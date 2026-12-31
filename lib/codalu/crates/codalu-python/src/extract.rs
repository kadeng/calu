//! Extract file-local review units, type evidence, and candidate uses from a
//! single decoded Python module or stub.
//!
//! Two concepts stay separate throughout the AST walk:
//! - The **owner** (`Collector::owner`) is the review unit whose behavior changes
//!   if a referenced target changes. For example, code in a class body executes
//!   when the enclosing module or function defines the class, so the enclosing
//!   unit owns those uses; code inside a `lambda` or comprehension belongs to
//!   the enclosing function.
//! - The **lexical scope** (`Collector::lexical`) is where bare names are looked
//!   up. A class body resolves names in the class namespace, and a `lambda` or
//!   comprehension introduces a local expression scope so its parameters or loop
//!   targets do not shadow sibling expressions.
//!
//! Imports, attribute chains, and deferred initializer expressions are stored as
//! raw source spellings rather than resolved here, because their destinations
//! depend on the rest of the checkout and can change across snapshots.

use codalu_core::{
    CallShape, ConstructorField, Facts, LintKind, LocalKind, Scope, SiteKind, Unit, join,
};
use ruff_python_ast::{
    self as ast, Expr, ExprContext, Pattern, Stmt,
    visitor::{self, Visitor},
};
use ruff_python_parser::{
    ParseOptions, parse_expression, parse_parenthesized_expression_range, parse_unchecked,
};
use ruff_text_size::Ranged;
use std::collections::{BTreeMap, BTreeSet};

/// Parse one decoded Python buffer into file-local [`Facts`] without reading
/// imported files or executing Python.
///
/// Uses Ruff's latest supported Python version. If the parser reports any syntax
/// error, returns [`Facts::broken`] (word-level fallback hits plus a coverage
/// gap) rather than indexing a partial tree, so a parse failure never hides a
/// real caller. Note that `unsupported_syntax_errors` alone do not abort
/// extraction. Panics if `text.len()` exceeds `u32::MAX` (Ruff's `TextSize`
/// limit).
///
/// Args:
/// - `text`: Decoded UTF-8 Python source whose length fits in `u32`.
/// - `stub`: `true` to parse with `.pyi` stub grammar, `false` for `.py` modules.
///
/// Returns:
/// Completed file-local [`Facts`], or [`Facts::broken`] on the first syntax error.
pub fn extract(text: &str, stub: bool) -> Facts {
    let mode = if stub {
        ast::PySourceType::Stub
    } else {
        ast::PySourceType::Python
    };
    let parsed = parse_unchecked(
        text,
        ParseOptions::from(mode).with_target_version(ast::PythonVersion::latest()),
    );
    if let Some(e) = parsed.errors().first() {
        return Facts::broken(text, e.to_string());
    }
    let mut v = Collector {
        text,
        f: Facts::new(text),
        scope: 0,
        owner: 0,
        local_stack: Vec::new(),
        scope_stack: vec![0],
        global_vars: vec![BTreeSet::new()],
        nonlocal_vars: vec![BTreeSet::new()],
        bound_vars: vec![BTreeSet::new()],
        non_import_locals: vec![BTreeSet::new()],
        scanned_imports: vec![BTreeMap::new()],
        annotated: BTreeSet::new(),
    };
    if let ast::Mod::Module(m) = parsed.syntax() {
        v.body(&m.body);
    }
    v.f.finish(text)
}

/// Collect bare identifier names bound by an assignment, `for`, or `with` target
/// pattern (`Tuple`, `List`, `Starred`, or `Name`), ignoring attribute/subscript writes.
///
/// Args:
/// - `target`: Target expression from an assignment, loop, or context manager.
/// - `locals`: Set extended with each lexically bound bare identifier name.
fn collect_target_names(target: &Expr, locals: &mut BTreeSet<String>) {
    match target {
        Expr::Name(n) => {
            locals.insert(n.id.to_string());
        }
        Expr::Tuple(t) => {
            for el in &t.elts {
                collect_target_names(el, locals);
            }
        }
        Expr::List(l) => {
            for el in &l.elts {
                collect_target_names(el, locals);
            }
        }
        Expr::Starred(s) => collect_target_names(&s.value, locals),
        _ => {}
    }
}

/// AST visitor that pre-scans one function, class, or module block for `global`,
/// `nonlocal`, and all lexically bound names in that block without crossing into
/// nested `def`, `class`, or `lambda` scopes.
#[derive(Default)]
struct ScopeDeclScanner {
    /// Identifiers declared `global` anywhere in the scanned block.
    globals: BTreeSet<String>,
    /// Identifiers declared `nonlocal` anywhere in the scanned block.
    nonlocals: BTreeSet<String>,
    /// Identifiers lexically bound anywhere in the scanned block (before removing `globals`/`nonlocals`).
    locals: BTreeSet<String>,
    /// Non-import identifiers bound by definitions, assignments, loops, or patterns in this block.
    non_import_locals: BTreeSet<String>,
    /// Pre-scanned import targets keyed by local alias so late-in-block imports resolve cleanly.
    imports: BTreeMap<String, Vec<String>>,
}

impl<'a> Visitor<'a> for ScopeDeclScanner {
    /// Collect `global`/`nonlocal` declarations, pre-scanned imports, and local
    /// bindings in statements, visiting outer expressions of nested `def`/`class`
    /// headers without entering their bodies.
    ///
    /// Args:
    /// - `stmt`: Statement in the scanned body or a nested control-flow block.
    fn visit_stmt(&mut self, stmt: &'a Stmt) {
        match stmt {
            Stmt::Global(g) => {
                for id in &g.names {
                    self.globals.insert(id.as_str().to_owned());
                }
                return;
            }
            Stmt::Nonlocal(n) => {
                for id in &n.names {
                    self.nonlocals.insert(id.as_str().to_owned());
                }
                return;
            }
            Stmt::FunctionDef(d) => {
                self.locals.insert(d.name.to_string());
                self.non_import_locals.insert(d.name.to_string());
                for dec in &d.decorator_list {
                    self.visit_decorator(dec);
                }
                for p in d.parameters.iter() {
                    if let Some(default) = p.default() {
                        self.visit_expr(default);
                    }
                }
                return;
            }
            Stmt::ClassDef(c) => {
                self.locals.insert(c.name.to_string());
                self.non_import_locals.insert(c.name.to_string());
                for dec in &c.decorator_list {
                    self.visit_decorator(dec);
                }
                if let Some(args) = &c.arguments {
                    self.visit_arguments(args);
                }
                return;
            }
            Stmt::Import(i) => {
                for a in &i.names {
                    let first = a.name.as_str().split('.').next().unwrap();
                    let (bound, dst) = a
                        .asname
                        .as_ref()
                        .map_or((first, first), |n| (n.as_str(), a.name.as_str()));
                    self.locals.insert(bound.to_owned());
                    let entry = self.imports.entry(bound.to_owned()).or_default();
                    if !entry.iter().any(|s| s == dst) {
                        entry.push(dst.to_owned());
                    }
                }
                return;
            }
            Stmt::ImportFrom(i) => {
                let module = format!(
                    "{}{}",
                    ".".repeat(i.level as usize),
                    i.module.as_ref().map_or("", |m| m.as_str())
                );
                for a in &i.names {
                    if a.name.as_str() != "*" {
                        let bound = a.asname.as_ref().unwrap_or(&a.name).as_str();
                        let dst = format!(
                            "{module}{}{}",
                            if module.ends_with('.') { "" } else { "." },
                            a.name
                        );
                        self.locals.insert(bound.to_owned());
                        let entry = self.imports.entry(bound.to_owned()).or_default();
                        if !entry.iter().any(|s| s == &dst) {
                            entry.push(dst);
                        }
                    }
                }
                return;
            }
            Stmt::TypeAlias(a) => {
                if let Expr::Name(n) = a.name.as_ref() {
                    self.locals.insert(n.id.to_string());
                    self.non_import_locals.insert(n.id.to_string());
                }
                return;
            }
            Stmt::Assign(a) => {
                for t in &a.targets {
                    collect_target_names(t, &mut self.locals);
                    collect_target_names(t, &mut self.non_import_locals);
                }
            }
            Stmt::AnnAssign(a) => {
                if let Expr::Name(n) = a.target.as_ref() {
                    self.locals.insert(n.id.to_string());
                    self.non_import_locals.insert(n.id.to_string());
                }
                if let Some(v) = &a.value {
                    self.visit_expr(v);
                }
                return;
            }
            Stmt::AugAssign(a) => {
                if let Expr::Name(n) = a.target.as_ref() {
                    self.locals.insert(n.id.to_string());
                    self.non_import_locals.insert(n.id.to_string());
                }
            }
            Stmt::Delete(d) => {
                for t in &d.targets {
                    if let Expr::Name(n) = t {
                        self.locals.insert(n.id.to_string());
                        self.non_import_locals.insert(n.id.to_string());
                    }
                }
            }
            Stmt::For(s) => {
                collect_target_names(&s.target, &mut self.locals);
                collect_target_names(&s.target, &mut self.non_import_locals);
            }
            Stmt::With(s) => {
                for item in &s.items {
                    if let Some(t) = &item.optional_vars {
                        collect_target_names(t, &mut self.locals);
                        collect_target_names(t, &mut self.non_import_locals);
                    }
                }
            }
            Stmt::Try(s) => {
                for h in &s.handlers {
                    let ast::ExceptHandler::ExceptHandler(eh) = h;
                    if let Some(n) = &eh.name {
                        self.locals.insert(n.id.to_string());
                        self.non_import_locals.insert(n.id.to_string());
                    }
                }
            }
            _ => {}
        }
        visitor::walk_stmt(self, stmt);
    }

    /// Record walrus (`:=`) bindings (including inside comprehensions) while skipping
    /// inner `lambda` bodies and type annotations.
    ///
    /// Args:
    /// - `expr`: Expression within the current scope or a comprehension inside it.
    fn visit_expr(&mut self, expr: &'a Expr) {
        match expr {
            Expr::Lambda(lambda) => {
                if let Some(params) = &lambda.parameters {
                    for p in params.iter() {
                        if let Some(default) = p.default() {
                            self.visit_expr(default);
                        }
                    }
                }
                return;
            }
            Expr::Named(named) => {
                if let Expr::Name(n) = named.target.as_ref() {
                    self.locals.insert(n.id.to_string());
                    self.non_import_locals.insert(n.id.to_string());
                }
            }
            _ => {}
        }
        visitor::walk_expr(self, expr);
    }

    /// Record identifiers bound by `match` patterns (`as`, mapping `**rest`, sequence `*rest`).
    ///
    /// Args:
    /// - `pattern`: Pattern inside a `match` `case` clause.
    fn visit_pattern(&mut self, pattern: &'a Pattern) {
        match pattern {
            Pattern::MatchAs(a) => {
                if let Some(n) = &a.name {
                    self.locals.insert(n.id.to_string());
                    self.non_import_locals.insert(n.id.to_string());
                }
            }
            Pattern::MatchMapping(m) => {
                if let Some(n) = &m.rest {
                    self.locals.insert(n.id.to_string());
                    self.non_import_locals.insert(n.id.to_string());
                }
            }
            Pattern::MatchStar(s) => {
                if let Some(n) = &s.name {
                    self.locals.insert(n.id.to_string());
                    self.non_import_locals.insert(n.id.to_string());
                }
            }
            _ => {}
        }
        visitor::walk_pattern(self, pattern);
    }
}

