//! Extract file-local review units, lexical bindings, and candidate uses from a
//! single decoded JavaScript, TypeScript, or JSX file.
//!
//! Two concepts stay separate during traversal:
//! - **Owner (`Collector::owner`)**: the review unit whose behavior changes when
//!   a referenced target changes. An arrow function assigned to a variable
//!   (`const save = () => ...`) becomes its own review unit named `save`, while
//!   an inline callback passed to `items.forEach(x => ...)` attributes its uses
//!   to the enclosing function so edits flag the enclosing caller.
//! - **Lexical scope (`Collector::scope`)**: where bare identifiers are looked
//!   up. Inline callbacks, `for..of` loops, and classes introduce their own
//!   scopes so parameters or loop variables do not collide with sibling code.
//!
//! Module specifiers are recorded raw in `Facts::specifiers` and resolved later
//! by [`crate::link_modules`] once the full snapshot is known. All byte spans
//! refer to the supplied UTF-8 buffer.

use codalu_core::{
    Access, CallShape, Facts, LintKind, LocalKind, Scope, SiteKind, Unit, digest, join,
};
use oxc_ast::ast::*;
use oxc_ast_visit::{Visit, walk};
use oxc_semantic::{Scoping, SemanticBuilder, SymbolId};
use oxc_span::{GetSpan, SourceType, Span};
use oxc_syntax::{
    operator::{AssignmentOperator, BinaryOperator},
    scope::{ScopeFlags, ScopeId},
};
use std::{collections::HashMap, path::Path};

/// Parse one decoded JS/TS/JSX buffer into unlinked file-local [`Facts`].
///
/// Selects the Oxc grammar from `path` (enabling JSX automatically for plain
/// JavaScript files) without opening `path` on disk. Any unsupported extension,
/// fatal parse error, or syntax error diagnostic returns [`Facts::broken`] so a
/// broken file falls back to word hits and a coverage gap instead of silently
/// dropping callers.
///
/// Seeds `Facts::exports` from Oxc's module record and runs
/// `SemanticBuilder::new_compiler()` so identifier references can distinguish
/// runtime reads from type-only or write-only positions and assignments resolve
/// to their declaring lexical scope.
///
/// Args:
/// - `text`: Decoded UTF-8 source small enough for Oxc's `u32` byte spans.
/// - `path`: Filename used solely to pick the JS/TS/JSX/d.ts dialect; never opened.
///
/// Returns:
/// Unlinked file-local [`Facts`], or [`Facts::broken`] on unsupported dialect
/// or syntax error.
pub fn extract(text: &str, path: &Path) -> Facts {
    let Ok(mut mode) = SourceType::from_path(path) else {
        return Facts::broken(text, "unsupported dialect".into());
    };
    if mode.is_javascript() {
        mode = mode.with_jsx(true);
    }
    let arena = oxc_allocator::Allocator::default();
    let parsed = oxc_parser::Parser::new(&arena, text, mode).parse();
    if parsed.fatal_error || parsed.diagnostics.errors().next().is_some() {
        return Facts::broken(text, "JavaScript or TypeScript syntax error".into());
    }
    let mut f = Facts::new(text);
    f.exports.extend(
        parsed
            .module_record
            .exported_bindings
            .keys()
            .map(|n| n.as_str().to_owned()),
    );
    let analysis = SemanticBuilder::new_compiler().build(&parsed.program);
    let mut v = Collector {
        text,
        comments: &parsed.program.comments,
        f,
        owner: 0,
        scope: Scope::Unit(0),
        scoping: analysis.semantic.scoping(),
        oxc_scopes: HashMap::new(),
        temp_counter: 0,
        typed: mode.is_typescript(),
        access: None,
        callback_elem: None,
        callback_label: None,
        callback_depth: 0,
        valueless: vec![],
        own_exports: vec![],
        member_writes: vec![],
    };
    v.visit_program(&parsed.program);
    v.settle_names();
    v.f.finish(text)
}

/// How many hexadecimal digits of the hash of a call's title a scope's label has. Two titles with
/// the same digits only get numbers, as two equal titles do.
const TITLE_HASH_CHARS: usize = 8;

/// Mutation mode active on the exact member expression targeted by an enclosing
/// assignment, loop, update (`++`/`--`/compound assign), or `delete` operator.
#[derive(Clone, Copy)]
enum Mutation {
    /// Simple assignment (`=`), destructuring, or `for..of`/`for..in` target that writes the
    /// property without reading it.
    Assign,
    /// Compound assignment (`+=`, etc.) or `++`/`--` that both reads and writes the property.
    Update,
    /// `delete obj.prop` removing the target property.
    Delete,
}

/// One value assigned to a member (`this.store = x`, `box.inner.store = x`).
struct MemberWrite {
    /// Scope that declares the receiver's root variable, or the class itself for `this`.
    scope: String,
    /// Receiver path below `scope` (`box.inner`), or `""` for `this`. A write below a member of
    /// `this` has one entry for `box` and one for `this.box`.
    receiver: String,
    /// Name of the assigned property.
    property: String,
    /// Entry for `Facts::types`: a deferred right-hand side, or `"?"`.
    value: String,
}
impl MemberWrite {
    /// Name what the property is assigned on.
    ///
    /// Returns:
    /// File-local path of the receiver, which is the class for `this`.
    fn owner(&self) -> String {
        join(&self.scope, &self.receiver)
    }
    /// Name the property as `Facts::types` does.
    ///
    /// Returns:
    /// File-local binding key of the property.
    fn key(&self) -> String {
        join(&self.owner(), &self.property)
    }
}

