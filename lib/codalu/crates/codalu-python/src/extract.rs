//! Extract Python facts without executing imports or evaluating annotations.
use codalu_core::{Facts, Scope, Unit, join};
use ruff_python_ast::{
    self as ast, Expr, ExprContext, Stmt,
    visitor::{self, Visitor},
};
use ruff_python_parser::{ParseOptions, parse_unchecked};
use ruff_text_size::Ranged;

/// Methods for which Python defines a common contract. An unfamiliar dunder
/// still gets ordinary call sites, as do context managers and callable objects.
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

/// Parse a decoded module. On syntax errors return current word hits and a coverage gap.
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
    };
    if let ast::Mod::Module(m) = parsed.syntax() {
        v.body(&m.body);
    }
    v.f.finish(text)
}

struct Collector<'s> {
    text: &'s str,
    f: Facts,
    scope: usize,
    owner: usize,
    local: Option<Scope>,
}

impl<'s> Collector<'s> {
    /// Slice a node in decoded source coordinates.
    fn src(&self, node: &impl Ranged) -> &'s str {
        &self.text[node.range()]
    }
    fn lexical(&self) -> Scope {
        self.local.unwrap_or(Scope::Unit(self.scope as u32))
    }
    fn name(&self, n: &str) -> String {
        join(self.f.scope_name(self.lexical()), n)
    }
    fn site(&mut self, e: &impl Ranged, k: &'static str, name: &str, args: Vec<String>) {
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
    /// Keep docstrings out of the executable word search.
    fn body(&mut self, body: &[Stmt]) {
        let mut start = 0;
        if let Some(Stmt::Expr(e)) = body.first()
            && let Expr::StringLiteral(s) = e.value.as_ref()
        {
            self.f.units[self.scope].doc = s.value.to_str().into();
            start = 1;
        }
        self.visit_body(&body[start..]);
    }
    /// Defaults, decorators and class bodies execute in the surrounding runtime owner.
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
        self.body(body);
        (self.scope, self.owner) = parent;
    }
    /// Python 3.12 generic syntax declares type variables in the definition's scope.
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

    /// Assign tuple elements without confusing the iterable with its element type.
    fn unpack(&mut self, dest: &Expr, value: &str) {
        match dest {
            Expr::Tuple(t) => {
                for (i, el) in t.elts.iter().enumerate() {
                    self.unpack(el, &format!("{value}#{i}"));
                }
            }
            Expr::Name(_) => self.f.bind(self.name(self.src(dest)), format!("={value}")),
            _ => {}
        }
    }

    /// A receiver is a use of the value, but calling x.draw() doesn't select x.
    fn receiver(&mut self, e: &Expr) {
        if matches!(e, Expr::Name(_)) {
            self.site(e, "receiver", self.src(e), vec![]);
        } else {
            self.visit_expr(e);
        }
    }
    /// Bind a local or instance field to an expression in the assigning scope.
    fn assign(&mut self, t: &Expr, annotation: Option<&Expr>, value: Option<&Expr>) {
        let dest = self.src(t);
        if matches!(t, Expr::Tuple(_)) {
            if let Some(v) = value {
                self.unpack(t, self.src(v));
            }
            return;
        }
        let key = if let Some(field) = dest.strip_prefix("self.") {
            join(
                self.f.units[self.scope]
                    .name
                    .rsplit_once('.')
                    .map_or("", |p| p.0),
                field,
            )
        } else {
            self.name(dest)
        };
        let source = value.map(|e| self.src(e));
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
            if let Some(v) = source {
                self.f.claims.insert(key.clone(), a.start().to_u32());
                self.site(t, "assign", v, vec![self.src(a).into()]);
            }
        }
        if let Some(v) = source {
            if annotation.is_none()
                && (!matches!(t, Expr::Name(_)) || self.f.types.contains_key(&key))
            {
                self.site(t, "store", v, vec![dest.into()]);
            }
            if annotation.is_none()
                || matches!(value,Some(Expr::Call(call)) if self.src(call.func.as_ref()).rsplit('.').next().is_some_and(|s|s.starts_with(char::is_uppercase)))
            {
                // Resolve a field's initializer where its local parameters are visible.
                let source = if dest.starts_with("self.") {
                    format!("={}\0{v}", self.f.units[self.scope].name)
                } else {
                    format!("={v}")
                };
                self.f.bind(key.clone(), source);
            }
            if matches!(value, Some(Expr::Name(_) | Expr::Attribute(_)))
                && matches!(self.f.units[self.scope].kind, "module" | "class")
            {
                self.f.value_aliases.insert(key, v.into());
            }
        }
    }
}
impl<'a> Visitor<'a> for Collector<'_> {
    fn visit_annotation(&mut self, _: &'a Expr) {}
    fn visit_stmt(&mut self, s: &'a Stmt) {
        match s {
            Stmt::ClassDef(c) => {
                self.type_params(&self.name(c.name.as_str()), c.type_params.as_deref());
                for d in &c.decorator_list {
                    self.visit_decorator(d);
                }
                let bases = if let Some(a) = &c.arguments {
                    self.visit_arguments(a);
                    a.args.iter().map(|e| self.src(e).to_string()).collect()
                } else {
                    vec![]
                };
                self.enter(
                    s,
                    Unit {
                        name: self.name(c.name.as_str()),
                        kind: "class",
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
                let mut decorators = vec![];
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
                        self.f
                            .lint
                            .push((p.start().to_u32(), format!("missing annotation for {n}")));
                        "?".into()
                    };
                    params.push((n.to_string(), ty.clone()));
                }
                if d.returns.is_none() {
                    self.f.lint.push((
                        d.name.start().to_u32(),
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
                            "alias"
                        } else {
                            "import"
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
                    self.site(a, "import", a.name.as_str(), vec![]);
                }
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
                    self.site(attr, "read", self.src(attr), vec![]);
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
            Stmt::For(a) => self.unpack(&a.target, &format!("{}#0", self.src(a.iter.as_ref()))),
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
                        self.site(v.as_ref(), "return", self.src(v.as_ref()), vec![ret]);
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
                        self.site(item, "implicit", &join(name, m), vec![]);
                    }
                    if let Some(t) = &item.optional_vars {
                        self.f.bind(
                            self.name(self.src(t.as_ref())),
                            format!(
                                "={name}.{}()",
                                if w.is_async {
                                    "__aenter__"
                                } else {
                                    "__enter__"
                                }
                            ),
                        );
                    }
                }
            }
            _ => {}
        }
        visitor::walk_stmt(self, s);
    }
    fn visit_decorator(&mut self, d: &'a ast::Decorator) {
        if matches!(d.expression, Expr::Name(_) | Expr::Attribute(_)) {
            self.site(d, "decorate", self.src(&d.expression), vec![]);
        } else {
            self.visit_expr(&d.expression);
        }
    }
    fn visit_comprehension(&mut self, c: &'a ast::Comprehension) {
        self.unpack(&c.target, &format!("{}#0", self.src(&c.iter)));
        visitor::walk_comprehension(self, c)
    }
    fn visit_except_handler(&mut self, h: &'a ast::ExceptHandler) {
        let ast::ExceptHandler::ExceptHandler(x) = h;
        if let (Some(n), Some(ty)) = (&x.name, &x.type_) {
            self.f
                .bind(self.name(n.as_str()), self.src(ty.as_ref()).into());
        }
        visitor::walk_except_handler(self, h)
    }
    fn visit_expr(&mut self, e: &'a Expr) {
        let text = self.src(e);
        match e {
            Expr::ListComp(_) | Expr::SetComp(_) | Expr::DictComp(_) | Expr::Generator(_) => {
                let outer = self.local;
                let prefix = self.name("");
                self.local = Some(self.f.local_scope(&prefix, e.start().to_u32()));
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
                self.local = Some(self.f.local_scope(&prefix, lambda.start().to_u32()));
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
                let fun = self.src(c.func.as_ref());
                let args = c
                    .arguments
                    .args
                    .iter()
                    .map(|x| self.src(x).into())
                    .chain(c.arguments.keywords.iter().map(|k| self.src(k).into()))
                    .collect();
                self.site(e, "call", fun, args);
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
                            self.site(l, "lookup", l.value.to_str(), vec![]);
                        }
                    } else if !matches!(c.arguments.args.first(), Some(Expr::StringLiteral(_))) {
                        self.f
                            .lint
                            .push((e.start().to_u32(), "computed attribute name".into()));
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
                    ExprContext::Store => "write",
                    ExprContext::Del => "delete",
                    _ => "read",
                };
                self.site(e, kind, text, vec![]);
                self.receiver(&a.value);
                return;
            }
            Expr::Name(n) if n.ctx == ExprContext::Load => self.site(e, "reference", text, vec![]),
            Expr::StringLiteral(l)
                if l.value.to_str().contains('.')
                    && !l.value.to_str().contains(char::is_whitespace) =>
            {
                self.site(
                    e,
                    "name_in_text",
                    &l.value.to_str().replace(':', "."),
                    vec![],
                )
            }
            Expr::Await(a) => self.site(
                e,
                "implicit",
                &join(self.src(a.value.as_ref()), "__await__"),
                vec![],
            ),
            _ => {}
        }
        visitor::walk_expr(self, e)
    }
}
