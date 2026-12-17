//! Extract Python review units and uses from a single decoded file.
//!
//! The owner answers “whose behavior can change?” while the lexical scope
//! answers “which name does this expression mean?” In a class body, the
//! module can own a call that looks up a class variable. In a lambda, the
//! enclosing function owns the call even when a parameter shadows its name.
//!
//! Keep imports and uncertain expressions as spellings. Resolving them needs
//! the rest of the checkout and may give different answers after an edit.

use codalu_core::{CallShape, ConstructorField, Facts, LintKind, Scope, SiteKind, Unit, join};
use ruff_python_ast::{
    self as ast, Expr, ExprContext, Stmt,
    visitor::{self, Visitor},
};
use ruff_python_parser::{ParseOptions, parse_unchecked};
use ruff_text_size::Ranged;
use std::collections::BTreeSet;

/// Recognize operations whose language-wide contract replaces per-call review.
/// Context managers, attribute hooks and functors still need individual uses.
///
/// Args:
/// - `name`: Unqualified method name, including any double underscores.
///
/// Returns:
/// Convention ID for a recognized operation, otherwise `None`.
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

/// Identify declarations, potential uses and type evidence without importing the
/// module. A syntax failure must never justify excluding a caller.
///
/// Args:
/// - `text`: Decoded source with byte length representable by `u32`.
/// - `stub`: True for Python stub grammar.
///
/// Returns:
/// File-local facts, or a gap and word hits for the current broken buffer.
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

/// Collect `global` and `nonlocal` declarations belonging to the current
/// Python block without descending into nested classes or functions.
///
/// Args:
/// - `stmts`: Statements in the current block or control-flow suite.
/// - `globals`: Accumulator for names declared `global` in this scope.
/// - `nonlocals`: Accumulator for names declared `nonlocal` in this scope.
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

/// One file's declaration, execution and expression contexts. Visiting a
/// nested definition must restore the enclosing contexts before the next
/// statement. Nothing here evaluates Python or reads imported modules.
struct Collector<'s> {
    text: &'s str,
    f: Facts,
    scope: usize,
    owner: usize,
    local: Option<Scope>,
    scope_stack: Vec<usize>,
    global_vars: Vec<BTreeSet<String>>,
    nonlocal_vars: Vec<BTreeSet<String>>,
}

