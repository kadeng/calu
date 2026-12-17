//! Read Rust source without invoking Cargo or executing project code.
//!
//! Use [module] for a path relative to one crate, then [extract] for that
//! file's UTF-8 contents. A trait and a struct both appear as classes in the
//! shared index. An explicit `impl Trait for Type` adds a base to a matching
//! type definition in the same file, even when the impl comes first.
//! Other impl blocks keep their type names for resolution in the linked view.
//!
//! We index names in macro input as uncertain uses. We don't expand macros, evaluate
//! `cfg`, infer the crate graph or check whether the program compiles.
//! Use one project root per crate. A parse error leaves word hits and a
//! coverage gap for the current text.

mod attributes;
mod pyo3;
mod traits;

use codalu_core::{Access, Facts, ImplBlock, Scope, SiteKind, Unit, join};
use proc_macro2::{Span, TokenTree};
use std::collections::BTreeMap;
use syn::{
    self as ast, Expr, Pat, Type,
    spanned::Spanned,
    visit::{self, Visit},
};

/// Map conventional Rust source paths to one crate namespace.
///
/// Args:
/// - `path`: Slash-separated path, optionally starting with `src/`.
///
/// Returns:
/// `crate` for root `lib.rs`, `main.rs` and `mod.rs`. Both `a.rs` and `a/mod.rs` give `crate.a`.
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

/// Measure syntax coverage for one file without invoking Cargo.
///
/// Args:
/// - `source`: Complete decoded Rust source.
///
/// Returns:
/// Top-level item count or the first parser error with a one-based line number.
pub fn check(source: &str) -> Result<usize, (u32, String)> {
    syn::parse_file(source)
        .map(|file| file.items.len())
        .map_err(|e| (e.span().start().line as u32, e.to_string()))
}

/// Build an index of declarations and uses in a single Rust file. Match
/// local trait implementations to their types regardless of item order.
///
/// Args:
/// - `source`: Decoded Rust buffer small enough for 32-bit byte offsets.
///
/// Returns:
/// Syntax facts, or current word hits and a gap if parsing fails.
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
        python_methods: false,
        implementations: vec![],
        impl_generics: None,
    };
    c.visit_file(&file);
    pyo3::constructors(&mut c.f);
    traits::contracts(&mut c.f, c.implementations);
    let local: BTreeMap<_, _> =
        c.f.units
            .iter()
            .enumerate()
            .filter(|(_, u)| u.kind == "class")
            .map(|(i, u)| (u.name.clone(), i))
            .collect();
    c.f.impl_blocks.retain(|block| {
        if !block.blanket_bounds.is_empty() {
            return true;
        }
        let Some(&i) = local.get(&join(&block.scope, &block.receiver)) else {
            return true;
        };
        if let Some(contract) = &block.contract {
            let bases = &mut c.f.units[i].bases;
            if !bases.contains(contract) {
                bases.push(contract.clone());
            }
        }
        false
    });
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
    python_methods: bool,
    implementations: Vec<(usize, String, String)>,
    impl_generics: Option<ast::Generics>,
}

/// Read documentation without evaluating attribute expressions.
///
/// Args:
/// - `attrs`: Attributes attached to a declaration.
///
/// Returns:
/// Literal `doc` values trimmed and joined by LF, empty if none.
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

/// Match raw identifiers to ordinary references.
///
/// Args:
/// - `name`: Identifier token.
///
/// Returns:
/// Spelling without a leading `r#`.
fn id(name: &ast::Ident) -> String {
    name.to_string().trim_start_matches("r#").to_owned()
}
/// Build the name used for path lookup independent of type arguments.
///
/// Args:
/// - `p`: Syntactic Rust path.
///
/// Returns:
/// Dot-separated identifiers without the leading separator or generic arguments.
fn path_name(p: &ast::Path) -> String {
    p.segments
        .iter()
        .map(|s| id(&s.ident))
        .collect::<Vec<_>>()
        .join(".")
}

