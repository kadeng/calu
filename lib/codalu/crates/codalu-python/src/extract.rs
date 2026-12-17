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

use codalu_core::{CallShape, ConstructorField, Facts, LintKind, Scope, SiteKind, Unit, join};
use ruff_python_ast::{
    self as ast, Expr, ExprContext, Stmt,
    visitor::{self, Visitor},
};
use ruff_python_parser::{ParseOptions, parse_unchecked};
use ruff_text_size::Ranged;
use std::collections::BTreeSet;

/// Map a Python dunder method to a language-wide convention ID when its
/// standard data-model contract replaces per-caller review.
///
/// Recognized hooks include equality/ordering, hashing, string/bytes/numeric
/// conversions, container access/iteration, copying/pickling, finalization
/// (`__del__`), and arithmetic operators (including reflected `r*` and in-place
/// `i*` variants). Open-ended hooks such as `__call__`, `__enter__`/`__exit__`,
/// `__getattr__`, and `__await__` are intentionally excluded because they carry
/// domain-specific behavior and still need per-caller review.
///
/// Args:
/// - `name`: Unqualified method name, including any leading and trailing `__`.
///
/// Returns:
/// `Some("convention.<name>")` for a recognized data-model hook, or `None`.
fn convention(name: &str) -> Option<String> {
    let method = name.strip_prefix("__")?.strip_suffix("__")?;
    let arithmetic = |op: &str| {
        matches!(
            op,
            "add"
                | "sub"
                | "mul"
                | "matmul"
                | "truediv"
                | "floordiv"
                | "mod"
                | "pow"
                | "lshift"
                | "rshift"
                | "and"
                | "xor"
                | "or"
        )
    };
    let known = matches!(
        method,
        "hash"
            | "eq"
            | "ne"
            | "lt"
            | "le"
            | "gt"
            | "ge"
            | "repr"
            | "str"
            | "bytes"
            | "format"
            | "bool"
            | "len"
            | "length_hint"
            | "copy"
            | "deepcopy"
            | "del"
            | "getitem"
            | "setitem"
            | "delitem"
            | "missing"
            | "iter"
            | "next"
            | "aiter"
            | "anext"
            | "reversed"
            | "contains"
            | "index"
            | "complex"
            | "float"
            | "int"
            | "round"
            | "trunc"
            | "floor"
            | "ceil"
            | "divmod"
            | "rdivmod"
            | "neg"
            | "pos"
            | "abs"
            | "invert"
            | "fspath"
            | "sizeof"
            | "getstate"
            | "setstate"
            | "reduce"
            | "reduce_ex"
    ) || arithmetic(method)
        || method.strip_prefix(['r', 'i']).is_some_and(arithmetic);
    known.then(|| format!("convention.{name}"))
}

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
        local: None,
        scope_stack: vec![0],
        global_vars: vec![BTreeSet::new()],
        nonlocal_vars: vec![BTreeSet::new()],
    };
    if let ast::Mod::Module(m) = parsed.syntax() {
        v.body(&m.body);
    }
    v.f.finish(text)
}

