//! Read Rust source without invoking Cargo or executing project code.
//!
//! Use [module] for a path relative to one crate, then [extract] for that
//! file's UTF-8 contents. A trait and a struct both appear as classes in the
//! shared index. An explicit `impl Trait for Type` adds a base to a matching
//! type definition in the same file, even when the impl comes first.
//!
//! We parse each file independently. We don't expand macros, evaluate
//! `cfg`, infer the crate graph or check whether the program compiles.
//! Use one project root per crate. A parse error leaves word hits and a
//! coverage gap for the current text.

use codalu_core::{Access, Facts, Scope, Unit, join};
use proc_macro2::Span;
use std::collections::BTreeMap;
use syn::{
    self as ast, Expr, Pat, Type,
    spanned::Spanned,
    visit::{self, Visit},
};

/// Derive a dotted module ID from a slash-separated path. Remove a leading
/// `src/` and the `.rs` suffix. Root `lib`, `main` and `mod` map to `crate`.
/// Both `a/mod.rs` and `a.rs` map to `crate.a`. No file lookup occurs.
pub fn module(path: &str) -> String {
    let stem = path.strip_suffix(".rs").unwrap_or(path);
    let stem = stem.strip_prefix("src/").unwrap_or(stem);
    if matches!(stem, "lib" | "main" | "mod") {
        return "crate".into();
    }
    join(
        "crate",
        &stem.strip_suffix("/mod").unwrap_or(stem).replace('/', "."),
    )
}

/// Parse a complete file and count its top-level items. On failure return
/// the parser's one-based line number and message.
pub fn check(source: &str) -> Result<usize, (u32, String)> {
    syn::parse_file(source)
        .map(|file| file.items.len())
        .map_err(|e| (e.span().start().line as u32, e.to_string()))
}

/// Build review units, scoped names, types and use sites for one buffer.
/// The buffer must fit in 32-bit byte offsets. On syntax failure return
/// [`Facts::broken`] with the parser's message.
pub fn extract(source: &str) -> Facts {
    let file = match syn::parse_file(source) {
        Ok(f) => f,
        Err(e) => return Facts::broken(source, e.to_string()),
    };
    let mut c = Collector {
        source,
        f: Facts::new(source),
        owner: 0,
        scope: Scope::Unit(0),
        module: String::new(),
        class: String::new(),
        contract: None,
        bases: BTreeMap::new(),
    };
    c.visit_file(&file);
    for u in &mut c.f.units {
        if u.kind == "class"
            && let Some(mut parents) = c.bases.remove(&u.name)
        {
            u.bases.append(&mut parents);
        }
    }
    c.f.finish(source)
}

/// State for one traversal. `owner` identifies the review unit, while
/// `scope` may also name a closure or loop. `class` and `contract` apply only
/// inside a trait or impl. Keep pending bases until every type has been seen.
struct Collector<'s> {
    source: &'s str,
    f: Facts,
    owner: usize,
    scope: Scope,
    module: String,
    class: String,
    contract: Option<String>,
    bases: BTreeMap<String, Vec<String>>,
}

/// Join literal `doc` attributes in order, trimming each line's outer
/// whitespace. Ignore other attributes and unevaluated expressions.
fn docs(attrs: &[ast::Attribute]) -> String {
    attrs
        .iter()
        .filter_map(|a| {
            if a.path().is_ident("doc")
                && let ast::Meta::NameValue(n) = &a.meta
                && let Expr::Lit(l) = &n.value
                && let ast::Lit::Str(s) = &l.lit
            {
                return Some(s.value().trim().to_string());
            }
            None
        })
        .collect::<Vec<_>>()
        .join("\n")
}

/// Use the identifier's spelling without the raw-identifier prefix `r#`.
fn id(name: &ast::Ident) -> String {
    name.to_string().trim_start_matches("r#").to_owned()
}
/// Join path identifiers with dots, dropping leading separators, generic
/// arguments and qualified-self information.
fn path_name(p: &ast::Path) -> String {
    p.segments
        .iter()
        .map(|s| id(&s.ident))
        .collect::<Vec<_>>()
        .join(".")
}