impl<'s> Collector<'s> {
    /// Read the exact text behind a parsed node.
    ///
    /// Args:
    /// - `span`: Span in this source buffer. Invalid byte ranges panic.
    ///
    /// Returns:
    /// Borrowed text including any internal whitespace.
    fn src(&self, span: Span) -> &'s str {
        &self.source[span.byte_range()]
    }
    /// Identify a declaration relative to its file.
    ///
    /// Args:
    /// - `n`: Local spelling, empty to request the scope itself.
    ///
    /// Returns:
    /// Name qualified by the current lexical scope.
    fn name(&self, n: &str) -> String {
        join(self.f.scope_name(self.scope), n)
    }
    /// Add a source use to the enclosing review unit while retaining the
    /// lexical bindings of the expression.
    ///
    /// Args:
    /// - `span`: Evidence span from this file.
    /// - `kind`: Operation observed at this site.
    /// - `name`: Normalized lookup spelling.
    /// - `args`: Arguments in call order, empty for other uses.
    fn site(&mut self, span: Span, kind: SiteKind, name: &str, args: Vec<String>) {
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
    /// Mark a prefixed path so a local value can't hide its module. Call
    /// immediately after recording the site. An empty site list would panic.
    ///
    /// Args:
    /// - `path`: Parsed path used by the last site.
    fn qualify(&mut self, path: &ast::Path) {
        if path.segments.len() > 1 {
            self.f
                .sites
                .last_mut()
                .expect("site before its path")
                .access = Access::Path;
        }
    }

    /// Keep relative imports valid when identical files appear in different modules.
    ///
    /// Args:
    /// - `path`: Dotted `self` or `super` path inside the current inline module.
    ///
    /// Returns:
    /// File-relative path. Each parent beyond the file module adds another leading dot.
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
    /// Obtain a name suitable for lookup without linking the crate.
    ///
    /// Args:
    /// - `path`: Rust path in the current type and inline module.
    ///
    /// Returns:
    /// Dotted spelling with known `Self` expanded and `self` or `super` file-relative.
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

    /// Identify traits that constrain a receiver's possible operations.
    ///
    /// Args:
    /// - `bounds`: Written bounds including any lifetimes.
    ///
    /// Returns:
    /// Trait paths in declaration order, omitting lifetimes and other bounds.
    fn bounds<'a>(&self, bounds: impl IntoIterator<Item = &'a ast::TypeParamBound>) -> Vec<String> {
        bounds
            .into_iter()
            .filter_map(|b| match b {
                ast::TypeParamBound::Trait(t) => Some(self.path(&t.path)),
                _ => None,
            })
            .collect()
    }
    /// Approximate the type available to member lookup. Look through references
    /// and common smart pointers. Ignore ownership, lifetimes and const arguments.
    ///
    /// Args:
    /// - `t`: Type annotation from the current scope.
    ///
    /// Returns:
    /// Normalized type, possibly a union of trait bounds, or `?` for unsupported syntax.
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
    /// Unwrap references, grouping and smart pointers on an `impl` target type
    /// to recover the underlying type path.
    ///
    /// Args:
    /// - `t`: Target type written after `impl` or `for`.
    ///
    /// Returns:
    /// Dotted type path without generic arguments, or `None` for non-path targets.
    fn impl_target(&self, t: &Type) -> Option<String> {
        match t {
            Type::Reference(r) => self.impl_target(&r.elem),
            Type::Group(g) => self.impl_target(&g.elem),
            Type::Paren(g) => self.impl_target(&g.elem),
            Type::Path(p) => {
                if let Some(seg) = p.path.segments.last()
                    && matches!(seg.ident.to_string().as_str(), "Box" | "Arc" | "Rc" | "Pin")
                    && let ast::PathArguments::AngleBracketed(a) = &seg.arguments
                    && let Some(inner) = a.args.iter().find_map(|arg| match arg {
                        ast::GenericArgument::Type(ty) => Some(ty),
                        _ => None,
                    })
                {
                    return self.impl_target(inner);
                }
                Some(self.path(&p.path))
            }
            _ => None,
        }
    }

    /// Detect when an `impl` target is one of the block's own type parameters
    /// (a blanket impl such as `impl<T: Render> Helper for T`) and collect its trait bounds.
    ///
    /// Args:
    /// - `generics`: Generic parameters and optional `where` clause on the `impl`.
    /// - `receiver`: Target name recovered from the `impl` self type.
    ///
    /// Returns:
    /// `Some(bounds)` when `receiver` is a type parameter of `generics`, otherwise `None`.
    fn blanket_bounds(&self, generics: &ast::Generics, receiver: &str) -> Option<Vec<String>> {
        let param = generics.type_params().find(|p| id(&p.ident) == receiver)?;
        let mut bounds = self.bounds(&param.bounds);
        for predicate in generics.where_clause.iter().flat_map(|w| &w.predicates) {
            if let ast::WherePredicate::Type(t) = predicate
                && self.ty(&t.bounded_ty) == receiver
            {
                for b in self.bounds(&t.bounds) {
                    if !bounds.contains(&b) {
                        bounds.push(b);
                    }
                }
            }
        }
        Some(bounds)
    }

    /// Extract the explicit trait qualifier from a Rust UFCS path such as `<X as B>::run`.
    ///
    /// Args:
    /// - `p`: Path expression possibly carrying a qualified self (`<Type as Trait>`).
    ///
    /// Returns:
    /// Dotted trait path in the current module scope, or `None` when no trait is named.
    fn ufcs_trait(&self, p: &ast::ExprPath) -> Option<String> {
        let qself = p.qself.as_ref()?;
        if qself.position == 0 {
            return None;
        }
        let raw = p
            .path
            .segments
            .iter()
            .take(qself.position)
            .map(|s| id(&s.ident))
            .collect::<Vec<_>>()
            .join(".");
        if raw.is_empty() {
            return None;
        }
        Some(if raw.starts_with("super.") || raw.starts_with("self.") {
            self.relative(&raw)
        } else {
            raw
        })
    }

    /// Bind type parameters for later receiver lookup. A matching where predicate
    /// replaces the inline bound. Missing inline bounds start as unknown.
    ///
    /// Args:
    /// - `g`: Generic parameters and where clause of the current declaration.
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

    /// Create a review unit with its header, documentation and any applicable
    /// standard trait contract. All supplied offsets must be valid in this file.
    ///
    /// Args:
    /// - `span`: Span of the complete declaration.
    /// - `name`: File-local qualified name.
    /// - `kind`: Unit category used for lookup.
    /// - `attrs`: Attributes to inspect for literal documentation.
    /// - `end`: Exclusive byte end of the signature.
    /// - `bases`: Supertraits already known at the declaration.
    ///
    /// Returns:
    /// Index of the declaration in this file's unit table.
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
        let index = self.f.define(
            Unit {
                name,
                kind,
                start: range.start as u32,
                end: range.end as u32,
                signature,
                doc: docs(attrs),
                bases,
                ..Default::default()
            },
            self.source,
        );
        if kind == "method"
            && let Some(contract) = &self.contract
        {
            let unit_name = self.f.units[index].name.clone();
            self.f.impl_traits.insert(unit_name, contract.clone());
            self.implementations
                .push((index, self.module.clone(), contract.clone()));
        }
        pyo3::record(&mut self.f, index, attrs, self.python_methods);
        index
    }
    /// Keep function-body uses under their own review unit and bind parameters
    /// in that scope. A nested function inside a method remains a free function.
    ///
    /// Args:
    /// - `span`: Range of the complete item.
    /// - `attrs`: Attributes supplying documentation.
    /// - `sig`: Signature with name, generics, parameters and return type.
    /// - `body`: Body to index, absent for a required trait method.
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
        if method && let Some(g) = self.impl_generics.clone() {
            self.generics(&g);
        }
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
                self.f.alias_value(self.name("Self"), class.clone());
            }
            self.visit_block(block);
        }
        self.class = class;
        self.contract = contract;
        (self.scope, self.owner) = before;
    }

    /// Record named imports and re-exports. A grouped `self` binds the parent
    /// module unless renamed. Skip globs. Keep bare paths distinct from
    /// explicit `crate::` references until a view supplies the dependency names.
    ///
    /// Args:
    /// - `prefix`: Dotted prefix shared by the remaining leaves.
    /// - `tree`: Remaining use tree, including renames and nested groups.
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
        } else {
            full
        };
        self.f.alias(self.name(&local), dst.clone());
        self.site(
            tree.span(),
            if alias {
                SiteKind::Alias
            } else {
                SiteKind::Import
            },
            &dst,
            vec![],
        );
    }

    /// Represent an expression for later type or call lookup without executing it.
    ///
    /// Args:
    /// - `expr`: Source expression in the current module.
    ///
    /// Returns:
    /// Lookup spelling with borrows and grouping removed and struct literals treated as construction.
    fn value(&self, expr: &Expr) -> String {
        match expr {
            Expr::Reference(r) => self.value(&r.expr),
            Expr::Paren(p) => self.value(&p.expr),
            Expr::Struct(s) => format!("{}()", self.path(&s.path)),
            Expr::Path(p) if p.qself.is_some() => {
                let raw = self.ty(&p.qself.as_ref().unwrap().ty);
                let base = raw.split('[').next().unwrap_or(&raw);
                join(base, &id(&p.path.segments.last().unwrap().ident))
            }
            Expr::Path(p) => self.path(&p.path),
            _ => self.src(expr.span()).replace("::", "."),
        }
    }
    /// Bind identifiers reached through references or tuple patterns. Prefer
    /// explicit annotations and ignore unsupported forms of destructuring.
    ///
    /// Args:
    /// - `pat`: Pattern receiving a value.
    /// - `value`: Candidate type or deferred value expression to project.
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
    /// Index an inline module and its nested declarations under their own name.
    /// A literal path on an external module becomes an import for the worker
    /// to link against the files in its current snapshot.
    ///
    /// Args:
    /// - `x`: Module item with or without an inline body.
    fn visit_item_mod(&mut self, x: &ast::ItemMod) {
        let name = self.name(&id(&x.ident));
        let Some((_, items)) = &x.content else {
            attributes::module_file(&mut self.f, self.owner, &self.module, name, &x.attrs);
            return;
        };
        if x.attrs.iter().any(|a| a.path().is_ident("path")) {
            self.f
                .gaps
                .push(format!("path override on inline Rust module {name}"));
        }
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
    /// Make imported names visible in the current scope for later lookup.
    ///
    /// Args:
    /// - `x`: Private use or public re-export, possibly grouped.
    fn visit_item_use(&mut self, x: &ast::ItemUse) {
        self.import("", &x.tree);
    }
    /// Make the declared alias resolve to its normalized right-hand type.
    ///
    /// Args:
    /// - `x`: Type alias in the current scope.
    fn visit_item_type(&mut self, x: &ast::ItemType) {
        self.f.alias_value(self.name(&id(&x.ident)), self.ty(&x.ty));
    }
    /// Model a struct as a class with declared field types. Tuple fields use
    /// zero-based names and remain part of the struct's own text.
    ///
    /// Args:
    /// - `x`: Named, tuple or unit struct declaration.
    fn visit_item_struct(&mut self, x: &ast::ItemStruct) {
        let name = self.name(&id(&x.ident));
        let index = self.declaration(
            x.span(),
            name.clone(),
            "class",
            &x.attrs,
            x.span().byte_range().end,
            vec![],
        );
        attributes::serde(&mut self.f, index, &x.attrs);
        for (i, field) in x.fields.iter().enumerate() {
            attributes::serde(&mut self.f, index, &field.attrs);
            let n = field.ident.as_ref().map_or_else(|| i.to_string(), id);
            self.f.bind(join(&name, &n), self.ty(&field.ty));
        }
    }
    /// Give an enum one review unit containing all its variants.
    ///
    /// Args:
    /// - `x`: Enum declaration, including any associated data.
    fn visit_item_enum(&mut self, x: &ast::ItemEnum) {
        let index = self.declaration(
            x.span(),
            self.name(&id(&x.ident)),
            "class",
            &x.attrs,
            x.span().byte_range().end,
            vec![],
        );
        attributes::serde(&mut self.f, index, &x.attrs);
        for variant in &x.variants {
            attributes::serde(&mut self.f, index, &variant.attrs);
            for field in &variant.fields {
                attributes::serde(&mut self.f, index, &field.attrs);
            }
        }
    }
    /// Index a trait's methods under its name and record supertrait obligations.
    ///
    /// Args:
    /// - `x`: Trait declaration with required and default members.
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
    /// Associate methods with the implementing type and remember explicit trait
    /// contracts. Unwrap references and smart pointers on the target type and
    /// retain blanket `impl<T: Bound> Trait for T` bounds for cross-type linking.
    ///
    /// Args:
    /// - `x`: Inherent or trait implementation block.
    fn visit_item_impl(&mut self, x: &ast::ItemImpl) {
        let Some(receiver) = self.impl_target(x.self_ty.as_ref()) else {
            return;
        };
        let blanket_bounds = match self.blanket_bounds(&x.generics, &receiver) {
            Some(bounds) if bounds.is_empty() => {
                self.f.gaps.push(format!(
                    "unbounded blanket Rust impl for {receiver} at line {}",
                    x.span().start().line
                ));
                vec![]
            }
            Some(bounds) => bounds,
            None => vec![],
        };
        let scope = self.f.scope_name(self.scope).to_owned();
        let name = join(&scope, &receiver);
        let contract = x.trait_.as_ref().map(|(_, p, _)| self.path(p));
        let old = std::mem::replace(&mut self.class, name);
        let before = std::mem::replace(&mut self.contract, contract);
        let prev_generics = self.impl_generics.replace(x.generics.clone());
        let methods = std::mem::replace(
            &mut self.python_methods,
            x.attrs.iter().any(|a| pyo3::is(a, "pymethods")),
        );
        let mut indices = Vec::new();
        for item in &x.items {
            let index = self.f.units.len();
            self.visit_impl_item(item);
            if matches!(item, ast::ImplItem::Fn(_)) && self.f.units.len() > index {
                indices.push(index);
            }
        }
        self.f.impl_blocks.push(ImplBlock {
            scope,
            receiver,
            contract: self.contract.clone(),
            methods: indices,
            blanket_bounds,
        });
        self.class = old;
        self.contract = before;
        self.impl_generics = prev_generics;
        self.python_methods = methods;
    }
    /// Give a free or nested function responsibility for uses in its body.
    ///
    /// Args:
    /// - `x`: Function item in the surrounding module or block.
    fn visit_item_fn(&mut self, x: &ast::ItemFn) {
        self.function(x.span(), &x.attrs, &x.sig, Some(&x.block));
    }
    /// Index an implemented method against the current type and any trait contract.
    ///
    /// Args:
    /// - `x`: Method item in the enclosing implementation.
    fn visit_impl_item_fn(&mut self, x: &ast::ImplItemFn) {
        self.function(x.span(), &x.attrs, &x.sig, Some(&x.block));
    }
    /// Record a method contract and any uses in its default implementation.
    ///
    /// Args:
    /// - `x`: Trait method with an optional body.
    fn visit_trait_item_fn(&mut self, x: &ast::TraitItemFn) {
        self.function(x.span(), &x.attrs, &x.sig, x.default.as_ref());
    }
    /// Report one call for the callee and retain uses inside computed callees
    /// and arguments. A path callee doesn't need a second reference site.
    ///
    /// Args:
    /// - `x`: Function, associated function or computed call expression.
    fn visit_expr_call(&mut self, x: &ast::ExprCall) {
        self.site(
            x.span(),
            SiteKind::Call,
            &self.value(&x.func),
            x.args.iter().map(|a| self.value(a)).collect(),
        );
        if let Expr::Path(p) = x.func.as_ref() {
            if let Some(qualifier) = self.ufcs_trait(p) {
                self.f.sites.last_mut().unwrap().qualifier = Some(qualifier.into());
            }
            self.qualify(&p.path);
        } else {
            self.visit_expr(&x.func);
        }
        for arg in &x.args {
            self.visit_expr(arg);
        }
    }
    /// Keep a method call tied to its value receiver, even when a module has
    /// the same name. Include uses inside the receiver and arguments.
    ///
    /// Args:
    /// - `x`: Method call written with dot syntax.
    fn visit_expr_method_call(&mut self, x: &ast::ExprMethodCall) {
        self.site(
            x.span(),
            SiteKind::Call,
            &join(&self.value(&x.receiver), &id(&x.method)),
            x.args.iter().map(|a| self.value(a)).collect(),
        );
        self.f.sites.last_mut().unwrap().access = Access::Method;
        self.visit_expr(&x.receiver);
        for arg in &x.args {
            self.visit_expr(arg);
        }
    }
    /// Treat constructing a struct as a use of its type and preserve calls
    /// made while initializing fields.
    ///
    /// Args:
    /// - `x`: Struct literal including any update expression.
    fn visit_expr_struct(&mut self, x: &ast::ExprStruct) {
        self.site(x.span(), SiteKind::Call, &self.path(&x.path), vec![]);
        self.qualify(&x.path);
        visit::visit_expr_struct(self, x);
    }
    /// Keep a path passed as a value visible to reverse lookups. Multi-segment
    /// paths start in the type or module namespace.
    ///
    /// Args:
    /// - `x`: Path expression, for example a function supplied as a callback.
    fn visit_expr_path(&mut self, x: &ast::ExprPath) {
        let expr = if let Some(qself) = &x.qself {
            let raw = self.ty(&qself.ty);
            let base = raw.split('[').next().unwrap_or(&raw);
            join(base, &id(&x.path.segments.last().unwrap().ident))
        } else {
            self.path(&x.path)
        };
        self.site(x.span(), SiteKind::Reference, &expr, vec![]);
        if let Some(qualifier) = self.ufcs_trait(x) {
            self.f.sites.last_mut().unwrap().qualifier = Some(qualifier.into());
        }
        self.qualify(&x.path);
    }
    /// Index field access and any nested uses in its base. The adapter currently
    /// records even assignment targets as reads.
    ///
    /// Args:
    /// - `x`: Named or numbered field access.
    fn visit_expr_field(&mut self, x: &ast::ExprField) {
        self.site(
            x.span(),
            SiteKind::Read,
            &self.src(x.span()).replace("::", "."),
            vec![],
        );
        self.visit_expr(&x.base);
    }
    /// Make later uses of a local traceable to its declared type or initializer.
    /// Keep uses in the initializer and the optional diverging branch.
    ///
    /// Args:
    /// - `x`: Local binding, possibly uninitialized or written with `let ... else`.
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
    /// Bind the pattern to an iterable element only inside the loop. Body uses
    /// remain the enclosing function's responsibility.
    ///
    /// Args:
    /// - `x`: Loop with a pattern, iterable and body.
    fn visit_expr_for_loop(&mut self, x: &ast::ExprForLoop) {
        self.visit_expr(&x.expr);
        let old = self.scope;
        self.scope = self.f.local_scope(&self.name(""));
        self.bind_pattern(&x.pat, &format!("={}#iter", self.value(&x.expr)));
        self.visit_block(&x.body);
        self.scope = old;
    }
    /// Prevent closure parameters from leaking into sibling expressions while
    /// retaining the enclosing review owner. Unannotated inputs remain unknown.
    ///
    /// Args:
    /// - `x`: Closure expression including parameters and body.
    fn visit_expr_closure(&mut self, x: &ast::ExprClosure) {
        let old = self.scope;
        self.scope = self.f.local_scope(&self.name(""));
        for pat in &x.inputs {
            self.bind_pattern(pat, "?");
        }
        self.visit_expr(&x.body);
        self.scope = old;
    }
    /// Retain the operand of an await and the implicit IntoFuture and
    /// Future operations it can trigger. The operand is still evaluated
    /// once by the visitor, including calls that created the future.
    ///
    /// Args:
    /// - `x`: Await expression, including its operand.
    fn visit_expr_await(&mut self, x: &ast::ExprAwait) {
        let value = self.value(&x.base);
        for method in ["into_future", "poll"] {
            self.site(x.span(), SiteKind::Implicit, &join(&value, method), vec![]);
        }
        self.visit_expr(&x.base);
    }

    /// Keep word hits inside unexpanded macro inputs for review. Walk
    /// balanced token groups without interpreting the macro language.
    /// Identifiers and literal words are candidates, including inside a
    /// macro definition. A literal include path also names the source file
    /// whose contents are embedded. A computed code include leaves a gap.
    ///
    /// Args:
    /// - `node`: Invocation or definition in the current review unit.
    fn visit_macro(&mut self, node: &ast::Macro) {
        let name = path_name(&node.path);
        let builtin = name
            .strip_prefix("std.")
            .or_else(|| name.strip_prefix("core."))
            .unwrap_or(&name);
        if matches!(builtin, "include" | "include_str" | "include_bytes") {
            if let Ok(literal) = node.parse_body::<ast::LitStr>() {
                self.site(
                    literal.span(),
                    SiteKind::Include,
                    &literal.value(),
                    vec![builtin.into()],
                );
            } else if builtin == "include" {
                self.f.gaps.push(format!(
                    "computed Rust include at line {}",
                    node.span().start().line
                ));
            }
        }
        let mut pending = vec![node.tokens.clone().into_iter()];
        while let Some(tokens) = pending.last_mut() {
            match tokens.next() {
                None => {
                    pending.pop();
                }
                Some(TokenTree::Group(group)) => pending.push(group.stream().into_iter()),
                Some(TokenTree::Ident(name)) => {
                    self.site(name.span(), SiteKind::Macro, &id(&name), vec![])
                }
                Some(TokenTree::Literal(literal)) => {
                    let span = literal.span();
                    let raw = self.src(span);
                    for word in raw
                        .split(|c: char| !(c.is_alphanumeric() || c == '_'))
                        .filter(|part| part.starts_with(|c: char| c.is_alphabetic() || c == '_'))
                    {
                        let start = span.byte_range().start
                            + (word.as_ptr() as usize - raw.as_ptr() as usize);
                        self.f.site(
                            self.owner,
                            start as u32,
                            (start + word.len()) as u32,
                            SiteKind::Macro,
                            word,
                            vec![],
                        );
                        self.f.sites.last_mut().unwrap().scope = self.scope;
                    }
                }
                Some(TokenTree::Punct(_)) => {}
            }
        }
    }

    /// Keep a literal as a possible textual reference only when its value contains
    /// `::` or a dot and no whitespace. Ignore non-string literals.
    ///
    /// Args:
    /// - `x`: Literal in an expression position.
    fn visit_expr_lit(&mut self, x: &ast::ExprLit) {
        if let ast::Lit::Str(l) = &x.lit {
            let text = l.value();
            if (text.contains("::") || text.contains('.')) && !text.contains(char::is_whitespace) {
                self.site(
                    l.span(),
                    SiteKind::NameInText,
                    &text.replace("::", "."),
                    vec![],
                );
            }
        }
    }
}