impl<'s> Collector<'s> {
    /// Recover an expression's exact source spelling for later lookup.
    ///
    /// Args:
    /// - `node`: Node parsed from this buffer. An invalid range can panic.
    ///
    /// Returns:
    /// The corresponding slice of decoded text.
    fn src(&self, node: &impl Ranged) -> &'s str {
        &self.text[node.range()]
    }
    /// Build a lookup spelling from the parsed member names. Whitespace,
    /// comments and line continuations after a dot have no part in the name.
    ///
    /// Args:
    /// - `expr`: Attribute chain or the expression at its root.
    ///
    /// Returns:
    /// Dotted names with the original text for a non-attribute receiver.
    fn access(&self, expr: &Expr) -> String {
        match expr {
            Expr::Attribute(a) => join(&self.access(&a.value), a.attr.as_str()),
            _ => self.src(expr).to_owned(),
        }
    }
    /// Determine which names are visible at the current expression.
    ///
    /// Returns:
    /// The innermost lambda or comprehension scope, otherwise the current declaration.
    fn lexical(&self) -> Scope {
        self.local.unwrap_or(Scope::Unit(self.scope as u32))
    }
    /// Build the lookup key for a local binding.
    ///
    /// Args:
    /// - `n`: Bare name, empty to request the current scope's prefix.
    ///
    /// Returns:
    /// File-local name including the current lexical parents.
    fn name(&self, n: &str) -> String {
        join(self.f.scope_name(self.lexical()), n)
    }
    /// Resolve where an assignment to a bare name stores its binding, honoring
    /// `global` and `nonlocal` declarations in the enclosing block.
    ///
    /// Args:
    /// - `bare`: Unqualified target identifier.
    ///
    /// Returns:
    /// Pair of the target binding key and whether it writes across scopes
    /// (requiring the RHS to remember the current lexical scope).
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
    /// Attribute a use to the unit whose execution can trigger it, retaining
    /// the separate lexical scope needed for resolution.
    ///
    /// Args:
    /// - `e`: Syntax node that supplies the evidence range.
    /// - `k`: Operation such as `call`, `read` or `implicit`.
    /// - `name`: Spelling to resolve, including any implied protocol method.
    /// - `args`: Written arguments, or the type or destination of a hand-over.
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
    /// Attach a leading docstring to its declaration. Process the remaining
    /// statements as code so dotted names in documentation don't become uses.
    ///
    /// Args:
    /// - `body`: Statements forming a module, class or function body.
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
    /// Scan a slice of source text for inline `# codalu: implements Proto1, Proto2`
    /// directives attached to a class header or the comment block right above it.
    ///
    /// Args:
    /// - `class`: File-local class name receiving any declared bindings.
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
    /// Record a declaration and index its body. Function bodies own their
    /// uses. A class body runs as part of the enclosing unit but sees its
    /// own class namespace. Restore both contexts for the next statement.
    ///
    /// Args:
    /// - `stmt`: Full declaration, including header and body.
    /// - `unit`: Provisional unit with local name, kind and type evidence.
    /// - `body`: Suite supplying the optional docstring and nested declarations.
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
            // Define the parameters under the final accessor/overload identity.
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
    /// Record upper bounds of inline type variables. Unbounded parameters
    /// remain unknown and variadic parameters are skipped.
    ///
    /// Args:
    /// - `name`: Local name of the generic declaration.
    /// - `params`: Its type parameter list, if present.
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

    /// Track which value or element supplies a local name during destructuring.
    /// Preserve tuple positions recursively and skip unsupported targets.
    ///
    /// Args:
    /// - `dest`: Target expression, possibly a nested tuple.
    /// - `value`: Expression to resolve later, including any element projection.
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

    /// Preserve uses inside a receiver without counting a simple receiver as a
    /// separate choice of implementation.
    ///
    /// Args:
    /// - `e`: Base expression before a member access.
    fn receiver(&mut self, e: &Expr) {
        if matches!(e, Expr::Name(_)) {
            self.site(e, SiteKind::Receiver, self.src(e), vec![]);
        } else {
            self.visit_expr(e);
        }
    }
    /// Remember an annotated field for a possible dataclass initializer.
    /// Preserve declaration order and explicit constructor options. A
    /// dataclasses.field call describes the default, not the stored value.
    ///
    /// Args:
    /// - `name`: Simple field name in a decorated class.
    /// - `annotation`: Field annotation as written in this file.
    /// - `value`: Initializer expression, if one was supplied.
    ///
    /// Returns:
    /// Default value expression for transfer analysis. A factory contributes
    /// the result of calling it without arguments. No default yields None.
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

    /// Associate a binding with the evidence available at assignment time.
    /// Keep fields assigned through `self` visible to other methods and retain
    /// the original scope for resolving their values. Record explicit claims
    /// and possible transfers separately from ordinary expression uses.
    ///
    /// Args:
    /// - `t`: Assignment target, possibly a field or tuple.
    /// - `annotation`: Written type, absent for an unannotated binding.
    /// - `value`: Assigned expression, absent for a declaration without a value.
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
                // A literal has the same type after a change from 0 to 1.
                // Don't keep its spelling in a deferred binding.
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
                // Resolve a field or global/nonlocal initializer where its local parameters are visible.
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
                    self.f.type_aliases.insert(key, v.into());
                }
            }
        }
    }
}
impl<'a> Visitor<'a> for Collector<'_> {
    /// Keep annotations out of ordinary runtime use sites. Declaration handlers
    /// collect the type information needed for lookup.
    ///
    /// Args:
    /// - `_annotation`: Annotation expression, deliberately skipped during the expression walk.
    fn visit_annotation(&mut self, _annotation: &'a Expr) {}
    /// Collect declarations and binding evidence while attributing uses to the
    /// unit that executes them. For example, defaults and decorators belong
    /// to the defining context, while a return belongs to the function.
    /// A `with` statement can invoke both entry and exit methods.
    ///
    /// Args:
    /// - `s`: Statement in the current lexical and review context.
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
                let skip_receiver = usize::from(kind == "method" && !is_static);
                // Python passes the instance implicitly for a plain bound
                // method. A wrapper can accept a different argument list.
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
    /// Keep simple decorators visible as implicit calls. A decorator factory
    /// also contributes the calls and arguments used to construct it.
    ///
    /// Args:
    /// - `d`: Decorator evaluated in the defining context.
    fn visit_decorator(&mut self, d: &'a ast::Decorator) {
        if matches!(d.expression, Expr::Name(_) | Expr::Attribute(_)) {
            self.site(d, SiteKind::Decorate, &self.access(&d.expression), vec![]);
        } else {
            self.visit_expr(&d.expression);
        }
    }
    /// Relate the iteration target to an element of its source so uses in the
    /// comprehension can inherit the element type.
    ///
    /// Args:
    /// - `c`: A generator clause in the enclosing comprehension's local scope.
    fn visit_comprehension(&mut self, c: &'a ast::Comprehension) {
        let projection = if c.is_async { "aiter" } else { "iter" };
        self.unpack(&c.target, &format!("{}#{projection}", self.src(&c.iter)));
        visitor::walk_comprehension(self, c)
    }
    /// Make a named exception's written type available when resolving calls in
    /// the handler. This evidence is scoped to the enclosing unit.
    ///
    /// Args:
    /// - `h`: Exception clause with optional exception type and binding.
    fn visit_except_handler(&mut self, h: &'a ast::ExceptHandler) {
        let ast::ExceptHandler::ExceptHandler(x) = h;
        if let (Some(n), Some(ty)) = (&x.name, &x.type_) {
            self.f
                .bind(self.name(n.as_str()), self.src(ty.as_ref()).into());
        }
        visitor::walk_except_handler(self, h)
    }
    /// Record candidate calls, references and attribute operations, including
    /// implicit awaiting and literal reflective lookups. Preserve nested uses,
    /// but avoid double-counting a callee as a bare reference. Lambda parameters
    /// and comprehension targets mustn't shadow siblings outside the expression.
    ///
    /// Args:
    /// - `e`: Expression in the current lexical scope and review unit.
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