/// Normalize selected trait spellings to their standard-library names.
/// Unrecognized names return `None`. A local trait with the same spelling
/// can be mistaken for a standard one because imports aren't linked here.
fn standard_trait(name: &str) -> Option<&'static str> {
    Some(
        match name.trim_start_matches("core.").trim_start_matches("std.") {
            "Iterator" | "iter.Iterator" => "std.iter.Iterator",
            "IntoIterator" | "iter.IntoIterator" => "std.iter.IntoIterator",
            "Drop" | "ops.Drop" => "std.ops.Drop",
            "Clone" | "clone.Clone" => "std.clone.Clone",
            "From" | "convert.From" => "std.convert.From",
            "Into" | "convert.Into" => "std.convert.Into",
            "Default" | "default.Default" => "std.default.Default",
            "PartialEq" | "cmp.PartialEq" => "std.cmp.PartialEq",
            "Ord" | "cmp.Ord" => "std.cmp.Ord",
            "PartialOrd" | "cmp.PartialOrd" => "std.cmp.PartialOrd",
            "fmt.Display" => "std.fmt.Display",
            "fmt.Debug" => "std.fmt.Debug",
            "ops.Index" => "std.ops.Index",
            "ops.IndexMut" => "std.ops.IndexMut",
            "ops.Deref" => "std.ops.Deref",
            "ops.DerefMut" => "std.ops.DerefMut",
            "hash.Hash" => "std.hash.Hash",
            _ => return None,
        },
    )
}