/// Pre-scan a statement block for `global` and `nonlocal` declarations.
///
/// Python applies `global` and `nonlocal` across the entire enclosing function
/// or class body even when the declaration appears inside a branch or after an
/// assignment, while never leaking across nested `def` or `class` boundaries.
/// Collecting them before visiting statements lets [`Collector::binding_target`]
/// route earlier assignments to the right scope.
///
/// Args:
/// - `stmts`: Statements in the current body or nested control-flow suite.
/// - `globals`: Set updated with every identifier declared `global` in this scope.
/// - `nonlocals`: Set updated with every identifier declared `nonlocal` in this scope.
fn collect_scope_decls(
    stmts: &[Stmt],
    globals: &mut BTreeSet<String>,
    nonlocals: &mut BTreeSet<String>,
) {
    for stmt in stmts {
        match stmt {
            Stmt::Global(g) => {
                for id in &g.names {
                    globals.insert(id.as_str().to_owned());
                }
            }
            Stmt::Nonlocal(n) => {
                for id in &n.names {
                    nonlocals.insert(id.as_str().to_owned());
                }
            }
            Stmt::If(s) => {
                collect_scope_decls(&s.body, globals, nonlocals);
                for clause in &s.elif_else_clauses {
                    collect_scope_decls(&clause.body, globals, nonlocals);
                }
            }
            Stmt::For(s) => {
                collect_scope_decls(&s.body, globals, nonlocals);
                collect_scope_decls(&s.orelse, globals, nonlocals);
            }
            Stmt::While(s) => {
                collect_scope_decls(&s.body, globals, nonlocals);
                collect_scope_decls(&s.orelse, globals, nonlocals);
            }
            Stmt::With(s) => collect_scope_decls(&s.body, globals, nonlocals),
            Stmt::Try(s) => {
                collect_scope_decls(&s.body, globals, nonlocals);
                for h in &s.handlers {
                    let ast::ExceptHandler::ExceptHandler(h) = h;
                    collect_scope_decls(&h.body, globals, nonlocals);
                }
                collect_scope_decls(&s.orelse, globals, nonlocals);
                collect_scope_decls(&s.finalbody, globals, nonlocals);
            }
            Stmt::Match(s) => {
                for case in &s.cases {
                    collect_scope_decls(&case.body, globals, nonlocals);
                }
            }
            _ => {}
        }
    }
}