/// Pre-scan a statement block for `global`, `nonlocal`, local bindings, and imports.
///
/// Python applies `global`, `nonlocal`, and local variable bindings across the
/// entire enclosing function or class body regardless of statement order, while
/// never leaking across nested `def`, `class`, or `lambda` boundaries.
/// Collecting them before visiting statements lets [`Collector::binding_target`]
/// route assignments and multi-level `nonlocal` writes to the right scope and lets
/// [`Collector::resolve_dotted_from`] resolve late-in-file imports without losing
/// shadowing detection for late definitions or assignments.
///
/// Args:
/// - `stmts`: Statements in the current body.
/// - `globals`: Set updated with every identifier declared `global` in this scope.
/// - `nonlocals`: Set updated with every identifier declared `nonlocal` in this scope.
/// - `locals`: Set updated with every identifier lexically bound in this scope.
/// - `non_import_locals`: Set updated with non-import bindings in this scope.
/// - `imports`: Map updated with pre-scanned import destinations in this scope.
fn collect_scope_decls(
    stmts: &[Stmt],
    globals: &mut BTreeSet<String>,
    nonlocals: &mut BTreeSet<String>,
    locals: &mut BTreeSet<String>,
    non_import_locals: &mut BTreeSet<String>,
    imports: &mut BTreeMap<String, Vec<String>>,
) {
    let mut scanner = ScopeDeclScanner::default();
    scanner.visit_body(stmts);
    scanner
        .locals
        .retain(|name| !scanner.globals.contains(name) && !scanner.nonlocals.contains(name));
    scanner
        .non_import_locals
        .retain(|name| !scanner.globals.contains(name) && !scanner.nonlocals.contains(name));
    globals.extend(scanner.globals);
    nonlocals.extend(scanner.nonlocals);
    locals.extend(scanner.locals);
    non_import_locals.extend(scanner.non_import_locals);
    for (name, targets) in scanner.imports {
        let entry = imports.entry(name).or_default();
        for target in targets {
            if !entry.contains(&target) {
                entry.push(target);
            }
        }
    }
}

/// Map a Python literal expression to its qualified builtin type spelling so
/// trivial literal changes do not churn deferred bindings.
///
/// Args:
/// - `expr`: Right-hand side expression to inspect.
///
/// Returns:
/// Builtin type name (`"builtins.int"`, `"None"`, etc.) for literals, or `None`.
fn literal_type(expr: &Expr) -> Option<&'static str> {
    match expr {
        Expr::NumberLiteral(n) => Some(match n.value {
            ast::Number::Int(_) => "builtins.int",
            ast::Number::Float(_) => "builtins.float",
            ast::Number::Complex { .. } => "builtins.complex",
        }),
        Expr::StringLiteral(_) | Expr::FString(_) => Some("builtins.str"),
        Expr::BytesLiteral(_) => Some("builtins.bytes"),
        Expr::BooleanLiteral(_) => Some("builtins.bool"),
        Expr::NoneLiteral(_) => Some("None"),
        _ => None,
    }
}

/// Check whether an expression is a syntactic PEP 604 `A | B` union of type atoms
/// (names, dotted attributes, generic subscripts, `None`, or nested `|` unions)
/// rather than a numeric bitwise-OR expression like `1 | 2`.
///
/// Args:
/// - `expr`: Value expression on the right-hand side of a module/class assignment.
///
/// Returns:
/// `true` when `expr` is a `|` binary expression whose operands all look like types.
fn is_union_type_expr(expr: &Expr) -> bool {
    /// Check whether `atom` is a valid non-literal leaf or nested `|` inside a PEP 604 union.
    ///
    /// Args:
    /// - `atom`: Sub-expression inside a `|` union.
    ///
    /// Returns:
    /// `true` if `atom` is a name, attribute, generic subscript, `None`, or nested union.
    fn is_type_atom(atom: &Expr) -> bool {
        match atom {
            Expr::Name(_) | Expr::Attribute(_) | Expr::NoneLiteral(_) => true,
            Expr::Subscript(sub) => is_type_atom(&sub.value),
            Expr::BinOp(bin) if bin.op == ast::Operator::BitOr => {
                is_type_atom(&bin.left) && is_type_atom(&bin.right)
            }
            _ => false,
        }
    }
    matches!(expr, Expr::BinOp(bin) if bin.op == ast::Operator::BitOr) && is_type_atom(expr)
}

/// Classification of a Python function or method decorator resolved from imports.
#[derive(Clone, Copy, PartialEq, Eq)]
enum DecoratorRole {
    /// Built-in `@staticmethod` descriptor.
    StaticMethod,
    /// Built-in `@classmethod` descriptor.
    ClassMethod,
    /// `@typing.overload` or `@typing_extensions.overload`.
    Overload,
    /// Standard signature- and return-preserving decorator (`@abstractmethod`, `@override`, `@cache`, `@lru_cache`).
    SignaturePreserving,
    /// Any other custom, descriptor, or unrecognized decorator.
    Other,
}

/// Mutable traversal state for extracting [`Facts`] from a single decoded file.
///
/// Every nested declaration or expression scope must restore `scope`, `owner`,
/// `local_stack`, and the scope stacks before returning so sibling statements see the
/// enclosing context. Nothing here evaluates Python or reads imported modules.
struct Collector<'s> {
    /// Decoded UTF-8 source buffer for slicing exact AST spans.
    text: &'s str,
    /// Accumulated file-local facts being built.
    f: Facts,
    /// Unit index of the current declaration namespace (module, class, or function).
    scope: usize,
    /// Unit index credited with executing sites (stays at the enclosing unit inside a class body).
    owner: usize,
    /// Stack of active expression-local scopes (`(scope, is_comprehension)`).
    local_stack: Vec<(Scope, bool)>,
    /// Stack of active unit indices from module (`0`) down to `scope`, used for `nonlocal` lookup.
    scope_stack: Vec<usize>,
    /// Per-unit `global` declarations matching `scope_stack`.
    global_vars: Vec<BTreeSet<String>>,
    /// Per-unit `nonlocal` declarations matching `scope_stack`.
    nonlocal_vars: Vec<BTreeSet<String>>,
    /// Per-unit pre-scanned local bindings matching `scope_stack`.
    bound_vars: Vec<BTreeSet<String>>,
    /// Per-unit pre-scanned non-import bindings matching `scope_stack`.
    non_import_locals: Vec<BTreeSet<String>>,
    /// Per-unit pre-scanned import destinations matching `scope_stack`.
    scanned_imports: Vec<BTreeMap<String, Vec<String>>>,
    /// Keys of `f.types` whose type is a written annotation or a parameter's type, as
    /// opposed to one inferred from an assigned value.
    annotated: BTreeSet<String>,
}