/// Traversal state for indexing one parsed JS/TS file into [`Facts`].
///
/// Tracks `owner` (review unit) separately from `scope` (lexical lookup), uses
/// Oxc's `scoping` to ignore type-only and write-only identifier references and
/// resolve declaring scopes on assignments, and propagates `access` only to the
/// exact span of a mutated property target.
struct Collector<'s> {
    /// Decoded UTF-8 source buffer used to slice exact AST spans.
    text: &'s str,
    /// Comments collected by Oxc in source order with exact spans and kinds.
    comments: &'s [Comment],
    /// Accumulated file-local facts being constructed.
    f: Facts,
    /// Unit index credited with executing sites (stays at enclosing owner inside classes/callbacks).
    owner: usize,
    /// Active lexical scope (either a declaration unit or a local callback/loop scope).
    scope: Scope,
    /// Oxc semantic scoping table for filtering references and resolving declaring scopes.
    scoping: &'s Scoping,
    /// Mapping from Oxc `ScopeId`s entered by Codalu to the corresponding [`Scope`].
    oxc_scopes: HashMap<ScopeId, Scope>,
    /// Monotonic counter for synthetic destructuring/parameter/loop base placeholders.
    temp_counter: u32,
    /// `true` for TypeScript dialects (enables missing-annotation boundary lints).
    typed: bool,
    /// Exact target span and mutation kind for an enclosing assignment, loop target, update,
    /// or `delete`.
    access: Option<(Span, Mutation)>,
    /// Deferred element expression (`=outer_scope\0recv#iter`) passed into the first unannotated
    /// parameter of an inline collection callback (`items.forEach(x => ...)`).
    callback_elem: Option<String>,
    /// Label for the scope of the anonymous function that is visited next
    /// ([`Collector::callback_label_of`]); taken when any function is entered.
    callback_label: Option<String>,
    /// Nesting depth of anonymous inline callbacks (`function (...) {}` / `x => ...`)
    /// relative to `self.owner`. Zero directly inside a named unit's body (including
    /// nested block, loop, `catch`, and `switch` scopes), so `return` statements record
    /// `returned_expr` for `self.owner` without leaking returns from inline callbacks.
    callback_depth: usize,
    /// Keys of variables declared without annotation and initializer (`let x;`,
    /// `for (const k in obj)`), for [`Collector::settle_names`].
    valueless: Vec<String>,
    /// Module-level names that CommonJS exports under the same name (`module.exports = { save }`).
    own_exports: Vec<String>,
    /// Values assigned to members, bound by [`Collector::settle_member_writes`].
    member_writes: Vec<MemberWrite>,
}
impl<'s> Collector<'s> {
    /// Slice the exact UTF-8 source text for an AST span.
    ///
    /// Panics if `s.start..s.end` is out of bounds or not on UTF-8 character
    /// boundaries in `self.text`.
    ///
    /// Args:
    /// - `s`: Byte span from `self.text`.
    ///
    /// Returns:
    /// Borrowed slice of `self.text` covered by `s`.
    fn src(&self, s: Span) -> &'s str {
        &self.text[s.start as usize..s.end as usize]
    }
    /// Qualify a local name with the current lexical scope prefix.
    ///
    /// Args:
    /// - `n`: Bare identifier, or `""` to obtain just the current scope prefix.
    ///
    /// Returns:
    /// File-local name qualified by `self.scope`.
    fn name(&self, n: &str) -> String {
        join(self.f.scope_name(self.scope), n)
    }
    /// Record a candidate use site under `self.owner` while retaining `self.scope`
    /// for later name resolution.
    ///
    /// Args:
    /// - `s`: Byte span of the supporting syntax node.
    /// - `kind`: Operation kind (call, read, write, assign, return, etc.).
    /// - `expr`: Normalized lookup spelling.
    /// - `args`: Written call arguments, or expected type for `Assign`/`Return` sites.
    fn site(&mut self, s: Span, kind: SiteKind, expr: &str, args: Vec<String>) {
        self.f.site(self.owner, s.start, s.end, kind, expr, args);
        self.f.sites.last_mut().unwrap().scope = self.scope;
    }

    /// Register a raw `(source, export_name)` entry in `self.f.specifiers` so
    /// [`crate::link_modules`] can resolve it against any snapshot without
    /// re-parsing this file.
    ///
    /// Args:
    /// - `source`: Raw module specifier string (e.g. `"./store.js"` or `"react"`).
    /// - `name`: Imported/re-exported binding name, `"default"` for default imports,
    ///   or `""` for namespace, wildcard, or side-effect imports.
    ///
    /// Returns:
    /// Combined specifier key (`join(source, name)`) referenced by aliases and sites.
    fn link(&mut self, source: &str, name: &str) -> String {
        let key = join(source, name);
        self.f
            .specifiers
            .insert(key.clone(), (source.to_owned(), name.to_owned()));
        key
    }

    /// Allocate a fresh synthetic local placeholder name (e.g. `<param@0>`, `<destr@1>`).
    ///
    /// Args:
    /// - `prefix`: Human-readable tag indicating the placeholder's origin.
    ///
    /// Returns:
    /// Distinct file-local placeholder identifier.
    fn fresh_temp(&mut self, prefix: &str) -> String {
        let id = self.temp_counter;
        self.temp_counter += 1;
        format!("<{prefix}@{id}>")
    }

    /// Resolve an Oxc semantic [`SymbolId`] to its declaring Codalu [`Scope`].
    ///
    /// Walks Oxc's parent scope chain from `symbol_scope_id(sym_id)` until
    /// hitting a scope registered in `self.oxc_scopes` (falling back to the
    /// top-level module scope `Scope::Unit(0)`).
    ///
    /// Args:
    /// - `sym_id`: Semantic symbol identifier from `self.scoping`.
    ///
    /// Returns:
    /// The Codalu lexical [`Scope`] owning `sym_id`.
    fn symbol_scope(&self, sym_id: SymbolId) -> Scope {
        for sid in self
            .scoping
            .scope_ancestors(self.scoping.symbol_scope_id(sym_id))
        {
            if let Some(&scope) = self.oxc_scopes.get(&sid) {
                return scope;
            }
        }
        Scope::Unit(0)
    }

    /// Resolve the declaring Codalu [`Scope`] for a [`BindingIdentifier`],
    /// honoring `var` hoisting out of block/`for..of` scopes via `self.scoping`.
    ///
    /// Args:
    /// - `id`: Binding identifier AST node.
    ///
    /// Returns:
    /// Declaring [`Scope`], or `self.scope` if Oxc recorded no symbol ID.
    fn binding_scope(&self, id: &BindingIdentifier) -> Scope {
        id.symbol_id
            .get()
            .map_or(self.scope, |sym| self.symbol_scope(sym))
    }

    /// Resolve the declaring Codalu [`Scope`] for an [`IdentifierReference`],
    /// finding outer `let`/`var` bindings when reassigned inside loops, arrows,
    /// or inner functions.
    ///
    /// Args:
    /// - `id`: Identifier reference AST node.
    ///
    /// Returns:
    /// Declaring [`Scope`] when bound by Oxc semantic analysis, otherwise `self.scope`.
    fn reference_scope(&self, id: &IdentifierReference) -> Scope {
        id.reference_id
            .get()
            .and_then(|rid| self.scoping.get_reference(rid).symbol_id())
            .map_or(self.scope, |sym| self.symbol_scope(sym))
    }

    /// Say whether names declared in a scope can be used as members of a module or namespace.
    ///
    /// Args:
    /// - `scope`: Declaring scope.
    ///
    /// Returns:
    /// `true` for the file's top level and the body of a TypeScript namespace.
    fn is_module(&self, scope: Scope) -> bool {
        matches!(scope, Scope::Unit(i) if self.f.units[i as usize].kind == "module")
    }

    /// Check whether an identifier reference matches `name` and has no local
    /// lexical declaration in `self.scoping` (e.g. global CommonJS `require`,
    /// `module`, or `exports`).
    ///
    /// Args:
    /// - `id`: Identifier reference node to inspect.
    /// - `name`: Expected global identifier spelling.
    ///
    /// Returns:
    /// `true` when `id` spells `name` and is not shadowed by a local binding.
    fn is_unbound_global(&self, id: &IdentifierReference, name: &str) -> bool {
        id.name == name
            && id
                .reference_id
                .get()
                .and_then(|rid| self.scoping.get_reference(rid).symbol_id())
                .is_none()
    }

    /// Walk backward from `at` over leading modifier/declaration keywords
    /// (`export`, `default`, `declare`, `abstract`, `const`, `let`, `var`) on
    /// identifier boundaries so attached JSDoc and directive comments before
    /// `export const fn = ...` or multiline `export\nclass C` are found.
    ///
    /// Args:
    /// - `at`: Byte offset of the inner declaration node in `self.text`.
    ///
    /// Returns:
    /// Byte offset immediately before any contiguous leading keywords.
    fn decl_start(&self, at: u32) -> u32 {
        let mut pos = (at as usize).min(self.text.len());
        loop {
            let trimmed = self.text[..pos].trim_end();
            pos = trimmed.len();
            // Never strip keywords from inside or at the end of a comment (`// do not export`).
            let idx = self
                .comments
                .partition_point(|c| (c.span.start as usize) < pos);
            if idx > 0 && (self.comments[idx - 1].span.end as usize) >= pos {
                return pos as u32;
            }
            let mut stripped = false;
            for kw in [
                "export", "default", "declare", "abstract", "const", "let", "var",
            ] {
                if let Some(before) = trimmed.strip_suffix(kw) {
                    let boundary = before
                        .chars()
                        .next_back()
                        .is_none_or(|c| !(c.is_ascii_alphanumeric() || c == '_' || c == '$'));
                    if boundary {
                        pos = before.len();
                        stripped = true;
                        break;
                    }
                }
            }
            if !stripped {
                return pos as u32;
            }
        }
    }

    /// Collect the comments from `self.comments` that precede `decl_start` with only
    /// whitespace in between. Blank lines may separate the last comment from the
    /// declaration; a blank line between two comments ends the collection.
    ///
    /// Args:
    /// - `at`: Declaration start byte offset before keyword stripping.
    ///
    /// Returns:
    /// Contiguous leading comments in source order.
    fn leading_comments(&self, at: u32) -> Vec<&'s Comment> {
        let decl_start = self.decl_start(at);
        let idx = self.comments.partition_point(|c| c.span.end <= decl_start);
        let mut cursor = decl_start as usize;
        let mut collected = vec![];
        for c in self.comments[..idx].iter().rev() {
            let end = c.span.end as usize;
            if end > cursor {
                continue;
            }
            let gap = &self.text[end..cursor];
            if !gap.trim().is_empty() || gap.split('\n').count() > 2 {
                break;
            }
            collected.push(c);
            cursor = c.span.start as usize;
        }
        collected.reverse();
        collected
    }

    /// Find the nearest `/** ... */` JSDoc block immediately preceding a
    /// declaration (including across `export`, `default`, `declare`, `abstract`,
    /// `const`, `let`, and `var` keywords or intervening line comments).
    ///
    /// Args:
    /// - `at`: Start byte offset of the declaration in `self.text`.
    ///
    /// Returns:
    /// The matched JSDoc comment including `/**` and `*/`, or `""` if none matches.
    fn documentation(&self, at: u32) -> &'s str {
        for c in self.leading_comments(at).into_iter().rev() {
            if matches!(
                c.kind,
                CommentKind::SingleLineBlock | CommentKind::MultiLineBlock
            ) {
                let raw = self.src(c.span);
                if raw.starts_with("/**") && raw.len() >= 5 {
                    return raw;
                }
            }
        }
        ""
    }

    /// Register a declaration unit, extending `unit.start` backward to include
    /// any attached JSDoc comment so editing a method's doc changes only that
    /// method's own-text hash rather than the enclosing class's hash.
    ///
    /// Maps well-known symbol methods (`[Symbol::iterator]`,
    /// `[Symbol::asyncIterator]`, `[Symbol::toPrimitive]`) to language
    /// convention IDs. Panics if `span.start` or `end` are out of bounds,
    /// inverted, or not valid UTF-8 boundaries in `self.text`.
    ///
    /// Args:
    /// - `span`: Complete declaration span in `self.text`.
    /// - `name`: Local declaration name or normalized property name.
    /// - `kind`: Unit category (`"class"`, `"function"`, `"method"`, `"get"`, `"set"`, `"module"`).
    /// - `end`: Exclusive byte end of the declaration header/signature.
    /// - `bases`: Written base classes, implemented interfaces, or `"Protocol"`.
    /// - `overload`: `true` for bodyless overload signatures that a later definition may absorb.
    ///
    /// Returns:
    /// Index of the created or merged unit in `self.f.units`.
    fn define(
        &mut self,
        span: Span,
        name: &str,
        kind: &'static str,
        end: u32,
        bases: Vec<String>,
        overload: bool,
    ) -> usize {
        self.define_in(self.scope, span, name, kind, end, bases, overload)
    }

    /// Register a declaration unit inside an explicit lexical `target_scope`
    /// (supporting `var`-hoisted functions alongside ordinary declarations).
    ///
    /// Args:
    /// - `target_scope`: Lexical scope receiving the new unit's qualified name.
    /// - `span`: Complete declaration span in `self.text`.
    /// - `name`: Local declaration name or normalized property name.
    /// - `kind`: Unit category (`"class"`, `"function"`, `"method"`, `"get"`, `"set"`, `"module"`).
    /// - `end`: Exclusive byte end of the declaration header/signature.
    /// - `bases`: Written base classes, implemented interfaces, or `"Protocol"`.
    /// - `overload`: `true` for bodyless overload signatures that a later definition may absorb.
    ///
    /// Returns:
    /// Index of the created or merged unit in `self.f.units`.
    #[allow(clippy::too_many_arguments)]
    fn define_in(
        &mut self,
        target_scope: Scope,
        span: Span,
        name: &str,
        kind: &'static str,
        end: u32,
        bases: Vec<String>,
        overload: bool,
    ) -> usize {
        let convention = matches!(
            name,
            "[Symbol::iterator]" | "[Symbol::asyncIterator]" | "[Symbol::toPrimitive]"
        )
        .then(|| format!("convention.{}", name.replace("::", ".")));
        // Pull attached JSDoc into the unit's own span so editing a method's
        // comment invalidates only that method, not the enclosing class.
        let doc = self.documentation(span.start);
        let start = if doc.is_empty() {
            span.start
        } else {
            self.text[..span.start as usize]
                .rfind(doc)
                .map_or(span.start, |i| i as u32)
        };
        let qualified = join(self.f.scope_name(target_scope), name);
        self.f.define(
            Unit {
                name: qualified,
                kind,
                convention,
                start,
                end: span.end,
                signature: self.text[span.start as usize..end as usize].trim().into(),
                doc: doc.into(),
                bases,
                overload,
                ..Default::default()
            },
            self.text,
        )
    }

    /// Push into the lexical scope of a unit or of an anonymous function, record `oxc_scope`
    /// in `self.oxc_scopes` when present, and return the prior `(owner, scope)`
    /// pair so the caller can restore it on exit.
    ///
    /// Named functions, methods, and namespaces become both the active `scope`
    /// and `owner`. Classes (and interfaces/structural types) update only `scope`,
    /// keeping `owner` at the enclosing unit; an anonymous function (`id = None`) allocates
    /// a fresh `Scope::Local` while keeping `owner`. Takes `self.callback_label` in any case.
    ///
    /// Args:
    /// - `id`: Target unit index in `self.f.units`, or `None` for an anonymous function.
    /// - `oxc_scope`: Oxc `ScopeId` of the entered AST node, if any.
    ///
    /// Returns:
    /// Previous `(owner, scope)` pair to restore after visiting the body.
    fn enter_oxc(&mut self, id: Option<usize>, oxc_scope: Option<ScopeId>) -> (usize, Scope) {
        let label = self.callback_label.take();
        let Some(i) = id else {
            let label = label.as_deref().unwrap_or("function");
            return self.enter_local(label, LocalKind::Function, oxc_scope);
        };
        let previous = (self.owner, self.scope);
        self.scope = Scope::Unit(i as u32);
        if self.f.units[i].kind != "class" {
            self.owner = i;
        }
        if let Some(sid) = oxc_scope {
            self.oxc_scopes.insert(sid, self.scope);
        }
        previous
    }

    /// Push into a fresh local scope below the current one, keeping `owner`, and record
    /// `oxc_scope` in `self.oxc_scopes` when present.
    ///
    /// Args:
    /// - `label`: What the scope is ([`Facts::local_scope`]).
    /// - `kind`: Whether it is a function's.
    /// - `oxc_scope`: Oxc `ScopeId` of the entered AST node, if any.
    ///
    /// Returns:
    /// Previous `(owner, scope)` pair to restore after visiting the node.
    fn enter_local(
        &mut self,
        label: &str,
        kind: LocalKind,
        oxc_scope: Option<ScopeId>,
    ) -> (usize, Scope) {
        let previous = (self.owner, self.scope);
        self.scope = self.f.local_scope(&self.name(""), label, kind);
        if let Some(sid) = oxc_scope {
            self.oxc_scopes.insert(sid, self.scope);
        }
        previous
    }

    /// Say whether an argument is an arrow function or a function expression.
    ///
    /// Args:
    /// - `argument`: The argument, possibly in parentheses.
    ///
    /// Returns:
    /// True if so.
    fn is_function(argument: &Argument) -> bool {
        argument.as_expression().is_some_and(|e| {
            matches!(
                Self::unwrap_parens(e),
                Expression::ArrowFunctionExpression(_) | Expression::FunctionExpression(_)
            )
        })
    }

    /// Visit one argument of a call; the scope of an anonymous function gets a label of the call
    /// ([`Self::callback_label_of`]).
    ///
    /// Args:
    /// - `callee`: The called expression.
    /// - `arguments`: All arguments of the call.
    /// - `argument`: The one to visit.
    fn visit_labelled<'a>(
        &mut self,
        callee: &Expression<'a>,
        arguments: &[Argument<'a>],
        argument: &Argument<'a>,
    ) {
        if Self::is_function(argument) {
            self.callback_label = Some(self.callback_label_of(callee, arguments));
        }
        self.visit_argument(argument);
    }

    /// Label the callbacks of a call with what the call says about them.
    ///
    /// Args:
    /// - `callee`: The called expression.
    /// - `arguments`: The arguments of the call.
    ///
    /// Returns:
    /// The last name of the callee (`it`, `then`; `each` for `it.each(rows)(...)`), or `call`
    /// if the callee is neither an identifier nor a plain `a.b` access. When the call has a
    /// string among its arguments, a hash of the first one follows, so that `it("adds", ...)`
    /// and `it("removes", ...)` have labels of their own.
    fn callback_label_of(&self, callee: &Expression, arguments: &[Argument]) -> String {
        let mut called = Self::unwrap_parens(callee);
        while let Expression::CallExpression(call) = called {
            called = Self::unwrap_parens(&call.callee);
        }
        let name = match called {
            Expression::Identifier(id) => id.name.as_str(),
            Expression::StaticMemberExpression(member) => member.property.name.as_str(),
            _ => "call",
        };
        let title = arguments.iter().find_map(|argument| match argument {
            Argument::StringLiteral(text) => text.value.as_str().map(str::to_owned),
            Argument::TemplateLiteral(text) => Some(self.src(text.span).trim_matches('`').into()),
            _ => None,
        });
        match title {
            Some(title) => format!("{name}-{}", &digest(title.as_bytes())[..TITLE_HASH_CHARS]),
            None => name.to_owned(),
        }
    }

    /// Walk a block, loop, `catch`, or `switch` node inside a fresh local
    /// [`Scope`] whenever Oxc assigned it an unregistered `ScopeId` with lexical
    /// bindings, restoring `(owner, scope)` on exit.
    ///
    /// Nodes without lexical bindings in Oxc's scoping table are walked directly
    /// in the current scope, while hoisted `var` declarations continue resolving
    /// to their enclosing function scope via [`Self::binding_scope`].
    ///
    /// Args:
    /// - `scope_id`: Oxc `ScopeId` attached to the visited node, if any.
    /// - `walk_fn`: Closure invoking the node's `oxc_ast_visit::walk::walk_*` helper.
    fn with_lexical_scope(&mut self, scope_id: Option<ScopeId>, walk_fn: impl FnOnce(&mut Self)) {
        if let Some(sid) = scope_id
            && !self.oxc_scopes.contains_key(&sid)
            && !self.scoping.get_bindings(sid).is_empty()
        {
            let before = self.enter_local("block", LocalKind::Block, Some(sid));
            walk_fn(self);
            (self.owner, self.scope) = before;
            return;
        }
        walk_fn(self);
    }

    /// Record generic type parameter upper bounds (`extends Constraint`) in
    /// `self.f.type_bounds` under the current scope. Unconstrained parameters
    /// are stored as `"?"`.
    ///
    /// Args:
    /// - `params`: Optional `<T extends ...>` type parameter list on the current declaration.
    fn bounds(&mut self, params: Option<&TSTypeParameterDeclaration>) {
        for p in params.into_iter().flat_map(|x| &x.params) {
            self.f.type_bounds.insert(
                self.name(p.name.name.as_str()),
                p.constraint
                    .as_ref()
                    .map_or("?", |t| self.src(t.span()))
                    .to_owned(),
            );
        }
    }

    /// Extract the static property name from a [`PropertyKey`], returning `None`
    /// for dynamic computed keys so callers can emit `LintKind::DynamicLookup`.
    ///
    /// Args:
    /// - `key`: AST property key from an object pattern, type literal, or object literal.
    ///
    /// Returns:
    /// Static member spelling, or `None` for a dynamic expression key.
    fn static_property_name(&self, key: &PropertyKey) -> Option<String> {
        match key {
            PropertyKey::StaticIdentifier(id) => Some(id.name.as_str().to_owned()),
            PropertyKey::PrivateIdentifier(id) => Some(format!("#{}", id.name)),
            PropertyKey::StaticStringLiteral(s) | PropertyKey::StringLiteral(s) => {
                s.value.as_str().map(str::to_owned)
            }
            PropertyKey::StaticNumericLiteral(n) => Some(self.src(n.span).to_owned()),
            PropertyKey::NumericLiteral(n) => Some(self.src(n.span).to_owned()),
            _ => None,
        }
    }

    /// Normalize a TypeScript type AST node into a lookup string, converting
    /// TypeScript tuple syntax (`[A, B]`) into `tuple[A, B]` so element
    /// projections (`#0`, `#1`) resolve fixed-position tuple members uniformly.
    ///
    /// Only a tuple without a rest element is converted, and only at the top of the
    /// type, in parentheses, or as an element of another converted tuple. Every other
    /// type, including one that contains a tuple (`[A, B] | null`), keeps its source text.
    ///
    /// Args:
    /// - `ty`: Parsed TypeScript type AST node.
    ///
    /// Returns:
    /// Normalized type spelling for bindings, parameters, and return types.
    fn type_text(&self, ty: &TSType) -> String {
        match ty {
            TSType::TSParenthesizedType(p) => self.type_text(&p.type_annotation),
            TSType::TSNamedTupleMember(m) => self.tuple_element_text(&m.element_type),
            TSType::TSTupleType(t)
                if !t
                    .element_types
                    .iter()
                    .any(|e| matches!(e, TSTupleElement::TSRestType(_))) =>
            {
                let items = t
                    .element_types
                    .iter()
                    .map(|elem| self.tuple_element_text(elem))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("tuple[{items}]")
            }
            _ => self.src(ty.span()).to_owned(),
        }
    }

    /// Render one element inside a [`TSTupleType`] as an element type string.
    ///
    /// Args:
    /// - `elem`: Tuple element AST node (bare type, optional element, or named label).
    ///
    /// Returns:
    /// Element type spelling, or `"?"` if an inner type cannot be extracted.
    fn tuple_element_text(&self, elem: &TSTupleElement) -> String {
        match elem {
            TSTupleElement::TSOptionalType(opt) => self.type_text(&opt.type_annotation),
            TSTupleElement::TSRestType(rest) => self.type_text(&rest.type_annotation),
            _ => elem
                .as_ts_type()
                .map_or_else(|| "?".to_owned(), |t| self.type_text(t)),
        }
    }

    /// Recursively bind inline object-type literal members (`{ room: Room }`)
    /// under `prefix` in `self.f.types` so `props.room` and destructured
    /// `{ room }: { room: Room }` parameters resolve without artificial locals.
    ///
    /// Args:
    /// - `prefix`: File-local binding path owning the object-typed value.
    /// - `ty`: TypeScript type AST node attached to that binding.
    fn bind_type_annotation(&mut self, prefix: &str, ty: &TSType) {
        match ty {
            TSType::TSParenthesizedType(p) => self.bind_type_annotation(prefix, &p.type_annotation),
            TSType::TSTypeLiteral(lit) => {
                for member in &lit.members {
                    if let TSSignature::TSPropertySignature(prop) = member
                        && let Some(name) = self.static_property_name(&prop.key)
                        && let Some(ta) = &prop.type_annotation
                    {
                        let key = join(prefix, &name);
                        self.f
                            .bind(key.clone(), self.type_text(&ta.type_annotation));
                        self.bind_type_annotation(&key, &ta.type_annotation);
                    }
                }
            }
            TSType::TSIntersectionType(inter) => {
                for arm in &inter.types {
                    self.bind_type_annotation(prefix, arm);
                }
            }
            TSType::TSUnionType(union) => {
                for arm in &union.types {
                    if !matches!(
                        arm,
                        TSType::TSNullKeyword(_) | TSType::TSUndefinedKeyword(_)
                    ) {
                        self.bind_type_annotation(prefix, arm);
                    }
                }
            }
            _ => {}
        }
    }

    /// Recursively bind a destructuring [`BindingPattern`] against `base`,
    /// emitting `SiteKind::Read` for each statically named object property of a known
    /// `base` and recording index projections (`#0`, `#1`, ...) for array patterns.
    ///
    /// Rest elements, targets of computed keys and everything below an unknown `base`
    /// are bound to `"?"`; a computed key also records a `LintKind::DynamicLookup` lint.
    /// A default value is bound in addition to the extracted value.
    ///
    /// Args:
    /// - `pat`: Destructuring or identifier binding pattern.
    /// - `base`: Normalized expression or synthetic temp representing the pattern's input,
    ///   or `"?"` when it is unknown.
    /// - `assign_scope`: Lexical scope name where `base` resolves (for cross-scope defaults/bindings).
    /// - `alias_top`: When `true` and `base` is a static path at module scope, also record `value_aliases`.
    fn bind_pattern(
        &mut self,
        pat: &BindingPattern,
        base: &str,
        assign_scope: &str,
        alias_top: bool,
    ) {
        match pat {
            BindingPattern::BindingIdentifier(id) => {
                let decl_scope = self.binding_scope(id);
                let key = join(self.f.scope_name(decl_scope), id.name.as_str());
                let binding = if base == "?" {
                    "?".to_owned()
                } else if decl_scope == self.scope {
                    format!("={base}")
                } else {
                    format!("={assign_scope}\0{base}")
                };
                self.f.bind(key.clone(), binding);
                if alias_top
                    && base != "?"
                    && decl_scope == Scope::Unit(0)
                    && !base.starts_with('<')
                {
                    self.f.alias_value(key, base.to_owned());
                }
            }
            BindingPattern::AssignmentPattern(ap) => {
                self.bind_pattern(&ap.left, base, assign_scope, alias_top);
                self.bind_default(ap, assign_scope);
            }
            BindingPattern::ObjectPattern(obj) => {
                for prop in &obj.properties {
                    let Some(pname) = self.static_property_name(&prop.key) else {
                        self.f.lint.push((
                            prop.span.start,
                            LintKind::DynamicLookup,
                            "computed destructuring key".into(),
                        ));
                        self.bind_pattern(&prop.value, "?", assign_scope, false);
                        continue;
                    };
                    if base == "?" {
                        self.bind_pattern(&prop.value, "?", assign_scope, false);
                    } else {
                        let member_expr = join(base, &pname);
                        self.site(prop.span, SiteKind::Read, &member_expr, vec![]);
                        self.bind_pattern(&prop.value, &member_expr, assign_scope, alias_top);
                    }
                }
                if let Some(rest) = &obj.rest {
                    self.bind_pattern(&rest.argument, "?", assign_scope, false);
                }
            }
            BindingPattern::ArrayPattern(arr) => {
                for (idx, elem) in arr.elements.iter().enumerate() {
                    if let Some(inner) = elem.as_binding_pattern() {
                        if base == "?" {
                            self.bind_pattern(inner, "?", assign_scope, false);
                        } else {
                            let elem_expr = format!("{base}#{idx}");
                            self.bind_pattern(inner, &elem_expr, assign_scope, false);
                        }
                    }
                }
                if let Some(rest) = &arr.rest {
                    self.bind_pattern(&rest.argument, "?", assign_scope, false);
                }
            }
        }
    }

    /// Bind the target of a pattern element with a default (`{ save = fallback }`) to the
    /// default value, in addition to its other bindings.
    ///
    /// Args:
    /// - `ap`: Pattern element with its default.
    /// - `assign_scope`: Lexical scope name where the default is evaluated.
    fn bind_default(&mut self, ap: &AssignmentPattern, assign_scope: &str) {
        let rhs = self.expr_key(&ap.right);
        if let BindingPattern::BindingIdentifier(id) = &ap.left {
            let decl_scope = self.binding_scope(id);
            let key = join(self.f.scope_name(decl_scope), id.name.as_str());
            let binding = if decl_scope == self.scope {
                format!("={rhs}")
            } else {
                format!("={assign_scope}\0{rhs}")
            };
            self.f.bind(key, binding);
        } else {
            let temp = self.fresh_temp("default");
            self.f
                .bind(self.name(&temp), format!("={assign_scope}\0{rhs}"));
            let local_scope = self.name("");
            self.bind_pattern(&ap.left, &temp, &local_scope, false);
        }
    }

    /// Recursively bind an [`AssignmentTarget`] (`x`, `({ close } = obj)`,
    /// `[a, b] = pair`, or member target) against `base` in each target
    /// identifier's declaring scope.
    ///
    /// Object patterns also emit `SiteKind::Read` for each statically named property of a
    /// known `base`. A computed key in a pattern records a `LintKind::DynamicLookup` lint,
    /// and its target, like a rest element, is bound to `"?"`.
    ///
    /// A member target with a dynamic key (`obj[key] = x`) binds nothing. The
    /// visitor of that member reports it as `LintKind::DynamicLookup`.
    ///
    /// Args:
    /// - `target`: Left-hand assignment target pattern or expression.
    /// - `base`: Normalized expression or synthetic temp for the right-hand value.
    /// - `assign_scope`: Lexical scope name where `base` is evaluated.
    /// - `alias_target`: Optional static RHS spelling for updating module-level `value_aliases`.
    fn bind_assignment_target(
        &mut self,
        target: &AssignmentTarget,
        base: &str,
        assign_scope: &str,
        alias_target: Option<&str>,
    ) {
        match target {
            AssignmentTarget::AssignmentTargetIdentifier(id) => {
                let decl_scope = self.reference_scope(id);
                let key = join(self.f.scope_name(decl_scope), id.name.as_str());
                let binding = if base == "?" {
                    "?".to_owned()
                } else {
                    format!("={assign_scope}\0{base}")
                };
                self.f.bind(key.clone(), binding);
                if let Some(rhs_alias) = alias_target
                    && self.is_module(decl_scope)
                {
                    self.f.alias_value(key, rhs_alias.to_owned());
                }
            }
            AssignmentTarget::TSAsExpression(x) => {
                self.bind_simple_expr_target(&x.expression, base, assign_scope, alias_target);
            }
            AssignmentTarget::TSSatisfiesExpression(x) => {
                self.bind_simple_expr_target(&x.expression, base, assign_scope, alias_target);
            }
            AssignmentTarget::TSNonNullExpression(x) => {
                self.bind_simple_expr_target(&x.expression, base, assign_scope, alias_target);
            }
            AssignmentTarget::TSTypeAssertion(x) => {
                self.bind_simple_expr_target(&x.expression, base, assign_scope, alias_target);
            }
            AssignmentTarget::StaticMemberExpression(m) => {
                self.bind_member_target(&m.object, m.property.name.as_str(), base, assign_scope);
            }
            AssignmentTarget::PrivateFieldExpression(m) => {
                let property = format!("#{}", m.field.name);
                self.bind_member_target(&m.object, &property, base, assign_scope);
            }
            AssignmentTarget::ComputedMemberExpression(m) => {
                if let Some(property) = Self::literal_key(m) {
                    self.bind_member_target(&m.object, property, base, assign_scope);
                }
            }
            AssignmentTarget::ObjectAssignmentTarget(obj) => {
                for prop in &obj.properties {
                    match prop {
                        AssignmentTargetProperty::AssignmentTargetPropertyIdentifier(p) => {
                            let pname = p.binding.name.as_str();
                            if base == "?" {
                                self.bind_assignment_id(&p.binding, "?", assign_scope);
                            } else {
                                let member_expr = join(base, pname);
                                self.site(p.span, SiteKind::Read, &member_expr, vec![]);
                                self.bind_assignment_id(&p.binding, &member_expr, assign_scope);
                            }
                            if let Some(init) = &p.init {
                                let rhs = self.expr_key(init);
                                self.bind_assignment_id(&p.binding, &rhs, assign_scope);
                            }
                        }
                        AssignmentTargetProperty::AssignmentTargetPropertyProperty(p) => {
                            let Some(pname) = self.static_property_name(&p.name) else {
                                self.f.lint.push((
                                    p.span.start,
                                    LintKind::DynamicLookup,
                                    "computed destructuring key".into(),
                                ));
                                self.bind_assignment_maybe_default(&p.binding, "?", assign_scope);
                                continue;
                            };
                            if base == "?" {
                                self.bind_assignment_maybe_default(&p.binding, "?", assign_scope);
                            } else {
                                let member_expr = join(base, &pname);
                                self.site(p.span, SiteKind::Read, &member_expr, vec![]);
                                self.bind_assignment_maybe_default(
                                    &p.binding,
                                    &member_expr,
                                    assign_scope,
                                );
                            }
                        }
                    }
                }
                if let Some(rest) = &obj.rest {
                    self.bind_assignment_target(&rest.target, "?", assign_scope, None);
                }
            }
            AssignmentTarget::ArrayAssignmentTarget(arr) => {
                for (idx, elem) in arr.elements.iter().enumerate() {
                    if let Some(inner) = elem.as_assignment_target_maybe_default() {
                        if base == "?" {
                            self.bind_assignment_maybe_default(inner, "?", assign_scope);
                        } else {
                            let elem_expr = format!("{base}#{idx}");
                            self.bind_assignment_maybe_default(inner, &elem_expr, assign_scope);
                        }
                    }
                }
                if let Some(rest) = &arr.rest {
                    self.bind_assignment_target(&rest.target, "?", assign_scope, None);
                }
            }
        }
    }

    /// Bind an [`IdentifierReference`] inside an assignment target in its
    /// declaring scope.
    ///
    /// Args:
    /// - `id`: Target identifier reference.
    /// - `base`: Normalized RHS expression or `"?"`.
    /// - `assign_scope`: Lexical scope name where `base` is evaluated.
    fn bind_assignment_id(&mut self, id: &IdentifierReference, base: &str, assign_scope: &str) {
        let decl_scope = self.reference_scope(id);
        let key = join(self.f.scope_name(decl_scope), id.name.as_str());
        let binding = if base == "?" {
            "?".to_owned()
        } else {
            format!("={assign_scope}\0{base}")
        };
        self.f.bind(key, binding);
    }

    /// Bind an [`AssignmentTargetMaybeDefault`] element in an object or array
    /// assignment pattern.
    ///
    /// Args:
    /// - `target`: Pattern element, optionally with an assignment default.
    /// - `base`: Element projection expression or `"?"`.
    /// - `assign_scope`: Lexical scope name where `base` and any default evaluate.
    fn bind_assignment_maybe_default(
        &mut self,
        target: &AssignmentTargetMaybeDefault,
        base: &str,
        assign_scope: &str,
    ) {
        match target {
            AssignmentTargetMaybeDefault::AssignmentTargetWithDefault(def) => {
                self.bind_assignment_target(&def.binding, base, assign_scope, None);
                let rhs = self.expr_key(&def.init);
                self.bind_assignment_target(&def.binding, &rhs, assign_scope, None);
            }
            _ => {
                if let Some(inner) = target.as_assignment_target() {
                    self.bind_assignment_target(inner, base, assign_scope, None);
                }
            }
        }
    }

    /// Unwrap expression-wrapped assignment targets (`(x as any) = ...`, `x! = ...`)
    /// to bind the underlying identifier or member target. As in
    /// [`Collector::bind_assignment_target`], a dynamic key binds nothing.
    ///
    /// Args:
    /// - `expr`: Inner expression of a type-asserted or non-null assignment target.
    /// - `base`: Normalized RHS expression.
    /// - `assign_scope`: Lexical scope name where `base` is evaluated.
    /// - `alias_target`: Optional static RHS spelling for module-level aliases.
    fn bind_simple_expr_target(
        &mut self,
        expr: &Expression,
        base: &str,
        assign_scope: &str,
        alias_target: Option<&str>,
    ) {
        match expr {
            Expression::ParenthesizedExpression(x) => {
                self.bind_simple_expr_target(&x.expression, base, assign_scope, alias_target);
            }
            Expression::TSAsExpression(x) => {
                self.bind_simple_expr_target(&x.expression, base, assign_scope, alias_target);
            }
            Expression::TSSatisfiesExpression(x) => {
                self.bind_simple_expr_target(&x.expression, base, assign_scope, alias_target);
            }
            Expression::TSNonNullExpression(x) => {
                self.bind_simple_expr_target(&x.expression, base, assign_scope, alias_target);
            }
            Expression::TSTypeAssertion(x) => {
                self.bind_simple_expr_target(&x.expression, base, assign_scope, alias_target);
            }
            Expression::Identifier(id) => {
                let decl_scope = self.reference_scope(id);
                let key = join(self.f.scope_name(decl_scope), id.name.as_str());
                self.f.bind(key.clone(), format!("={assign_scope}\0{base}"));
                if let Some(rhs_alias) = alias_target
                    && self.is_module(decl_scope)
                {
                    self.f.alias_value(key, rhs_alias.to_owned());
                }
            }
            Expression::StaticMemberExpression(m) => {
                self.bind_member_target(&m.object, m.property.name.as_str(), base, assign_scope);
            }
            Expression::PrivateFieldExpression(m) => {
                let property = format!("#{}", m.field.name);
                self.bind_member_target(&m.object, &property, base, assign_scope);
            }
            Expression::ComputedMemberExpression(m) => {
                if let Some(property) = Self::literal_key(m) {
                    self.bind_member_target(&m.object, property, base, assign_scope);
                }
            }
            _ => {}
        }
    }

    /// Return the property that a bracket access with a string-literal key names.
    ///
    /// Args:
    /// - `member`: Computed member expression (`obj["name"]` or `obj[expr]`).
    ///
    /// Returns:
    /// The key's value, or `None` for a dynamic key or one with a lone UTF-16 surrogate.
    fn literal_key<'a>(member: &ComputedMemberExpression<'a>) -> Option<&'a str> {
        match &member.expression {
            Expression::StringLiteral(name) => name.value.as_str(),
            _ => None,
        }
    }

    /// Note the value assigned to `object.property` in `self.member_writes`. Notes
    /// nothing when [`Collector::member_owner`] can't name the receiver.
    ///
    /// A write below a member of `this` (`this.box.store = x`) is also noted under that
    /// spelling, with `"?"` beside the value.
    ///
    /// Args:
    /// - `object`: Receiver expression of the member target.
    /// - `property`: Name of the assigned property.
    /// - `base`: Normalized RHS expression or `"?"`.
    /// - `assign_scope`: Lexical scope name where `base` is evaluated.
    fn bind_member_target(
        &mut self,
        object: &Expression,
        property: &str,
        base: &str,
        assign_scope: &str,
    ) {
        if let Some((scope, receiver)) = self.member_owner(object) {
            let value = if base == "?" {
                "?".to_owned()
            } else {
                format!("={assign_scope}\0{base}")
            };
            // A read of `this.box.store` is looked up under that spelling. A nested function
            // finds this entry too, and its `this` can be another object, so `"?"` is added.
            if !receiver.is_empty()
                && self
                    .f
                    .units
                    .iter()
                    .any(|u| u.name == scope && u.kind == "class")
            {
                for value in [value.clone(), "?".to_owned()] {
                    self.member_writes.push(MemberWrite {
                        scope: scope.clone(),
                        receiver: join("this", &receiver),
                        property: property.to_owned(),
                        value,
                    });
                }
            }
            self.member_writes.push(MemberWrite {
                scope,
                receiver,
                property: property.to_owned(),
                value,
            });
        }
    }

    /// Name the receiver of a member assignment target (`this.field`, `obj.field`,
    /// `obj.nested.field`).
    ///
    /// Resolves `this` to the nearest enclosing class, and identifier-rooted member
    /// chains in the root identifier's declaring scope. A nested regular function is
    /// treated like an arrow or a method: its `this` counts as the surrounding class,
    /// although it can be another object at run time. A string-literal key
    /// (`obj["nested"].field`) and a private field (`this.#box.field`) count as member
    /// names. Parentheses, `!`, and type assertions around a receiver are ignored.
    ///
    /// Args:
    /// - `object`: Receiver expression of the member target.
    ///
    /// Returns:
    /// `MemberWrite::scope` and `MemberWrite::receiver`, or `None` for `this` outside every
    /// class and for receivers that are not such a member chain (calls, dynamic keys).
    fn member_owner(&self, object: &Expression) -> Option<(String, String)> {
        let mut chain = vec![];
        let mut cur = object;
        loop {
            match cur.get_inner_expression() {
                Expression::ThisExpression(_) => {
                    // Walk outward from `self.scope` to the nearest `kind == "class"` unit,
                    // also out of nested functions. A top-level `function init(this: Box)`
                    // has none, so nothing is bound for it. `self.owner` can't start the
                    // walk: in a static block or a field initializer it is the unit around
                    // the class.
                    let mut cur = self.f.scope_name(self.scope);
                    let class_name = loop {
                        if let Some(u) = self.f.units.iter().find(|u| u.name == cur)
                            && u.kind == "class"
                        {
                            break Some(u.name.as_str());
                        }
                        match cur.rsplit_once('.') {
                            Some((parent_name, _)) => cur = parent_name,
                            None => break None,
                        }
                    };
                    chain.reverse();
                    return Some((class_name?.to_owned(), chain.join(".")));
                }
                Expression::Identifier(id) => {
                    let decl_scope = self.reference_scope(id);
                    chain.push(id.name.to_string());
                    chain.reverse();
                    return Some((self.f.scope_name(decl_scope).to_owned(), chain.join(".")));
                }
                Expression::StaticMemberExpression(m) => {
                    chain.push(m.property.name.to_string());
                    cur = &m.object;
                }
                Expression::ComputedMemberExpression(m) => {
                    chain.push(Self::literal_key(m)?.to_owned());
                    cur = &m.object;
                }
                Expression::PrivateFieldExpression(m) => {
                    chain.push(format!("#{}", m.field.name));
                    cur = &m.object;
                }
                _ => return None,
            }
        }
    }

    /// Resolve a static RHS alias string suitable for [`Facts::alias_value`] on a
    /// module-level binding when the RHS is an identifier or a static member path.
    ///
    /// The root identifier may be declared in the scope of any unit (module, namespace,
    /// function, ...). The alias is the plain spelling when that scope is `target_scope`,
    /// and otherwise starts with the declaring unit's name.
    ///
    /// Args:
    /// - `expr`: Assigned RHS expression.
    /// - `target_scope`: Declaring scope of the assigned variable (`Scope::Unit`).
    ///
    /// Returns:
    /// File-local alias spelling, or `None` for any other expression and for a root
    /// declared in a local scope (a block, loop or anonymous callback).
    fn static_value_alias(&self, expr: &Expression, target_scope: Scope) -> Option<String> {
        let mut cur = expr;
        loop {
            match cur {
                Expression::ParenthesizedExpression(p) => cur = &p.expression,
                Expression::TSNonNullExpression(n) => cur = &n.expression,
                Expression::Identifier(id) => {
                    let rhs_scope = self.reference_scope(id);
                    if rhs_scope == target_scope {
                        return Some(id.name.as_str().to_owned());
                    }
                    if let Scope::Unit(u) = rhs_scope {
                        return Some(join(&self.f.units[u as usize].name, id.name.as_str()));
                    }
                    return None;
                }
                Expression::StaticMemberExpression(m) => {
                    let mut parts = vec![m.property.name.as_str()];
                    let mut inner = &m.object;
                    while let Expression::StaticMemberExpression(nested) = inner {
                        parts.push(nested.property.name.as_str());
                        inner = &nested.object;
                    }
                    if let Expression::Identifier(root) = inner {
                        let rhs_scope = self.reference_scope(root);
                        parts.push(root.name.as_str());
                        parts.reverse();
                        let joined = parts.join(".");
                        if rhs_scope == target_scope {
                            return Some(joined);
                        }
                        if let Scope::Unit(u) = rhs_scope {
                            return Some(join(&self.f.units[u as usize].name, &joined));
                        }
                    }
                    return None;
                }
                _ => return None,
            }
        }
    }

    /// Add the bindings that depend on the whole file. Call it once, after the traversal.
    ///
    /// - A variable in `self.valueless` that nothing else gave a meaning is bound to `"?"`.
    ///   Otherwise a lookup would fall through to an outer variable of the same name.
    /// - A name in `self.own_exports` that has more than one meaning (declared here,
    ///   imported, assigned) is bound to itself. An example is
    ///   `const { save } = require("./a"); exports.save = save; exports.save = () => 1;`.
    ///   That binding keeps codalu from taking one of the meanings as the only one.
    fn settle_names(&mut self) {
        self.settle_member_writes();
        for key in std::mem::take(&mut self.valueless) {
            if !self.f.types.contains_key(&key)
                && !self.f.imports.contains_key(&key)
                && !self.f.units.iter().any(|u| u.name == key)
            {
                self.f.bind(key, "?".into());
            }
        }
        for name in std::mem::take(&mut self.own_exports) {
            let meanings = [
                self.f.units.iter().any(|u| u.name == name),
                self.f.imports.contains_key(&name),
                self.f.types.contains_key(&name) || self.f.value_aliases.contains_key(&name),
            ];
            if meanings.into_iter().filter(|m| *m).count() > 1 {
                let itself = format!("=\0{name}");
                self.f.bind(name, itself);
            }
        }
    }

    /// Bind the values in `self.member_writes`. A binding hides the type that the member
    /// has in the class of its receiver, so a member without a declaration under the same
    /// key also gets [`Collector::type_behind`].
    fn settle_member_writes(&mut self) {
        let writes = std::mem::take(&mut self.member_writes);
        let behind: Vec<_> = writes
            .iter()
            .filter(|w| !self.f.types.contains_key(&w.key()))
            .filter_map(|w| Some((w.key(), self.type_behind(w)?)))
            .collect();
        let written = writes.iter().map(|w| (w.key(), w.value.clone()));
        for (key, value) in behind.into_iter().chain(written) {
            self.f.bind(key, value);
        }
    }

    /// Express the type that an assigned member has apart from the assignments to it.
    ///
    /// Args:
    /// - `write`: Assignment to a member that is not declared under its own key.
    ///
    /// Returns:
    /// Deferred `super.<property>` when the receiver is a class of this file with bases,
    /// `None` for another class or a function, which have no further type. For any other
    /// receiver the member of its type: in `(box).store` the parentheses keep the lookup
    /// from finding the binding of `box.store` itself.
    fn type_behind(&self, write: &MemberWrite) -> Option<String> {
        let owner = write.owner();
        let property = &write.property;
        match self.f.units.iter().find(|u| u.name == owner) {
            Some(unit) if unit.kind == "class" && !unit.bases.is_empty() => {
                Some(format!("={owner}\0super.{property}"))
            }
            Some(_) => None,
            None => Some(format!("={}\0({}).{property}", write.scope, write.receiver)),
        }
    }

    /// Bind formal parameters (including destructured patterns, default initializers,
    /// and rest parameters) in the current scope and populate signature metadata on
    /// named units. A `this` parameter is not handled here; [`Self::function_in`] binds it.
    ///
    /// Takes a pending `self.callback_elem` and binds the first parameter to it when
    /// that parameter has no annotation.
    ///
    /// When `id` is `Some`:
    /// - Copies parameters onto `unit.params` and binds TypeScript constructor
    ///   parameter properties (`public`/`private`/`protected`/`readonly`) onto
    ///   `class` so `this.<field>` resolves in other methods.
    /// - Sets `call_shape` with `max_pos: None` and `has_kwargs: true`, because
    ///   JavaScript ignores extra trailing arguments and a function with fewer
    ///   parameters still satisfies a wider interface method.
    /// - In TypeScript (`self.typed`), emits `LintKind::Boundary` for unannotated
    ///   parameters and missing return annotations (exempting `set` accessors
    ///   and `.constructor`, where TypeScript forbids return annotations).
    ///   JavaScript files and anonymous callbacks (`id = None`) skip these lints.
    ///
    /// Args:
    /// - `params`: Formal parameter list including optional rest parameter.
    /// - `returns`: Written return type annotation, if present.
    /// - `fallback_returns`: Optional fallback return type from a surrounding field type signature.
    /// - `fallback_params`: Optional fallback parameter types from a surrounding field type signature.
    /// - `id`: Target review unit index, or `None` for an anonymous callback.
    /// - `class`: Enclosing class name for constructor parameter properties, or `""` when not in a class.
    fn signature(
        &mut self,
        params: &FormalParameters,
        returns: Option<&TSTypeAnnotation>,
        fallback_returns: Option<&TSType>,
        fallback_params: Option<&FormalParameters>,
        id: Option<usize>,
        class: &str,
    ) {
        let regular = params.items.iter().enumerate().map(|(idx, p)| {
            let fallback_ann = fallback_params
                .and_then(|fp| fp.items.get(idx))
                .and_then(|fp| fp.type_annotation.as_deref());
            (
                &p.pattern,
                p.pattern.span(),
                p.type_annotation.as_deref().or(fallback_ann),
                p.initializer.as_deref(),
                p.accessibility.is_some() || p.readonly,
            )
        });
        let rest = params.rest.iter().map(|p| {
            let fallback_ann = fallback_params
                .and_then(|fp| fp.rest.as_deref())
                .and_then(|fr| fr.type_annotation.as_deref());
            (
                &p.rest.argument,
                p.rest.argument.span(),
                p.type_annotation.as_deref().or(fallback_ann),
                None,
                false,
            )
        });
        let scope_name = self.name("");
        let mut pending_cb = self.callback_elem.take();
        for (idx, (pattern, span, annotation, initializer, property)) in
            regular.chain(rest).enumerate()
        {
            let raw_name = self.src(span);
            let cb_elem = if idx == 0 && annotation.is_none() {
                pending_cb.take()
            } else {
                None
            };
            let ty =
                annotation.map_or_else(|| "?".to_owned(), |a| self.type_text(&a.type_annotation));
            let binding_val = cb_elem.as_deref().unwrap_or(&ty);
            match pattern {
                BindingPattern::BindingIdentifier(ident) => {
                    let key = self.name(ident.name.as_str());
                    self.f.bind(key.clone(), binding_val.to_owned());
                    if let Some(a) = annotation {
                        self.bind_type_annotation(&key, &a.type_annotation);
                    } else if let Some(init) = initializer {
                        self.f.bind(key, format!("={}", self.expr_key(init)));
                    }
                    if property && !class.is_empty() && id.is_some() {
                        self.f.bind(join(class, ident.name.as_str()), ty.clone());
                    }
                }
                _ => {
                    let base = self.fresh_temp("param");
                    let base_key = self.name(&base);
                    self.f.bind(base_key.clone(), binding_val.to_owned());
                    if let Some(a) = annotation {
                        self.bind_type_annotation(&base_key, &a.type_annotation);
                    } else if let Some(init) = initializer {
                        self.f.bind(base_key, format!("={}", self.expr_key(init)));
                    }
                    self.bind_pattern(pattern, &base, &scope_name, false);
                }
            }
            if let Some(i) = id {
                self.f.units[i].params.push((raw_name.into(), ty));
                if self.typed && annotation.is_none() {
                    self.f.lint.push((
                        span.start,
                        LintKind::Boundary,
                        format!("missing annotation for {raw_name}"),
                    ));
                }
            }
        }
        if let Some(i) = id {
            let min_pos = params
                .items
                .iter()
                .filter(|p| !p.optional && p.initializer.is_none())
                .count() as u32;
            self.f.units[i].call_shape = Some(CallShape {
                min_pos,
                // JavaScript ignores extra trailing arguments, so an implementation
                // taking fewer parameters still satisfies a wider interface method.
                max_pos: None,
                kw_names: vec![],
                kw_only_names: vec![],
                required_kw: vec![],
                has_kwargs: true,
            });
            if let Some(ret) = returns {
                self.f.units[i].returns = self.type_text(&ret.type_annotation);
            } else if let Some(ret_ty) = fallback_returns {
                self.f.units[i].returns = self.type_text(ret_ty);
            } else {
                let unit = &self.f.units[i];
                if self.typed
                    && unit.kind != "set"
                    && !(unit.kind == "method" && unit.name.ends_with(".constructor"))
                {
                    self.f.lint.push((
                        params.span.end,
                        LintKind::Boundary,
                        format!("missing return annotation for {}", unit.name),
                    ));
                }
            }
        }
    }

    /// Index a function declaration, function expression, or class method/accessor.
    ///
    /// Named functions receive a review unit (with `overload = true` when
    /// bodyless, e.g. TypeScript overload signatures or `declare function`),
    /// while anonymous function expressions enter a local scope under the
    /// enclosing owner. For `"method"`, `"get"`, and `"set"` kinds,
    /// binds `this` to the enclosing class name; an explicit `this: T` parameter
    /// also binds `this` to `T`. Visits parameter default expressions and the
    /// function body, then restores `(owner, scope)`.
    ///
    /// Args:
    /// - `x`: Parsed function AST node, possibly bodyless.
    /// - `span`: Declaration span (including any `const name =` wrapper when named from a variable).
    /// - `name`: Local unit name, or `None` for an anonymous function expression.
    /// - `kind`: Unit category (`"function"`, `"method"`, `"get"`, or `"set"`).
    fn function<'a>(
        &mut self,
        x: &Function<'a>,
        span: Span,
        name: Option<&str>,
        kind: &'static str,
    ) {
        self.function_in(self.scope, x, span, name, kind, None, false, false);
    }

    /// Index a function declaration or expression inside an explicit lexical
    /// `target_scope`, optionally inheriting fallback parameter/return types
    /// from an enclosing class field annotation and marking `optional` / `is_static`.
    ///
    /// Binds `this` to the surrounding class for a class member, and to the annotation of a
    /// `this` parameter. In any other function, also a method of an object literal, `this` is
    /// bound to `"?"`.
    ///
    /// Args:
    /// - `target_scope`: Lexical scope receiving the unit when named.
    /// - `x`: Parsed function AST node.
    /// - `span`: Complete declaration span in `self.text`.
    /// - `name`: Local unit name, or `None` for an anonymous function expression.
    /// - `kind`: Unit category (`"function"`, `"method"`, `"get"`, or `"set"`).
    /// - `fallback_sig`: Optional enclosing `TSFunctionType` supplying fallback annotations.
    /// - `optional`: Whether the owning class member is optional (`?`).
    /// - `is_static`: Whether the owning class member is `static`.
    #[allow(clippy::too_many_arguments)]
    fn function_in<'a>(
        &mut self,
        target_scope: Scope,
        x: &Function<'a>,
        span: Span,
        name: Option<&str>,
        kind: &'static str,
        fallback_sig: Option<&TSFunctionType<'a>>,
        optional: bool,
        is_static: bool,
    ) {
        let class = self.name("");
        let id = name.map(|n| {
            let idx = self.define_in(
                target_scope,
                span,
                n,
                kind,
                x.body.as_ref().map_or(span.end, |b| b.span.start),
                vec![],
                x.body.is_none(),
            );
            if optional {
                self.f.units[idx].optional = true;
            }
            if is_static {
                self.f.units[idx].is_static = true;
            }
            idx
        });
        let before = self.enter_oxc(id, x.scope_id.get());
        let prev_callback_depth = self.callback_depth;
        if id.is_some() {
            self.callback_depth = 0;
        } else {
            self.callback_depth += 1;
        }
        if matches!(kind, "method" | "get" | "set") {
            self.f.bind(self.name("this"), class.clone());
        }
        let this_type = x
            .this_param
            .as_ref()
            .and_then(|p| p.type_annotation.as_ref());
        if let Some(ta) = this_type {
            self.f.bind(
                self.name("this"),
                self.src(ta.type_annotation.span()).into(),
            );
        } else if kind == "function" {
            // The caller decides what `this` is. Without an entry a lookup would go on to a
            // class around the function.
            self.f.bind(self.name("this"), "?".into());
        }
        self.bounds(x.type_parameters.as_deref());
        self.signature(
            &x.params,
            x.return_type.as_deref(),
            fallback_sig.map(|f| &f.return_type.type_annotation),
            fallback_sig.map(|f| f.params.as_ref()),
            id,
            &class,
        );
        self.visit_formal_parameters(&x.params);
        if let Some(body) = &x.body {
            self.visit_function_body(body);
        }
        self.callback_depth = prev_callback_depth;
        (self.owner, self.scope) = before;
    }

    /// Index an arrow function without introducing a new `this` binding (arrows
    /// inherit lexical `this` from their enclosing scope).
    ///
    /// When `name` is `Some` (e.g. `const f = (x): T => expr`), creates a named
    /// `"function"` unit; if the body is a concise expression rather than a
    /// block, emits its return transfer site via [`Self::returned_expr`] because
    /// there is no `ReturnStatement` node. When `name` is `None`, uses a local
    /// scope under the enclosing owner.
    ///
    /// Args:
    /// - `x`: Arrow function expression with block or expression body.
    /// - `span`: Declaration or expression span for ownership.
    /// - `name`: Variable name for a named arrow, or `None` for an inline callback.
    fn arrow(&mut self, x: &ArrowFunctionExpression, span: Span, name: Option<&str>) {
        self.arrow_in(
            self.scope, x, span, name, "function", None, false, false, false,
        );
    }

    /// Index an arrow function as either a free/variable-bound `"function"` or a
    /// class-property `"method"` unit inside `target_scope`.
    ///
    /// Args:
    /// - `target_scope`: Lexical scope receiving the unit when named.
    /// - `x`: Arrow function expression.
    /// - `span`: Declaration or expression span for ownership.
    /// - `name`: Unit name, or `None` for an anonymous callback.
    /// - `kind`: Unit category (`"function"` or `"method"`).
    /// - `fallback_sig`: Optional enclosing `TSFunctionType` supplying fallback annotations.
    /// - `bind_this`: Whether to bind `this` to `target_scope` (true for class fields).
    /// - `optional`: Whether the owning class member is optional (`?`).
    /// - `is_static`: Whether the owning class member is `static`.
    #[allow(clippy::too_many_arguments)]
    fn arrow_in<'a>(
        &mut self,
        target_scope: Scope,
        x: &ArrowFunctionExpression<'a>,
        span: Span,
        name: Option<&str>,
        kind: &'static str,
        fallback_sig: Option<&TSFunctionType<'a>>,
        bind_this: bool,
        optional: bool,
        is_static: bool,
    ) {
        let class = self.f.scope_name(target_scope).to_owned();
        let id = name.map(|n| {
            let idx = self.define_in(
                target_scope,
                span,
                n,
                kind,
                x.body.span().start,
                vec![],
                false,
            );
            if optional {
                self.f.units[idx].optional = true;
            }
            if is_static {
                self.f.units[idx].is_static = true;
            }
            idx
        });
        let before = self.enter_oxc(id, x.scope_id.get());
        let prev_callback_depth = self.callback_depth;
        if id.is_some() {
            self.callback_depth = 0;
        } else {
            self.callback_depth += 1;
        }
        if bind_this {
            self.f.bind(self.name("this"), class);
        }
        self.bounds(x.type_parameters.as_deref());
        self.signature(
            &x.params,
            x.return_type.as_deref(),
            fallback_sig.map(|f| &f.return_type.type_annotation),
            fallback_sig.map(|f| f.params.as_ref()),
            id,
            "",
        );
        self.visit_formal_parameters(&x.params);
        if let Some(i) = id
            && let Some(expr) = x.body.as_expression()
        {
            self.returned_expr(expr, i);
        }
        self.visit_arrow_function_body(&x.body);
        self.callback_depth = prev_callback_depth;
        (self.owner, self.scope) = before;
    }

    /// Emit a `SiteKind::Return` transfer site linking a returned expression to
    /// unit `i`'s declared return type, if `unit.returns` is non-empty, using
    /// normalized expression spelling so `!`, `?.`, and `satisfies` match.
    ///
    /// Args:
    /// - `expr`: Returned expression AST node.
    /// - `i`: Index in `self.f.units` whose return annotation applies.
    fn returned_expr(&mut self, expr: &Expression, i: usize) {
        let ty = self.f.units[i].returns.clone();
        if !ty.is_empty() {
            self.site(
                expr.span(),
                SiteKind::Return,
                &self.expr_key(expr),
                vec![ty],
            );
        }
    }

    /// Normalize a class or interface member key for use in a dotted unit ID.
    ///
    /// Strips surrounding single/double quotes and rewrites well-known symbols
    /// (`Symbol.iterator`, `Symbol.asyncIterator`, `Symbol.toPrimitive`) to
    /// `[Symbol::iterator]`, etc. Replacing `.` with `::` keeps the symbol name
    /// inside one component when Codalu splits qualified unit IDs on `.`. Every other
    /// key keeps its source text, a computed key that of its expression without the
    /// brackets, so a dot in it (`"a.b"`, `[Keys.id]`) splits the ID into more components.
    ///
    /// Args:
    /// - `key`: AST property key from a class, interface, or object-type member.
    ///
    /// Returns:
    /// Unquoted member name, or bracketed `::` spelling for recognized symbols.
    fn property_name(&self, key: &PropertyKey) -> String {
        let name = self.src(key.span()).trim_matches(['"', '\'']);
        match name {
            "Symbol.iterator" | "Symbol.asyncIterator" | "Symbol.toPrimitive" => {
                format!("[{}]", name.replace('.', "::"))
            }
            _ => name.to_string(),
        }
    }

    /// Build a normalized lookup spelling for an expression, so that call/member sites,
    /// `visit_ts_as_expression`, and variable bindings spell it alike.
    ///
    /// Follows member accesses, callees, `await` operands and assertions, and in these
    /// writes optional chaining as `.`, strips non-null assertions (`!`), grouping
    /// parentheses, `satisfies` and `as const`, writes `x["y"]` as `x.y`, and writes
    /// both `expr as Type` and `<Type>expr` as `expr as Type`. Call arguments keep their
    /// source text. So does every other expression, such as `items![0]`, except that
    /// `?.` is replaced by `.` in it.
    ///
    /// Args:
    /// - `expr`: Arbitrary expression AST node.
    ///
    /// Returns:
    /// Normalized expression spelling for bindings and site lookup.
    fn expr_key(&self, expr: &Expression) -> String {
        match expr {
            Expression::ParenthesizedExpression(x) => self.expr_key(&x.expression),
            Expression::TSNonNullExpression(x) => self.expr_key(&x.expression),
            Expression::TSSatisfiesExpression(x) => self.expr_key(&x.expression),
            Expression::TSTypeAssertion(x) => {
                let ty = self.src(x.type_annotation.span()).trim();
                if ty == "const" {
                    self.expr_key(&x.expression)
                } else {
                    format!("{} as {ty}", self.expr_key(&x.expression))
                }
            }
            Expression::TSAsExpression(x) => {
                let ty = self.src(x.type_annotation.span()).trim();
                if ty == "const" {
                    self.expr_key(&x.expression)
                } else {
                    format!("{} as {ty}", self.expr_key(&x.expression))
                }
            }
            Expression::ChainExpression(x) => self.chain_key(&x.expression),
            Expression::StaticMemberExpression(x) => {
                join(&self.expr_key(&x.object), x.property.name.as_str())
            }
            Expression::PrivateFieldExpression(x) => {
                join(&self.expr_key(&x.object), &format!("#{}", x.field.name))
            }
            Expression::ComputedMemberExpression(x)
                if let Expression::StringLiteral(name) = &x.expression =>
            {
                join(&self.expr_key(&x.object), name.value.as_str().unwrap_or(""))
            }
            Expression::CallExpression(x) => {
                let args = x
                    .arguments
                    .iter()
                    .map(|a| self.src(a.span()))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("{}({args})", self.expr_key(&x.callee))
            }
            Expression::AwaitExpression(x) => format!("await {}", self.expr_key(&x.argument)),
            _ => self.src(expr.span()).replace("?.", "."),
        }
    }

    /// Normalize a [`ChainElement`] inside an optional-chaining expression by the
    /// rules of [`Self::expr_key`], with the same exceptions for call arguments and
    /// computed members whose key is not a string literal.
    ///
    /// Args:
    /// - `elem`: Optional-chaining element node.
    ///
    /// Returns:
    /// Normalized dotted/call spelling with `?.` and trailing `!` removed.
    fn chain_key(&self, elem: &ChainElement) -> String {
        match elem {
            ChainElement::StaticMemberExpression(x) => {
                join(&self.expr_key(&x.object), x.property.name.as_str())
            }
            ChainElement::PrivateFieldExpression(x) => {
                join(&self.expr_key(&x.object), &format!("#{}", x.field.name))
            }
            ChainElement::ComputedMemberExpression(x)
                if let Expression::StringLiteral(name) = &x.expression =>
            {
                join(&self.expr_key(&x.object), name.value.as_str().unwrap_or(""))
            }
            ChainElement::TSNonNullExpression(x) => self.expr_key(&x.expression),
            ChainElement::CallExpression(x) => {
                let args = x
                    .arguments
                    .iter()
                    .map(|a| self.src(a.span()))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("{}({args})", self.expr_key(&x.callee))
            }
            _ => self.src(elem.span()).replace("?.", "."),
        }
    }

    /// Visit nested expressions inside a call's callee without re-visiting the
    /// callee's own final identifier, `super`, or member access (which would
    /// duplicate the call site as a standalone `Reference` or `Read`).
    ///
    /// For computed member calls (`obj[key]()`), visits both `obj` and `key`, and
    /// emits `LintKind::DynamicLookup` when `key` is dynamic.
    /// Unwraps `!`, parentheses, `satisfies`, and optional-chain wrappers.
    ///
    /// Args:
    /// - `expr`: Callee of a `CallExpression` or `NewExpression`, or a decorator expression.
    fn receiver(&mut self, expr: &Expression) {
        match expr {
            Expression::StaticMemberExpression(x) => self.visit_expression(&x.object),
            Expression::PrivateFieldExpression(x) => self.visit_expression(&x.object),
            Expression::ComputedMemberExpression(x) => {
                self.lint_dynamic_key(x);
                self.visit_expression(&x.object);
                self.visit_expression(&x.expression);
            }
            Expression::TSNonNullExpression(x) => self.receiver(&x.expression),
            Expression::ParenthesizedExpression(x) => self.receiver(&x.expression),
            Expression::TSSatisfiesExpression(x) => self.receiver(&x.expression),
            Expression::ChainExpression(x) => match &x.expression {
                ChainElement::StaticMemberExpression(m) => self.visit_expression(&m.object),
                ChainElement::PrivateFieldExpression(m) => self.visit_expression(&m.object),
                ChainElement::ComputedMemberExpression(m) => {
                    self.lint_dynamic_key(m);
                    self.visit_expression(&m.object);
                    self.visit_expression(&m.expression);
                }
                ChainElement::TSNonNullExpression(n) => self.receiver(&n.expression),
                ChainElement::CallExpression(c) => self.visit_call_expression(c),
            },
            Expression::Identifier(_) | Expression::Super(_) => {}
            _ => self.visit_expression(expr),
        }
    }

    /// Emit `LintKind::DynamicLookup` for a bracket access whose key is not a string literal.
    ///
    /// Args:
    /// - `x`: Computed member expression, read, written, or called.
    fn lint_dynamic_key(&mut self, x: &ComputedMemberExpression) {
        if !matches!(x.expression, Expression::StringLiteral(_)) {
            self.f.lint.push((
                x.span.start,
                LintKind::DynamicLookup,
                "computed member name".into(),
            ));
        }
    }

    /// Split `tail` on commas outside balanced `<>`, `()`, `[]`, and `{}`
    /// groups so generic directives like `Multi<string, number>` stay intact.
    ///
    /// Args:
    /// - `tail`: Comma-separated list of protocol names after `codalu: implements`.
    ///
    /// Returns:
    /// Trimmed individual protocol entries in order.
    fn split_directive_list(tail: &str) -> Vec<&str> {
        let mut depth = 0_u32;
        let mut start = 0;
        let mut out = vec![];
        for (i, c) in tail.char_indices() {
            match c {
                '<' | '(' | '[' | '{' => depth += 1,
                '>' | ')' | ']' | '}' => depth = depth.saturating_sub(1),
                ',' if depth == 0 => {
                    out.push(tail[start..i].trim());
                    start = i + 1;
                }
                _ => {}
            }
        }
        out.push(tail[start..].trim());
        out
    }

    /// Extract a single protocol name from one entry of a `codalu: implements`
    /// directive, preserving spaces inside `<...>` while stopping at trailing
    /// punctuation (`;`) or prose comments outside brackets and stripping generic
    /// type arguments so `Gen<string>` and `Multi<a, b>` resolve cleanly.
    ///
    /// Args:
    /// - `entry`: One comma-separated entry from a `codalu: implements` directive.
    ///
    /// Returns:
    /// Normalized protocol name, or `""` if empty.
    fn parse_directive_proto(entry: &str) -> &str {
        let trimmed = entry.trim();
        let mut depth = 0_u32;
        let mut end = trimmed.len();
        for (i, c) in trimmed.char_indices() {
            match c {
                '<' | '(' | '[' | '{' => depth += 1,
                '>' | ')' | ']' | '}' => depth = depth.saturating_sub(1),
                ';' if depth == 0 => {
                    end = i;
                    break;
                }
                c if c.is_whitespace() && depth == 0 => {
                    end = i;
                    break;
                }
                _ => {}
            }
        }
        let token = trimmed[..end].trim().trim_end_matches(';').trim();
        token.split(['<', '[']).next().unwrap_or(token).trim()
    }

    /// Scan contiguous comments immediately above a class declaration (across
    /// multiline `export` / `default` / `declare` / `abstract` keywords) and
    /// header comments through the line containing `{` for `codalu: implements`
    /// directives.
    ///
    /// Handles `//`, single-line JSDoc (`/** codalu: implements A */`), starless
    /// block comments (`/*\n  codalu: implements A\n*/`), multiline `*` blocks,
    /// tabs/whitespace, trailing semicolons, and generic interface arguments
    /// (`Gen<string>`, `Multi<a, b>`).
    ///
    /// Args:
    /// - `class`: File-local qualified class name receiving any declared bindings.
    /// - `class_start`: Start byte offset of the class declaration (including decorators).
    /// - `body_start`: Start byte offset of the class body `{`.
    fn scan_implements_comments(&mut self, class: &str, class_start: u32, body_start: u32) {
        let body_idx = (body_start as usize).min(self.text.len());
        let header_end = self.text[body_idx..]
            .find('\n')
            .map_or(self.text.len(), |i| body_idx + i + 1) as u32;
        let mut candidates = self.leading_comments(class_start);
        for c in self.comments {
            if c.span.start >= class_start
                && c.span.start < header_end
                && !candidates
                    .iter()
                    .any(|prev| prev.span.start == c.span.start)
            {
                candidates.push(c);
            }
        }
        for c in candidates {
            let is_block = matches!(
                c.kind,
                CommentKind::SingleLineBlock | CommentKind::MultiLineBlock
            );
            if !is_block && c.kind != CommentKind::Line {
                continue;
            }
            let raw = self.src(c.span);
            let body = if is_block {
                raw.strip_prefix("/*")
                    .and_then(|s| s.strip_suffix("*/"))
                    .unwrap_or(raw)
            } else {
                raw.strip_prefix("//").unwrap_or(raw)
            };
            let mut offset = c.span.start as usize + 2;
            for raw_line in body.split_inclusive('\n') {
                let line_clean = raw_line.trim_end_matches(['\r', '\n']);
                let stripped = if is_block {
                    line_clean.trim().trim_start_matches('*').trim()
                } else {
                    line_clean.trim()
                };
                let lower = stripped.to_ascii_lowercase();
                if let Some(rest_len) = lower.strip_prefix("codalu:").map(str::len) {
                    let rest = stripped[stripped.len() - rest_len..].trim();
                    let rest_lower = rest.to_ascii_lowercase();
                    if let Some(after_kw) = rest_lower.strip_prefix("implements")
                        && after_kw.starts_with(char::is_whitespace)
                    {
                        let tail = rest["implements".len()..].trim();
                        let start = if c.span.start as usize == offset - 2 {
                            c.span.start
                        } else {
                            offset as u32
                        };
                        let end = (offset + line_clean.len()).min(c.span.end as usize) as u32;
                        for part in Self::split_directive_list(tail) {
                            let proto = Self::parse_directive_proto(part);
                            if !proto.is_empty() {
                                self.f.declared_bindings.push((
                                    class.to_owned(),
                                    proto.to_owned(),
                                    start,
                                    end,
                                ));
                            }
                        }
                    }
                }
                offset += raw_line.len();
            }
        }
    }

    /// Register a TypeScript object-type alias (`type P = { ... }`) or
    /// structural intersection (`type P = A & B`) as a `"class"` unit with
    /// `"Protocol"` appended to `bases`, so `codalu-core`'s structural protocol
    /// matcher treats it identically to a TypeScript `interface` or Python
    /// `Protocol`.
    ///
    /// Args:
    /// - `x`: Type alias declaration supplying the name, span, and type parameters.
    /// - `bases`: Referenced base interfaces or type aliases from an intersection.
    /// - `literals`: Object-type literal bodies whose member signatures are indexed.
    fn define_structural_type<'a>(
        &mut self,
        x: &TSTypeAliasDeclaration<'a>,
        mut bases: Vec<String>,
        literals: &[&TSTypeLiteral<'a>],
    ) {
        bases.push("Protocol".into());
        let idx = self.define(
            x.span,
            x.id.name.as_str(),
            "class",
            x.type_annotation.span().start,
            bases,
            false,
        );
        let before = self.enter_oxc(Some(idx), x.scope_id.get());
        self.bounds(x.type_parameters.as_deref());
        for lit in literals {
            for member in &lit.members {
                self.visit_ts_signature(member);
            }
        }
        (self.owner, self.scope) = before;
    }

    /// Register a named or anonymous class declaration/expression as a `"class"`
    /// unit with its `extends` base, `implements` clauses, `codalu: implements`
    /// comments, generic bounds, and member body. Decorators, the base expression, and
    /// computed member keys are visited in the enclosing owner/scope.
    ///
    /// Args:
    /// - `x`: Class AST node.
    /// - `span`: Declaration span (including any `const Name =` or `export default` wrapper).
    /// - `name`: Local class unit name (`"default"` for anonymous default export).
    fn define_class<'a>(&mut self, x: &Class<'a>, mut span: Span, name: &str) {
        let mut bases: Vec<_> = x
            .heritage
            .iter()
            .map(|e| self.src(e.expression.span()).into())
            .collect();
        let promises: Vec<String> = x
            .implements
            .iter()
            .map(|e| self.src(e.expression.span()).to_string())
            .collect();
        bases.extend(promises.iter().cloned());
        if let Some(dec) = x.decorators.first() {
            span.start = span.start.min(dec.span.start);
        }
        let idx = self.define(span, name, "class", x.body.span.start, bases, false);
        let class_name = self.f.units[idx].name.clone();
        if !promises.is_empty() {
            self.f.promises.insert(class_name.clone(), promises);
        }
        self.scan_implements_comments(&class_name, span.start, x.body.span.start);
        for dec in &x.decorators {
            self.visit_decorator(dec);
        }
        if let Some(base) = &x.heritage {
            self.visit_expression(&base.expression);
        }
        self.visit_class_keys(&x.body);
        let before = self.enter_oxc(Some(idx), x.scope_id.get());
        self.f.bind(self.name("this"), class_name);
        self.bounds(x.type_parameters.as_deref());
        self.visit_class_body(&x.body);
        (self.owner, self.scope) = before;
    }

    /// Unwrap grouping parentheses around an expression.
    ///
    /// Args:
    /// - `expr`: Expression AST node.
    ///
    /// Returns:
    /// Innermost non-parenthesized expression.
    fn unwrap_parens<'a>(mut expr: &'a Expression<'a>) -> &'a Expression<'a> {
        while let Expression::ParenthesizedExpression(p) = expr {
            expr = &p.expression;
        }
        expr
    }

    /// Extract a function-type signature from an optional type annotation,
    /// unwrapping any surrounding TypeScript parenthesized type nodes.
    ///
    /// Args:
    /// - `ta`: Optional type annotation attached to a field or variable binding.
    ///
    /// Returns:
    /// Underlying [`TSFunctionType`] when `ta` annotates a function signature.
    fn fn_type_sig<'a>(ta: Option<&'a TSTypeAnnotation<'a>>) -> Option<&'a TSFunctionType<'a>> {
        let mut ty = &ta?.type_annotation;
        while let TSType::TSParenthesizedType(p) = ty {
            ty = &p.type_annotation;
        }
        match ty {
            TSType::TSFunctionType(f) => Some(f.as_ref()),
            _ => None,
        }
    }

    /// If `expr` is a static CommonJS `require("./mod")` call on an unbound
    /// `require` identifier with a string literal path, return that module
    /// specifier string.
    ///
    /// Args:
    /// - `expr`: Candidate initializer or expression.
    ///
    /// Returns:
    /// Static module specifier string when `expr` is `require("...")`.
    fn require_source<'a>(&self, expr: &'a Expression<'a>) -> Option<&'a str> {
        let Expression::CallExpression(call) = Self::unwrap_parens(expr) else {
            return None;
        };
        let Expression::Identifier(callee) = Self::unwrap_parens(&call.callee) else {
            return None;
        };
        if !self.is_unbound_global(callee, "require") {
            return None;
        }
        let Some(Argument::StringLiteral(lit)) = call.arguments.first() else {
            return None;
        };
        lit.value.as_str()
    }

    /// If `expr` is a static `import("./mod")` or `await import("./mod")`
    /// expression with a string literal specifier, return that specifier.
    ///
    /// Args:
    /// - `expr`: Candidate initializer or expression.
    ///
    /// Returns:
    /// Static module specifier string when `expr` is `(await) import("...")`.
    fn dynamic_import_source<'a>(&self, expr: &'a Expression<'a>) -> Option<&'a str> {
        let inner = match Self::unwrap_parens(expr) {
            Expression::AwaitExpression(a) => Self::unwrap_parens(&a.argument),
            other => other,
        };
        let Expression::ImportExpression(imp) = inner else {
            return None;
        };
        let Expression::StringLiteral(lit) = Self::unwrap_parens(&imp.source) else {
            return None;
        };
        lit.value.as_str()
    }

    /// Bind the target of `const ... = require("./mod")` or `const ... = await import("./a")`
    /// into `self.f.imports`, `self.f.specifiers`, and `Import`/`Alias` sites.
    ///
    /// - A plain identifier (`const m = ...`) becomes an alias of the whole module.
    /// - Each property of an object pattern (`{ a, b: c }`) becomes an alias of that
    ///   export; nested patterns are bound through a synthetic base. A computed key
    ///   records a `LintKind::DynamicLookup` lint, and its target, like a rest element,
    ///   is bound to `"?"`. A default value is bound in addition to the export.
    /// - An array pattern is bound through a synthetic alias of the whole module.
    ///
    /// Args:
    /// - `pat`: Identifier or destructuring target pattern.
    /// - `source`: Static module specifier string.
    /// - `span`: Enclosing declarator span, used for the site of a whole-module import.
    fn bind_destructured_module_import(&mut self, pat: &BindingPattern, source: &str, span: Span) {
        match pat {
            BindingPattern::BindingIdentifier(id) => {
                let link = self.link(source, "");
                let decl_scope = self.binding_scope(id);
                let key = join(self.f.scope_name(decl_scope), id.name.as_str());
                self.f.alias(key, link.clone());
                self.site(span, SiteKind::Import, &link, vec![]);
            }
            BindingPattern::ObjectPattern(obj) => {
                for prop in &obj.properties {
                    let Some(imported) = self.static_property_name(&prop.key) else {
                        self.f.lint.push((
                            prop.span.start,
                            LintKind::DynamicLookup,
                            "computed destructuring key".into(),
                        ));
                        self.bind_pattern(&prop.value, "?", &self.name(""), false);
                        continue;
                    };
                    let link = self.link(source, &imported);
                    match &prop.value {
                        BindingPattern::BindingIdentifier(id) => {
                            let local = id.name.as_str();
                            let decl_scope = self.binding_scope(id);
                            self.f
                                .alias(join(self.f.scope_name(decl_scope), local), link.clone());
                            let kind = if imported != local {
                                SiteKind::Alias
                            } else {
                                SiteKind::Import
                            };
                            self.site(prop.span, kind, &link, vec![]);
                        }
                        BindingPattern::AssignmentPattern(ap) => {
                            if let BindingPattern::BindingIdentifier(id) = &ap.left {
                                let local = id.name.as_str();
                                let decl_scope = self.binding_scope(id);
                                let key = join(self.f.scope_name(decl_scope), local);
                                self.f.alias(key.clone(), link.clone());
                                // A second destination, so that uses of the name are
                                // also found from the default.
                                if let Some(default) =
                                    self.static_value_alias(&ap.right, Scope::Unit(0))
                                {
                                    self.f.alias_value(key, default);
                                }
                                let kind = if imported != local {
                                    SiteKind::Alias
                                } else {
                                    SiteKind::Import
                                };
                                self.site(prop.span, kind, &link, vec![]);
                            } else {
                                let temp = self.fresh_temp("import");
                                self.f.alias(self.name(&temp), link.clone());
                                self.site(prop.span, SiteKind::Import, &link, vec![]);
                                let scope_name = self.name("");
                                self.bind_pattern(&ap.left, &temp, &scope_name, false);
                            }
                            self.bind_default(ap, &self.name(""));
                        }
                        nested => {
                            let temp = self.fresh_temp("import");
                            self.f.alias(self.name(&temp), link.clone());
                            self.site(prop.span, SiteKind::Import, &link, vec![]);
                            let scope_name = self.name("");
                            self.bind_pattern(nested, &temp, &scope_name, false);
                        }
                    }
                }
                if let Some(rest) = &obj.rest {
                    self.bind_pattern(&rest.argument, "?", &self.name(""), false);
                }
            }
            other => {
                let temp = self.fresh_temp("import");
                let link = self.link(source, "");
                self.f.alias(self.name(&temp), link.clone());
                self.site(span, SiteKind::Import, &link, vec![]);
                let scope_name = self.name("");
                self.bind_pattern(other, &temp, &scope_name, false);
            }
        }
    }

    /// Record a CommonJS exported property (`exports.x = rhs`, `module.exports.x = rhs`,
    /// or one entry of `module.exports = { ... }`) in `self.f.exports`, creating
    /// a module-level unit for function/arrow/class expressions or recording a
    /// `value_aliases` / type binding for existing symbols and expressions. A module-level
    /// binding exported under its own name is noted in `self.own_exports` instead.
    ///
    /// Args:
    /// - `exported`: Public CommonJS export property name.
    /// - `span`: Declaration or property span for unit creation.
    /// - `rhs`: Exported value expression.
    fn record_commonjs_property<'a>(&mut self, exported: &str, span: Span, rhs: &Expression<'a>) {
        self.f.exports.insert(exported.to_owned());
        match Self::unwrap_parens(rhs) {
            Expression::ArrowFunctionExpression(a) => {
                self.arrow_in(
                    Scope::Unit(0),
                    a,
                    span,
                    Some(exported),
                    "function",
                    None,
                    false,
                    false,
                    false,
                );
            }
            Expression::FunctionExpression(f) => {
                self.function_in(
                    Scope::Unit(0),
                    f,
                    span,
                    Some(exported),
                    "function",
                    None,
                    false,
                    false,
                );
            }
            Expression::ClassExpression(c) => {
                let before = (self.owner, self.scope);
                self.scope = Scope::Unit(0);
                self.define_class(c, span, exported);
                (self.owner, self.scope) = before;
            }
            other => {
                // `module.exports = { save }` exports the binding `save` itself, so it
                // has no value of its own. An undeclared global `save` has no binding.
                let exports_itself = matches!(other, Expression::Identifier(id)
                    if id.name == exported
                        && self.reference_scope(id) == Scope::Unit(0)
                        && !self.is_unbound_global(id, exported));
                if exports_itself {
                    self.own_exports.push(exported.to_owned());
                } else {
                    if let Some(target) = self.static_value_alias(other, Scope::Unit(0))
                        && target != exported
                    {
                        self.f.alias_value(exported.to_owned(), target);
                    }
                    self.f.bind(
                        exported.to_owned(),
                        format!("={}\0{}", self.name(""), self.expr_key(other)),
                    );
                }
                self.visit_expression(rhs);
            }
        }
    }

    /// Record a whole-module CommonJS export (`module.exports = rhs` or
    /// TypeScript `export = rhs`), expanding object-literal exports property by
    /// property and recording single-value functions, classes, aliases, or
    /// expressions via `self.f.cjs_export` (using their declared name or `"default"`).
    ///
    /// Args:
    /// - `span`: Enclosing assignment or `export =` declaration span.
    /// - `rhs`: Exported expression on the right-hand side.
    fn export_commonjs_value<'a>(&mut self, span: Span, rhs: &Expression<'a>) {
        match Self::unwrap_parens(rhs) {
            Expression::ObjectExpression(obj) => {
                for prop_kind in &obj.properties {
                    match prop_kind {
                        ObjectPropertyKind::ObjectProperty(prop) => {
                            if let Some(name) = self.static_property_name(&prop.key) {
                                self.record_commonjs_property(&name, prop.span, &prop.value);
                            } else {
                                self.f.lint.push((
                                    prop.span.start,
                                    LintKind::DynamicLookup,
                                    "computed CommonJS export key".into(),
                                ));
                                self.visit_property_key(&prop.key);
                                self.visit_expression(&prop.value);
                            }
                        }
                        ObjectPropertyKind::MethodProperty(m) => {
                            if let Some(name) = self.static_property_name(&m.key) {
                                self.f.exports.insert(name.clone());
                                let kind = match m.kind {
                                    ObjectMethodKind::Get => "get",
                                    ObjectMethodKind::Set => "set",
                                    ObjectMethodKind::Method => "function",
                                };
                                self.function_in(
                                    Scope::Unit(0),
                                    &m.value,
                                    m.span,
                                    Some(&name),
                                    kind,
                                    None,
                                    false,
                                    false,
                                );
                            } else {
                                self.f.lint.push((
                                    m.span.start,
                                    LintKind::DynamicLookup,
                                    "computed CommonJS export key".into(),
                                ));
                                self.visit_property_key(&m.key);
                                self.visit_function(&m.value, ScopeFlags::Function);
                            }
                        }
                        ObjectPropertyKind::SpreadProperty(spread) => {
                            self.f.lint.push((
                                spread.span.start,
                                LintKind::DynamicLookup,
                                "spread in module.exports".into(),
                            ));
                            self.visit_expression(&spread.argument);
                        }
                    }
                }
            }
            Expression::ArrowFunctionExpression(a) => {
                self.f.cjs_export = Some("default".into());
                self.f.exports.insert("default".into());
                self.arrow_in(
                    Scope::Unit(0),
                    a,
                    span,
                    Some("default"),
                    "function",
                    None,
                    false,
                    false,
                    false,
                );
            }
            Expression::FunctionExpression(f) => {
                let name = f.id.as_ref().map_or("default", |i| i.name.as_str());
                self.f.cjs_export = Some(name.to_owned());
                self.f.exports.insert(name.to_owned());
                self.function_in(
                    Scope::Unit(0),
                    f,
                    span,
                    Some(name),
                    "function",
                    None,
                    false,
                    false,
                );
            }
            Expression::ClassExpression(c) => {
                let name = c.id.as_ref().map_or("default", |i| i.name.as_str());
                self.f.cjs_export = Some(name.to_owned());
                self.f.exports.insert(name.to_owned());
                let before = (self.owner, self.scope);
                self.scope = Scope::Unit(0);
                self.define_class(c, span, name);
                (self.owner, self.scope) = before;
            }
            other => {
                if let Some(source) = self.require_source(other) {
                    let temp = self.fresh_temp("cjs");
                    let link = self.link(source, "");
                    self.f.alias(temp.clone(), link.clone());
                    self.f.cjs_export = Some(temp);
                    self.site(span, SiteKind::Import, &link, vec![]);
                    return;
                }
                if let Some(target) = self.static_value_alias(other, Scope::Unit(0)) {
                    self.f.cjs_export = Some(target);
                } else {
                    self.f.cjs_export = Some("default".into());
                    self.f.bind(
                        "default".into(),
                        format!("={}\0{}", self.name(""), self.expr_key(other)),
                    );
                }
                self.visit_expression(rhs);
            }
        }
    }

    /// Handle CommonJS `exports.x = ...`, `module.exports.x = ...`, and
    /// `module.exports = ...` assignments when `module` / `exports` are unbound globals.
    ///
    /// Args:
    /// - `x`: Assignment expression whose LHS may target `exports` or `module.exports`.
    ///
    /// Returns:
    /// `true` if `x` was handled as a CommonJS export assignment.
    fn handle_commonjs_assignment<'a>(&mut self, x: &AssignmentExpression<'a>) -> bool {
        if x.operator != AssignmentOperator::Assign {
            return false;
        }
        let AssignmentTarget::StaticMemberExpression(lhs) = &x.left else {
            return false;
        };
        let is_module_exports = match Self::unwrap_parens(&lhs.object) {
            Expression::Identifier(id) => {
                self.is_unbound_global(id, "module") && lhs.property.name == "exports"
            }
            _ => false,
        };
        if is_module_exports {
            self.export_commonjs_value(x.span, &x.right);
            return true;
        }
        let is_exports_prop = match Self::unwrap_parens(&lhs.object) {
            Expression::Identifier(id) => self.is_unbound_global(id, "exports"),
            Expression::StaticMemberExpression(inner) => {
                matches!(Self::unwrap_parens(&inner.object), Expression::Identifier(id) if self.is_unbound_global(id, "module"))
                    && inner.property.name == "exports"
            }
            _ => false,
        };
        if is_exports_prop {
            self.record_commonjs_property(lhs.property.name.as_str(), x.span, &x.right);
            return true;
        }
        false
    }

    /// Emit `Read`, `Write`, `Delete`, or both `Read`+`Write` for a property
    /// access, matching `self.access` only on exact span equality.
    ///
    /// Checking exact span equality ensures that in `a.b.x++`, only `a.b.x`
    /// receives `Read`+`Write`, while the inner receiver `a.b` is recorded as a
    /// plain `Read`.
    ///
    /// Args:
    /// - `span`: Exact span of the member expression being visited.
    /// - `expr`: Normalized dotted member expression.
    fn member(&mut self, span: Span, expr: &str) {
        match self
            .access
            .filter(|(target, _)| *target == span)
            .map(|(_, op)| op)
        {
            Some(Mutation::Assign) => self.site(span, SiteKind::Write, expr, vec![]),
            Some(Mutation::Delete) => self.site(span, SiteKind::Delete, expr, vec![]),
            Some(Mutation::Update) => {
                self.site(span, SiteKind::Read, expr, vec![]);
                self.site(span, SiteKind::Write, expr, vec![]);
            }
            None => self.site(span, SiteKind::Read, expr, vec![]),
        }
    }

    /// Find the span of the member expression inside parentheses, `!`, and type
    /// assertions, which is the span [`Collector::member`] compares.
    ///
    /// Args:
    /// - `expr`: Operand of `delete`, or the inner expression of an assignment target.
    ///
    /// Returns:
    /// Span of the innermost wrapped expression.
    fn unwrapped_span(expr: &Expression) -> Span {
        match expr.get_inner_expression() {
            Expression::ChainExpression(chain) => match &chain.expression {
                ChainElement::TSNonNullExpression(n) => Self::unwrapped_span(&n.expression),
                element => element.span(),
            },
            inner => inner.span(),
        }
    }

    /// Visit one assignment target while `self.access` marks it as mutated by `op`,
    /// then restore the previous `self.access`.
    ///
    /// Args:
    /// - `target`: Identifier or member target, possibly wrapped in type assertions.
    /// - `op`: How the enclosing expression or loop changes the target.
    fn visit_mutated(&mut self, target: &SimpleAssignmentTarget, op: Mutation) {
        let span = target
            .get_expression()
            .map_or_else(|| target.span(), Self::unwrapped_span);
        let old = self.access.replace((span, op));
        self.visit_simple_assignment_target(target);
        self.access = old;
    }

    /// Bind a class field to its declared type or its normalized initializer, and visit
    /// the initializer.
    ///
    /// Args:
    /// - `name`: Property name in the class scope, which is the current scope.
    /// - `span`: Span of the whole field.
    /// - `annotation`: Declared type, if any.
    /// - `value`: Initializer, if any.
    fn field<'a>(
        &mut self,
        name: &str,
        span: Span,
        annotation: Option<&TSTypeAnnotation<'a>>,
        value: Option<&Expression<'a>>,
    ) {
        let key = self.name(name);
        if let Some(annotation) = annotation {
            let ty = self.type_text(&annotation.type_annotation);
            self.f.bind(key.clone(), ty.clone());
            self.bind_type_annotation(&key, &annotation.type_annotation);
            if let Some(init) = value {
                self.site(span, SiteKind::Assign, &self.expr_key(init), vec![ty]);
            }
        } else if let Some(init) = value {
            self.f.bind(key, format!("={}", self.expr_key(init)));
        }
        if let Some(init) = value {
            self.visit_expression(init);
        }
    }

    /// Visit the computed keys of a class's methods, fields, and auto-accessors
    /// (`[key()]() {}`, `[key()] = 1`, `accessor [key()] = 1`). They run once, when the
    /// class is defined, so call this in the owner and scope around the class. The names
    /// of its members don't shadow there.
    ///
    /// Args:
    /// - `body`: Class body whose member keys are visited.
    fn visit_class_keys(&mut self, body: &ClassBody) {
        for element in &body.body {
            let key = match element {
                ClassElement::MethodDefinition(m) => &m.key,
                ClassElement::PropertyDefinition(p) => &p.key,
                ClassElement::AccessorProperty(p) => &p.key,
                ClassElement::StaticBlock(_) | ClassElement::TSIndexSignature(_) => continue,
            };
            if let Some(computed) = key.as_expression() {
                self.visit_expression(computed);
            }
        }
    }
}