impl<'s> Collector<'s> {
    /// Borrow the exact source bytes of a parsed span. The span must belong
    /// to this buffer or slicing can panic.
    fn src(&self, span: Span) -> &'s str {
        &self.source[span.byte_range()]
    }
    /// Qualify a local spelling in the current scope. An empty spelling names the scope itself.
    fn name(&self, n: &str) -> String {
        join(self.f.scope_name(self.scope), n)
    }
    /// Append a site with the current owner and lexical scope. The span and
    /// arguments must describe the same expression in this source buffer.
    fn site(&mut self, span: Span, kind: &'static str, name: &str, args: Vec<String>) {
        let range = span.byte_range();
        self.f.site(
            self.owner,
            range.start as u32,
            range.end as u32,
            kind,
            name,
            args,
        );
        self.f.sites.last_mut().unwrap().scope = self.scope;
    }
    /// Mark the last site as a type or module path when it has a prefix.
    /// Call immediately after recording that site's syntax. A bare name
    /// can still refer to a local value.
    fn qualify(&mut self, path: &ast::Path) {
        if path.segments.len() > 1 {
            self.f
                .sites
                .last_mut()
                .expect("site before its path")
                .access = Access::Path;
        }
    }

    /// Encode a `self` or `super` path relative to the current file. Consume
    /// inline module levels first. Each remaining parent adds one leading dot
    /// beyond the dot that names the file module.
    fn relative(&self, path: &str) -> String {
        let mut tail = path;
        let mut scope = self.module.as_str();
        let mut levels = 1;
        while let Some(rest) = tail.strip_prefix("super.") {
            if scope.is_empty() {
                levels += 1;
            } else {
                scope = scope.rsplit_once('.').map_or("", |p| p.0);
            }
            tail = rest;
        }
        format!(
            "{}{}",
            ".".repeat(levels),
            join(scope, tail.trim_start_matches("self."))
        )
    }
    /// Normalize a parsed path and expand `Self` when the enclosing type is
    /// known. Keep `self` and `super` file-relative for later linking.
    fn path(&self, path: &ast::Path) -> String {
        let name = path_name(path);
        if name == "Self" && !self.class.is_empty() {
            return self.class.clone();
        }
        if let Some(s) = name.strip_prefix("Self.")
            && !self.class.is_empty()
        {
            return join(&self.class, s);
        }
        if name.starts_with("super.") || name.starts_with("self.") {
            return self.relative(&name);
        }
        name
    }

    /// Collect trait paths in declaration order. Lifetimes and other bounds
    /// don't contribute receiver types.
    fn bounds<'a>(&self, bounds: impl IntoIterator<Item = &'a ast::TypeParamBound>) -> Vec<String> {
        bounds
            .into_iter()
            .filter_map(|b| match b {
                ast::TypeParamBound::Trait(t) => Some(self.path(&t.path)),
                _ => None,
            })
            .collect()
    }
    /// Convert a Rust type to the resolver's spelling. Strip references and
    /// common smart pointers, retain collection arguments, and use trait bounds
    /// as candidates. Unsupported syntax yields `?`. This loses ownership,
    /// lifetimes and const arguments.
    fn ty(&self, t: &Type) -> String {
        match t {
            Type::Reference(r) => self.ty(&r.elem),
            Type::Group(g) => self.ty(&g.elem),
            Type::Paren(g) => self.ty(&g.elem),
            Type::Slice(s) => format!("Vec[{}]", self.ty(&s.elem)),
            Type::Array(a) => format!("Vec[{}]", self.ty(&a.elem)),
            Type::Tuple(t) => format!(
                "tuple[{}]",
                t.elems
                    .iter()
                    .map(|t| self.ty(t))
                    .collect::<Vec<_>>()
                    .join(",")
            ),
            Type::TraitObject(t) => self.bounds(&t.bounds).join("|"),
            Type::ImplTrait(t) => self.bounds(&t.bounds).join("|"),
            Type::Path(p) => {
                let base = self.path(&p.path);
                if let Some(seg) = p.path.segments.last()
                    && let ast::PathArguments::AngleBracketed(a) = &seg.arguments
                {
                    let params = a
                        .args
                        .iter()
                        .filter_map(|arg| match arg {
                            ast::GenericArgument::Type(t) => Some(self.ty(t)),
                            _ => None,
                        })
                        .collect::<Vec<_>>();
                    if !params.is_empty() {
                        if matches!(seg.ident.to_string().as_str(), "Box" | "Arc" | "Rc" | "Pin") {
                            return params[0].clone();
                        }
                        return format!("{base}[{}]", params.join(","));
                    }
                }
                base
            }
            _ => "?".into(),
        }
    }
    /// Record type parameters and their trait bounds in the current scope.
    /// An inline parameter without a bound gets `?`. A matching where predicate
    /// replaces the earlier entry.
    fn generics(&mut self, g: &ast::Generics) {
        for p in g.type_params() {
            let bound = self.bounds(&p.bounds).join("|");
            self.f.type_bounds.insert(
                self.name(&id(&p.ident)),
                if bound.is_empty() { "?".into() } else { bound },
            );
        }
        for predicate in g.where_clause.iter().flat_map(|w| &w.predicates) {
            if let ast::WherePredicate::Type(t) = predicate {
                let bound = self.bounds(&t.bounds).join("|");
                self.f
                    .type_bounds
                    .insert(self.name(&self.ty(&t.bounded_ty)), bound);
            }
        }
    }

    /// Append a unit and return its file-local index. Use the whole span for
    /// hashing, and source through byte `end` (exclusive) as its signature.
    /// Known trait implementations also get a language convention. The span
    /// and header boundary must lie in this file or slicing can panic.
    fn declaration(
        &mut self,
        span: Span,
        name: String,
        kind: &'static str,
        attrs: &[ast::Attribute],
        end: usize,
        bases: Vec<String>,
    ) -> usize {
        let range = span.byte_range();
        let signature = self.source[range.start..end].trim().into();
        let convention = if kind == "method" {
            self.contract
                .as_deref()
                .and_then(standard_trait)
                .map(|t| join(t, name.rsplit('.').next().unwrap_or("")))
        } else {
            None
        };
        self.f.define(
            Unit {
                name,
                kind,
                start: range.start as u32,
                end: range.end as u32,
                signature,
                doc: docs(attrs),
                bases,
                convention,
                ..Default::default()
            },
            self.source,
        )
    }
    /// Index a free function or method, including signatures with no body.
    /// Bind parameters and generics in its own scope. While walking the body
    /// keep `Self` as an alias and clear the method context for nested functions.
    /// Restore the enclosing owner, scope and trait information on return.
    fn function(
        &mut self,
        span: Span,
        attrs: &[ast::Attribute],
        sig: &ast::Signature,
        body: Option<&ast::Block>,
    ) {
        let method = !self.class.is_empty();
        let name = if method {
            join(&self.class, &id(&sig.ident))
        } else {
            self.name(&id(&sig.ident))
        };
        let i = self.declaration(
            span,
            name,
            if method { "method" } else { "function" },
            attrs,
            sig.span().byte_range().end,
            vec![],
        );
        let before = (self.scope, self.owner);
        self.owner = i;
        self.scope = Scope::Unit(i as u32);
        self.generics(&sig.generics);
        for param in &sig.inputs {
            let (n, ty) = match param {
                ast::FnArg::Receiver(_) => ("self".to_owned(), self.class.clone()),
                ast::FnArg::Typed(v) => (
                    match v.pat.as_ref() {
                        Pat::Ident(p) => id(&p.ident),
                        other => self.src(other.span()).to_owned(),
                    },
                    self.ty(&v.ty),
                ),
            };
            self.f.bind(self.name(&n), ty.clone());
            self.f.units[i].params.push((n, ty));
        }
        if let ast::ReturnType::Type(_, t) = &sig.output {
            self.f.units[i].returns = self.ty(t);
        }
        let class = std::mem::take(&mut self.class);
        let contract = self.contract.take();
        if let Some(block) = body {
            if method {
                self.f
                    .value_aliases
                    .insert(self.name("Self"), class.clone());
            }
            self.visit_block(block);
        }
        self.class = class;
        self.contract = contract;
        (self.scope, self.owner) = before;
    }

    /// Expand a use tree into scoped imports and source sites. A grouped
    /// `self` imports the parent module under its own name unless renamed.
    /// Treat bare module paths as crate-local except for standard libraries.
    /// Skip wildcard leaves because their names depend on other files.
    fn import(&mut self, prefix: &str, tree: &ast::UseTree) {
        let (mut full, mut local, alias) = match tree {
            ast::UseTree::Path(p) => {
                self.import(&join(prefix, &id(&p.ident)), &p.tree);
                return;
            }
            ast::UseTree::Group(g) => {
                for t in &g.items {
                    self.import(prefix, t);
                }
                return;
            }
            ast::UseTree::Glob(_) => return,
            ast::UseTree::Name(n) => (join(prefix, &id(&n.ident)), id(&n.ident), false),
            ast::UseTree::Rename(n) => (join(prefix, &id(&n.ident)), id(&n.rename), true),
        };
        if let Some(module) = full.strip_suffix(".self") {
            if !alias {
                local = module.rsplit('.').next().unwrap_or(module).to_owned();
            }
            full = module.into();
        }
        let dst = if full.starts_with("super.") || full.starts_with("self.") {
            self.relative(&full)
        } else if !matches!(
            full.split('.').next(),
            Some("crate" | "std" | "core" | "alloc")
        ) {
            join("crate", &full)
        } else {
            full
        };
        self.f.alias(self.name(&local), dst.clone());
        self.site(
            tree.span(),
            if alias { "alias" } else { "import" },
            &dst,
            vec![],
        );
    }

    /// Return a lookup spelling for an expression. Drop borrows and grouping,
    /// model struct literals as construction, and use the stated receiver type
    /// for qualified calls. Otherwise normalize path separators in the source.
    fn value(&self, expr: &Expr) -> String {
        match expr {
            Expr::Reference(r) => self.value(&r.expr),
            Expr::Paren(p) => self.value(&p.expr),
            Expr::Struct(s) => format!("{}()", self.path(&s.path)),
            Expr::Path(p) if p.qself.is_some() => {
                let base = self.ty(&p.qself.as_ref().unwrap().ty);
                join(&base, &id(&p.path.segments.last().unwrap().ident))
            }
            Expr::Path(p) => self.path(&p.path),
            _ => self.src(expr.span()).replace("::", "."),
        }
    }
    /// Bind identifiers to a candidate type or deferred value. An explicit
    /// type takes precedence. Append `#N` for tuple projections, unwrap
    /// reference patterns and skip unsupported destructuring.
    fn bind_pattern(&mut self, pat: &Pat, value: &str) {
        match pat {
            Pat::Ident(p) => self.f.bind(self.name(&id(&p.ident)), value.into()),
            Pat::Reference(p) => self.bind_pattern(&p.pat, value),
            Pat::Type(t) => self.bind_pattern(&t.pat, &self.ty(&t.ty)),
            Pat::Tuple(t) => {
                for (i, p) in t.elems.iter().enumerate() {
                    self.bind_pattern(p, &format!("{value}#{i}"));
                }
            }
            _ => {}
        }
    }
}

