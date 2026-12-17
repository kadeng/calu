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

use codalu_core::{CallShape, Facts, LintKind, Scope, SiteKind, Unit, join};
use oxc_ast::ast::*;
use oxc_ast_visit::{Visit, walk};
use oxc_semantic::{Scoping, SemanticBuilder};
use oxc_span::{GetSpan, SourceType, Span};
use oxc_syntax::{operator::BinaryOperator, scope::ScopeFlags};
use std::path::Path;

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
/// runtime reads from type-only or write-only positions.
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
        f,
        owner: 0,
        scope: Scope::Unit(0),
        scoping: analysis.semantic.scoping(),
        typed: mode.is_typescript(),
        access: None,
    };
    v.visit_program(&parsed.program);
    v.f.finish(text)
}

/// Mutation mode active on the exact member expression targeted by an enclosing
/// assignment, update (`++`/`--`/compound assign), or `delete` operator.
#[derive(Clone, Copy)]
enum Mutation {
    /// Simple assignment (`=`) that writes the target property without reading it.
    Assign,
    /// Compound assignment (`+=`, etc.) or `++`/`--` that both reads and writes the property.
    Update,
    /// `delete obj.prop` removing the target property.
    Delete,
}

/// Traversal state for indexing one parsed JS/TS file into [`Facts`].
///
/// Tracks `owner` (review unit) separately from `scope` (lexical lookup), uses
/// Oxc's `scoping` to ignore type-only and write-only identifier references,
/// and propagates `access` only to the exact span of a mutated property target.
struct Collector<'s> {
    /// Decoded UTF-8 source buffer used to slice exact AST spans.
    text: &'s str,
    /// Accumulated file-local facts being constructed.
    f: Facts,
    /// Unit index credited with executing sites (stays at enclosing owner inside classes/callbacks).
    owner: usize,
    /// Active lexical scope (either a declaration unit or a local callback/loop scope).
    scope: Scope,
    /// Oxc semantic scoping table for filtering type-only and write-only identifier references.
    scoping: &'s Scoping,
    /// `true` for TypeScript dialects (enables missing-annotation boundary lints).
    typed: bool,
    /// Exact target span and mutation kind for an enclosing assignment, update, or `delete`.
    access: Option<(Span, Mutation)>,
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

    /// Find a single `/** ... */` JSDoc block immediately preceding a declaration,
    /// skipping trailing `declare`, `default`, and `export` modifiers in that
    /// reverse syntactic order (e.g. `export default` or `export declare`).
    ///
    /// Requires `doc.matches("*/").count() == 1` so an earlier `/**` cannot
    /// accidentally span across an intervening `/* ... */` comment. Panics if
    /// `at` is out of bounds or not a UTF-8 character boundary in `self.text`.
    ///
    /// Args:
    /// - `at`: Start byte offset of the declaration in `self.text`.
    ///
    /// Returns:
    /// The matched JSDoc comment including `/**` and `*/`, or `""` if none matches.
    fn documentation(&self, at: u32) -> &'s str {
        let mut text = self.text[..at as usize].trim_end();
        for prefix in ["declare", "default", "export"] {
            text = text.trim_end_matches(prefix).trim_end();
        }
        if !text.ends_with("*/") {
            return "";
        }
        text.rfind("/**")
            .map(|i| &text[i..])
            .filter(|doc| doc.matches("*/").count() == 1)
            .unwrap_or("")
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
    /// - `kind`: Unit category (`"class"`, `"function"`, `"method"`, `"get"`, `"set"`).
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
        self.f.define(
            Unit {
                name: self.name(name),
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

    /// Push into a unit or expression-local lexical scope and return the prior
    /// `(owner, scope)` pair so the caller can restore it on exit.
    ///
    /// Named functions and methods become both the active `scope` and `owner`.
    /// Classes (and interfaces/structural types) update only `scope`, keeping
    /// `owner` at the enclosing unit; anonymous callbacks and `for..of` loops
    /// (`id = None`) allocate a fresh `Scope::Local` while also keeping `owner`.
    ///
    /// Args:
    /// - `id`: Target unit index in `self.f.units`, or `None` for a fresh local scope.
    ///
    /// Returns:
    /// Previous `(owner, scope)` pair to restore after visiting the body.
    fn enter(&mut self, id: Option<usize>) -> (usize, Scope) {
        let previous = (self.owner, self.scope);
        if let Some(i) = id {
            self.scope = Scope::Unit(i as u32);
            if self.f.units[i].kind != "class" {
                self.owner = i;
            }
        } else {
            self.scope = self.f.local_scope(&self.name(""));
        }
        previous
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

    /// Bind formal parameters (including rest parameters) in the current scope
    /// and populate signature metadata on named units.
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
    /// - `id`: Target review unit index, or `None` for an anonymous callback.
    /// - `class`: Enclosing class name for constructor parameter properties, or `""` when not in a class.
    fn signature(
        &mut self,
        params: &FormalParameters,
        returns: Option<&TSTypeAnnotation>,
        id: Option<usize>,
        class: &str,
    ) {
        let regular = params.items.iter().map(|p| {
            (
                p.pattern.span(),
                p.type_annotation.as_deref(),
                p.accessibility.is_some() || p.readonly,
            )
        });
        let rest = params
            .rest
            .iter()
            .map(|p| (p.rest.argument.span(), p.type_annotation.as_deref(), false));
        for (span, annotation, property) in regular.chain(rest) {
            let name = self.src(span);
            let ty = annotation.map_or("?", |a| self.src(a.type_annotation.span()));
            self.f.bind(self.name(name), ty.into());
            if let Some(i) = id {
                self.f.units[i].params.push((name.into(), ty.into()));
                if property && !class.is_empty() {
                    self.f.bind(join(class, name), ty.into());
                }
                if self.typed && annotation.is_none() {
                    self.f.lint.push((
                        span.start,
                        LintKind::Boundary,
                        format!("missing annotation for {name}"),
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
                self.f.units[i].returns = self.src(ret.type_annotation.span()).into();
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
    /// enclosing owner. For `"method"`, `"get"`, and `"set"` kinds, binds `this`
    /// to the enclosing class name. Visits parameter default expressions and the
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
        let class = self.name("");
        let id = name.map(|n| {
            self.define(
                span,
                n,
                kind,
                x.body.as_ref().map_or(span.end, |b| b.span.start),
                vec![],
                x.body.is_none(),
            )
        });
        let before = self.enter(id);
        if matches!(kind, "method" | "get" | "set") {
            self.f.bind(self.name("this"), class.clone());
        }
        self.bounds(x.type_parameters.as_deref());
        self.signature(&x.params, x.return_type.as_deref(), id, &class);
        self.visit_formal_parameters(&x.params);
        if let Some(body) = &x.body {
            self.visit_function_body(body);
        }
        (self.owner, self.scope) = before;
    }

    /// Index an arrow function without introducing a new `this` binding (arrows
    /// inherit lexical `this` from their enclosing scope).
    ///
    /// When `name` is `Some` (e.g. `const f = (x): T => expr`), creates a named
    /// `"function"` unit; if the body is a concise expression rather than a
    /// block, emits its return transfer site via [`Self::returned`] because
    /// there is no `ReturnStatement` node. When `name` is `None`, uses a local
    /// scope under the enclosing owner.
    ///
    /// Args:
    /// - `x`: Arrow function expression with block or expression body.
    /// - `span`: Declaration or expression span for ownership.
    /// - `name`: Variable name for a named arrow, or `None` for an inline callback.
    fn arrow(&mut self, x: &ArrowFunctionExpression, span: Span, name: Option<&str>) {
        let id = name.map(|n| self.define(span, n, "function", x.body.span().start, vec![], false));
        let before = self.enter(id);
        self.bounds(x.type_parameters.as_deref());
        self.signature(&x.params, x.return_type.as_deref(), id, "");
        self.visit_formal_parameters(&x.params);
        if let Some(i) = id
            && !matches!(x.body, ArrowFunctionBody::FunctionBody(_))
        {
            self.returned(x.body.span(), i);
        }
        self.visit_arrow_function_body(&x.body);
        (self.owner, self.scope) = before;
    }

    /// Emit a `SiteKind::Return` transfer site linking a returned expression to
    /// unit `i`'s declared return type, if `unit.returns` is non-empty.
    ///
    /// Args:
    /// - `span`: Span of the returned expression.
    /// - `i`: Index in `self.f.units` whose return annotation applies.
    fn returned(&mut self, span: Span, i: usize) {
        let ty = self.f.units[i].returns.clone();
        if !ty.is_empty() {
            self.site(span, SiteKind::Return, self.src(span), vec![ty]);
        }
    }

    /// Normalize a class or interface member key into a single dotted-ID segment.
    ///
    /// Strips surrounding single/double quotes and rewrites well-known symbols
    /// (`Symbol.iterator`, `Symbol.asyncIterator`, `Symbol.toPrimitive`) to
    /// `[Symbol::iterator]`, etc. Replacing `.` with `::` keeps the symbol name
    /// inside one component when Codalu splits qualified unit IDs on `.`.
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

    /// Build a normalized dotted lookup spelling for a call callee or member chain.
    ///
    /// Flattens static member chains (`a.b.c`) and computed string-literal keys
    /// (`a["b"]`, substituting `""` if the literal contains a lone UTF-16
    /// surrogate) via `join`, and normalizes optional chaining (`?.` -> `.`) so
    /// optional and ordinary calls look up the same member name.
    ///
    /// Args:
    /// - `expr`: Callee or member-chain receiver expression.
    ///
    /// Returns:
    /// Normalized dotted spelling for lookup.
    fn callee(&self, expr: &Expression) -> String {
        match expr {
            Expression::StaticMemberExpression(x) => {
                join(&self.callee(&x.object), x.property.name.as_str())
            }
            Expression::ComputedMemberExpression(x)
                if let Expression::StringLiteral(name) = &x.expression =>
            {
                join(&self.callee(&x.object), name.value.as_str().unwrap_or(""))
            }
            _ => self.src(expr.span()).replace("?.", "."),
        }
    }

    /// Visit nested expressions inside a call's callee without re-visiting the
    /// callee's own final identifier, `super`, or static member access (which
    /// would duplicate the call site as a standalone `Reference` or `Read`).
    ///
    /// For computed member calls (`obj[key]()`), visits both `obj` and `key`.
    ///
    /// Args:
    /// - `expr`: Callee expression of a `CallExpression` or `NewExpression`.
    fn receiver(&mut self, expr: &Expression) {
        match expr {
            Expression::StaticMemberExpression(x) => self.visit_expression(&x.object),
            Expression::ComputedMemberExpression(x) => {
                self.visit_expression(&x.object);
                self.visit_expression(&x.expression);
            }
            Expression::Identifier(_) | Expression::Super(_) => {}
            _ => self.visit_expression(expr),
        }
    }

    /// Scan contiguous comment lines immediately above a class declaration and
    /// its opening header lines (through the line containing `{`) for inline
    /// `// codalu: implements Proto1, Proto2` or block-comment
    /// `/* codalu: implements Proto1, Proto2 */` directives (including multiline
    /// `* codalu: implements ...` continuation lines).
    ///
    /// Walks backward over lines trimmed to start with `//`, `/*`, or `*`
    /// (stopping at blank lines or code). On each scanned line, checks the
    /// earliest `//` or `/*`, or a leading `*` continuation prefix. Matches
    /// `codalu:` and `implements ` ASCII-case-insensitively while preserving
    /// protocol name case, taking the first whitespace token of each
    /// comma-separated entry. Panics if `class_start` or `body_start` is not a
    /// valid UTF-8 boundary (or `class_start > self.text.len()`).
    ///
    /// Args:
    /// - `class`: File-local qualified class name receiving any declared bindings.
    /// - `class_start`: Start byte offset of the class declaration (including decorators).
    /// - `body_start`: Start byte offset of the class body `{`.
    fn scan_implements_comments(&mut self, class: &str, class_start: u32, body_start: u32) {
        let mut scan_start = self.text[..class_start as usize]
            .rfind('\n')
            .map_or(0, |i| i + 1);
        while scan_start > 0 {
            let prev_end = scan_start - 1;
            let prev_start = self.text[..prev_end].rfind('\n').map_or(0, |i| i + 1);
            let line = self.text[prev_start..prev_end].trim();
            if line.starts_with("//") || line.starts_with("/*") || line.starts_with('*') {
                scan_start = prev_start;
            } else {
                break;
            }
        }
        let body_idx = (body_start as usize).min(self.text.len());
        let scan_end = self.text[body_idx..]
            .find('\n')
            .map_or(self.text.len(), |i| body_idx + i + 1);
        let mut offset = scan_start;
        for line in self.text[scan_start..scan_end].split_inclusive('\n') {
            let trimmed_start = line.trim_start();
            let marker = match (line.find("//"), line.find("/*")) {
                (Some(a), Some(b)) => Some(if a < b { (a, 2usize) } else { (b, 2usize) }),
                (Some(a), None) => Some((a, 2usize)),
                (None, Some(b)) => Some((b, 2usize)),
                (None, None) => trimmed_start
                    .starts_with('*')
                    .then(|| (line.len() - trimmed_start.len(), 1usize)),
            };
            if let Some((pos, prefix_len)) = marker {
                let raw_comment = line[pos + prefix_len..].trim_end_matches(['\r', '\n']);
                let comment = raw_comment.strip_suffix("*/").unwrap_or(raw_comment).trim();
                let lower = comment.to_ascii_lowercase();
                if let Some(rest) = lower
                    .strip_prefix("codalu:")
                    .map(|r| &comment[comment.len() - r.len()..])
                {
                    let rest = rest.trim();
                    let rest_lower = rest.to_ascii_lowercase();
                    if let Some(tail) = rest_lower
                        .strip_prefix("implements ")
                        .map(|r| &rest[rest.len() - r.len()..])
                    {
                        let start = (offset + pos) as u32;
                        let end = (offset + line.trim_end_matches(['\r', '\n']).len()) as u32;
                        for part in tail.split(',') {
                            let proto = part
                                .split_whitespace()
                                .next()
                                .unwrap_or("")
                                .trim_end_matches("*/")
                                .trim();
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
            }
            offset += line.len();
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
        let before = self.enter(Some(idx));
        self.bounds(x.type_parameters.as_deref());
        for lit in literals {
            for member in &lit.members {
                self.visit_ts_signature(member);
            }
        }
        (self.owner, self.scope) = before;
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
}

impl<'a> Visit<'a> for Collector<'_> {
    /// Record import bindings and specifier links for every `import` statement.
    ///
    /// Type-only imports (`import type ...` and `import { type T }`) still
    /// record aliases and specifiers so type annotations can resolve them, but
    /// do not emit runtime `Import`/`Alias` sites. Side-effect imports
    /// (`import "./init"`) emit `SiteKind::Import` with an empty export name;
    /// renamed named imports emit `SiteKind::Alias`.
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
                    self.src(i.imported.span()),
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
    /// `imports`, and `specifiers`, emitting `SiteKind::Import` (same name) or
    /// `SiteKind::Alias` (renamed) for value re-exports only.
    ///
    /// Args:
    /// - `x`: Re-export declaration with specifier list and source module.
    fn visit_export_from_declaration(&mut self, x: &ExportFromDeclaration<'a>) {
        let source = x.source.value.as_str().unwrap_or("");
        for sp in &x.specifiers {
            let name = self.src(sp.local.span());
            let exported = self.src(sp.exported.span());
            let dest = self.link(source, name);
            self.f.alias(self.name(exported), dest.clone());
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
            let name = self.src(sp.local.span());
            let exported = self.src(sp.exported.span());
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
    /// Record `export * as ns from "./m"` as a namespace export alias and bare
    /// `export * from "./m"` in `export_all` for [`crate::link_modules`] to
    /// expand once the full snapshot is available. Emits `SiteKind::Import`
    /// unless the declaration is `export type *`.
    ///
    /// Args:
    /// - `x`: Wildcard export declaration with optional exported namespace alias.
    fn visit_export_all_declaration(&mut self, x: &ExportAllDeclaration<'a>) {
        let from = self.link(x.source.value.as_str().unwrap_or(""), "");
        if let Some(exported) = &x.exported {
            let name = self.src(exported.span());
            self.f.alias(self.name(name), from.clone());
            self.f.exports.insert(name.into());
        } else {
            self.f.export_all.push(from.clone());
        }
        if x.export_kind != ImportOrExportKind::Type {
            self.site(x.span, SiteKind::Import, &from, vec![]);
        }
    }
    /// Record `"default"` in `exports` and alias `"default"` to a named
    /// function, class, or identifier when present.
    ///
    /// An anonymous `export default function() {}` gets its own `"function"`
    /// unit named `"default"`. Other default declarations and expressions
    /// (including anonymous default classes and arrow functions) are walked
    /// normally without creating a `"default"` unit.
    ///
    /// Args:
    /// - `x`: Default export declaration or expression.
    fn visit_export_default_declaration(&mut self, x: &ExportDefaultDeclaration<'a>) {
        self.f.exports.insert("default".into());
        let name = match &x.declaration {
            ExportDefaultDeclarationKind::FunctionDeclaration(f) => {
                f.id.as_ref().map(|i| i.name.as_str())
            }
            ExportDefaultDeclarationKind::ClassDeclaration(c) => {
                c.id.as_ref().map(|i| i.name.as_str())
            }
            ExportDefaultDeclarationKind::Identifier(i) => Some(i.name.as_str()),
            _ => None,
        };
        if let Some(name) = name {
            self.f.alias_value(self.name("default"), name.into());
        }
        if let ExportDefaultDeclarationKind::FunctionDeclaration(f) = &x.declaration
            && f.id.is_none()
        {
            self.function(f, f.span, Some("default"), "function");
        } else {
            walk::walk_export_default_declaration(self, x);
        }
    }

    /// Index a named class with its `extends` base, `implements` clauses,
    /// inline `codalu: implements` comments, and generic bounds.
    ///
    /// Extends the unit span back to the first decorator if present, and visits
    /// decorators and the `extends` expression in the enclosing owner/scope
    /// before entering the class scope. Anonymous class expressions (`x.id` is
    /// `None`) are walked without creating a class unit.
    ///
    /// Args:
    /// - `x`: Class declaration or expression, possibly decorated.
    fn visit_class(&mut self, x: &Class<'a>) {
        let Some(id) = &x.id else {
            walk::walk_class(self, x);
            return;
        };
        let mut bases: Vec<_> = x
            .heritage
            .iter()
            .map(|e| self.src(e.expression.span()).into())
            .collect();
        bases.extend(
            x.implements
                .iter()
                .map(|e| self.src(e.expression.span()).to_string()),
        );
        let mut span = x.span;
        if let Some(dec) = x.decorators.first() {
            span.start = span.start.min(dec.span.start);
        }
        let idx = self.define(
            span,
            id.name.as_str(),
            "class",
            x.body.span.start,
            bases,
            false,
        );
        let class_name = self.f.units[idx].name.clone();
        self.scan_implements_comments(&class_name, span.start, x.body.span.start);
        for dec in &x.decorators {
            self.visit_decorator(dec);
        }
        if let Some(base) = &x.heritage {
            self.visit_expression(&base.expression);
        }
        let before = self.enter(Some(idx));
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
        let before = self.enter(Some(idx));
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
        let before = self.enter(Some(id));
        self.signature(&x.params, x.return_type.as_deref(), Some(id), "");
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
            let before = self.enter(Some(id));
            self.bounds(f.type_parameters.as_deref());
            self.signature(&f.params, Some(&f.return_type), Some(id), "");
            (self.owner, self.scope) = before;
            return;
        }
        let ty = x
            .type_annotation
            .as_deref()
            .map_or("", |ta| self.src(ta.type_annotation.span()));
        self.f.bind(
            self.name(&name),
            if ty.is_empty() { "?".into() } else { ty.into() },
        );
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
        match &x.type_annotation {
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
        self.function(&x.value, x.span, Some(&self.property_name(&x.key)), kind);
    }
    /// Bind a class field's type annotation (or deferred `=<init>` expression if
    /// unannotated) under the class scope, emit `SiteKind::Assign` when both an
    /// annotation and initializer are present, and visit any decorators and
    /// initializer expression.
    ///
    /// Args:
    /// - `x`: Class field definition with optional annotation, initializer, and decorators.
    fn visit_property_definition(&mut self, x: &PropertyDefinition<'a>) {
        let key = self.name(&self.property_name(&x.key));
        if let Some(ty) = &x.type_annotation {
            let ty = self.src(ty.type_annotation.span());
            self.f.bind(key, ty.into());
            if let Some(init) = &x.value {
                self.site(
                    x.span,
                    SiteKind::Assign,
                    self.src(init.span()),
                    vec![ty.into()],
                );
            }
        } else if let Some(init) = &x.value {
            self.f.bind(key, format!("={}", self.src(init.span())));
        }
        for dec in &x.decorators {
            self.visit_decorator(dec);
        }
        if let Some(v) = &x.value {
            self.visit_expression(v);
        }
    }

    /// Record a decorator on a class, method, or field.
    ///
    /// Decorator factories (`@log()`) are walked as ordinary call expressions so
    /// their callee and arguments are indexed (without emitting a separate
    /// `Decorate` site); bare or member decorators (`@sealed`) emit
    /// `SiteKind::Decorate`.
    ///
    /// Args:
    /// - `x`: Decorator evaluated in the enclosing context.
    fn visit_decorator(&mut self, x: &Decorator<'a>) {
        if matches!(x.expression, Expression::CallExpression(_)) {
            self.visit_expression(&x.expression);
        } else {
            self.site(
                x.span,
                SiteKind::Decorate,
                self.src(x.expression.span()),
                vec![],
            );
        }
    }
    /// Delegate a function declaration or function expression to [`Collector::function`],
    /// giving named functions their own review unit and anonymous ones a local scope.
    ///
    /// Args:
    /// - `x`: Function declaration or expression.
    /// - `_flags`: Oxc scope flags, unused because ownership follows declaration syntax.
    fn visit_function(&mut self, x: &Function<'a>, _flags: ScopeFlags) {
        self.function(
            x,
            x.span,
            x.id.as_ref().map(|i| i.name.as_str()),
            "function",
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
    /// Index a variable declarator (`const`/`let`/`var`), recording annotations,
    /// claims, named function units, top-level aliases, and deferred bindings.
    ///
    /// Uses the raw source of `x.id` as the binding key (does not unpack
    /// destructuring patterns). When initialized with an arrow or function
    /// expression, promotes it to a named `"function"` unit and returns early.
    /// Records `value_aliases` for top-level (`self.owner == 0`) identifier or
    /// static-member aliases. Keeps `=<expr>` for unannotated variables and also
    /// for annotated `new ...` expressions so `const x: Base = new Impl()` can
    /// narrow `x` to `Impl`.
    ///
    /// Args:
    /// - `x`: Variable declarator with target pattern, optional type annotation, and optional initializer.
    fn visit_variable_declarator(&mut self, x: &VariableDeclarator<'a>) {
        let name = self.src(x.id.span());
        let key = self.name(name);
        if let Some(a) = &x.type_annotation {
            let ty = self.src(a.type_annotation.span());
            self.f.bind(key.clone(), ty.into());
            if let Some(expr) = &x.init {
                self.site(
                    x.span,
                    SiteKind::Assign,
                    self.src(expr.span()),
                    vec![ty.into()],
                );
                self.f.claims.insert(key.clone(), a.span.start);
            }
        }
        if let Some(expr) = &x.init {
            let raw = self.src(expr.span());
            match expr {
                Expression::ArrowFunctionExpression(a) => {
                    self.arrow(a, x.span, Some(name));
                    return;
                }
                Expression::FunctionExpression(f) => {
                    self.function(f, x.span, Some(name), "function");
                    return;
                }
                Expression::Identifier(_) | Expression::StaticMemberExpression(_)
                    if self.owner == 0 =>
                {
                    self.f.alias_value(key.clone(), raw.into());
                }
                _ => {}
            }
            if x.type_annotation.is_none() || matches!(expr, Expression::NewExpression(_)) {
                self.f.bind(key, format!("={raw}"));
            }
            self.visit_expression(expr);
        }
    }
    /// Emit a `SiteKind::Return` site against `self.owner`'s declared return
    /// type when returning directly from a unit (`Scope::Unit`), then walk the
    /// return expression.
    ///
    /// Inside an inline callback (`Scope::Local`), `return` exits the callback
    /// rather than `self.owner`, so `self.returned` is skipped.
    ///
    /// Args:
    /// - `x`: Return statement with optional return value.
    fn visit_return_statement(&mut self, x: &ReturnStatement<'a>) {
        if let Some(a) = &x.argument
            && matches!(self.scope, Scope::Unit(_))
        {
            self.returned(a.span(), self.owner);
        }
        walk::walk_return_statement(self, x);
    }
    /// Visit a `for..of` (or `for await..of`) statement, evaluating the iterable
    /// in the enclosing scope and binding any declared loop variable to
    /// `={right}#iter` inside a fresh local scope for the loop body.
    ///
    /// Args:
    /// - `x`: `for..of` / `for await..of` loop statement.
    fn visit_for_of_statement(&mut self, x: &ForOfStatement<'a>) {
        self.visit_expression(&x.right);
        let previous = self.enter(None);
        if let ForStatementLeft::VariableDeclaration(decl) = &x.left {
            for d in &decl.declarations {
                self.f.bind(
                    self.name(self.src(d.id.span())),
                    format!("={}#iter", self.src(x.right.span())),
                );
            }
        }
        self.visit_statement(&x.body);
        (self.owner, self.scope) = previous;
    }

    /// Record a `SiteKind::Call` with normalized callee and argument spellings,
    /// then visit the receiver (via [`Collector::receiver`] to avoid duplicating the
    /// callee) and all arguments.
    ///
    /// Args:
    /// - `x`: Function or method call expression, including optional calls (`f?.()`).
    fn visit_call_expression(&mut self, x: &CallExpression<'a>) {
        self.site(
            x.span,
            SiteKind::Call,
            &self.callee(&x.callee),
            x.arguments
                .iter()
                .map(|a| self.src(a.span()).into())
                .collect(),
        );
        self.receiver(&x.callee);
        for arg in &x.arguments {
            self.visit_argument(arg);
        }
    }
    /// Record `new Foo(...)` as a `SiteKind::Call` with its callee and argument
    /// spellings, then visit the receiver and arguments.
    ///
    /// Args:
    /// - `x`: Constructor `new` expression.
    fn visit_new_expression(&mut self, x: &NewExpression<'a>) {
        self.site(
            x.span,
            SiteKind::Call,
            &self.callee(&x.callee),
            x.arguments
                .iter()
                .map(|a| self.src(a.span()).into())
                .collect(),
        );
        self.receiver(&x.callee);
        for arg in &x.arguments {
            self.visit_argument(arg);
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
                self.src(x.left.span()),
                self.src(x.right.span()),
            );
        }
        walk::walk_binary_expression(self, x);
    }
    /// Bind the full `expr as Type` spelling to its asserted type, record its
    /// byte offset in `self.f.claims` so reviewers can verify the cast, and walk
    /// the underlying expression.
    ///
    /// Args:
    /// - `x`: TypeScript `as` type assertion expression.
    fn visit_ts_as_expression(&mut self, x: &TSAsExpression<'a>) {
        let key = self.name(self.src(x.span));
        self.f
            .bind(key.clone(), self.src(x.type_annotation.span()).into());
        self.f.claims.insert(key, x.span.start);
        self.visit_expression(&x.expression);
    }
    /// Record an assignment binding and visit its LHS with the matching
    /// [`Mutation`] mode (`Assign` for `=`, `Update` for compound operators like
    /// `+=` that both read and write the target) before visiting the RHS.
    ///
    /// Assignments to `this.<field>` bind under the parent of `self.owner`'s
    /// name (the enclosing class when inside a method) so other methods see the
    /// field, while always tagging the deferred RHS with `self.name("")` so its
    /// variables resolve in the assigning scope.
    ///
    /// Args:
    /// - `x`: Simple or compound assignment expression.
    fn visit_assignment_expression(&mut self, x: &AssignmentExpression<'a>) {
        let dest = self.src(x.left.span());
        let src = self.src(x.right.span());
        let key = if let Some(field) = dest.strip_prefix("this.") {
            let owner = &self.f.units[self.owner].name;
            join(owner.rsplit_once('.').map_or("", |p| p.0), field)
        } else {
            self.name(dest)
        };
        self.f.bind(key, format!("={}\0{src}", self.name("")));
        let old = self.access.replace((
            x.left.span(),
            if x.operator.is_assign() {
                Mutation::Assign
            } else {
                Mutation::Update
            },
        ));
        self.visit_assignment_target(&x.left);
        self.access = old;
        self.visit_expression(&x.right);
    }
    /// Mark the exact operand span of `++`/`--` with [`Mutation::Update`] while
    /// walking it so the updated property gets both `Read` and `Write` sites
    /// without affecting its receiver chain.
    ///
    /// Args:
    /// - `x`: Prefix or postfix increment/decrement expression.
    fn visit_update_expression(&mut self, x: &UpdateExpression<'a>) {
        let old = self.access.replace((x.argument.span(), Mutation::Update));
        walk::walk_update_expression(self, x);
        self.access = old;
    }
    /// Mark the exact operand span of `delete` with [`Mutation::Delete`] while
    /// visiting it; walk all other unary operators normally.
    ///
    /// Args:
    /// - `x`: Unary expression, possibly `delete`.
    fn visit_unary_expression(&mut self, x: &UnaryExpression<'a>) {
        if x.operator.as_str() == "delete" {
            let old = self.access.replace((x.argument.span(), Mutation::Delete));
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
            &join(&self.callee(&x.object), x.property.name.as_str()),
        );
        self.visit_expression(&x.object);
    }
    /// Record a bracket property access (`obj[expr]`): string-literal keys
    /// dispatch to [`Collector::member`] (using `""` on lone UTF-16 surrogates),
    /// while dynamic keys emit `LintKind::DynamicLookup`. Always walks both the
    /// object and key expressions.
    ///
    /// Args:
    /// - `x`: Computed member expression.
    fn visit_computed_member_expression(&mut self, x: &ComputedMemberExpression<'a>) {
        if let Expression::StringLiteral(name) = &x.expression {
            self.member(
                x.span,
                &join(&self.callee(&x.object), name.value.as_str().unwrap_or("")),
            );
        } else {
            self.f.lint.push((
                x.span.start,
                LintKind::DynamicLookup,
                "computed member name".into(),
            ));
        }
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
    /// Emit `SiteKind::Reference` for custom JSX components (tags starting with
    /// an uppercase letter or containing `.`, such as `<Button>` or
    /// `<Icons.Home>`), skipping lowercase intrinsic HTML/SVG tags like `<div>`,
    /// then visit all JSX attributes.
    ///
    /// Args:
    /// - `x`: Opening or self-closing JSX element tag.
    fn visit_jsx_opening_element(&mut self, x: &JSXOpeningElement<'a>) {
        let tag = self.src(x.name.span());
        if tag.contains('.') || tag.starts_with(char::is_uppercase) {
            self.site(x.name.span(), SiteKind::Reference, tag, vec![]);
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