/// Mutable traversal state for extracting [`Facts`] from a single decoded file.
///
/// Every nested declaration or expression scope must restore `scope`, `owner`,
/// `local`, and the scope stacks before returning so sibling statements see the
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
    /// Active expression-local scope for a `lambda` or comprehension, if inside one.
    local: Option<Scope>,
    /// Stack of active unit indices from module (`0`) down to `scope`, used for `nonlocal` lookup.
    scope_stack: Vec<usize>,
    /// Per-unit `global` declarations matching `scope_stack`.
    global_vars: Vec<BTreeSet<String>>,
    /// Per-unit `nonlocal` declarations matching `scope_stack`.
    nonlocal_vars: Vec<BTreeSet<String>>,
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
    /// Return the lexical scope used to resolve names at the current expression.
    ///
    /// Returns:
    /// The innermost `lambda` or comprehension scope if active, otherwise
    /// `Scope::Unit(self.scope)`.
    fn lexical(&self) -> Scope {
        self.local.unwrap_or(Scope::Unit(self.scope as u32))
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
    /// Determine which scope key an assignment to a bare identifier writes to,
    /// respecting `global` and `nonlocal` declarations in the enclosing unit.
    ///
    /// Inside a `lambda` or comprehension (`self.local.is_some()`), `global` and
    /// `nonlocal` tables are skipped and the binding stays local. For `nonlocal`,
    /// enclosing class scopes are skipped (matching Python's LEGB rules) and the
    /// innermost enclosing function that already defines or takes `bare` is
    /// chosen, falling back to the nearest enclosing function if none is known
    /// yet (or to the current scope if no enclosing function exists).
    ///
    /// When the target lives in an outer scope, the second tuple element is
    /// `true` so callers tag deferred RHS expressions with the inner scope where
    /// the RHS's own local variables live.
    ///
    /// Args:
    /// - `bare`: Unqualified target identifier.
    ///
    /// Returns:
    /// `(target_key, cross_scope)` where `cross_scope` is `true` if the binding
    /// targets an outer `global` or `nonlocal` scope.
    fn binding_target(&self, bare: &str) -> (String, bool) {
        if self.local.is_none() {
            if self.global_vars.last().is_some_and(|s| s.contains(bare)) {
                return (bare.to_owned(), true);
            }
            if self.nonlocal_vars.last().is_some_and(|s| s.contains(bare)) {
                let enclosing_fns: Vec<usize> = self
                    .scope_stack
                    .iter()
                    .rev()
                    .skip(1)
                    .copied()
                    .filter(|&idx| idx != 0 && self.f.units[idx].kind != "class")
                    .collect();
                let target_scope = enclosing_fns
                    .iter()
                    .copied()
                    .find(|&idx| {
                        let unit = &self.f.units[idx];
                        self.f.types.contains_key(&join(&unit.name, bare))
                            || unit.params.iter().any(|(p, _)| p == bare)
                    })
                    .or_else(|| enclosing_fns.first().copied());
                if let Some(idx) = target_scope {
                    return (join(&self.f.units[idx].name, bare), true);
                }
            }
        }
        (self.name(bare), false)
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
        if let (Some(g), Some(n)) = (self.global_vars.last_mut(), self.nonlocal_vars.last_mut()) {
            collect_scope_decls(&body[start..], g, n);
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
    /// `self.f.define` so they attach to the finalized name (which may have been
    /// disambiguated for property accessors or overloads). Classes update only
    /// `scope`, keeping `owner` at the enclosing unit because class-body
    /// statements execute during class creation. Panics if `stmt` or `body`
    /// offsets are not valid UTF-8 boundaries in `self.text`.
    ///
    /// Args:
    /// - `stmt`: Complete `class` or `def` statement, including decorators and body.
    /// - `unit`: Provisional unit carrying local name, kind, decorators, and type evidence.
    /// - `body`: Statements forming the declaration's body suite.
    fn enter(&mut self, stmt: &Stmt, mut unit: Unit, body: &[Stmt]) {
        let parent = (self.scope, self.owner);
        unit.start = stmt.start().to_u32();
        unit.end = stmt.end().to_u32();
        let end = body.first().map_or(unit.end, |s| s.start().to_u32());
        unit.signature = self.text[unit.start as usize..end as usize]
            .trim()
            .to_owned();
        let class = unit.kind == "class";
        self.scope = self.f.define(unit, self.text);
        if !class {
            self.owner = self.scope;
            // Insert parameter types after `define` so property accessors and
            // overloads use their finalized disambiguated unit name.
            let unit = &self.f.units[self.scope];
            for (param, ty) in &unit.params {
                self.f
                    .types
                    .insert(join(&unit.name, param), vec![ty.clone()]);
            }
        }
        self.scope_stack.push(self.scope);
        self.global_vars.push(BTreeSet::new());
        self.nonlocal_vars.push(BTreeSet::new());
        self.body(body);
        self.scope_stack.pop();
        self.global_vars.pop();
        self.nonlocal_vars.pop();
        (self.scope, self.owner) = parent;
    }
    /// Record PEP 695 inline `TypeVar` upper bounds (`def f[T: Bound]`,
    /// `class C[T]`) under `name`.
    ///
    /// Unbounded type variables are recorded as `"?"`; `ParamSpec` and
    /// `TypeVarTuple` parameters are skipped.
    ///
    /// Args:
    /// - `name`: File-local qualified name of the generic declaration.
    /// - `params`: Inline type parameter list, if present.
    fn type_params(&mut self, name: &str, params: Option<&ast::TypeParams>) {
        for param in params.into_iter().flatten() {
            if let ast::TypeParam::TypeVar(t) = param {
                self.f.type_bounds.insert(
                    join(name, t.name.as_str()),
                    t.bound
                        .as_ref()
                        .map_or("?", |b| self.src(b.as_ref()))
                        .into(),
                );
            }
        }
    }

    /// Bind names introduced by tuple unpacking (`a, (b, c) = expr`) or a single
    /// bare identifier to a deferred value expression.
    ///
    /// Nested tuples append `#0`, `#1`, ... projections recursively, and bare
    /// names honor `global`/`nonlocal` via [`Self::binding_target`]. List
    /// unpacking, starred targets (`*rest`), attributes, and subscripts are
    /// silently skipped.
    ///
    /// Args:
    /// - `dest`: Target expression (bare name or nested tuple).
    /// - `value`: Deferred expression or element projection (`expr#iter`, `expr#0`) to bind.
    fn unpack(&mut self, dest: &Expr, value: &str) {
        match dest {
            Expr::Tuple(t) => {
                for (i, el) in t.elts.iter().enumerate() {
                    self.unpack(el, &format!("{value}#{i}"));
                }
            }
            Expr::Name(_) => {
                let (key, cross_scope) = self.binding_target(self.src(dest));
                let rhs = if cross_scope {
                    format!("={}\0{value}", self.f.scope_name(self.lexical()))
                } else {
                    format!("={value}")
                };
                self.f.bind(key, rhs);
            }
            _ => {}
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
    /// When `value` calls `dataclasses.field(...)` (verified against
    /// `self.f.imports` so an unrelated local `field()` is not misread), reads
    /// `default`, `default_factory` (encoded as `"{factory}()"`), `init` (false
    /// only for literal `False`), and `kw_only` (true only for literal `True`),
    /// ignoring other keyword arguments. Appends the field to
    /// `self.f.constructor_fields` in declaration order.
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
        if let Some(Expr::Call(call)) = value {
            let callee = self.access(&call.func);
            let (head, suffix) = callee.split_once('.').unwrap_or((&callee, ""));
            if self
                .f
                .imports
                .get(head)
                .is_some_and(|path| join(path, suffix) == "dataclasses.field")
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
        }
        let class = &self.f.units[self.scope].name;
        self.f
            .constructor_fields
            .entry(class.clone())
            .or_default()
            .push(field);
        default
    }

    /// Record type bindings, claims, aliases, callback tables, and transfer
    /// evidence from an assignment or annotated declaration.
    ///
    /// Handles several special Python patterns:
    /// - Tuple targets delegate to [`Self::unpack`].
    /// - `self.<field>` writes bind under the enclosing scope's parent (the
    ///   class when inside a method) with `cross_scope = true` so other methods
    ///   can see the field while the RHS still resolves in the assigning method.
    /// - Module-level `dict` literals whose values are names or attributes are
    ///   indexed in `self.f.callback_tables` for dispatch lookup.
    /// - `TypeVar(...)` / `typing.TypeVar(...)` records `bound=` (or `"?"`) in
    ///   `self.f.type_bounds` and returns early.
    /// - Unannotated `cast(T, x)` / `typing.cast(T, x)` records the claimed type
    ///   in `self.f.types` and `self.f.claims` and returns early.
    /// - Annotated assignments record the annotation, delegate decorated-class
    ///   fields to [`Self::constructor_field`], and emit `SiteKind::Assign` +
    ///   `claims` when an initial value exists.
    /// - Value bindings are stored for unannotated targets and also for
    ///   annotated calls whose callee ends with an uppercase name (so
    ///   `x: Base = Concrete()` retains `Concrete()` to narrow `x` beyond
    ///   `Base`). Primitive literals map directly to `builtins.*`/`None` so
    ///   literal edits do not churn deferred expressions.
    /// - Module- and class-level `Name`/`Attribute` assignments record
    ///   `value_aliases`, and non-literal subscripts (e.g. `Alias = list[int]`,
    ///   excluding string/number/bytes keys) record `type_aliases`.
    ///
    /// Args:
    /// - `t`: Assignment target (bare name, `self.attr`, tuple, or other expression).
    /// - `annotation`: Written type annotation, if present.
    /// - `value`: Assigned right-hand side expression, if present.
    fn assign(&mut self, t: &Expr, annotation: Option<&Expr>, value: Option<&Expr>) {
        let dest = self.src(t);
        if matches!(t, Expr::Tuple(_)) {
            if let Some(v) = value {
                self.unpack(t, self.src(v));
            }
            return;
        }
        let (key, cross_scope) = if let Some(field) = dest.strip_prefix("self.") {
            (
                join(
                    self.f.units[self.scope]
                        .name
                        .rsplit_once('.')
                        .map_or("", |p| p.0),
                    field,
                ),
                true,
            )
        } else if matches!(t, Expr::Name(_)) {
            self.binding_target(dest)
        } else {
            (self.name(dest), false)
        };
        let source = value.map(|e| self.src(e));
        if self.scope == 0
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
            && matches!(self.src(call.func.as_ref()), "TypeVar" | "typing.TypeVar")
        {
            let bound = call
                .arguments
                .keywords
                .iter()
                .find(|k| k.arg.as_ref().is_some_and(|n| n.as_str() == "bound"))
                .map_or("?", |k| self.src(&k.value));
            self.f.type_bounds.insert(key, bound.into());
            return;
        }
        if annotation.is_none()
            && let Some(Expr::Call(call)) = value
            && matches!(self.src(call.func.as_ref()), "cast" | "typing.cast")
            && let Some(ty) = call.arguments.args.first()
        {
            self.f.bind(key.clone(), self.src(ty).into());
            self.f.claims.insert(key, ty.start().to_u32());
            return;
        }
        if let Some(a) = annotation {
            self.f.bind(key.clone(), self.src(a).into());
            let class = &self.f.units[self.scope];
            let initial = if class.kind == "class"
                && !class.decorators.is_empty()
                && matches!(t, Expr::Name(_))
            {
                self.constructor_field(dest, self.src(a), value)
            } else {
                source.map(str::to_owned)
            };
            if let Some(v) = initial {
                self.f.claims.insert(key.clone(), a.start().to_u32());
                self.site(t, SiteKind::Assign, &v, vec![self.src(a).into()]);
            }
        }
        if let Some(v) = source {
            if annotation.is_none()
                || matches!(value,Some(Expr::Call(call)) if self.src(call.func.as_ref()).rsplit('.').next().is_some_and(|s|s.starts_with(char::is_uppercase)))
            {
                // Map primitive literals directly to builtin types so editing
                // `0` to `1` does not change deferred binding strings.
                let literal = match value {
                    Some(Expr::NumberLiteral(n)) => Some(match n.value {
                        ast::Number::Int(_) => "builtins.int",
                        ast::Number::Float(_) => "builtins.float",
                        ast::Number::Complex { .. } => "builtins.complex",
                    }),
                    Some(Expr::StringLiteral(_) | Expr::FString(_)) => Some("builtins.str"),
                    Some(Expr::BytesLiteral(_)) => Some("builtins.bytes"),
                    Some(Expr::BooleanLiteral(_)) => Some("builtins.bool"),
                    Some(Expr::NoneLiteral(_)) => Some("None"),
                    _ => None,
                };
                // Tag cross-scope bindings (fields, global, nonlocal) with the
                // assigning scope so RHS locals resolve in the right place.
                let source = if let Some(ty) = literal {
                    ty.to_owned()
                } else if cross_scope {
                    format!("={}\0{v}", self.f.scope_name(self.lexical()))
                } else {
                    format!("={v}")
                };
                self.f.bind(key.clone(), source);
            }
            if matches!(self.f.units[self.scope].kind, "module" | "class") {
                if matches!(value, Some(Expr::Name(_) | Expr::Attribute(_))) {
                    self.f.alias_value(key, v.into());
                } else if let Some(Expr::Subscript(sub)) = value
                    && matches!(sub.value.as_ref(), Expr::Name(_) | Expr::Attribute(_))
                    && !matches!(
                        sub.slice.as_ref(),
                        Expr::StringLiteral(_) | Expr::NumberLiteral(_) | Expr::BytesLiteral(_)
                    )
                {
                    // Distinguish generic type aliases (`Items = list[int]`) from
                    // constant indexing (`X = TABLE["k"]` or `ITEMS[0]`).
                    self.f.type_aliases.insert(key, v.into());
                }
            }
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
                self.type_params(&name, c.type_params.as_deref());
                let mut decorators: Vec<String> = vec![];
                for d in &c.decorator_list {
                    self.visit_decorator(d);
                    let decorator = match &d.expression {
                        Expr::Call(call) => {
                            let fun = self.src(call.func.as_ref());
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
                                    .insert((name.clone(), fun.into()), options);
                            }
                            fun
                        }
                        expr => self.src(expr),
                    };
                    decorators.push(decorator.into());
                }
                let bases = if let Some(a) = &c.arguments {
                    self.visit_arguments(a);
                    a.args.iter().map(|e| self.src(e).to_string()).collect()
                } else {
                    vec![]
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
                        ..Default::default()
                    },
                    &c.body,
                );
                return;
            }
            Stmt::FunctionDef(d) => {
                let mut kind = if self.f.units[self.scope].kind == "class" {
                    "method"
                } else {
                    "function"
                };
                let mut decorators: Vec<String> = vec![];
                let mut overload = false;
                for dec in &d.decorator_list {
                    self.visit_decorator(dec);
                    let raw = self.src(&dec.expression);
                    let decorator = raw.split('(').next().unwrap_or(raw).trim();
                    match decorator.rsplit('.').next().unwrap_or("") {
                        "property" | "getter" => kind = "get",
                        "setter" => kind = "set",
                        "deleter" => kind = "delete",
                        "overload" => overload = true,
                        _ => {}
                    }
                    decorators.push(decorator.into());
                }
                if matches!(d.name.as_str(), "__getattr__" | "__getattribute__") && kind == "method"
                {
                    self.f.dynamic.insert(self.f.units[self.scope].name.clone());
                }
                let name = self.name(d.name.as_str());
                self.type_params(&name, d.type_params.as_deref());
                let mut params = vec![];
                for p in d.parameters.iter() {
                    if let Some(e) = p.default() {
                        // A default is supplied in the defining scope, even if
                        // nobody in this view calls the function explicitly.
                        if let Some(a) = p.annotation() {
                            self.site(e, SiteKind::Assign, self.src(e), vec![self.src(a).into()]);
                        }
                        self.visit_expr(e);
                    }
                    let n = p.name().as_str();
                    let ty = if matches!(n, "self" | "cls")
                        && self.f.units[self.scope].kind == "class"
                    {
                        self.f.units[self.scope].name.clone()
                    } else if let Some(a) = p.annotation() {
                        self.src(a).to_string()
                    } else {
                        self.f.lint.push((
                            p.start().to_u32(),
                            LintKind::Boundary,
                            format!("missing annotation for {n}"),
                        ));
                        "?".into()
                    };
                    params.push((n.to_string(), ty.clone()));
                }
                let is_static = decorators
                    .iter()
                    .any(|dec| dec.rsplit('.').next() == Some("staticmethod"));
                let skip_receiver =
                    usize::from(matches!(kind, "method" | "get" | "set" | "delete") && !is_static);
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
                let shape_ok = decorators.iter().all(|dec| {
                    matches!(
                        dec.rsplit('.').next().unwrap_or(""),
                        "staticmethod"
                            | "classmethod"
                            | "property"
                            | "abstractmethod"
                            | "override"
                            | "overload"
                            | "lru_cache"
                            | "cache"
                    )
                });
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
                self.enter(
                    s,
                    Unit {
                        name,
                        kind,
                        returns,
                        convention: if kind == "method" {
                            convention(d.name.as_str())
                        } else {
                            None
                        },
                        params,
                        bound_arity,
                        call_shape,
                        decorators,
                        overload,
                        ..Default::default()
                    },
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
                    self.src(a.value.as_ref())
                } else {
                    "?"
                };
                self.f.type_aliases.insert(name, ty.into());
                return;
            }
            Stmt::Assign(a) => {
                for t in &a.targets {
                    self.assign(t, None, Some(&a.value))
                }
            }
            Stmt::AugAssign(a) => {
                // The in-place operation reads the old value before writing it back.
                if let Expr::Attribute(attr) = a.target.as_ref() {
                    self.site(attr, SiteKind::Read, &self.access(&a.target), vec![]);
                }
            }
            Stmt::AnnAssign(a) => {
                self.assign(&a.target, Some(&a.annotation), a.value.as_deref());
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
                    &format!("{}#{projection}", self.src(a.iter.as_ref())),
                );
            }
            Stmt::Match(m) => {
                let subject = self.src(m.subject.as_ref());
                for case in &m.cases {
                    let pattern = match &case.pattern {
                        ast::Pattern::MatchAs(a) => a.pattern.as_deref().unwrap_or(&case.pattern),
                        p => p,
                    };
                    if let ast::Pattern::MatchClass(class) = pattern {
                        let class = self.src(class.cls.as_ref());
                        self.f.guard(self.owner, subject, class);
                        if let ast::Pattern::MatchAs(a) = &case.pattern
                            && let Some(name) = &a.name
                        {
                            self.f.bind(self.name(name.as_str()), class.into());
                        }
                    }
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
                    let name = self.src(&item.context_expr);
                    for m in if w.is_async {
                        ["__aenter__", "__aexit__"]
                    } else {
                        ["__enter__", "__exit__"]
                    } {
                        self.site(item, SiteKind::Implicit, &join(name, m), vec![]);
                    }
                    if let Some(t) = &item.optional_vars {
                        let enter = if w.is_async {
                            "__aenter__"
                        } else {
                            "__enter__"
                        };
                        self.unpack(t, &format!("{name}.{enter}()"));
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
    /// `SiteKind::Decorate`. Decorator factories such as `@retry(times=3)` are
    /// walked as ordinary expressions so the factory call and its arguments are
    /// indexed (without emitting a separate `Decorate` site).
    ///
    /// Args:
    /// - `d`: Decorator evaluated in the enclosing owner and scope.
    fn visit_decorator(&mut self, d: &'a ast::Decorator) {
        if matches!(d.expression, Expr::Name(_) | Expr::Attribute(_)) {
            self.site(d, SiteKind::Decorate, &self.access(&d.expression), vec![]);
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
        self.unpack(&c.target, &format!("{}#{projection}", self.src(&c.iter)));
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
    ///   `SiteKind::Lookup` when the second positional argument is a dot-free
    ///   string literal, or `LintKind::DynamicLookup` otherwise unless the first
    ///   positional argument is a string literal.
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
                let outer = self.local;
                let prefix = self.name("");
                self.local = Some(self.f.local_scope(&prefix));
                visitor::walk_expr(self, e);
                self.local = outer;
                return;
            }
            Expr::Lambda(lambda) => {
                if let Some(params) = &lambda.parameters {
                    for p in params.iter() {
                        if let Some(value) = p.default() {
                            self.visit_expr(value);
                        }
                    }
                }
                let outer = self.local;
                let prefix = self.name("");
                self.local = Some(self.f.local_scope(&prefix));
                if let Some(params) = &lambda.parameters {
                    for p in params.iter() {
                        self.f.bind(self.name(p.name().as_str()), "?".into());
                    }
                }
                self.visit_expr(&lambda.body);
                self.local = outer;
                return;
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
                if fun == "isinstance"
                    && let [value, ty] = c.arguments.args.as_slice()
                {
                    let subject = self.src(value);
                    if let Expr::Tuple(tuple) = ty {
                        for item in &tuple.elts {
                            self.f.guard(self.owner, subject, self.src(item));
                        }
                    } else {
                        self.f.guard(self.owner, subject, self.src(ty));
                    }
                }
                if matches!(
                    fun.rsplit('.').next(),
                    Some("getattr" | "setattr" | "hasattr" | "delattr")
                ) || fun.ends_with("patch.object")
                {
                    if let Some(Expr::StringLiteral(l)) = c.arguments.args.get(1) {
                        if !l.value.to_str().contains('.') {
                            self.site(l, SiteKind::Lookup, l.value.to_str(), vec![]);
                        }
                    } else if !matches!(c.arguments.args.first(), Some(Expr::StringLiteral(_))) {
                        self.f.lint.push((
                            e.start().to_u32(),
                            LintKind::DynamicLookup,
                            "computed attribute name".into(),
                        ));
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
                &join(self.src(a.value.as_ref()), "__await__"),
                vec![],
            ),
            _ => {}
        }
        visitor::walk_expr(self, e)
    }
}