impl<'s> Collector<'s> {
    /// Slice the exact source text covered by an AST node.
    ///
    /// Panics if `node.range()` is out of bounds or not on UTF-8 character
    /// boundaries in `self.text`.
    ///
    /// Args:
    /// - `node`: AST node parsed from `self.text`.
    ///
    /// Returns:
    /// Borrowed substring of `self.text` matching `node.range()`.
    fn src(&self, node: &impl Ranged) -> &'s str {
        &self.text[node.range()]
    }
    /// Build a normalized dotted spelling for an attribute chain.
    ///
    /// Walking the AST instead of slicing raw source strips whitespace,
    /// comments, and line continuations around `.` (e.g., `obj.\n  method`
    /// becomes `obj.method`). For any non-attribute root expression, falls back
    /// to its raw source text.
    ///
    /// Args:
    /// - `expr`: Attribute expression or its non-attribute receiver root.
    ///
    /// Returns:
    /// Dotted attribute chain, or the raw source text for a non-attribute root.
    fn access(&self, expr: &Expr) -> String {
        match expr {
            Expr::Attribute(a) => join(&self.access(&a.value), a.attr.as_str()),
            _ => self.src(expr).to_owned(),
        }
    }
    /// Build a normalized dotted path only when `expr` is a bare identifier or an
    /// attribute chain rooted at an identifier (ignoring calls, subscripts, and literals).
    ///
    /// Args:
    /// - `expr`: Candidate name or attribute chain expression.
    ///
    /// Returns:
    /// Normalized dotted path without whitespace or line continuations, or `None`.
    fn dotted_path(&self, expr: &Expr) -> Option<String> {
        match expr {
            Expr::Name(n) => Some(n.id.to_string()),
            Expr::Attribute(a) => Some(join(&self.dotted_path(&a.value)?, a.attr.as_str())),
            _ => None,
        }
    }
    /// Extract clean type text for an expression, unwrapping a single quoted string
    /// forward-reference literal (`"Shape"` -> `Shape`) while leaving other expressions
    /// in source form.
    ///
    /// Args:
    /// - `expr`: Type annotation or constraint expression.
    ///
    /// Returns:
    /// Unquoted literal text for `StringLiteral`, or exact source text otherwise.
    fn type_expr_text(&self, expr: &Expr) -> String {
        match expr {
            Expr::StringLiteral(s) => s.value.to_str().to_owned(),
            _ => self.src(expr).to_owned(),
        }
    }
    /// Return the active innermost `lambda` or comprehension scope, if inside one.
    ///
    /// Returns:
    /// The top scope on `local_stack`, or `None` when directly inside a `Unit`.
    fn local(&self) -> Option<Scope> {
        self.local_stack.last().map(|&(s, _)| s)
    }
    /// Return the lexical scope used to resolve names at the current expression.
    ///
    /// Returns:
    /// The innermost `lambda` or comprehension scope if active, otherwise
    /// `Scope::Unit(self.scope)`.
    fn lexical(&self) -> Scope {
        self.local().unwrap_or(Scope::Unit(self.scope as u32))
    }
    /// Qualify a bare identifier with the current lexical scope prefix.
    ///
    /// Args:
    /// - `n`: Bare identifier, or `""` to obtain just the current scope prefix.
    ///
    /// Returns:
    /// File-local qualified name under [`Self::lexical`].
    fn name(&self, n: &str) -> String {
        join(self.f.scope_name(self.lexical()), n)
    }
    /// Resolve a name or attribute expression through local imports, conditional
    /// alternatives, same-file value aliases, and Python LEGB shadowing rules.
    ///
    /// Returns `vec![]` when the root identifier is shadowed by a parameter, local
    /// variable, comprehension variable, nested definition, or ambiguous alias; returns
    /// `"builtins.<path>"` when unshadowed and not imported in this file.
    ///
    /// Args:
    /// - `expr`: Identifier or dotted attribute expression to resolve.
    ///
    /// Returns:
    /// Candidate resolved canonical names (`typing.cast`, `builtins.isinstance`, etc.).
    fn resolve_symbol(&self, expr: &Expr) -> Vec<String> {
        let Some(dotted) = self.dotted_path(expr) else {
            return vec![];
        };
        self.resolve_dotted_from(&dotted, self.scope_stack.len(), 0)
    }
    /// Resolve a normalized dotted path recursively from `scope_stack[..scope_len]`
    /// through lexical scopes, imports, `alternatives`, and simple same-file `value_aliases`.
    ///
    /// Args:
    /// - `dotted`: Dotted path rooted at an identifier.
    /// - `scope_len`: Prefix length of `scope_stack` where resolution begins.
    /// - `depth`: Current alias-following depth, capped at 4.
    ///
    /// Returns:
    /// Candidate resolved canonical names, or an empty vector when shadowed locally.
    fn resolve_dotted_from(&self, dotted: &str, scope_len: usize, depth: u8) -> Vec<String> {
        if depth > 4 || dotted.is_empty() {
            return vec![];
        }
        let (head, suffix) = dotted.split_once('.').unwrap_or((dotted, ""));
        if scope_len == self.scope_stack.len() {
            for &(local_scope, _) in self.local_stack.iter().rev() {
                let key = join(self.f.scope_name(local_scope), head);
                if self.f.types.contains_key(&key) || self.f.imports.contains_key(&key) {
                    return vec![];
                }
            }
        }
        let mut jump_to_module = false;
        for pos in (0..scope_len).rev() {
            if jump_to_module && pos > 0 {
                continue;
            }
            let idx = self.scope_stack[pos];
            if pos + 1 < scope_len && self.f.units[idx].kind == "class" {
                continue;
            }
            if pos > 0 && self.global_vars[pos].contains(head) {
                jump_to_module = true;
                continue;
            }
            let scope_name = &self.f.units[idx].name;
            let local_key = join(scope_name, head);
            let has_unit = self.f.units.iter().any(|u| u.name == local_key);
            let has_type = self.f.types.contains_key(&local_key);
            let shadowed_later = self.f.units[idx].kind != "class"
                && self.non_import_locals[pos].contains(head)
                && !self.nonlocal_vars[pos].contains(head);
            if self.f.imports.contains_key(&local_key) && !has_unit && !has_type && !shadowed_later
            {
                if let Some(alts) = self.f.alternatives.get(&local_key) {
                    return alts.iter().map(|d| join(d, suffix)).collect();
                }
                if let Some(dest) = self.f.imports.get(&local_key)
                    && !dest.is_empty()
                {
                    return vec![join(dest, suffix)];
                }
                return vec![];
            }
            if !has_unit
                && !has_type
                && !shadowed_later
                && let Some(targets) = self.scanned_imports[pos].get(head)
                && !targets.is_empty()
            {
                return targets.iter().map(|d| join(d, suffix)).collect();
            }
            if !has_unit
                && !self.f.imports.contains_key(&local_key)
                && !self.scanned_imports[pos].contains_key(head)
                && let Some(branches) = self.f.value_aliases.get(&local_key)
                && branches.len() == 1
                && self
                    .f
                    .types
                    .get(&local_key)
                    .is_none_or(|vals| vals.iter().filter(|t| t.starts_with('=')).count() <= 1)
            {
                let target = join(&branches[0], suffix);
                return self.resolve_dotted_from(&target, pos + 1, depth + 1);
            }
            let bound_here = self.f.units[idx].kind != "class"
                && self.bound_vars[pos].contains(head)
                && !self.nonlocal_vars[pos].contains(head);
            if has_unit || has_type || bound_here {
                return vec![];
            }
        }
        vec![format!("builtins.{dotted}")]
    }
    /// Determine which scope key an assignment to a bare identifier writes to in the
    /// enclosing unit scope, respecting `global` and multi-level `nonlocal` declarations.
    ///
    /// Uses pre-scanned `bound_vars` and parameter lists so `nonlocal` resolves to the
    /// true declaring enclosing function regardless of statement order in the outer block.
    ///
    /// Args:
    /// - `bare`: Unqualified target identifier.
    ///
    /// Returns:
    /// `(target_key, cross_scope)` where `cross_scope` is `true` if the binding
    /// targets an outer `global` or `nonlocal` scope.
    fn binding_target_in_unit(&self, bare: &str) -> (String, bool) {
        if self.global_vars.last().is_some_and(|s| s.contains(bare)) {
            return (bare.to_owned(), true);
        }
        if self.nonlocal_vars.last().is_some_and(|s| s.contains(bare)) {
            let enclosing_fns: Vec<usize> = self
                .scope_stack
                .iter()
                .enumerate()
                .rev()
                .skip(1)
                .filter(|&(_, &idx)| idx != 0 && self.f.units[idx].kind != "class")
                .map(|(pos, _)| pos)
                .collect();
            let target_pos = enclosing_fns
                .iter()
                .copied()
                .find(|&pos| {
                    let unit = &self.f.units[self.scope_stack[pos]];
                    self.bound_vars[pos].contains(bare)
                        || unit.params.iter().any(|(p, _)| p == bare)
                })
                .or_else(|| enclosing_fns.first().copied());
            if let Some(pos) = target_pos {
                return (join(&self.f.units[self.scope_stack[pos]].name, bare), true);
            }
        }
        (join(&self.f.units[self.scope].name, bare), false)
    }
    /// Determine which scope key an assignment to a bare identifier writes to,
    /// respecting `global`, `nonlocal`, and active `lambda`/comprehension scopes.
    ///
    /// Args:
    /// - `bare`: Unqualified target identifier.
    ///
    /// Returns:
    /// `(target_key, cross_scope)` where `cross_scope` is `true` if the binding
    /// targets an outer `global` or `nonlocal` scope.
    fn binding_target(&self, bare: &str) -> (String, bool) {
        if self.local().is_none() {
            return self.binding_target_in_unit(bare);
        }
        (self.name(bare), false)
    }
    /// Check whether a method's first-parameter annotation (`self` or `cls`) refers
    /// to `class_name` rather than a foreign type (such as `self: Circle` on a mixin).
    ///
    /// Accepts the full file-local class name (`Outer.Inner`), bare class name
    /// (`Inner`), quoted forward references (`"Box"`), generic instantiations
    /// (`Box[T]`), `Self`/`typing.Self`, and—for `@classmethod`—`type[...]` /
    /// `typing.Type[...]` wrappers around any of those.
    ///
    /// Args:
    /// - `first_ty`: Recorded type spelling of the method's first parameter.
    /// - `class_name`: Enclosing class unit name (`Box` or `Outer.Inner`).
    /// - `is_classmethod`: `true` when checking a `cls` receiver on a classmethod.
    /// - `pos`: Index of the method in `self.scope_stack` for resolving `Self`/`Type`.
    ///
    /// Returns:
    /// `true` when `first_ty` names `class_name` (or its class object for `is_classmethod`).
    fn receiver_matches_class(
        &self,
        first_ty: &str,
        class_name: &str,
        is_classmethod: bool,
        pos: usize,
    ) -> bool {
        let ty = first_ty.trim().trim_matches(['\'', '"']).trim();
        let short = class_name.rsplit('.').next().unwrap_or(class_name);
        let matches_instance = |raw: &str| -> bool {
            let clean = raw.trim().trim_matches(['\'', '"']).trim();
            let base = clean.split('[').next().unwrap_or(clean).trim();
            if base == class_name || base == short {
                return true;
            }
            let syms = self.resolve_dotted_from(base, pos, 0);
            !syms.is_empty()
                && syms
                    .iter()
                    .all(|s| matches!(s.as_str(), "typing.Self" | "typing_extensions.Self"))
        };
        if !is_classmethod {
            return matches_instance(ty);
        }
        if let Some((outer, rest)) = ty.split_once('[')
            && let Some(inner) = rest.strip_suffix(']')
        {
            let outer = outer.trim();
            let syms = self.resolve_dotted_from(outer, pos, 0);
            if !syms.is_empty()
                && syms.iter().all(|s| {
                    matches!(
                        s.as_str(),
                        "builtins.type" | "typing.Type" | "typing_extensions.Type"
                    )
                })
            {
                return matches_instance(inner);
            }
        }
        matches_instance(ty)
    }
    /// Resolve `self.<field>` or `cls.<field>` to the owning enclosing class field key
    /// when inside a class method, `@classmethod`, or nested function inside one.
    ///
    /// Honors explicit foreign annotations on `self`/`cls` (e.g. `self: Circle` inside
    /// `Mixin`), ignores `@staticmethod` parameters, stops if an inner scope shadows
    /// `self`/`cls`, and handles multiline attribute syntax via AST nodes.
    ///
    /// Args:
    /// - `attr`: Attribute assignment target expression.
    ///
    /// Returns:
    /// `Some("<ClassName>.<field>")` when writing an enclosing class/instance attribute,
    /// or `None` for any other attribute write (`b.item`, `@staticmethod`, shadowed `self`).
    fn enclosing_class_receiver_target(&self, attr: &ast::ExprAttribute) -> Option<String> {
        let Expr::Name(base) = attr.value.as_ref() else {
            return None;
        };
        let base_name = base.id.as_str();
        if !matches!(base_name, "self" | "cls") {
            return None;
        }
        for &(local_scope, _) in self.local_stack.iter().rev() {
            if self
                .f
                .types
                .contains_key(&join(self.f.scope_name(local_scope), base_name))
            {
                return None;
            }
        }
        for pos in (1..self.scope_stack.len()).rev() {
            let idx = self.scope_stack[pos];
            let unit = &self.f.units[idx];
            if unit.kind == "class" {
                continue;
            }
            let parent_idx = self.scope_stack[pos - 1];
            let parent_unit = &self.f.units[parent_idx];
            if parent_unit.kind == "class" {
                let is_static = unit.decorators.iter().any(|dec| {
                    let syms = self.resolve_dotted_from(dec, pos, 0);
                    !syms.is_empty() && syms.iter().all(|s| s == "builtins.staticmethod")
                });
                if !is_static {
                    let is_classmethod = unit.decorators.iter().any(|dec| {
                        let syms = self.resolve_dotted_from(dec, pos, 0);
                        !syms.is_empty() && syms.iter().all(|s| s == "builtins.classmethod")
                    }) || matches!(
                        unit.name.rsplit('.').next().unwrap_or(""),
                        "__new__" | "__init_subclass__" | "__class_getitem__"
                    );
                    if let Some((first_param, first_ty)) = unit.params.first()
                        && first_param == base_name
                        && (base_name == "self" || is_classmethod)
                    {
                        if self.receiver_matches_class(
                            first_ty,
                            &parent_unit.name,
                            is_classmethod,
                            pos,
                        ) {
                            return Some(join(&parent_unit.name, attr.attr.as_str()));
                        }
                        return None;
                    }
                }
            }
            if unit.params.iter().any(|(p, _)| p == base_name)
                || self.f.types.contains_key(&join(&unit.name, base_name))
                || self.f.imports.contains_key(&join(&unit.name, base_name))
                || (self.bound_vars[pos].contains(base_name)
                    && !self.nonlocal_vars[pos].contains(base_name)
                    && !self.global_vars[pos].contains(base_name))
            {
                return None;
            }
        }
        None
    }
    /// Resolve an assignment or pattern target to `(key, taint_unknown)`.
    ///
    /// When `walrus` is `true`, bindings skip comprehension scopes and resolve in the
    /// nearest enclosing `lambda` or `Unit` scope per PEP 572. Non-`self`/`cls` attribute
    /// writes return `taint_unknown = true` so conditional writes never exclusively shadow
    /// class-level field types.
    ///
    /// Args:
    /// - `target`: Assignment target (`Expr::Name` or `Expr::Attribute`).
    /// - `walrus`: `true` when binding from a `:=` named expression.
    ///
    /// Returns:
    /// `Some((key, taint_unknown))`, or `None` for non-binding targets like subscripts.
    fn target_binding(&self, target: &Expr, walrus: bool) -> Option<(String, bool)> {
        if walrus {
            let Expr::Name(n) = target else {
                return None;
            };
            let bare = n.id.as_str();
            if let Some(&(lambda_scope, _)) = self
                .local_stack
                .iter()
                .rev()
                .find(|&&(_, is_comp)| !is_comp)
            {
                return Some((join(self.f.scope_name(lambda_scope), bare), false));
            }
            let (key, _) = self.binding_target_in_unit(bare);
            return Some((key, false));
        }
        match target {
            Expr::Name(n) => Some((self.binding_target(n.id.as_str()).0, false)),
            Expr::Attribute(attr) => {
                if let Some(field_key) = self.enclosing_class_receiver_target(attr) {
                    Some((field_key, false))
                } else {
                    Some((self.name(&self.access(target)), true))
                }
            }
            _ => None,
        }
    }
    /// Bind a resolved value or literal type to `key`, tagging deferred RHS expressions
    /// with `self.lexical()` whenever `key` lives in a different enclosing scope, and
    /// adding `"?"` first when `taint_unknown` is set.
    ///
    /// Args:
    /// - `key`: Scoped target key in `self.f.types`.
    /// - `taint_unknown`: `true` to also record `"?"` (for external attribute writes).
    /// - `value_str`: Raw or projection-suffixed RHS expression.
    /// - `literal`: Pre-mapped builtin type name when RHS is a primitive literal.
    fn bind_value(
        &mut self,
        key: String,
        taint_unknown: bool,
        value_str: &str,
        literal: Option<&str>,
    ) {
        if taint_unknown {
            self.f.bind(key.clone(), "?".into());
        }
        let target_scope = key.rsplit_once('.').map_or("", |p| p.0);
        let current_scope = self.f.scope_name(self.lexical());
        let source = if let Some(ty) = literal {
            ty.to_owned()
        } else if target_scope != current_scope {
            format!("={current_scope}\0{value_str}")
        } else {
            format!("={value_str}")
        };
        self.f.bind(key, source);
    }
    /// Record a candidate use site under `self.owner` while preserving the
    /// expression's separate lexical scope (`self.lexical()`).
    ///
    /// Args:
    /// - `e`: AST node supplying the byte span of the evidence.
    /// - `k`: Kind of operation observed (call, read, implicit hook, etc.).
    /// - `name`: Normalized lookup spelling, including any implied protocol method.
    /// - `args`: Written call arguments, or expected type/destination for transfers.
    fn site(&mut self, e: &impl Ranged, k: SiteKind, name: &str, args: Vec<String>) {
        self.f.site(
            self.owner,
            e.start().to_u32(),
            e.end().to_u32(),
            k,
            name,
            args,
        );
        self.f.sites.last_mut().unwrap().scope = self.lexical();
    }
    /// Index a module, class, or function body.
    ///
    /// Captures a leading string-literal expression as the current unit's
    /// docstring and skips visiting it so dotted names in documentation do not
    /// become `NameInText` sites. Then pre-scans the remaining statements with
    /// [`collect_scope_decls`] for `global`/`nonlocal` declarations before
    /// walking the body.
    ///
    /// Args:
    /// - `body`: Statements forming the module, class, or function suite.
    fn body(&mut self, body: &[Stmt]) {
        let mut start = 0;
        if let Some(Stmt::Expr(e)) = body.first()
            && let Expr::StringLiteral(s) = e.value.as_ref()
        {
            self.f.units[self.scope].doc = s.value.to_str().into();
            start = 1;
        }
        if let (Some(g), Some(n), Some(b), Some(ni), Some(imp)) = (
            self.global_vars.last_mut(),
            self.nonlocal_vars.last_mut(),
            self.bound_vars.last_mut(),
            self.non_import_locals.last_mut(),
            self.scanned_imports.last_mut(),
        ) {
            collect_scope_decls(&body[start..], g, n, b, ni, imp);
        }
        self.visit_body(&body[start..]);
    }
    /// Scan contiguous comment/blank lines above a class and the class header
    /// (including decorators) for `# codalu: implements Proto1, Proto2`
    /// directives.
    ///
    /// Directive keywords (`codalu:`, `implements `) are matched
    /// ASCII-case-insensitively while preserving the written case of protocol
    /// names. On each scanned line, scanning starts at the first `#` and takes
    /// only the first whitespace-separated token of each comma-separated entry,
    /// allowing trailing prose notes on the same line. Panics if `stmt_start`
    /// or `body_start` is not a valid UTF-8 boundary (or `stmt_start > self.text.len()`).
    ///
    /// Args:
    /// - `class`: File-local class name that receives any declared protocol bindings.
    /// - `stmt_start`: Start byte offset of the `class` statement (including decorators).
    /// - `body_start`: Start byte offset of the first statement inside the class body.
    fn extract_binding_comments(&mut self, class: &str, stmt_start: u32, body_start: u32) {
        let mut scan_start = stmt_start as usize;
        // Walk backwards over contiguous comment or blank lines right above the class.
        let before = &self.text[..scan_start];
        let mut cursor = before.len();
        for line in before.rsplit('\n') {
            let trimmed = line.trim();
            if trimmed.is_empty() || trimmed.starts_with('#') {
                cursor = cursor.saturating_sub(line.len());
                scan_start = cursor;
                cursor = cursor.saturating_sub(1);
            } else {
                break;
            }
        }
        let scan_end = (body_start as usize).min(self.text.len());
        let mut offset = scan_start;
        for line in self.text[scan_start..scan_end].split_inclusive('\n') {
            if let Some(hash) = line.find('#') {
                let comment = &line[hash + 1..];
                let trimmed = comment.trim();
                let lower = trimmed.to_ascii_lowercase();
                if let Some(rest) = lower
                    .strip_prefix("codalu:")
                    .map(|r| &trimmed[trimmed.len() - r.len()..])
                {
                    let rest = rest.trim();
                    let rest_lower = rest.to_ascii_lowercase();
                    if let Some(tail) = rest_lower
                        .strip_prefix("implements ")
                        .map(|r| &rest[rest.len() - r.len()..])
                    {
                        let start = (offset + hash) as u32;
                        let end = (offset + line.trim_end_matches(['\r', '\n']).len()) as u32;
                        for part in tail.split(',') {
                            let proto = part.split_whitespace().next().unwrap_or("").trim();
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
    /// Register a class or function unit, visit its body in the appropriate
    /// owner/scope context, and restore the enclosing state afterward.
    ///
    /// Functions and methods become both the new `scope` and the new `owner`,
    /// and their parameters are inserted into `self.f.types` after
    /// `self.f.define` so they attach to the finalized name. That name has a
    /// `#2`, `#3`, ... suffix when an earlier declaration has the same name, such
    /// as a property getter or a conditional definition; an overload set is
    /// merged into one unit and gets no suffix for it. The bounds of inline type
    /// parameters are recorded under that name for the same reason: two
    /// conditional definitions of one name keep their own bounds. Classes update only
    /// `scope`, keeping `owner` at the enclosing unit because class-body
    /// statements execute during class creation. Panics if `stmt` or `body`
    /// offsets are not valid UTF-8 boundaries in `self.text`.
    ///
    /// Args:
    /// - `stmt`: Complete `class` or `def` statement, including decorators and body.
    /// - `unit`: Provisional unit carrying local name, kind, decorators, and type evidence.
    /// - `type_params`: Inline type parameter list of the declaration, if present.
    /// - `body`: Statements forming the declaration's body suite.
    fn enter(
        &mut self,
        stmt: &Stmt,
        mut unit: Unit,
        type_params: Option<&ast::TypeParams>,
        body: &[Stmt],
    ) {
        let parent = (self.scope, self.owner);
        unit.start = stmt.start().to_u32();
        unit.end = stmt.end().to_u32();
        let end = body.first().map_or(unit.end, |s| s.start().to_u32());
        unit.signature = self.text[unit.start as usize..end as usize]
            .trim()
            .to_owned();
        let class = unit.kind == "class";
        self.scope = self.f.define(unit, self.text);
        let name = self.f.units[self.scope].name.clone();
        self.type_params(&name, type_params);
        if !class {
            self.owner = self.scope;
            // Insert parameter types after `define` so a repeated declaration, such
            // as a property setter, uses its finalized name with the `#N` suffix.
            let unit = &self.f.units[self.scope];
            for (param, ty) in &unit.params {
                let key = join(&name, param);
                self.annotated.insert(key.clone());
                self.f.types.insert(key, vec![ty.clone()]);
            }
        }
        self.scope_stack.push(self.scope);
        self.global_vars.push(BTreeSet::new());
        self.nonlocal_vars.push(BTreeSet::new());
        self.bound_vars.push(BTreeSet::new());
        self.non_import_locals.push(BTreeSet::new());
        self.scanned_imports.push(BTreeMap::new());
        self.body(body);
        self.scope_stack.pop();
        self.global_vars.pop();
        self.nonlocal_vars.pop();
        self.bound_vars.pop();
        self.non_import_locals.pop();
        self.scanned_imports.pop();
        (self.scope, self.owner) = parent;
    }
    /// Record PEP 695 inline `TypeVar` upper bounds (`def f[T: Bound]`,
    /// `class C[T]`, `def f[T: (A, B)]`) under `name`.
    ///
    /// Constrained tuple bounds `(A, B)` are joined with `" | "` so union lookup
    /// preserves every alternative. Unbounded type variables are recorded as
    /// `"?"`; `ParamSpec` and `TypeVarTuple` parameters are skipped.
    ///
    /// Args:
    /// - `name`: Finalized file-local qualified name of the generic declaration.
    /// - `params`: Inline type parameter list, if present.
    fn type_params(&mut self, name: &str, params: Option<&ast::TypeParams>) {
        for param in params.into_iter().flatten() {
            if let ast::TypeParam::TypeVar(t) = param {
                let bound = match t.bound.as_deref() {
                    Some(Expr::Tuple(tuple)) if !tuple.elts.is_empty() => tuple
                        .elts
                        .iter()
                        .map(|e| self.type_expr_text(e))
                        .collect::<Vec<_>>()
                        .join(" | "),
                    Some(Expr::Tuple(_)) => "?".into(),
                    Some(b) => self.type_expr_text(b),
                    None => "?".into(),
                };
                self.f
                    .type_bounds
                    .insert(join(name, t.name.as_str()), bound);
            }
        }
    }

    /// Bind names or attributes introduced by tuple/list unpacking (`a, (b, c) = expr`,
    /// `[a, b] = expr`, `*head, last = expr`, `self.a, self.b = expr`) to a deferred
    /// expression or exact literal sequence element.
    ///
    /// When the RHS is a spread-free tuple or list literal whose length fits the
    /// targets, elements match up by exact index (including before and after a
    /// single `*rest`). Otherwise, elements before `*rest` use `#i`, `*rest` binds
    /// `[{value}#iter]`, and trailing elements after `*rest` bind `{value}#iter` so
    /// an unknown iterable length never shifts indices or falsely rules out the
    /// true slot type.
    ///
    /// Args:
    /// - `dest`: Target expression (name, attribute, starred, tuple, or list).
    /// - `value_expr`: Optional RHS expression for exact literal sequence matching.
    /// - `value_str`: Deferred expression or element projection (`expr#iter`, `expr#0`) to bind.
    fn unpack(&mut self, dest: &Expr, value_expr: Option<&Expr>, value_str: &str) {
        match dest {
            Expr::Tuple(t) => self.unpack_seq(&t.elts, value_expr, value_str),
            Expr::List(l) => self.unpack_seq(&l.elts, value_expr, value_str),
            Expr::Starred(s) => self.unpack(&s.value, None, &format!("[{value_str}#iter]")),
            Expr::Name(_) | Expr::Attribute(_) => {
                if let Some((key, taint_unknown)) = self.target_binding(dest, false) {
                    let literal = value_expr.and_then(literal_type);
                    self.bind_value(key, taint_unknown, value_str, literal);
                }
            }
            _ => {}
        }
    }
    /// Unpack a sequence target (`Tuple` or `List` elements) against `value_expr` or
    /// `value_str`, with at most one `Expr::Starred` among the targets.
    ///
    /// Targets before and after the star match elements by exact index only when
    /// `value_expr` is a spread-free tuple or list literal whose length fits the
    /// targets. Otherwise `value_str` is projected: `#i` for targets before the star
    /// (or for all targets without a star), `[{value_str}#iter]` for the starred
    /// target, and `#iter` for targets after it.
    ///
    /// Args:
    /// - `elts`: Target elements in source order.
    /// - `value_expr`: Optional RHS expression for exact literal tuple/list matching.
    /// - `value_str`: Deferred expression string to project when `value_expr` does not match by index.
    fn unpack_seq(&mut self, elts: &[Expr], value_expr: Option<&Expr>, value_str: &str) {
        let star_pos = elts.iter().position(|e| matches!(e, Expr::Starred(_)));
        let rhs_elts = match value_expr {
            Some(Expr::Tuple(t)) if !t.elts.iter().any(|e| matches!(e, Expr::Starred(_))) => {
                Some(t.elts.as_slice())
            }
            Some(Expr::List(l)) if !l.elts.iter().any(|e| matches!(e, Expr::Starred(_))) => {
                Some(l.elts.as_slice())
            }
            _ => None,
        };
        if let Some(rhs) = rhs_elts {
            if let Some(sp) = star_pos {
                let after = elts.len() - 1 - sp;
                if rhs.len() >= sp + after {
                    for (i, el) in elts.iter().enumerate() {
                        if i < sp {
                            self.unpack(el, Some(&rhs[i]), &self.access(&rhs[i]));
                        } else if i == sp {
                            if let Expr::Starred(s) = el {
                                let mid = &rhs[sp..rhs.len() - after];
                                if mid.is_empty() {
                                    if let Some((key, taint_unknown)) =
                                        self.target_binding(&s.value, false)
                                    {
                                        if taint_unknown {
                                            self.f.bind(key.clone(), "?".into());
                                        }
                                        self.f.bind(key, "list[?]".into());
                                    }
                                } else {
                                    let slice_expr = format!(
                                        "[{}]",
                                        mid.iter()
                                            .map(|e| self.access(e))
                                            .collect::<Vec<_>>()
                                            .join(", ")
                                    );
                                    self.unpack(&s.value, None, &slice_expr);
                                }
                            }
                        } else {
                            let rhs_idx = rhs.len() - (elts.len() - i);
                            self.unpack(el, Some(&rhs[rhs_idx]), &self.access(&rhs[rhs_idx]));
                        }
                    }
                    return;
                }
            } else if rhs.len() == elts.len() {
                for (el, r) in elts.iter().zip(rhs.iter()) {
                    self.unpack(el, Some(r), &self.access(r));
                }
                return;
            }
        }
        if let Some(sp) = star_pos {
            for (i, el) in elts.iter().enumerate() {
                if i < sp {
                    self.unpack(el, None, &format!("{value_str}#{i}"));
                } else if i == sp {
                    if let Expr::Starred(s) = el {
                        self.unpack(&s.value, None, &format!("[{value_str}#iter]"));
                    }
                } else {
                    self.unpack(el, None, &format!("{value_str}#iter"));
                }
            }
        } else {
            for (i, el) in elts.iter().enumerate() {
                self.unpack(el, None, &format!("{value_str}#{i}"));
            }
        }
    }

    /// Record the receiver expression of a member access or method call.
    ///
    /// A bare identifier receiver (`x` in `x.save()`) is emitted as
    /// `SiteKind::Receiver` rather than `SiteKind::Reference` so resolution can
    /// inspect `x`'s type without treating `x` as a standalone value passed as
    /// a callback or returned. Compound receivers (such as `get_obj().save()`)
    /// are walked normally so inner calls and reads are preserved.
    ///
    /// Args:
    /// - `e`: Base expression to the left of `.`.
    fn receiver(&mut self, e: &Expr) {
        if matches!(e, Expr::Name(_)) {
            self.site(e, SiteKind::Receiver, self.src(e), vec![]);
        } else {
            self.visit_expr(e);
        }
    }
    /// Record an annotated field on a decorated class (such as `@dataclass`) for
    /// synthesized constructor analysis, and extract its effective default value.
    ///
    /// Resolves `dataclasses.field(...)` through lexical imports, conditional
    /// alternatives, and same-file value aliases (so an unrelated local `field()`
    /// is not misread). Reads `default`, `default_factory` (encoded as
    /// `"{factory}()"`), `init` (false only for literal `False`), and `kw_only`
    /// (true only for literal `True`), ignoring other keyword arguments. Appends
    /// the field to `self.f.constructor_fields` in declaration order.
    ///
    /// Args:
    /// - `name`: Bare field name inside the decorated class.
    /// - `annotation`: Field type annotation as written in source.
    /// - `value`: Field initializer expression, if any.
    ///
    /// Returns:
    /// Default value expression for transfer analysis (`"{factory}()"` for
    /// `default_factory`), or `None` if no default is specified.
    fn constructor_field(
        &mut self,
        name: &str,
        annotation: &str,
        value: Option<&Expr>,
    ) -> Option<String> {
        let mut field = ConstructorField {
            name: name.into(),
            annotation: annotation.into(),
            init: true,
            keyword_only: None,
        };
        let mut default = value.map(|v| self.src(v).to_owned());
        if let Some(Expr::Call(call)) = value
            && self.resolves_to(&call.func, &["dataclasses.field"])
        {
            default = None;
            for keyword in &call.arguments.keywords {
                let value = self.src(&keyword.value);
                match keyword.arg.as_ref().map(|n| n.as_str()) {
                    Some("default") => default = Some(value.into()),
                    Some("default_factory") => default = Some(format!("{value}()")),
                    Some("init") => field.init = value != "False",
                    Some("kw_only") => field.keyword_only = Some(value == "True"),
                    _ => {}
                }
            }
        }
        let class = &self.f.units[self.scope].name;
        self.f
            .constructor_fields
            .entry(class.clone())
            .or_default()
            .push(field);
        default
    }

    /// Check whether every resolved candidate of `expr` matches a canonical symbol in `targets`.
    ///
    /// Requiring all candidates to match prevents conditional imports
    /// (`if cond: from typing import cast else: from other import cast`) from
    /// being unsoundly treated as guaranteed built-ins.
    ///
    /// Args:
    /// - `expr`: Identifier or attribute expression to resolve.
    /// - `targets`: Canonical target symbol names (`"typing.cast"`, etc.).
    ///
    /// Returns:
    /// `true` when `expr` resolves to at least one candidate and every candidate is in `targets`.
    fn resolves_to(&self, expr: &Expr, targets: &[&str]) -> bool {
        let syms = self.resolve_symbol(expr);
        !syms.is_empty() && syms.iter().all(|s| targets.contains(&s.as_str()))
    }
    /// Emit `SiteKind::Lookup` for a dot-free string literal attribute argument, or
    /// `LintKind::DynamicLookup` when the attribute expression is missing or non-literal.
    ///
    /// Args:
    /// - `call_expr`: Enclosing call expression supplying the fallback lint offset.
    /// - `attr_expr`: Attribute-name argument expression, if supplied.
    fn record_lookup_site(&mut self, call_expr: &Expr, attr_expr: Option<&Expr>) {
        if let Some(Expr::StringLiteral(l)) = attr_expr {
            if !l.value.to_str().contains('.') {
                self.site(l, SiteKind::Lookup, l.value.to_str(), vec![]);
            }
        } else {
            self.f.lint.push((
                call_expr.start().to_u32(),
                LintKind::DynamicLookup,
                "computed attribute name".into(),
            ));
        }
    }
    /// Extract the target type expression passed to a `typing.cast(...)` call.
    ///
    /// Args:
    /// - `call`: Parsed call node for `cast`.
    ///
    /// Returns:
    /// First positional argument or explicit `typ=` keyword argument, if present.
    fn cast_type_arg(call: &ast::ExprCall) -> Option<&Expr> {
        call.arguments.args.first().or_else(|| {
            call.arguments
                .keywords
                .iter()
                .find(|k| k.arg.as_ref().is_some_and(|n| n.as_str() == "typ"))
                .map(|k| &k.value)
        })
    }
    /// Classify a function or method decorator expression via import resolution.
    ///
    /// Requires all resolved candidates of `dec_expr` to agree on the same role so
    /// conditional imports cannot misclassify an unknown decorator. Property
    /// descriptors (`@property`, `@cached_property`, `@<prop>.setter`, etc.) stay
    /// [`DecoratorRole::Other`] here and are refined post-link in `codalu-core`.
    ///
    /// Args:
    /// - `dec_expr`: Callee expression of `@dec(...)` or bare decorator expression `@dec`.
    ///
    /// Returns:
    /// Resolved [`DecoratorRole`] controlling overload and signature-preservation metadata.
    fn classify_decorator(&self, dec_expr: &Expr) -> DecoratorRole {
        let syms = self.resolve_symbol(dec_expr);
        if !syms.is_empty() {
            let mut agreed: Option<DecoratorRole> = None;
            let mut all_match = true;
            for sym in &syms {
                let role = match sym.as_str() {
                    "builtins.staticmethod" => DecoratorRole::StaticMethod,
                    "builtins.classmethod" => DecoratorRole::ClassMethod,
                    "typing.overload" | "typing_extensions.overload" => DecoratorRole::Overload,
                    "abc.abstractmethod"
                    | "typing.override"
                    | "typing_extensions.override"
                    | "typing.final"
                    | "typing_extensions.final"
                    | "functools.lru_cache"
                    | "functools.cache" => DecoratorRole::SignaturePreserving,
                    _ => {
                        all_match = false;
                        break;
                    }
                };
                if let Some(prev) = agreed
                    && prev != role
                {
                    all_match = false;
                    break;
                }
                agreed = Some(role);
            }
            if all_match && let Some(role) = agreed {
                return role;
            }
        }
        DecoratorRole::Other
    }
    /// Record runtime type guards (`isinstance(x, ...)`) recursively for a class,
    /// tuple of types, PEP 604 `A | B` union, or `typing.Union[...]`.
    ///
    /// Args:
    /// - `subject`: Normalized operand expression tested by `isinstance`.
    /// - `ty`: Type argument expression passed as the second argument.
    fn record_guard_types(&mut self, subject: &str, ty: &Expr) {
        match ty {
            Expr::Tuple(tuple) => {
                for item in &tuple.elts {
                    self.record_guard_types(subject, item);
                }
            }
            Expr::BinOp(bin) if bin.op == ast::Operator::BitOr => {
                self.record_guard_types(subject, &bin.left);
                self.record_guard_types(subject, &bin.right);
            }
            Expr::Subscript(sub)
                if self
                    .resolve_symbol(&sub.value)
                    .iter()
                    .any(|s| matches!(s.as_str(), "typing.Union" | "typing_extensions.Union")) =>
            {
                self.record_guard_types(subject, &sub.slice);
            }
            _ => self.f.guard(self.owner, subject, &self.access(ty)),
        }
    }
    /// Extract type guards and pattern-variable bindings recursively from one `match`
    /// pattern node.
    ///
    /// Top-level `MatchClass` and `MatchOr` arms record guards on `subject`; nested
    /// sub-patterns receive `subject = None` so inner patterns (such as
    /// `case Box(item=Circle() as c):`) bind `c` without erroneously narrowing the outer
    /// `match` subject to `Circle`.
    ///
    /// Args:
    /// - `pattern`: Pattern node inside a `case` clause or sub-pattern.
    /// - `subject`: Normalized `match` subject expression when at top-level or `|`/`as` wrapper.
    ///
    /// Returns:
    /// Candidate type spellings inferred for `pattern` to pass to an enclosing `as` binding.
    fn visit_match_pattern(&mut self, pattern: &Pattern, subject: Option<&str>) -> Vec<String> {
        match pattern {
            Pattern::MatchClass(cls) => {
                let class = self.access(cls.cls.as_ref());
                if let Some(subj) = subject {
                    self.f.guard(self.owner, subj, &class);
                }
                for p in &cls.arguments.patterns {
                    self.visit_match_pattern(p, None);
                }
                for kw in &cls.arguments.keywords {
                    self.visit_match_pattern(&kw.pattern, None);
                }
                vec![class]
            }
            Pattern::MatchAs(as_pat) => {
                let types = if let Some(inner) = &as_pat.pattern {
                    self.visit_match_pattern(inner, subject)
                } else if let Some(subj) = subject {
                    vec![format!("={subj}")]
                } else {
                    vec!["?".into()]
                };
                if let Some(name) = &as_pat.name {
                    let (key, _) = self.binding_target(name.as_str());
                    let vals = if types.is_empty() {
                        vec!["?".into()]
                    } else {
                        types.clone()
                    };
                    for val in vals {
                        if let Some(expr) = val.strip_prefix('=') {
                            self.bind_value(key.clone(), false, expr, None);
                        } else {
                            self.f.bind(key.clone(), val);
                        }
                    }
                }
                types
            }
            Pattern::MatchOr(or_pat) => {
                let mut out = vec![];
                for p in &or_pat.patterns {
                    out.extend(self.visit_match_pattern(p, subject));
                }
                out
            }
            Pattern::MatchSequence(seq) => {
                for p in &seq.patterns {
                    self.visit_match_pattern(p, None);
                }
                vec!["?".into()]
            }
            Pattern::MatchMapping(map) => {
                for p in &map.patterns {
                    self.visit_match_pattern(p, None);
                }
                if let Some(rest) = &map.rest {
                    let (key, _) = self.binding_target(rest.as_str());
                    self.f.bind(key, "?".into());
                }
                vec!["?".into()]
            }
            Pattern::MatchStar(star) => {
                if let Some(name) = &star.name {
                    let (key, _) = self.binding_target(name.as_str());
                    self.f.bind(key, "list[?]".into());
                }
                vec!["list[?]".into()]
            }
            _ => vec!["?".into()],
        }
    }

    /// Record type bindings, claims, aliases, callback tables, and transfer
    /// evidence from an assignment, annotated declaration, or walrus expression.
    ///
    /// Handles several special Python patterns:
    /// - PEP 613 `: TypeAlias = ...` declarations record `type_aliases` without
    ///   emitting a bogus `type_claim` or `TypeAlias` variable type. A name,
    ///   attribute, or subscript value is also stored as a deferred value binding.
    /// - Sequence targets (`Tuple` and `List`) delegate to [`Self::unpack`].
    /// - `self.<field>` and `@classmethod` `cls.<field>` writes bind under the
    ///   enclosing class via [`Self::enclosing_class_receiver_target`], while
    ///   external attribute writes (`b.item = ...`, also with an annotation or a
    ///   `cast`) taint with `"?"` so they never exclusively shadow class-level
    ///   attributes.
    /// - Module-level `dict` literals whose values are names or attributes are
    ///   indexed in `self.f.callback_tables` for dispatch lookup.
    /// - Resolved `TypeVar(...)` calls record `bound=` or positional constraints
    ///   joined with `" | "` in `self.f.type_bounds` (`"?"` when there are
    ///   neither) and return early.
    /// - Unannotated resolved `cast(T, x)` calls record the claimed type in
    ///   `self.f.types` and `self.f.claims` and return early.
    /// - Annotated assignments record the annotation, delegate decorated-class
    ///   fields to [`Self::constructor_field`], and emit `SiteKind::Assign` +
    ///   `claims` when an initial value exists.
    /// - Otherwise, value bindings are stored for unannotated targets and also
    ///   for annotated calls whose callee's last name starts with an uppercase
    ///   letter. Primitive literals map directly to `builtins.*`/`None`.
    /// - Module- and class-level `Name`/`Attribute` assignments record
    ///   `value_aliases`, and non-literal subscripts or PEP 604 `A | B` unions
    ///   record `type_aliases`.
    ///
    /// Args:
    /// - `t`: Assignment target (bare name, attribute, tuple, list, or other expression).
    /// - `annotation`: Written type annotation, if present.
    /// - `value`: Assigned right-hand side expression, if present.
    /// - `walrus`: `true` when invoked for a `:=` named expression.
    fn assign(&mut self, t: &Expr, annotation: Option<&Expr>, value: Option<&Expr>, walrus: bool) {
        if annotation.is_some_and(|a| {
            self.resolves_to(a, &["typing.TypeAlias", "typing_extensions.TypeAlias"])
        }) {
            if let Some((key, _)) = self.target_binding(t, walrus)
                && let Some(val_expr) = value
            {
                self.f
                    .type_aliases
                    .insert(key.clone(), self.type_expr_text(val_expr));
                if matches!(
                    val_expr,
                    Expr::Name(_) | Expr::Attribute(_) | Expr::Subscript(_)
                ) {
                    self.bind_value(key, false, &self.access(val_expr), None);
                }
            }
            return;
        }
        if matches!(t, Expr::Tuple(_) | Expr::List(_)) {
            if let Some(v) = value {
                self.unpack(t, Some(v), &self.access(v));
            }
            return;
        }
        let Some((key, taint_unknown)) = self.target_binding(t, walrus) else {
            return;
        };
        let source = value.map(|e| self.access(e));
        if self.scope == 0
            && !walrus
            && self.local_stack.is_empty()
            && matches!(t, Expr::Name(_))
            && let Some(Expr::Dict(dict)) = value
        {
            // Keep the ordinary reference at registration even when we
            // can also find a later call through this table.
            for item in &dict.items {
                if let Some(index) = &item.key
                    && matches!(item.value, Expr::Name(_) | Expr::Attribute(_))
                {
                    let entry = (self.src(index).into(), self.src(&item.value).into());
                    self.f
                        .callback_tables
                        .entry(key.clone())
                        .or_default()
                        .push(entry);
                }
            }
        }
        if let Some(Expr::Call(call)) = value
            && self.resolves_to(&call.func, &["typing.TypeVar", "typing_extensions.TypeVar"])
        {
            let bound = if let Some(kw) = call
                .arguments
                .keywords
                .iter()
                .find(|k| k.arg.as_ref().is_some_and(|n| n.as_str() == "bound"))
            {
                self.type_expr_text(&kw.value)
            } else if call.arguments.args.len() > 1 {
                call.arguments
                    .args
                    .iter()
                    .skip(1)
                    .map(|arg| self.type_expr_text(arg))
                    .collect::<Vec<_>>()
                    .join(" | ")
            } else {
                "?".into()
            };
            self.f.type_bounds.insert(key, bound);
            return;
        }
        if taint_unknown {
            self.f.bind(key.clone(), "?".into());
        }
        if annotation.is_none()
            && let Some(Expr::Call(call)) = value
            && self.resolves_to(&call.func, &["typing.cast", "typing_extensions.cast"])
            && let Some(ty) = Self::cast_type_arg(call)
        {
            self.f.bind(key.clone(), self.type_expr_text(ty));
            self.f.claims.insert(key, ty.start().to_u32());
            return;
        }
        if let Some(a) = annotation {
            self.f.bind(key.clone(), self.src(a).into());
            self.annotated.insert(key.clone());
            let class = &self.f.units[self.scope];
            let initial = if class.kind == "class"
                && !class.decorators.is_empty()
                && matches!(t, Expr::Name(_))
            {
                self.constructor_field(self.src(t), self.src(a), value)
            } else {
                source.clone()
            };
            if let Some(v) = initial {
                self.f.claims.insert(key.clone(), a.start().to_u32());
                self.site(t, SiteKind::Assign, &v, vec![self.src(a).into()]);
            }
        }
        if let Some(v) = source.as_deref() {
            if annotation.is_none()
                || matches!(value, Some(Expr::Call(call)) if self.access(call.func.as_ref()).rsplit('.').next().is_some_and(|s| s.starts_with(char::is_uppercase)))
            {
                let literal = value.and_then(literal_type);
                self.bind_value(key.clone(), false, v, literal);
            }
            if !walrus
                && self.local_stack.is_empty()
                && matches!(self.f.units[self.scope].kind, "module" | "class")
                && matches!(t, Expr::Name(_))
                && let Some(val_expr) = value
            {
                if matches!(val_expr, Expr::Name(_) | Expr::Attribute(_)) {
                    self.f.alias_value(key, self.access(val_expr));
                } else if let Expr::Subscript(sub) = val_expr
                    && matches!(sub.value.as_ref(), Expr::Name(_) | Expr::Attribute(_))
                    && !matches!(
                        sub.slice.as_ref(),
                        Expr::StringLiteral(_) | Expr::NumberLiteral(_) | Expr::BytesLiteral(_)
                    )
                {
                    // Distinguish generic type aliases (`Items = list[int]`) from
                    // constant indexing (`X = TABLE["k"]` or `ITEMS[0]`).
                    self.f.type_aliases.insert(key, v.into());
                } else if is_union_type_expr(val_expr) {
                    self.f.type_aliases.insert(key, v.into());
                }
            }
        }
    }
    /// Emit [`SiteKind::Reference`] sites for type names referenced inside a
    /// class-body field annotation (for example `item: Inner` or
    /// `items: list[models.Inner] | None` on a Pydantic model or dataclass).
    ///
    /// Keeps function parameter/return and local-variable annotations excluded
    /// while capturing class-level schema dependencies executed at class
    /// definition time. Calls nested inside `Annotated[T, ...]` metadata and the
    /// arguments of `Literal[...]` are values, so they are walked as regular
    /// expressions.
    ///
    /// A quoted annotation (`"Inner"`, `"list[Inner]"`, `"Inner | None"`) is
    /// parsed and walked like the unquoted form. A string that is no Python
    /// expression, such as a description in `Annotated` metadata, names no type
    /// and is skipped. An escaped or concatenated string has no source positions
    /// for its parts, so it records a coverage gap with its line number.
    ///
    /// Args:
    /// - `expr`: Field annotation expression from a class-body `AnnAssign`.
    fn visit_field_annotation(&mut self, expr: &Expr) {
        match expr {
            Expr::Name(_) | Expr::Attribute(_) => {
                let text = self.access(expr);
                self.site(expr, SiteKind::Reference, &text, vec![]);
            }
            Expr::Subscript(s) => {
                self.visit_field_annotation(&s.value);
                if self.resolves_to(&s.value, &["typing.Literal", "typing_extensions.Literal"]) {
                    self.visit_expr(&s.slice);
                } else {
                    self.visit_field_annotation(&s.slice);
                }
            }
            Expr::BinOp(b) => {
                self.visit_field_annotation(&b.left);
                self.visit_field_annotation(&b.right);
            }
            Expr::Tuple(t) => {
                for elt in &t.elts {
                    self.visit_field_annotation(elt);
                }
            }
            Expr::List(l) => {
                for elt in &l.elts {
                    self.visit_field_annotation(elt);
                }
            }
            Expr::Call(_) => self.visit_expr(expr),
            Expr::StringLiteral(s) => {
                let plain = s
                    .as_single_part_string()
                    .filter(|part| &self.text[part.content_range()] == part.as_str());
                if let Some(part) = plain {
                    // Type checkers read a quoted annotation as if it were in parentheses.
                    let quoted =
                        parse_parenthesized_expression_range(self.text, part.content_range());
                    if let Ok(quoted) = quoted {
                        self.visit_field_annotation(quoted.expr());
                    }
                } else if parse_expression(s.value.to_str()).is_ok() {
                    let start = expr.start().to_u32();
                    let line = 1 + self.f.newlines.partition_point(|&n| n < start);
                    self.f.gaps.push(format!(
                        "escaped or concatenated Python annotation at line {line}"
                    ));
                }
            }
            _ => {}
        }
    }
}
impl<'a> Visitor<'a> for Collector<'_> {
    /// Skip type annotations during the expression walk so type expressions do
    /// not show up as runtime call or reference sites. Declaration handlers
    /// read annotations directly whenever they need type information.
    ///
    /// Args:
    /// - `_annotation`: Type annotation expression, intentionally ignored.
    fn visit_annotation(&mut self, _annotation: &'a Expr) {}
    /// Extract declarations, imports, assignments, control-flow bindings, and
    /// implicit hooks from one Python statement.
    ///
    /// Evaluates decorators, class bases, and default argument values in the
    /// enclosing context before entering a new declaration. Emits
    /// `LintKind::Boundary` for unannotated parameters (except `self`/`cls` on
    /// class members) and missing return annotations, records `bound_arity` and
    /// `call_shape` only when decorators are known not to alter signatures,
    /// marks classes defining `__getattr__`/`__getattribute__` as `dynamic`,
    /// records `Read` before `Write` on attribute augmented assignments, records
    /// `MatchClass` guards, emits `SiteKind::Return` for annotated returns, and
    /// emits `SiteKind::Implicit` for `with`/`async with` context-manager hooks.
    ///
    /// Args:
    /// - `s`: Statement in the current lexical scope and review owner.
    fn visit_stmt(&mut self, s: &'a Stmt) {
        match s {
            Stmt::ClassDef(c) => {
                let name = self.name(c.name.as_str());
                let mut decorators: Vec<String> = vec![];
                for d in &c.decorator_list {
                    self.visit_decorator(d);
                    let decorator = match &d.expression {
                        Expr::Call(call) => {
                            let fun = self.access(call.func.as_ref());
                            if !call.arguments.keywords.is_empty() {
                                let options = call
                                    .arguments
                                    .keywords
                                    .iter()
                                    .map(|k| {
                                        let arg = k.arg.as_ref().map_or("", |a| a.as_str());
                                        (arg.into(), self.src(&k.value).into())
                                    })
                                    .collect();
                                self.f
                                    .decorator_keywords
                                    .insert((name.clone(), fun.clone()), options);
                            }
                            fun
                        }
                        expr => self.access(expr),
                    };
                    decorators.push(decorator);
                }
                let (bases, metaclass) = if let Some(a) = &c.arguments {
                    self.visit_arguments(a);
                    let bases = a.args.iter().map(|e| self.src(e).to_string()).collect();
                    let metaclass = a.keywords.iter().find_map(|k| {
                        (k.arg.as_deref() == Some("metaclass"))
                            .then(|| self.access(&k.value))
                            .filter(|s| !s.is_empty())
                    });
                    (bases, metaclass)
                } else {
                    (vec![], None)
                };
                let body_start = c
                    .body
                    .first()
                    .map_or(s.end().to_u32(), |b| b.start().to_u32());
                self.extract_binding_comments(&name, s.start().to_u32(), body_start);
                self.enter(
                    s,
                    Unit {
                        name,
                        kind: "class",
                        decorators,
                        bases,
                        metaclass,
                        ..Default::default()
                    },
                    c.type_params.as_deref(),
                    &c.body,
                );
                return;
            }
            Stmt::FunctionDef(d) => {
                let kind = if self.f.units[self.scope].kind == "class" {
                    "method"
                } else {
                    "function"
                };
                let mut decorators: Vec<String> = vec![];
                let mut roles: Vec<DecoratorRole> = vec![];
                let mut overload = false;
                for dec in &d.decorator_list {
                    self.visit_decorator(dec);
                    let dec_expr = match &dec.expression {
                        Expr::Call(call) => call.func.as_ref(),
                        expr => expr,
                    };
                    let decorator = self.access(dec_expr);
                    let role = self.classify_decorator(dec_expr);
                    if role == DecoratorRole::Overload {
                        overload = true;
                    }
                    roles.push(role);
                    decorators.push(decorator);
                }
                if matches!(d.name.as_str(), "__getattr__" | "__getattribute__") && kind == "method"
                {
                    self.f.dynamic.insert(self.f.units[self.scope].name.clone());
                }
                let is_static = roles.contains(&DecoratorRole::StaticMethod);
                let is_classmethod = roles.contains(&DecoratorRole::ClassMethod);
                let in_class = self.f.units[self.scope].kind == "class";
                let first_pos_name = d
                    .parameters
                    .posonlyargs
                    .first()
                    .or_else(|| d.parameters.args.first())
                    .map(|p| p.parameter.name.as_str());
                let name = self.name(d.name.as_str());
                let mut params = vec![];
                for (p_idx, p) in d.parameters.iter().enumerate() {
                    if let Some(e) = p.default() {
                        // A default is supplied in the defining scope, even if
                        // nobody in this view calls the function explicitly.
                        if let Some(a) = p.annotation() {
                            self.site(e, SiteKind::Assign, self.src(e), vec![self.src(a).into()]);
                        }
                        self.visit_expr(e);
                    }
                    let n = p.name().as_str();
                    let is_implicit_receiver = in_class
                        && !is_static
                        && p_idx == 0
                        && first_pos_name == Some(n)
                        && matches!(n, "self" | "cls");
                    let ty = if let Some(a) = p.annotation() {
                        if is_implicit_receiver
                            && !is_classmethod
                            && self.resolves_to(a, &["typing.Self", "typing_extensions.Self"])
                        {
                            self.f.units[self.scope].name.clone()
                        } else {
                            self.type_expr_text(a)
                        }
                    } else if is_implicit_receiver {
                        self.f.units[self.scope].name.clone()
                    } else {
                        self.f.lint.push((
                            p.start().to_u32(),
                            LintKind::Boundary,
                            format!("missing annotation for {n}"),
                        ));
                        "?".into()
                    };
                    params.push((n.to_string(), ty));
                }
                let skip_receiver = usize::from(kind == "method" && !is_static);
                // Plain methods bind `self` implicitly (and `@classmethod` binds
                // `cls`), while `@staticmethod` does not. Unknown decorators can
                // wrap the callable with a different parameter list, so only
                // undecorated plain methods record `bound_arity`, and `call_shape`
                // is restricted to non-overloads with known signature-preserving
                // decorators.
                let bound_arity = (kind == "method"
                    && decorators.is_empty()
                    && d.parameters.vararg.is_none()
                    && d.parameters.kwarg.is_none()
                    && !params.is_empty())
                .then(|| {
                    let required = d
                        .parameters
                        .iter()
                        .skip(1)
                        .filter(|p| p.default().is_none())
                        .count();
                    (required as u32, (params.len() - 1) as u32)
                });
                let shape_ok = roles.iter().all(|role| *role != DecoratorRole::Other);
                let call_shape = (shape_ok && !overload).then(|| {
                    let mut min_pos = 0_u32;
                    let mut max_pos = 0_u32;
                    let mut kw_names = vec![];
                    let mut kw_only_names = vec![];
                    let mut required_kw = vec![];
                    for (pos_idx, p) in d
                        .parameters
                        .posonlyargs
                        .iter()
                        .chain(&d.parameters.args)
                        .enumerate()
                    {
                        if pos_idx < skip_receiver {
                            continue;
                        }
                        let is_posonly = pos_idx < d.parameters.posonlyargs.len();
                        max_pos += 1;
                        if p.default.is_none() {
                            min_pos += 1;
                        }
                        if !is_posonly {
                            kw_names.push(p.parameter.name.as_str().to_owned());
                        }
                    }
                    for p in &d.parameters.kwonlyargs {
                        let name = p.parameter.name.as_str().to_owned();
                        kw_names.push(name.clone());
                        kw_only_names.push(name.clone());
                        if p.default.is_none() {
                            required_kw.push(name);
                        }
                    }
                    CallShape {
                        min_pos,
                        max_pos: d.parameters.vararg.is_none().then_some(max_pos),
                        kw_names,
                        kw_only_names,
                        required_kw,
                        has_kwargs: d.parameters.kwarg.is_some(),
                    }
                });
                if d.returns.is_none() {
                    self.f.lint.push((
                        d.name.start().to_u32(),
                        LintKind::Boundary,
                        format!("missing return annotation for {name}"),
                    ));
                }
                let returns = d
                    .returns
                    .as_ref()
                    .map(|r| self.src(r.as_ref()).into())
                    .unwrap_or_default();
                let leaves_scope = [&self.global_vars, &self.nonlocal_vars]
                    .iter()
                    .any(|vars| vars.last().is_some_and(|v| v.contains(d.name.as_str())));
                self.enter(
                    s,
                    Unit {
                        name,
                        kind,
                        returns,
                        convention: if kind == "method" {
                            codalu_core::python_magic_convention(d.name.as_str())
                        } else {
                            None
                        },
                        params,
                        bound_arity,
                        call_shape,
                        decorators,
                        overload,
                        leaves_scope,
                        ..Default::default()
                    },
                    d.type_params.as_deref(),
                    &d.body,
                );
                return;
            }
            Stmt::ImportFrom(i) => {
                let module = format!(
                    "{}{}",
                    ".".repeat(i.level as usize),
                    i.module.as_ref().map_or("", |m| m.as_str())
                );
                for a in &i.names {
                    let dst = format!(
                        "{module}{}{}",
                        if module.ends_with('.') { "" } else { "." },
                        a.name
                    );
                    self.f.alias(
                        self.name(a.asname.as_ref().unwrap_or(&a.name).as_str()),
                        dst.clone(),
                    );
                    self.site(
                        a,
                        if a.asname.is_some() {
                            SiteKind::Alias
                        } else {
                            SiteKind::Import
                        },
                        &dst,
                        vec![],
                    );
                }
                return;
            }
            Stmt::Import(i) => {
                for a in &i.names {
                    let first = a.name.as_str().split('.').next().unwrap();
                    let (n, dst) = a
                        .asname
                        .as_ref()
                        .map_or((first, first), |n| (n.as_str(), a.name.as_str()));
                    self.f.alias(self.name(n), dst.into());
                    self.site(a, SiteKind::Import, a.name.as_str(), vec![]);
                }
                return;
            }
            Stmt::TypeAlias(a) => {
                let name = self.name(self.src(a.name.as_ref()));
                let ty = if a.type_params.is_none() {
                    self.type_expr_text(a.value.as_ref())
                } else {
                    "?".into()
                };
                self.f.type_aliases.insert(name, ty);
                return;
            }
            Stmt::Assign(a) => {
                for t in &a.targets {
                    self.assign(t, None, Some(&a.value), false)
                }
            }
            Stmt::AugAssign(a) => {
                // The in-place operation reads the old value before writing it back.
                if let Expr::Attribute(attr) = a.target.as_ref() {
                    self.site(attr, SiteKind::Read, &self.access(&a.target), vec![]);
                }
                // Record an uncertain binding when the target is not already explicitly
                // annotated in this scope, so an unannotated augmented assignment cannot
                // leave a stale inferred type or silently fall back to an outer binding.
                // The type of a literal start value (`total = 0`) is inferred, too.
                if let Some((key, _)) = self.target_binding(&a.target, false)
                    && !self.annotated.contains(&key)
                {
                    self.f.bind(key, "?".into());
                }
            }
            Stmt::AnnAssign(a) => {
                self.assign(&a.target, Some(&a.annotation), a.value.as_deref(), false);
                if self.local_stack.is_empty() && self.f.units[self.scope].kind == "class" {
                    self.visit_field_annotation(&a.annotation);
                }
                self.visit_expr(&a.target);
                if let Some(v) = &a.value {
                    self.visit_expr(v);
                }
                return;
            }
            Stmt::For(a) => {
                let projection = if a.is_async { "aiter" } else { "iter" };
                self.unpack(
                    &a.target,
                    None,
                    &format!("{}#{projection}", self.access(a.iter.as_ref())),
                );
            }
            Stmt::Match(m) => {
                let subject = self.access(m.subject.as_ref());
                for case in &m.cases {
                    self.visit_match_pattern(&case.pattern, Some(&subject));
                }
            }
            Stmt::Return(r) => {
                if let Some(v) = &r.value {
                    let ret = self.f.units[self.scope].returns.clone();
                    if !ret.is_empty() {
                        self.site(
                            v.as_ref(),
                            SiteKind::Return,
                            self.src(v.as_ref()),
                            vec![ret],
                        );
                    }
                }
            }
            Stmt::With(w) => {
                for item in &w.items {
                    let name = self.access(&item.context_expr);
                    for m in if w.is_async {
                        ["__aenter__", "__aexit__"]
                    } else {
                        ["__enter__", "__exit__"]
                    } {
                        self.site(item, SiteKind::Implicit, &join(&name, m), vec![]);
                    }
                    if let Some(t) = &item.optional_vars {
                        let enter = if w.is_async {
                            "__aenter__"
                        } else {
                            "__enter__"
                        };
                        self.unpack(t, None, &format!("{name}.{enter}()"));
                    }
                }
            }
            _ => {}
        }
        visitor::walk_stmt(self, s);
    }
    /// Record a decorator expression evaluated at definition time.
    ///
    /// Bare names and attribute chains (`@wraps`, `@app.route`) become
    /// `SiteKind::Decorate`. The object of an attribute is walked too, so the call in
    /// `@registry().register` is indexed. A bare name as the object gets no site of its
    /// own: `@size.setter` would list every property as used by its setter.
    /// Decorator factories such as `@retry(times=3)` are
    /// walked as ordinary expressions so the factory call and its arguments are
    /// indexed (without emitting a separate `Decorate` site).
    ///
    /// Args:
    /// - `d`: Decorator evaluated in the enclosing owner and scope.
    fn visit_decorator(&mut self, d: &'a ast::Decorator) {
        if matches!(d.expression, Expr::Name(_) | Expr::Attribute(_)) {
            self.site(d, SiteKind::Decorate, &self.access(&d.expression), vec![]);
            if let Expr::Attribute(a) = &d.expression
                && !a.value.is_name_expr()
            {
                self.visit_expr(&a.value);
            }
        } else {
            self.visit_expr(&d.expression);
        }
    }
    /// Bind a comprehension generator's target to elements of its iterable
    /// (`#iter` or `#aiter`) inside the comprehension's local scope, then walk
    /// the generator's iterable, target, and filter expressions.
    ///
    /// Args:
    /// - `c`: One `for` / `async for` clause inside a comprehension or generator.
    fn visit_comprehension(&mut self, c: &'a ast::Comprehension) {
        let projection = if c.is_async { "aiter" } else { "iter" };
        self.unpack(
            &c.target,
            None,
            &format!("{}#{projection}", self.access(&c.iter)),
        );
        visitor::walk_comprehension(self, c)
    }
    /// Bind a named `except Exc as err:` variable to its raw exception-type
    /// spelling in the current scope, then walk the handler body.
    ///
    /// Args:
    /// - `h`: Exception handler clause with optional exception type and alias.
    fn visit_except_handler(&mut self, h: &'a ast::ExceptHandler) {
        let ast::ExceptHandler::ExceptHandler(x) = h;
        if let (Some(n), Some(ty)) = (&x.name, &x.type_) {
            self.f
                .bind(self.name(n.as_str()), self.src(ty.as_ref()).into());
        }
        visitor::walk_except_handler(self, h)
    }
    /// Extract calls, attribute operations, bare references, implicit awaits,
    /// reflective lookups, and string-literal dotted names from an expression.
    ///
    /// Key rules handled here:
    /// - Comprehensions and generators run in a fresh local scope so their loop
    ///   variables do not leak into sibling expressions.
    /// - `lambda` parameter defaults are visited in the enclosing scope (matching
    ///   Python's definition-time default evaluation), while the parameters and
    ///   body run in a fresh local scope owned by the enclosing unit.
    /// - Subscript calls (`Queue[str]()` or `handlers[key]()`) also index the
    ///   subscript base in `self.f.uses` and `self.f.indexed_calls` because
    ///   generic instantiation and table dispatch share the same syntax.
    /// - Two-argument `isinstance(x, T)` calls record type guards (unpacking
    ///   tuple second arguments).
    /// - `getattr`/`setattr`/`hasattr`/`delattr` and `*.patch.object` emit
    ///   `SiteKind::Lookup` when the attribute name is a dot-free string literal,
    ///   or `LintKind::DynamicLookup` when it is computed or absent. The name is
    ///   the second positional argument, else the keyword `name=` (`attribute=`
    ///   for `patch.object`). Pytest's `monkeypatch.setattr("pkg.mod.name", value)`
    ///   and `delattr` with such a target name no attribute apart: the dotted
    ///   string is only a `SiteKind::NameInText`.
    ///   `operator.methodcaller` follows the same rule with
    ///   its first positional argument.
    /// - `operator.attrgetter` emits one `SiteKind::Lookup` per dotted segment of
    ///   each string literal argument, and `LintKind::DynamicLookup` when it has no
    ///   positional argument or one that is not a string literal.
    /// - A walrus expression binds its target through [`Collector::assign`] and
    ///   also binds its own source text to the assigned value.
    /// - Direct call callees skip re-visiting bare `Name` callees so the callee
    ///   is not double-counted as a `Reference`, while attribute callees pass
    ///   their object through [`Collector::receiver`].
    /// - Whitespace-free string literals containing `.` or `:` become
    ///   `SiteKind::NameInText` (normalizing `:` to `.`), and `await x` emits
    ///   an implicit `x.__await__` site.
    ///
    /// Args:
    /// - `e`: Expression in the current lexical scope and review owner.
    fn visit_expr(&mut self, e: &'a Expr) {
        let text = self.src(e);
        match e {
            Expr::ListComp(_) | Expr::SetComp(_) | Expr::DictComp(_) | Expr::Generator(_) => {
                let prefix = self.name("");
                let comp_scope = self
                    .f
                    .local_scope(&prefix, "comprehension", LocalKind::Block);
                self.local_stack.push((comp_scope, true));
                visitor::walk_expr(self, e);
                self.local_stack.pop();
                return;
            }
            Expr::Lambda(lambda) => {
                let outer_scope = self.f.scope_name(self.lexical()).to_owned();
                let mut defaults = Vec::new();
                if let Some(params) = &lambda.parameters {
                    for p in params.iter() {
                        if let Some(value) = p.default() {
                            defaults.push((
                                p.name().as_str().to_owned(),
                                self.src(value).to_owned(),
                                literal_type(value),
                            ));
                            self.visit_expr(value);
                        }
                    }
                }
                let lambda_scope = self
                    .f
                    .local_scope(&outer_scope, "lambda", LocalKind::Function);
                self.local_stack.push((lambda_scope, false));
                if let Some(params) = &lambda.parameters {
                    for p in params.iter() {
                        let pname = p.name().as_str();
                        let key = self.name(pname);
                        self.f.bind(key.clone(), "?".into());
                        if let Some((_, val_src, lit)) =
                            defaults.iter().find(|(n, _, _)| n == pname)
                        {
                            let rhs = if let Some(ty) = *lit {
                                ty.to_owned()
                            } else {
                                format!("={outer_scope}\0{val_src}")
                            };
                            self.f.bind(key, rhs);
                        }
                    }
                }
                self.visit_expr(&lambda.body);
                self.local_stack.pop();
                return;
            }
            Expr::Named(named) => {
                self.assign(&named.target, None, Some(&named.value), true);
                let expr_key = self.name(text);
                let val_str = self.access(&named.value);
                self.bind_value(expr_key, false, &val_str, literal_type(&named.value));
            }
            Expr::Call(c) => {
                let spelling = self.access(&c.func);
                let fun = spelling.as_str();
                let args = c
                    .arguments
                    .args
                    .iter()
                    .map(|x| self.src(x).into())
                    .chain(c.arguments.keywords.iter().map(|k| self.src(k).into()))
                    .collect();
                self.site(e, SiteKind::Call, fun, args);
                if let Expr::Subscript(subscript) = c.func.as_ref() {
                    // Queue[str]() and handlers[key]() have the same syntax.
                    // Index the base so a class lookup can find the first one.
                    let base = self.access(&subscript.value);
                    let index = self.f.sites.len() - 1;
                    self.f
                        .uses
                        .entry(codalu_core::resolve::last(&base).into())
                        .or_default()
                        .push(index as u32);
                    self.f.indexed_calls.push((index, base));
                }
                let resolved = self.resolve_symbol(&c.func);
                if !resolved.is_empty()
                    && resolved.iter().all(|s| s == "builtins.isinstance")
                    && let [value, ty] = c.arguments.args.as_slice()
                {
                    let subject = self.access(value);
                    self.record_guard_types(&subject, ty);
                }
                // Pytest's form with the whole target in one string, such as "pkg.mod.name".
                let dotted_target = matches!(
                    c.arguments.args.first(),
                    Some(Expr::StringLiteral(l)) if l.value.to_str().contains('.')
                );
                let is_attr_builtin = resolved.iter().any(|s| {
                    matches!(
                        s.as_str(),
                        "builtins.getattr"
                            | "builtins.setattr"
                            | "builtins.hasattr"
                            | "builtins.delattr"
                    )
                }) || !dotted_target
                    && matches!(fun.rsplit('.').next(), Some("setattr" | "delattr"));
                let is_patch_object = resolved.iter().any(|s| {
                    matches!(
                        s.as_str(),
                        "unittest.mock.patch.object" | "mock.patch.object"
                    )
                }) || fun == "patch.object"
                    || fun.ends_with(".patch.object");
                if is_attr_builtin || is_patch_object {
                    let attr_expr = c.arguments.args.get(1).or_else(|| {
                        let kw_name = if is_patch_object { "attribute" } else { "name" };
                        c.arguments
                            .keywords
                            .iter()
                            .find(|k| k.arg.as_ref().is_some_and(|n| n.as_str() == kw_name))
                            .map(|k| &k.value)
                    });
                    self.record_lookup_site(e, attr_expr);
                } else if resolved.iter().any(|s| s == "operator.methodcaller") {
                    self.record_lookup_site(e, c.arguments.args.first());
                } else if resolved.iter().any(|s| s == "operator.attrgetter") {
                    if c.arguments.args.is_empty()
                        || c.arguments
                            .args
                            .iter()
                            .any(|arg| !matches!(arg, Expr::StringLiteral(_)))
                    {
                        self.f.lint.push((
                            e.start().to_u32(),
                            LintKind::DynamicLookup,
                            "computed attribute name".into(),
                        ));
                    }
                    for arg in &c.arguments.args {
                        if let Expr::StringLiteral(l) = arg {
                            for seg in l.value.to_str().split('.').filter(|s| !s.is_empty()) {
                                self.site(l, SiteKind::Lookup, seg, vec![]);
                            }
                        }
                    }
                }
                if let Expr::Attribute(a) = c.func.as_ref() {
                    self.receiver(&a.value);
                } else if !matches!(c.func.as_ref(), Expr::Name(_)) {
                    self.visit_expr(&c.func);
                }
                self.visit_arguments(&c.arguments);
                return;
            }
            Expr::Attribute(a) => {
                let kind = match a.ctx {
                    ExprContext::Store => SiteKind::Write,
                    ExprContext::Del => SiteKind::Delete,
                    _ => SiteKind::Read,
                };
                self.site(e, kind, &self.access(e), vec![]);
                self.receiver(&a.value);
                return;
            }
            Expr::Name(n) if n.ctx == ExprContext::Load => {
                self.site(e, SiteKind::Reference, text, vec![])
            }
            Expr::StringLiteral(l)
                if l.value.to_str().contains(['.', ':'])
                    && !l.value.to_str().contains(char::is_whitespace) =>
            {
                self.site(
                    e,
                    SiteKind::NameInText,
                    &l.value.to_str().replace(':', "."),
                    vec![],
                )
            }
            Expr::Await(a) => self.site(
                e,
                SiteKind::Implicit,
                &join(&self.access(a.value.as_ref()), "__await__"),
                vec![],
            ),
            _ => {}
        }
        visitor::walk_expr(self, e)
    }
}