impl<'a> Visit<'a> for Collector<'_> {
    /// Index an inline module and visit its items under that name, then restore
    /// the parent. External module declarations leave discovery to the worker.
    fn visit_item_mod(&mut self, x: &ast::ItemMod) {
        let Some((_, items)) = &x.content else {
            return;
        };
        let name = self.name(&id(&x.ident));
        let i = self.declaration(
            x.span(),
            name.clone(),
            "module",
            &x.attrs,
            x.ident.span().byte_range().end,
            vec![],
        );
        let previous = (
            self.owner,
            self.scope,
            std::mem::replace(&mut self.module, name),
        );
        self.owner = i;
        self.scope = Scope::Unit(i as u32);
        for item in items {
            self.visit_item(item);
        }
        (self.owner, self.scope, self.module) = previous;
    }
    /// Record all named leaves of this use tree, including public re-exports.
    fn visit_item_use(&mut self, x: &ast::ItemUse) {
        self.import("", &x.tree);
    }
    /// Bind the alias to the normalized right-hand type in the current scope.
    fn visit_item_type(&mut self, x: &ast::ItemType) {
        self.f
            .value_aliases
            .insert(self.name(&id(&x.ident)), self.ty(&x.ty));
    }
    /// Record a class and bind each field's declared type. Tuple fields use
    /// zero-based numeric names. The declaration includes the fields.
    fn visit_item_struct(&mut self, x: &ast::ItemStruct) {
        let name = self.name(&id(&x.ident));
        self.declaration(
            x.span(),
            name.clone(),
            "class",
            &x.attrs,
            x.span().byte_range().end,
            vec![],
        );
        for (i, field) in x.fields.iter().enumerate() {
            let n = field.ident.as_ref().map_or_else(|| i.to_string(), id);
            self.f.bind(join(&name, &n), self.ty(&field.ty));
        }
    }
    /// Record one class spanning the enum. Variants remain part of its text
    /// and don't get separate units.
    fn visit_item_enum(&mut self, x: &ast::ItemEnum) {
        self.declaration(
            x.span(),
            self.name(&id(&x.ident)),
            "class",
            &x.attrs,
            x.span().byte_range().end,
            vec![],
        );
    }
    /// Record a class with its supertraits as bases, visit its members as
    /// methods where applicable, then restore the enclosing class.
    fn visit_item_trait(&mut self, x: &ast::ItemTrait) {
        let name = self.name(&id(&x.ident));
        let bases = self.bounds(&x.supertraits);
        self.declaration(
            x.span(),
            name.clone(),
            "class",
            &x.attrs,
            x.brace_token.span.open().byte_range().start,
            bases,
        );
        let old = std::mem::replace(&mut self.class, name);
        for item in &x.items {
            self.visit_trait_item(item);
        }
        self.class = old;
    }
    /// For a path-shaped implementing type, remember the trait once and
    /// visit the block with that type and trait in scope. Ignore other target
    /// forms. An inherent impl has no trait contract.
    fn visit_item_impl(&mut self, x: &ast::ItemImpl) {
        let name = if let Type::Path(p) = x.self_ty.as_ref() {
            self.name(&self.path(&p.path))
        } else {
            return;
        };
        let contract = x.trait_.as_ref().map(|(_, p, _)| self.path(p));
        if let Some(parent) = &contract {
            let parents = self.bases.entry(name.clone()).or_default();
            if !parents.contains(parent) {
                parents.push(parent.clone());
            }
        }
        let old = std::mem::replace(&mut self.class, name);
        let before = std::mem::replace(&mut self.contract, contract);
        for item in &x.items {
            self.visit_impl_item(item);
        }
        self.class = old;
        self.contract = before;
    }
    /// Index the declaration and body of a free or nested function.
    fn visit_item_fn(&mut self, x: &ast::ItemFn) {
        self.function(x.span(), &x.attrs, &x.sig, Some(&x.block));
    }
    /// Index this implementation method under the current type and trait.
    fn visit_impl_item_fn(&mut self, x: &ast::ImplItemFn) {
        self.function(x.span(), &x.attrs, &x.sig, Some(&x.block));
    }
    /// Index the trait signature and visit its default body when present.
    fn visit_trait_item_fn(&mut self, x: &ast::TraitItemFn) {
        self.function(x.span(), &x.attrs, &x.sig, x.default.as_ref());
    }
    /// Record a call and its arguments. Distinguish an explicit module or type
    /// path from a local value, and visit computed callees and arguments for
    /// nested uses without duplicating a simple path reference.
    fn visit_expr_call(&mut self, x: &ast::ExprCall) {
        self.site(
            x.span(),
            "call",
            &self.value(&x.func),
            x.args.iter().map(|a| self.value(a)).collect(),
        );
        if let Expr::Path(p) = x.func.as_ref() {
            self.qualify(&p.path);
        } else {
            self.visit_expr(&x.func);
        }
        for arg in &x.args {
            self.visit_expr(arg);
        }
    }
    /// Append a receiver-qualified call. Keep the receiver in the value
    /// namespace and visit it and every argument for nested uses.
    fn visit_expr_method_call(&mut self, x: &ast::ExprMethodCall) {
        self.site(
            x.span(),
            "call",
            &join(&self.value(&x.receiver), &id(&x.method)),
            x.args.iter().map(|a| self.value(a)).collect(),
        );
        self.f.sites.last_mut().unwrap().access = Access::Method;
        self.visit_expr(&x.receiver);
        for arg in &x.args {
            self.visit_expr(arg);
        }
    }
    /// Record the literal as construction and visit the field expressions.
    /// Mark qualified type paths so a local value can't hide the type.
    fn visit_expr_struct(&mut self, x: &ast::ExprStruct) {
        self.site(x.span(), "call", &self.path(&x.path), vec![]);
        self.qualify(&x.path);
        visit::visit_expr_struct(self, x);
    }
    /// Record a path used as a value, including a function passed as an
    /// argument. A multi-segment path starts in the module or type namespace.
    fn visit_expr_path(&mut self, x: &ast::ExprPath) {
        self.site(x.span(), "reference", &self.path(&x.path), vec![]);
        self.qualify(&x.path);
    }
    /// Record the field as a read and visit the base for nested uses. This
    /// visitor doesn't distinguish assignment targets from other field access.
    fn visit_expr_field(&mut self, x: &ast::ExprField) {
        self.site(
            x.span(),
            "read",
            &self.src(x.span()).replace("::", "."),
            vec![],
        );
        self.visit_expr(&x.base);
    }
    /// Visit initializer and optional diverging else expression. Bind the
    /// pattern to the deferred initializer, or to `?` if absent, subject to
    /// any explicit type in the pattern.
    fn visit_local(&mut self, x: &ast::Local) {
        if let Some(init) = &x.init {
            self.visit_expr(&init.expr);
            self.bind_pattern(&x.pat, &format!("={}", self.value(&init.expr)));
            if let Some((_, e)) = &init.diverge {
                self.visit_expr(e);
            }
        } else {
            self.bind_pattern(&x.pat, "?");
        }
    }
    /// Visit the iterable in the current scope. Bind its first element
    /// projection in a fresh loop scope, visit the body, then restore the scope.
    fn visit_expr_for_loop(&mut self, x: &ast::ExprForLoop) {
        self.visit_expr(&x.expr);
        let old = self.scope;
        self.scope = self
            .f
            .local_scope(&self.name(""), x.span().byte_range().start as u32);
        self.bind_pattern(&x.pat, &format!("={}#0", self.value(&x.expr)));
        self.visit_block(&x.body);
        self.scope = old;
    }
    /// Bind closure parameters in a fresh scope with any explicit types.
    /// Visit the body under the enclosing review owner and restore the scope.
    fn visit_expr_closure(&mut self, x: &ast::ExprClosure) {
        let old = self.scope;
        self.scope = self
            .f
            .local_scope(&self.name(""), x.span().byte_range().start as u32);
        for pat in &x.inputs {
            self.bind_pattern(pat, "?");
        }
        self.visit_expr(&x.body);
        self.scope = old;
    }
    /// Record a whitespace-free string containing `::` or a dot as a possible
    /// qualified name. Ignore other literals. No string is evaluated.
    fn visit_expr_lit(&mut self, x: &ast::ExprLit) {
        if let ast::Lit::Str(l) = &x.lit {
            let text = l.value();
            if (text.contains("::") || text.contains('.')) && !text.contains(char::is_whitespace) {
                self.site(l.span(), "name_in_text", &text.replace("::", "."), vec![]);
            }
        }
    }
}