impl<'a> Visit<'a> for Collector<'_> {
    /// Record Oxc's root program scope as `Scope::Unit(0)` before walking
    /// top-level declarations and statements.
    ///
    /// Args:
    /// - `x`: Parsed program root AST node.
    fn visit_program(&mut self, x: &Program<'a>) {
        if let Some(sid) = x.scope_id.get() {
            self.oxc_scopes.insert(sid, Scope::Unit(0));
        }
        walk::walk_program(self, x);
    }

    /// Record import bindings and specifier links for every `import` statement.
    ///
    /// Type-only imports (`import type ...` and `import { type T }`) still
    /// record aliases and specifiers so type annotations can resolve them, but
    /// do not emit runtime `Import`/`Alias` sites. Side-effect imports
    /// (`import "./init"`) emit `SiteKind::Import` with an empty export name;
    /// renamed named imports emit `SiteKind::Alias`, except `{ default as X }`, which
    /// emits `SiteKind::Import` like a default import.
    ///
    /// Args:
    /// - `x`: Import declaration (default, named, namespace, side-effect, or type-only).
    fn visit_import_declaration(&mut self, x: &ImportDeclaration<'a>) {
        let source = x.source.value.as_str().unwrap_or("");
        let runtime = x.import_kind != ImportOrExportKind::Type;
        if runtime && x.specifiers.as_ref().is_none_or(|s| s.is_empty()) {
            let link = self.link(source, "");
            self.site(x.span, SiteKind::Import, &link, vec![]);
        }
        for sp in x.specifiers.iter().flatten() {
            let (local, name, is_value) = match sp {
                ImportDeclarationSpecifier::ImportSpecifier(i) => (
                    i.local.name.as_str(),
                    i.imported.name().as_str(),
                    i.import_kind != ImportOrExportKind::Type,
                ),
                ImportDeclarationSpecifier::ImportNamespaceSpecifier(i) => {
                    (i.local.name.as_str(), "", true)
                }
                ImportDeclarationSpecifier::ImportDefaultSpecifier(i) => {
                    (i.local.name.as_str(), "default", true)
                }
            };
            let link = self.link(source, name);
            self.f.alias(self.name(local), link.clone());
            if runtime && is_value {
                let kind = if !name.is_empty() && name != "default" && name != local {
                    SiteKind::Alias
                } else {
                    SiteKind::Import
                };
                self.site(sp.span(), kind, &link, vec![]);
            }
        }
    }

    /// Record named re-exports (`export { a as b } from "./m"`) in `exports`,
    /// `reexports`, and `specifiers` without polluting `self.f.imports`,
    /// because re-exports create no local lexical binding in JavaScript or TypeScript.
    ///
    /// Emits `SiteKind::Import` or `SiteKind::Alias` for value re-exports only.
    ///
    /// Args:
    /// - `x`: Re-export declaration with specifier list and source module.
    fn visit_export_from_declaration(&mut self, x: &ExportFromDeclaration<'a>) {
        let source = x.source.value.as_str().unwrap_or("");
        for sp in &x.specifiers {
            let name = sp.local.name().as_str();
            let exported = sp.exported.name().as_str();
            let dest = self.link(source, name);
            self.f
                .reexports
                .insert(exported.into(), (source.into(), name.into()));
            self.f.exports.insert(exported.into());
            if x.export_kind != ImportOrExportKind::Type
                && sp.export_kind != ImportOrExportKind::Type
            {
                self.site(
                    sp.span,
                    if name == exported {
                        SiteKind::Import
                    } else {
                        SiteKind::Alias
                    },
                    &dest,
                    vec![],
                );
            }
        }
    }
    /// Record local named exports (`export { a as b }`), aliasing renamed
    /// exports in `value_aliases` and emitting `SiteKind::Reference` for value
    /// exports only (skipping type-only exports).
    ///
    /// Args:
    /// - `x`: Local named export list with optional renames.
    fn visit_export_named_declaration(&mut self, x: &ExportNamedDeclaration<'a>) {
        for sp in &x.specifiers {
            let name = sp.local.name().as_str();
            let exported = sp.exported.name().as_str();
            self.f.exports.insert(exported.into());
            if exported != name {
                self.f.alias_value(self.name(exported), name.into());
            }
            if x.export_kind != ImportOrExportKind::Type
                && sp.export_kind != ImportOrExportKind::Type
            {
                self.site(sp.span, SiteKind::Reference, name, vec![]);
            }
        }
    }
    /// Record `export * as ns from "./m"` in `reexports` without creating a local
    /// import binding, and bare `export * from "./m"` in `export_all` for
    /// [`crate::link_modules`] to expand once the full snapshot is available.
    /// Emits `SiteKind::Import` unless the declaration is `export type *`.
    ///
    /// Args:
    /// - `x`: Wildcard export declaration with optional exported namespace alias.
    fn visit_export_all_declaration(&mut self, x: &ExportAllDeclaration<'a>) {
        let source = x.source.value.as_str().unwrap_or("");
        let from = self.link(source, "");
        if let Some(exported) = &x.exported {
            let name = exported.name().as_str();
            self.f
                .reexports
                .insert(name.into(), (source.into(), String::new()));
            self.f.exports.insert(name.into());
        } else {
            self.f.export_all.push(from.clone());
        }
        if x.export_kind != ImportOrExportKind::Type {
            self.site(x.span, SiteKind::Import, &from, vec![]);
        }
    }

    /// Record CommonJS `export = rhs` TypeScript assignment exports so
    /// `import X = require("./mod")` and CommonJS consumers resolve exported members.
    ///
    /// Args:
    /// - `x`: TypeScript `export =` declaration node.
    fn visit_ts_export_assignment(&mut self, x: &TSExportAssignment<'a>) {
        self.export_commonjs_value(x.span, &x.expression);
    }

    /// Record `"default"` in `exports`, promote unnamed default-exported functions,
    /// classes, and arrows to `"default"` review units, and alias or bind `"default"`
    /// when re-exporting an existing symbol or expression.
    ///
    /// Args:
    /// - `x`: Default export declaration or expression.
    fn visit_export_default_declaration(&mut self, x: &ExportDefaultDeclaration<'a>) {
        self.f.exports.insert("default".into());
        match &x.declaration {
            ExportDefaultDeclarationKind::FunctionDeclaration(f) => {
                if let Some(id) = &f.id {
                    self.f
                        .alias_value(self.name("default"), id.name.as_str().into());
                    walk::walk_export_default_declaration(self, x);
                } else {
                    self.function(f, x.span, Some("default"), "function");
                }
            }
            ExportDefaultDeclarationKind::ClassDeclaration(c) => {
                if let Some(id) = &c.id {
                    self.f
                        .alias_value(self.name("default"), id.name.as_str().into());
                    walk::walk_export_default_declaration(self, x);
                } else {
                    self.define_class(c, x.span, "default");
                }
            }
            ExportDefaultDeclarationKind::TSInterfaceDeclaration(i) => {
                self.f
                    .alias_value(self.name("default"), i.id.name.as_str().into());
                walk::walk_export_default_declaration(self, x);
            }
            _ => {
                if let Some(expr) = x.declaration.as_expression() {
                    match Self::unwrap_parens(expr) {
                        Expression::ArrowFunctionExpression(a) => {
                            self.arrow(a, x.span, Some("default"));
                        }
                        Expression::FunctionExpression(f) => {
                            if let Some(id) = &f.id {
                                self.f
                                    .alias_value(self.name("default"), id.name.as_str().into());
                                self.function(f, x.span, Some(id.name.as_str()), "function");
                            } else {
                                self.function(f, x.span, Some("default"), "function");
                            }
                        }
                        Expression::ClassExpression(c) => {
                            if let Some(id) = &c.id {
                                self.f
                                    .alias_value(self.name("default"), id.name.as_str().into());
                                self.define_class(c, x.span, id.name.as_str());
                            } else {
                                self.define_class(c, x.span, "default");
                            }
                        }
                        other => {
                            if let Some(alias) = self.static_value_alias(other, Scope::Unit(0))
                                && alias != "default"
                            {
                                self.f.alias_value(self.name("default"), alias);
                            }
                            self.f
                                .bind(self.name("default"), format!("={}", self.expr_key(other)));
                            self.visit_expression(expr);
                        }
                    }
                } else {
                    walk::walk_export_default_declaration(self, x);
                }
            }
        }
    }

    /// Index a named class with its `extends` base, `implements` clauses,
    /// inline `codalu: implements` comments, and generic bounds.
    ///
    /// Extends the unit span back to the first decorator if present, and visits
    /// decorators, the `extends` expression, and computed member keys in the enclosing
    /// owner/scope before entering the class scope. Anonymous class expressions (`x.id` is
    /// `None`) are walked without creating a class unit.
    ///
    /// Args:
    /// - `x`: Class declaration or expression, possibly decorated.
    fn visit_class(&mut self, x: &Class<'a>) {
        if let Some(id) = &x.id {
            self.define_class(x, x.span, id.name.as_str());
            return;
        }
        for dec in &x.decorators {
            self.visit_decorator(dec);
        }
        if let Some(base) = &x.heritage {
            self.visit_expression(&base.expression);
        }
        self.visit_class_keys(&x.body);
        let before = self.enter_local("class", LocalKind::Block, x.scope_id.get());
        self.bounds(x.type_parameters.as_deref());
        self.visit_class_body(&x.body);
        (self.owner, self.scope) = before;
    }
    /// Model a TypeScript `interface` as a `"class"` unit with `"Protocol"`
    /// appended to its `bases` (alongside any `extends` bases), so structural
    /// protocol matching checks implementing classes uniformly across languages.
    ///
    /// Args:
    /// - `x`: TypeScript interface declaration and its extended interfaces.
    fn visit_ts_interface_declaration(&mut self, x: &TSInterfaceDeclaration<'a>) {
        let mut bases: Vec<_> = x
            .extends
            .iter()
            .map(|b| self.src(b.type_name.span()).to_owned())
            .collect();
        bases.push("Protocol".into());
        let idx = self.define(
            x.span,
            x.id.name.as_str(),
            "class",
            x.body.span.start,
            bases,
            false,
        );
        let before = self.enter_oxc(Some(idx), x.scope_id.get());
        self.bounds(x.type_parameters.as_deref());
        self.visit_ts_interface_body(&x.body);
        (self.owner, self.scope) = before;
    }
    /// Mark the enclosing type as `dynamic` when it declares an index signature
    /// (`[key: string]: T`), so missing explicit members do not rule it out
    /// during member lookup.
    ///
    /// Args:
    /// - `_signature`: Index signature AST node; its presence alone is enough.
    fn visit_ts_index_signature(&mut self, _signature: &TSIndexSignature<'a>) {
        self.f.dynamic.insert(self.name(""));
    }
    /// Define a bodyless interface or object-type method/getter/setter unit so
    /// structural protocol matching can compare implementing classes against it,
    /// preserving optionality (`?`) and parameter/return types.
    ///
    /// Args:
    /// - `x`: Interface method, getter, or setter signature.
    fn visit_ts_method_signature(&mut self, x: &TSMethodSignature<'a>) {
        let kind = match x.kind {
            TSMethodSignatureKind::Get => "get",
            TSMethodSignatureKind::Set => "set",
            TSMethodSignatureKind::Method => "method",
        };
        let id = self.define(
            x.span,
            &self.property_name(&x.key),
            kind,
            x.span.end,
            vec![],
            false,
        );
        self.f.units[id].optional = x.optional;
        let before = self.enter_oxc(Some(id), None);
        self.bounds(x.type_parameters.as_deref());
        self.signature(
            &x.params,
            x.return_type.as_deref(),
            None,
            None,
            Some(id),
            "",
        );
        (self.owner, self.scope) = before;
    }
    /// Expose an interface or object-type property signature as a structural
    /// contract member.
    ///
    /// Function-typed properties (`fn: (x: T) => R`) are defined as `"method"`
    /// units with bounds and signature; other properties are bound in
    /// `self.f.types` (defaulting to `"?"`) and defined as `"get"` units so
    /// either a class field or a getter can satisfy them.
    ///
    /// Args:
    /// - `x`: Property signature with key, optionality, and optional type annotation.
    fn visit_ts_property_signature(&mut self, x: &TSPropertySignature<'a>) {
        let name = self.property_name(&x.key);
        if let Some(ta) = &x.type_annotation
            && let TSType::TSFunctionType(f) = &ta.type_annotation
        {
            let id = self.define(x.span, &name, "method", x.span.end, vec![], false);
            self.f.units[id].optional = x.optional;
            let before = self.enter_oxc(Some(id), None);
            self.bounds(f.type_parameters.as_deref());
            self.signature(&f.params, Some(&f.return_type), None, None, Some(id), "");
            (self.owner, self.scope) = before;
            return;
        }
        let ty = x
            .type_annotation
            .as_deref()
            .map_or("", |ta| self.src(ta.type_annotation.span()));
        let key = self.name(&name);
        self.f.bind(
            key.clone(),
            if ty.is_empty() { "?".into() } else { ty.into() },
        );
        if let Some(ta) = &x.type_annotation {
            self.bind_type_annotation(&key, &ta.type_annotation);
        }
        let id = self.define(x.span, &name, "get", x.span.end, vec![], false);
        self.f.units[id].optional = x.optional;
        self.f.units[id].returns = ty.into();
    }
    /// Index a TypeScript `type Name = ...` declaration.
    ///
    /// Object-type literals (`{ ... }`) and intersections containing at least
    /// one object-type literal or at least two type references (`A & B`) are
    /// indexed as structural protocol types via [`Collector::define_structural_type`]
    /// (ignoring any non-reference, non-literal intersection arms). All other
    /// aliases are stored in `self.f.type_aliases`, using `"?"` for generic
    /// aliases whose type parameters are not substituted.
    ///
    /// Args:
    /// - `x`: TypeScript type alias declaration.
    fn visit_ts_type_alias_declaration(&mut self, x: &TSTypeAliasDeclaration<'a>) {
        let mut unwrapped = &x.type_annotation;
        while let TSType::TSParenthesizedType(p) = unwrapped {
            unwrapped = &p.type_annotation;
        }
        match unwrapped {
            TSType::TSTypeLiteral(lit) => {
                self.define_structural_type(x, vec![], &[lit.as_ref()]);
            }
            TSType::TSIntersectionType(inter) => {
                let mut bases = vec![];
                let mut literals = vec![];
                for ty in &inter.types {
                    match ty {
                        TSType::TSTypeReference(r) => {
                            bases.push(self.src(r.type_name.span()).to_owned());
                        }
                        TSType::TSTypeLiteral(lit) => literals.push(lit.as_ref()),
                        _ => {}
                    }
                }
                if !literals.is_empty() || bases.len() >= 2 {
                    self.define_structural_type(x, bases, &literals);
                } else {
                    let rhs = if x.type_parameters.is_some() {
                        "?"
                    } else {
                        self.src(x.type_annotation.span())
                    };
                    self.f
                        .type_aliases
                        .insert(self.name(x.id.name.as_str()), rhs.into());
                }
            }
            _ => {
                let rhs = if x.type_parameters.is_some() {
                    "?"
                } else {
                    self.src(x.type_annotation.span())
                };
                self.f
                    .type_aliases
                    .insert(self.name(x.id.name.as_str()), rhs.into());
            }
        }
    }
    /// Index a class method, getter, or setter as its own unit, evaluating its
    /// decorators first in the enclosing context before entering the method.
    ///
    /// Args:
    /// - `x`: Class method definition with key, decorators, kind, and function body.
    fn visit_method_definition(&mut self, x: &MethodDefinition<'a>) {
        for dec in &x.decorators {
            self.visit_decorator(dec);
        }
        let kind = match x.kind {
            MethodDefinitionKind::Get => "get",
            MethodDefinitionKind::Set => "set",
            _ => "method",
        };
        let mut span = x.span;
        if let Some(dec) = x.decorators.first() {
            span.start = span.start.min(dec.span.start);
        }
        self.function_in(
            self.scope,
            &x.value,
            span,
            Some(&self.property_name(&x.key)),
            kind,
            None,
            x.optional,
            x.r#static,
        );
    }

    /// Index a class field (`PropertyDefinition`), promoting arrow-function and
    /// function-expression field initializers to real `"method"` units (with
    /// `is_static` set for `static` fields) and class `this` bound, while binding
    /// ordinary fields to their declared type or normalized initializer expression.
    /// An ordinary field with both an annotation and an initializer also emits
    /// `SiteKind::Assign` against the annotation.
    ///
    /// Args:
    /// - `x`: Class field definition with optional annotation, initializer, and decorators.
    fn visit_property_definition(&mut self, x: &PropertyDefinition<'a>) {
        for dec in &x.decorators {
            self.visit_decorator(dec);
        }
        let name = self.property_name(&x.key);
        let kind = "method";
        let mut span = x.span;
        if let Some(dec) = x.decorators.first() {
            span.start = span.start.min(dec.span.start);
        }
        let fallback_sig = Self::fn_type_sig(x.type_annotation.as_deref());
        if let Some(init) = &x.value {
            match Self::unwrap_parens(init) {
                Expression::ArrowFunctionExpression(a) => {
                    self.arrow_in(
                        self.scope,
                        a,
                        span,
                        Some(&name),
                        kind,
                        fallback_sig,
                        true,
                        x.optional,
                        x.r#static,
                    );
                    return;
                }
                Expression::FunctionExpression(f) => {
                    self.function_in(
                        self.scope,
                        f,
                        span,
                        Some(&name),
                        kind,
                        fallback_sig,
                        x.optional,
                        x.r#static,
                    );
                    return;
                }
                _ => {}
            }
        }
        self.field(
            &name,
            x.span,
            x.type_annotation.as_deref(),
            x.value.as_ref(),
        );
    }

    /// Index an auto-accessor (`accessor store = new A()`) as a field with that type.
    /// Its computed key was visited by [`Collector::visit_class_keys`].
    ///
    /// Args:
    /// - `x`: Auto-accessor with optional annotation, initializer, and decorators.
    fn visit_accessor_property(&mut self, x: &AccessorProperty<'a>) {
        for dec in &x.decorators {
            self.visit_decorator(dec);
        }
        self.field(
            &self.property_name(&x.key),
            x.span,
            x.type_annotation.as_deref(),
            x.value.as_ref(),
        );
    }

    /// Record a decorator on a class, method, or field.
    ///
    /// Decorator factories (`@log()`) are walked as ordinary call expressions so
    /// their callee and arguments are indexed (without emitting a separate
    /// `Decorate` site), also in parentheses; bare or member decorators (`@sealed`,
    /// `@(make().dec)`) emit `SiteKind::Decorate`, and their receiver is visited.
    ///
    /// Args:
    /// - `x`: Decorator evaluated in the enclosing context.
    fn visit_decorator(&mut self, x: &Decorator<'a>) {
        let expr = Self::unwrap_parens(&x.expression);
        if matches!(expr, Expression::CallExpression(_)) {
            self.visit_expression(expr);
        } else {
            self.site(x.span, SiteKind::Decorate, &self.expr_key(expr), vec![]);
            self.receiver(expr);
        }
    }

    /// Model a TypeScript `namespace` (including dotted `namespace A.B {}` and
    /// merged re-declarations) as nested `"module"` units so members qualify cleanly
    /// as `A.B.fn` and resolve through `A.B.fn()` calls.
    ///
    /// Args:
    /// - `x`: TypeScript namespace or module declaration node.
    fn visit_ts_namespace_declaration(&mut self, x: &TSNamespaceDeclaration<'a>) {
        let before = (self.owner, self.scope);
        let mut cur = x;
        loop {
            let name = cur.id.name.as_str();
            let qualified = self.name(name);
            let idx = self
                .f
                .units
                .iter()
                .position(|u| u.name == qualified && matches!(u.kind, "module" | "class"))
                .unwrap_or_else(|| {
                    let body_start = match &cur.body {
                        TSNamespaceDeclarationBody::TSNamespaceDeclaration(inner) => {
                            inner.span.start
                        }
                        TSNamespaceDeclarationBody::TSModuleBlock(block) => block.span.start,
                    };
                    self.define(cur.span, name, "module", body_start, vec![], false)
                });
            self.enter_oxc(Some(idx), cur.scope_id.get());
            match &cur.body {
                TSNamespaceDeclarationBody::TSNamespaceDeclaration(inner) => cur = inner,
                TSNamespaceDeclarationBody::TSModuleBlock(block) => {
                    self.visit_ts_module_block(block);
                    break;
                }
            }
        }
        (self.owner, self.scope) = before;
    }

    /// Model a TypeScript `enum` declaration as a `"class"` unit binding its
    /// members back to the enum type and walking member initializers. A member
    /// named by a computed template string (``[`a`]``) is not bound.
    ///
    /// Args:
    /// - `x`: TypeScript `enum` declaration node.
    fn visit_ts_enum_declaration(&mut self, x: &TSEnumDeclaration<'a>) {
        let enum_name = x.id.name.as_str();
        let idx = self.define(x.span, enum_name, "class", x.body.span.start, vec![], false);
        let full_enum = self.f.units[idx].name.clone();
        let before = self.enter_oxc(Some(idx), x.body.scope_id.get());
        for member in &x.body.members {
            let mname = match &member.id {
                TSEnumMemberName::Identifier(id) => Some(id.name.as_str()),
                TSEnumMemberName::String(s) | TSEnumMemberName::ComputedString(s) => {
                    s.value.as_str()
                }
                TSEnumMemberName::ComputedTemplateString(_) => None,
            };
            if let Some(mname) = mname {
                self.f.bind(self.name(mname), full_enum.clone());
            }
            if let Some(init) = &member.initializer {
                self.visit_expression(init);
            }
        }
        (self.owner, self.scope) = before;
    }

    /// Index TypeScript `import X = require("./mod")` and `import X = Namespace.Member`
    /// declarations into `self.f.imports` / `self.f.value_aliases`.
    ///
    /// Args:
    /// - `x`: TypeScript `import =` declaration node.
    fn visit_ts_import_equals_declaration(&mut self, x: &TSImportEqualsDeclaration<'a>) {
        let key = join(
            self.f.scope_name(self.binding_scope(&x.id)),
            x.id.name.as_str(),
        );
        match &x.module_reference {
            TSModuleReference::ExternalModuleReference(ext) => {
                let source = ext.expression.value.as_str().unwrap_or("");
                let link = self.link(source, "");
                self.f.alias(key, link.clone());
                if x.import_kind != ImportOrExportKind::Type {
                    self.site(x.span, SiteKind::Import, &link, vec![]);
                }
            }
            TSModuleReference::IdentifierReference(id) => {
                self.f.alias_value(key, id.name.as_str().into());
                if x.import_kind != ImportOrExportKind::Type {
                    self.visit_identifier_reference(id);
                }
            }
            TSModuleReference::QualifiedName(q) => {
                self.f.alias_value(key, self.src(q.span).into());
            }
        }
    }

    /// Delegate a function declaration or function expression to
    /// [`Collector::function_in`] using its declaring lexical scope (honoring
    /// `var`-style hoisting vs block scope via Oxc semantic info).
    ///
    /// Args:
    /// - `x`: Function declaration or expression.
    /// - `_flags`: Oxc scope flags, unused because ownership follows declaration syntax.
    fn visit_function(&mut self, x: &Function<'a>, _flags: ScopeFlags) {
        let target_scope =
            x.id.as_ref()
                .map_or(self.scope, |id| self.binding_scope(id));
        self.function_in(
            target_scope,
            x,
            x.span,
            x.id.as_ref().map(|i| i.name.as_str()),
            "function",
            None,
            false,
            false,
        );
    }
    /// Delegate an unattached arrow function expression to [`Collector::arrow`] with
    /// no unit name so its parameters stay local while its uses belong to the
    /// enclosing owner.
    ///
    /// Args:
    /// - `x`: Inline arrow expression not directly initialized into a variable.
    fn visit_arrow_function_expression(&mut self, x: &ArrowFunctionExpression<'a>) {
        self.arrow(x, x.span, None);
    }
    /// Index a variable declarator (`const`/`let`/`var`), honoring Oxc's declaring
    /// scope (for `var` hoisting vs block scope), unpacking object/array
    /// destructuring via [`Collector::bind_pattern`], recognizing CommonJS `require`
    /// and static `import(...)` imports, and promoting arrow, function, or
    /// class-expression initializers to named review units. A name without annotation
    /// and initializer is noted in `self.valueless`.
    ///
    /// The import forms, including `const y = require("m").prop`, emit an `Import` or
    /// `Alias` site. A declarator with both an annotation and an initializer emits
    /// `SiteKind::Assign` against the annotation; for a plain identifier the
    /// annotation is also recorded in `self.f.claims`. An identifier declared at the top
    /// level or in a namespace, with a static path as its value, is also recorded in
    /// `self.f.value_aliases`.
    ///
    /// Args:
    /// - `x`: Variable declarator with target pattern, optional type annotation, and initializer.
    fn visit_variable_declarator(&mut self, x: &VariableDeclarator<'a>) {
        let assign_scope = self.name("");
        if let Some(expr) = &x.init {
            if let Some(source) = self.require_source(expr) {
                self.bind_destructured_module_import(&x.id, source, x.span);
                self.visit_binding_pattern(&x.id);
                return;
            }
            if let Some(source) = self.dynamic_import_source(expr) {
                self.bind_destructured_module_import(&x.id, source, x.span);
                self.visit_binding_pattern(&x.id);
                return;
            }
            if let Expression::StaticMemberExpression(m) = Self::unwrap_parens(expr)
                && let Some(source) = self.require_source(&m.object)
                && let BindingPattern::BindingIdentifier(id) = &x.id
            {
                let decl_scope = self.binding_scope(id);
                let key = join(self.f.scope_name(decl_scope), id.name.as_str());
                let link = self.link(source, m.property.name.as_str());
                self.f.alias(key, link.clone());
                let kind = if m.property.name.as_str() != id.name.as_str() {
                    SiteKind::Alias
                } else {
                    SiteKind::Import
                };
                self.site(x.span, kind, &link, vec![]);
                return;
            }
        }
        match &x.id {
            BindingPattern::BindingIdentifier(id) => {
                let name = id.name.as_str();
                let decl_scope = self.binding_scope(id);
                let key = join(self.f.scope_name(decl_scope), name);
                if let Some(a) = &x.type_annotation {
                    let ty = self.type_text(&a.type_annotation);
                    self.f.bind(key.clone(), ty.clone());
                    self.bind_type_annotation(&key, &a.type_annotation);
                    if let Some(expr) = &x.init {
                        self.site(x.span, SiteKind::Assign, &self.expr_key(expr), vec![ty]);
                        self.f.claims.insert(key.clone(), a.span.start);
                    }
                } else if x.init.is_none() {
                    self.valueless.push(key.clone());
                }
                if let Some(expr) = &x.init {
                    match Self::unwrap_parens(expr) {
                        Expression::ArrowFunctionExpression(a) => {
                            self.arrow_in(
                                decl_scope,
                                a,
                                x.span,
                                Some(name),
                                "function",
                                Self::fn_type_sig(x.type_annotation.as_deref()),
                                false,
                                false,
                                false,
                            );
                        }
                        Expression::FunctionExpression(f) => {
                            if let Some(inner) = &f.id
                                && inner.name != name
                                && decl_scope == Scope::Unit(0)
                            {
                                self.f.alias_value(key.clone(), inner.name.as_str().into());
                            }
                            self.function_in(
                                decl_scope,
                                f,
                                x.span,
                                Some(name),
                                "function",
                                Self::fn_type_sig(x.type_annotation.as_deref()),
                                false,
                                false,
                            );
                        }
                        Expression::ClassExpression(c) => {
                            let before = (self.owner, self.scope);
                            self.scope = decl_scope;
                            if let Some(inner) = &c.id
                                && inner.name != name
                                && decl_scope == Scope::Unit(0)
                            {
                                self.f.alias_value(key.clone(), inner.name.as_str().into());
                            }
                            self.define_class(c, x.span, name);
                            (self.owner, self.scope) = before;
                        }
                        other => {
                            if self.is_module(decl_scope)
                                && let Some(alias) = self.static_value_alias(other, Scope::Unit(0))
                            {
                                self.f.alias_value(key.clone(), alias);
                            }
                            if x.type_annotation.is_none()
                                || matches!(other, Expression::NewExpression(_))
                            {
                                let rhs_key = self.expr_key(expr);
                                let binding = if decl_scope == self.scope {
                                    format!("={rhs_key}")
                                } else {
                                    format!("={assign_scope}\0{rhs_key}")
                                };
                                self.f.bind(key, binding);
                            }
                            self.visit_expression(expr);
                        }
                    }
                }
            }
            pattern => {
                let direct_static = if x.type_annotation.is_some() {
                    None
                } else {
                    x.init.as_ref().and_then(|expr| {
                        matches!(
                            Self::unwrap_parens(expr),
                            Expression::Identifier(_)
                                | Expression::StaticMemberExpression(_)
                                | Expression::ThisExpression(_)
                        )
                        .then(|| self.expr_key(expr))
                    })
                };
                let base = if let Some(static_rhs) = direct_static {
                    static_rhs
                } else {
                    let temp = self.fresh_temp("destr");
                    let temp_key = self.name(&temp);
                    if let Some(a) = &x.type_annotation {
                        let ty = self.type_text(&a.type_annotation);
                        self.f.bind(temp_key.clone(), ty.clone());
                        self.bind_type_annotation(&temp_key, &a.type_annotation);
                        if let Some(expr) = &x.init {
                            self.site(x.span, SiteKind::Assign, &self.expr_key(expr), vec![ty]);
                        }
                    } else if let Some(expr) = &x.init {
                        self.f.bind(temp_key, format!("={}", self.expr_key(expr)));
                    }
                    temp
                };
                self.bind_pattern(pattern, &base, &assign_scope, self.scope == Scope::Unit(0));
                self.visit_binding_pattern(pattern);
                if let Some(expr) = &x.init {
                    self.visit_expression(expr);
                }
            }
        }
    }
    /// Emit a `SiteKind::Return` site against `self.owner`'s declared return
    /// type when returning directly from a unit (`self.callback_depth == 0`),
    /// including from nested block, loop, `catch`, or `switch` scopes, then
    /// walk the return expression.
    ///
    /// Inside an inline anonymous callback (`self.callback_depth > 0`),
    /// `return` exits the callback rather than `self.owner`, so
    /// `self.returned_expr` is skipped.
    ///
    /// Args:
    /// - `x`: Return statement with optional return value.
    fn visit_return_statement(&mut self, x: &ReturnStatement<'a>) {
        if let Some(a) = &x.argument
            && self.callback_depth == 0
        {
            self.returned_expr(a, self.owner);
        }
        walk::walk_return_statement(self, x);
    }
    /// Isolate block-scoped `let`/`const` declarations (`if (flag) { let t = ... }`)
    /// into a fresh local scope whenever the block declares lexical bindings in Oxc,
    /// while hoisted `var` bindings continue resolving to their enclosing function scope.
    ///
    /// Args:
    /// - `x`: Block statement node with its Oxc `ScopeId`.
    fn visit_block_statement(&mut self, x: &BlockStatement<'a>) {
        self.with_lexical_scope(x.scope_id.get(), |this| walk::walk_block_statement(this, x));
    }

    /// Isolate `for (let x = ...; ...; ...)` lexical bindings in their own local scope.
    ///
    /// Args:
    /// - `x`: C-style `for` loop statement.
    fn visit_for_statement(&mut self, x: &ForStatement<'a>) {
        self.with_lexical_scope(x.scope_id.get(), |this| walk::walk_for_statement(this, x));
    }

    /// Isolate `for (const k in obj)` lexical bindings in their own local scope, and
    /// bind an assignment target (`for (k in obj)`) to `"?"`.
    ///
    /// Args:
    /// - `x`: `for..in` loop statement.
    fn visit_for_in_statement(&mut self, x: &ForInStatement<'a>) {
        self.with_lexical_scope(x.scope_id.get(), |this| {
            if let Some(target) = x.left.as_assignment_target() {
                this.bind_assignment_target(target, "?", "", None);
            }
            walk::walk_for_in_statement(this, x)
        });
    }

    /// Isolate `catch (err)` parameter and body bindings in their own local scope,
    /// with the names of the parameter bound to `"?"`.
    ///
    /// Args:
    /// - `x`: `catch` clause node.
    fn visit_catch_clause(&mut self, x: &CatchClause<'a>) {
        self.with_lexical_scope(x.scope_id.get(), |this| {
            if let Some(param) = &x.param {
                this.bind_pattern(&param.pattern, "?", "", false);
            }
            walk::walk_catch_clause(this, x);
        });
    }

    /// Isolate `switch` lexical bindings in their own local scope.
    ///
    /// Args:
    /// - `x`: `switch` statement node.
    fn visit_switch_statement(&mut self, x: &SwitchStatement<'a>) {
        self.with_lexical_scope(x.scope_id.get(), |this| {
            walk::walk_switch_statement(this, x)
        });
    }

    /// Visit a `for..of` (or `for await..of`) statement, evaluating the iterable
    /// in the enclosing scope and binding any declared loop variable to
    /// `={assign_scope}\0{right}#iter` inside a fresh local scope for the loop body.
    ///
    /// Args:
    /// - `x`: `for..of` / `for await..of` loop statement.
    fn visit_for_of_statement(&mut self, x: &ForOfStatement<'a>) {
        let assign_scope = self.name("");
        self.visit_expression(&x.right);
        let rhs_iter = format!("{}#iter", self.expr_key(&x.right));
        let previous = self.enter_local("for", LocalKind::Block, x.scope_id.get());
        match &x.left {
            ForStatementLeft::VariableDeclaration(decl) => {
                for d in &decl.declarations {
                    if let BindingPattern::BindingIdentifier(id) = &d.id {
                        let decl_scope = self.binding_scope(id);
                        let key = join(self.f.scope_name(decl_scope), id.name.as_str());
                        self.f.bind(key, format!("={assign_scope}\0{rhs_iter}"));
                    } else {
                        let temp = self.fresh_temp("loop");
                        self.f
                            .bind(self.name(&temp), format!("={assign_scope}\0{rhs_iter}"));
                        self.bind_pattern(&d.id, &temp, &self.name(""), false);
                        self.visit_binding_pattern(&d.id);
                    }
                }
            }
            other => {
                if let Some(target) = other.as_assignment_target() {
                    let temp = self.fresh_temp("loop");
                    self.f
                        .bind(self.name(&temp), format!("={assign_scope}\0{rhs_iter}"));
                    let target_scope = self.name("");
                    self.bind_assignment_target(target, &temp, &target_scope, None);
                    self.visit_assignment_target(target);
                }
            }
        }
        self.visit_statement(&x.body);
        (self.owner, self.scope) = previous;
    }

    /// Record dynamic `import(...)` expressions: literal specifiers emit
    /// `SiteKind::Import` linked to the target module, while computed specifiers
    /// emit `LintKind::DynamicLookup` and walk the specifier expression.
    ///
    /// Args:
    /// - `x`: Dynamic `import(source, options?)` expression node.
    fn visit_import_expression(&mut self, x: &ImportExpression<'a>) {
        if let Expression::StringLiteral(s) = Self::unwrap_parens(&x.source)
            && let Some(spec) = s.value.as_str()
        {
            let link = self.link(spec, "");
            self.site(x.span, SiteKind::Import, &link, vec![]);
        } else {
            self.f.lint.push((
                x.span.start,
                LintKind::DynamicLookup,
                "dynamic import".into(),
            ));
            self.visit_expression(&x.source);
        }
        if let Some(opts) = &x.options {
            self.visit_expression(opts);
        }
    }

    /// Record a `SiteKind::Call` with normalized callee and argument spellings
    /// (intercepting unbound CommonJS `require(...)` calls as `SiteKind::Import`
    /// or `LintKind::DynamicLookup`), then visit the receiver and all arguments.
    ///
    /// When the called member has the name of a collection method (`forEach`, `map`,
    /// `filter`, `find`, `some`, `every`, `flatMap`, `findIndex`, `findLast`), whatever
    /// the receiver's type, an inline function as first argument gets its first parameter
    /// bound to the receiver's element (`{receiver}#iter`) if that parameter has no
    /// annotation.
    ///
    /// Args:
    /// - `x`: Function or method call expression, including optional calls (`f?.()`).
    fn visit_call_expression(&mut self, x: &CallExpression<'a>) {
        if let Expression::Identifier(callee) = Self::unwrap_parens(&x.callee)
            && self.is_unbound_global(callee, "require")
        {
            if let Some(Argument::StringLiteral(lit)) = x.arguments.first()
                && let Some(spec) = lit.value.as_str()
            {
                let link = self.link(spec, "");
                self.site(x.span, SiteKind::Import, &link, vec![]);
                for arg in x.arguments.iter().skip(1) {
                    self.visit_argument(arg);
                }
                return;
            }
            self.f.lint.push((
                x.span.start,
                LintKind::DynamicLookup,
                "dynamic require".into(),
            ));
        }
        let callee = self.expr_key(&x.callee);
        let cb_iter = callee.rsplit_once('.').and_then(|(recv, method)| {
            matches!(
                method,
                "forEach"
                    | "map"
                    | "filter"
                    | "find"
                    | "some"
                    | "every"
                    | "flatMap"
                    | "findIndex"
                    | "findLast"
            )
            .then(|| format!("={}\0{recv}#iter", self.f.scope_name(self.scope)))
        });
        self.site(
            x.span,
            SiteKind::Call,
            &callee,
            x.arguments
                .iter()
                .map(|a| self.src(a.span()).into())
                .collect(),
        );
        self.receiver(&x.callee);
        for (idx, arg) in x.arguments.iter().enumerate() {
            let is_cb = idx == 0 && cb_iter.is_some() && Self::is_function(arg);
            let prev_cb = if is_cb {
                self.callback_elem.replace(cb_iter.clone().unwrap())
            } else {
                None
            };
            self.visit_labelled(&x.callee, &x.arguments, arg);
            if is_cb {
                self.callback_elem = prev_cb;
            }
        }
    }
    /// Record `new Foo(...)` as a `SiteKind::Call` with its callee and argument
    /// spellings, then visit the receiver and arguments.
    ///
    /// Args:
    /// - `x`: Constructor `new` expression.
    fn visit_new_expression(&mut self, x: &NewExpression<'a>) {
        let callee = self.expr_key(&x.callee);
        self.site(
            x.span,
            SiteKind::Call,
            &callee,
            x.arguments
                .iter()
                .map(|a| self.src(a.span()).into())
                .collect(),
        );
        self.f.sites.last_mut().unwrap().access = Access::New;
        self.receiver(&x.callee);
        for arg in &x.arguments {
            self.visit_labelled(&x.callee, &x.arguments, arg);
        }
    }
    /// Record an `instanceof` type guard for `self.owner`, then walk both
    /// operands of every binary expression.
    ///
    /// Args:
    /// - `x`: Binary expression in the current review unit.
    fn visit_binary_expression(&mut self, x: &BinaryExpression<'a>) {
        if x.operator == BinaryOperator::Instanceof {
            self.f.guard(
                self.owner,
                &self.expr_key(&x.left),
                &self.expr_key(&x.right),
            );
        }
        walk::walk_binary_expression(self, x);
    }

    /// Bind normalized `expr as Type` spellings (excluding `as const`) to their
    /// asserted type, record the cast's byte offset in `self.f.claims` so
    /// reviewers can audit the cast, and walk the underlying expression.
    ///
    /// Args:
    /// - `x`: TypeScript `as` type assertion expression.
    fn visit_ts_as_expression(&mut self, x: &TSAsExpression<'a>) {
        let ty = self.src(x.type_annotation.span()).trim();
        if ty != "const" {
            let key = self.name(&format!("{} as {ty}", self.expr_key(&x.expression)));
            self.f.bind(key.clone(), ty.into());
            self.f.claims.insert(key, x.span.start);
        }
        self.visit_expression(&x.expression);
    }

    /// Bind legacy `<Type>expr` assertions consistently with `expr as Type`
    /// and record the cast byte offset in `self.f.claims`.
    ///
    /// Args:
    /// - `x`: TypeScript angle-bracket type assertion expression.
    fn visit_ts_type_assertion(&mut self, x: &TSTypeAssertion<'a>) {
        let ty = self.src(x.type_annotation.span()).trim();
        if ty != "const" {
            let key = self.name(&format!("{} as {ty}", self.expr_key(&x.expression)));
            self.f.bind(key.clone(), ty.into());
            self.f.claims.insert(key, x.span.start);
        }
        self.visit_expression(&x.expression);
    }

    /// Emit `SiteKind::Assign` for `expr satisfies Type` checks and walk the
    /// underlying expression without overriding its inferred runtime type.
    ///
    /// Args:
    /// - `x`: TypeScript `satisfies` expression node.
    fn visit_ts_satisfies_expression(&mut self, x: &TSSatisfiesExpression<'a>) {
        let ty = self.src(x.type_annotation.span());
        self.site(
            x.span,
            SiteKind::Assign,
            &self.expr_key(&x.expression),
            vec![ty.into()],
        );
        self.visit_expression(&x.expression);
    }

    /// Record CommonJS exports (`exports.x = ...`, `module.exports = ...`) or
    /// resolve assignment targets (`x = ...`, `({ a } = obj)`, `this.field = ...`)
    /// into each variable's declaring scope, then walk LHS and RHS.
    ///
    /// `=`, `||=`, `&&=` and `??=` bind the right side to the targets, and `=` also
    /// records module-level `value_aliases`; arithmetic and bitwise compound operators
    /// bind nothing. A member as the target is marked as written for `=`, and as read
    /// and written for every other operator.
    ///
    /// Args:
    /// - `x`: Simple or compound assignment expression.
    fn visit_assignment_expression(&mut self, x: &AssignmentExpression<'a>) {
        if self.handle_commonjs_assignment(x) {
            return;
        }
        if matches!(
            x.operator,
            AssignmentOperator::Assign
                | AssignmentOperator::LogicalOr
                | AssignmentOperator::LogicalAnd
                | AssignmentOperator::LogicalNullish
        ) {
            let assign_scope = self.name("");
            let alias_target = (x.operator == AssignmentOperator::Assign)
                .then(|| self.static_value_alias(&x.right, Scope::Unit(0)))
                .flatten();
            let base = if matches!(
                &x.left,
                AssignmentTarget::ObjectAssignmentTarget(_)
                    | AssignmentTarget::ArrayAssignmentTarget(_)
            ) && !matches!(
                Self::unwrap_parens(&x.right),
                Expression::Identifier(_)
                    | Expression::StaticMemberExpression(_)
                    | Expression::ThisExpression(_)
            ) {
                let temp = self.fresh_temp("assign");
                self.f
                    .bind(self.name(&temp), format!("={}", self.expr_key(&x.right)));
                temp
            } else {
                self.expr_key(&x.right)
            };
            self.bind_assignment_target(&x.left, &base, &assign_scope, alias_target.as_deref());
        }
        match x.left.as_simple_assignment_target() {
            Some(target) if !x.operator.is_assign() => {
                self.visit_mutated(target, Mutation::Update);
            }
            _ => self.visit_assignment_target(&x.left),
        }
        self.visit_expression(&x.right);
    }
    /// Visit a target of `=`, of a destructuring assignment, or of a `for..of` /
    /// `for..in` loop, so that a member target gets a `Write` site. A pattern
    /// is walked, which visits each of its targets with this method.
    ///
    /// Args:
    /// - `x`: Assignment target pattern or expression.
    fn visit_assignment_target(&mut self, x: &AssignmentTarget<'a>) {
        if let Some(target) = x.as_simple_assignment_target() {
            self.visit_mutated(target, Mutation::Assign);
        } else {
            walk::walk_assignment_target(self, x);
        }
    }
    /// Mark the operand of `++`/`--` with [`Mutation::Update`] while walking it
    /// so the updated property gets both `Read` and `Write` sites without
    /// affecting its receiver chain.
    ///
    /// Args:
    /// - `x`: Prefix or postfix increment/decrement expression.
    fn visit_update_expression(&mut self, x: &UpdateExpression<'a>) {
        self.visit_mutated(&x.argument, Mutation::Update);
    }
    /// Mark the unwrapped operand span of `delete` with [`Mutation::Delete`] while
    /// visiting it; walk all other unary operators normally.
    ///
    /// Args:
    /// - `x`: Unary expression, possibly `delete`.
    fn visit_unary_expression(&mut self, x: &UnaryExpression<'a>) {
        if x.operator.as_str() == "delete" {
            let target = Self::unwrapped_span(&x.argument);
            let old = self.access.replace((target, Mutation::Delete));
            self.visit_expression(&x.argument);
            self.access = old;
        } else {
            walk::walk_unary_expression(self, x);
        }
    }
    /// Record a statically named property access (`a.b` or `a?.b`) using the
    /// active [`Mutation`] mode (or `Read` by default), then visit its receiver.
    ///
    /// Args:
    /// - `x`: Static member expression.
    fn visit_static_member_expression(&mut self, x: &StaticMemberExpression<'a>) {
        self.member(
            x.span,
            &join(&self.expr_key(&x.object), x.property.name.as_str()),
        );
        self.visit_expression(&x.object);
    }

    /// Record a private field access (`this.#field` or `obj.#field`) using the
    /// active [`Mutation`] mode (or `Read` by default), then visit its receiver.
    ///
    /// Args:
    /// - `x`: Private field expression.
    fn visit_private_field_expression(&mut self, x: &PrivateFieldExpression<'a>) {
        self.member(
            x.span,
            &join(&self.expr_key(&x.object), &format!("#{}", x.field.name)),
        );
        self.visit_expression(&x.object);
    }
    /// Record a bracket property access (`obj[expr]`): string-literal keys
    /// dispatch to [`Collector::member`] (using `""` on lone UTF-16 surrogates),
    /// while every other key, a numeric literal (`items[0]`) included, emits
    /// `LintKind::DynamicLookup`. Always walks both the object and key expressions.
    ///
    /// Args:
    /// - `x`: Computed member expression.
    fn visit_computed_member_expression(&mut self, x: &ComputedMemberExpression<'a>) {
        if let Expression::StringLiteral(name) = &x.expression {
            self.member(
                x.span,
                &join(&self.expr_key(&x.object), name.value.as_str().unwrap_or("")),
            );
        }
        self.lint_dynamic_key(x);
        walk::walk_computed_member_expression(self, x);
    }
    /// Emit `SiteKind::Reference` for value-read identifier references (such as
    /// variables or functions passed as callbacks).
    ///
    /// When Oxc semantic analysis assigned a `reference_id`, skips type-only
    /// references (`is_type()`) and write-only targets (`!is_read()`, such as
    /// the left-hand side of `x = 1`).
    ///
    /// Args:
    /// - `x`: Identifier reference node in the parsed AST.
    fn visit_identifier_reference(&mut self, x: &IdentifierReference<'a>) {
        if let Some(id) = x.reference_id.get() {
            let reference = self.scoping.get_reference(id);
            if reference.is_type() || !reference.is_read() {
                return;
            }
        }
        self.site(x.span, SiteKind::Reference, x.name.as_str(), vec![]);
    }
    /// Emit `SiteKind::Reference` for JSX tags that name a value (`<Button>`,
    /// `<_Row>`, `<Icons.Home>`), skipping intrinsic tags like `<div>` and
    /// namespaced ones like `<svg:path>`, then visit all JSX attributes.
    ///
    /// Args:
    /// - `x`: Opening or self-closing JSX element tag.
    fn visit_jsx_opening_element(&mut self, x: &JSXOpeningElement<'a>) {
        if matches!(
            x.name,
            JSXElementName::IdentifierReference(_) | JSXElementName::MemberExpression(_)
        ) {
            let span = x.name.span();
            self.site(span, SiteKind::Reference, self.src(span), vec![]);
        }
        for a in &x.attributes {
            self.visit_jsx_attribute_item(a);
        }
    }
    /// Skip closing JSX tags (`</Button>`) so each JSX element records only one
    /// component reference (on the opening tag).
    ///
    /// Args:
    /// - `_closing`: Closing JSX element tag, intentionally ignored.
    fn visit_jsx_closing_element(&mut self, _closing: &JSXClosingElement<'a>) {}
    /// Skip TypeScript type AST nodes during value traversal so references
    /// inside type annotations do not become runtime use sites.
    ///
    /// Args:
    /// - `_type`: Type syntax node, intentionally ignored.
    fn visit_ts_type(&mut self, _type: &TSType<'a>) {}
    /// Emit `SiteKind::NameInText` for whitespace-free string literals
    /// containing `.` or `:` (normalizing `:` to `.`), skipping strings with
    /// lone UTF-16 surrogates (`as_str()` is `None`) and ordinary prose strings.
    ///
    /// Args:
    /// - `x`: String literal in expression position.
    fn visit_string_literal(&mut self, x: &StringLiteral<'a>) {
        if let Some(s) = x.value.as_str()
            && s.contains(['.', ':'])
            && !s.contains(char::is_whitespace)
        {
            self.site(x.span, SiteKind::NameInText, &s.replace(':', "."), vec![]);
        }
    }
}

/// Unit tests for return-site attribution across lexical scopes and inline
/// callbacks, plus `static` member unit flags.
#[cfg(test)]
mod tests {
    use super::*;

    /// Verify that `return` inside lexical `if`/`for`/`catch` blocks still emits
    /// `SiteKind::Return` for the enclosing unit, while `return` inside inline
    /// arrow or function callbacks does not leak into it.
    #[test]
    fn return_sites_track_callbacks_separately_from_block_scopes() {
        let source = r#"
interface Foo { x: number }
interface Bar { y: number }
function outer(items: Foo[], cond: boolean): Foo {
    if (cond) {
        const local = items[0];
        return local;
    }
    try {
        for (const item of items) {
            return item;
        }
    } catch (err) {
        const fallback = items[0];
        return fallback;
    }
    items.map(x => {
        function inner(flag: boolean): Bar {
            if (flag) {
                const nested = makeBar(x);
                return nested;
            }
            return makeBar(x);
        }
        return inner(cond);
    });
    items.map(function (x) {
        return makeBar(x);
    });
    return items[0];
}
"#;
        let facts = extract(source, Path::new("sample.ts"));
        let outer_id = facts
            .units
            .iter()
            .position(|u| u.name == "outer")
            .expect("outer unit");
        let inner_id = facts
            .units
            .iter()
            .position(|u| u.name.ends_with(".inner"))
            .expect("inner unit");

        let outer_returns: Vec<_> = facts
            .sites
            .iter()
            .filter(|s| s.kind == SiteKind::Return && s.owner == outer_id)
            .map(|s| {
                (
                    s.expr.as_str(),
                    s.args.iter().map(|a| a.as_str()).collect::<Vec<_>>(),
                )
            })
            .collect();
        assert_eq!(
            outer_returns,
            vec![
                ("local", vec!["Foo"]),
                ("item", vec!["Foo"]),
                ("fallback", vec!["Foo"]),
                ("items[0]", vec!["Foo"]),
            ]
        );

        let inner_returns: Vec<_> = facts
            .sites
            .iter()
            .filter(|s| s.kind == SiteKind::Return && s.owner == inner_id)
            .map(|s| {
                (
                    s.expr.as_str(),
                    s.args.iter().map(|a| a.as_str()).collect::<Vec<_>>(),
                )
            })
            .collect();
        assert_eq!(
            inner_returns,
            vec![("nested", vec!["Bar"]), ("makeBar(x)", vec!["Bar"]),]
        );
    }

    /// Verify that `static` methods (including overloaded ones with nested
    /// functions) and `static` function/arrow class fields set `is_static` on
    /// the member unit directly without affecting nested units.
    #[test]
    fn static_class_members_set_is_static_directly() {
        let source = r#"
class Service {
    static build(x: number): void;
    static build(x: string): void;
    static build(x: number | string): void {
        function helper(): void {}
        helper();
    }
    static arrow = (x: number): number => x;
    static fnExpr = function (x: number): number { return x; };
    instance(): void {}
}
"#;
        let facts = extract(source, Path::new("service.ts"));
        let by_name = |name: &str| {
            facts
                .units
                .iter()
                .find(|u| u.name == name)
                .unwrap_or_else(|| panic!("missing unit {name}"))
        };
        assert!(by_name("Service.build").is_static);
        assert_eq!(by_name("Service.build").kind, "method");
        assert!(!by_name("Service.build.helper").is_static);
        assert!(by_name("Service.arrow").is_static);
        assert_eq!(by_name("Service.arrow").kind, "method");
        assert!(by_name("Service.fnExpr").is_static);
        assert_eq!(by_name("Service.fnExpr").kind, "method");
        assert!(!by_name("Service.instance").is_static);
    }
}
