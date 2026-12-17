//! Parse and extract file-local review facts from Rust source without invoking
//! `cargo`, expanding macros, or compiling project code.
//!
//! Call [`module`] to map a crate-relative `.rs` path into the `crate`
//! namespace (workspace callers prefix the crate name during linking), [`check`]
//! for a quick syntax parse, or [`extract`] to build file-local [`Facts`]:
//! - Structs, enums, and traits are all modeled as `"class"` units in the shared
//!   cross-language index.
//! - After visiting a file, [`extract`] folds same-file concrete `impl` blocks
//!   into their local type definitions (adding trait contracts to `unit.bases`,
//!   even when the `impl` precedes the type), while retaining cross-file and
//!   bounded blanket `impl` blocks in `Facts::impl_blocks` for linked-view
//!   resolution.
//! - Tokens inside macro invocations and `macro_rules!` definitions are indexed
//!   as uncertain `SiteKind::Macro` hits without expanding macros or evaluating
//!   `#[cfg(...)]`. Parse errors fall back to [`Facts::broken`] (word hits plus
//!   a coverage gap).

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

/// Map a conventional crate-relative Rust source path into the `crate`
/// namespace without consulting `Cargo.toml`.
///
/// Strips an optional leading `src/` and trailing `.rs`. Root files (`lib.rs`,
/// `main.rs`, `mod.rs`) map to `"crate"`; both `a.rs` and `a/mod.rs` map to
/// `"crate.a"`.
///
/// Args:
/// - `path`: Slash-separated path relative to one crate root, optionally prefixed with `src/`.
///
/// Returns:
/// Dotted module path rooted at `"crate"`.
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

/// Parse one Rust source buffer with `syn` without invoking Cargo or expanding
/// macros.
///
/// Args:
/// - `source`: Complete decoded UTF-8 Rust source.
///
/// Returns:
/// `Ok(item_count)` with the number of top-level items, or `Err((line, message))`
/// with the one-based line number of the first syntax error.
pub fn check(source: &str) -> Result<usize, (u32, String)> {
    syn::parse_file(source)
        .map(|file| file.items.len())
        .map_err(|e| (e.span().start().line as u32, e.to_string()))
}

/// Parse a single Rust file and extract its file-local [`Facts`].
///
/// After walking the AST with `Collector`, runs three file-level post-passes
/// so item order within the file does not matter:
/// 1. `pyo3::constructors`: rewrites same-file `#[new]` constructors to use
///    their `#[pyclass]`'s exported Python name (cross-file renames are
///    resolved later in `codalu-core`).
/// 2. `traits::contracts`: classifies explicit trait method implementations into
///    `Unit::convention` or `Facts::external_contracts` using the file's
///    complete set of local definitions and `use` imports.
/// 3. Local `impl_blocks` fold-in: attaches same-file non-blanket
///    `impl Trait for Type` contracts onto `unit.bases` and drops resolved
///    same-file concrete `impl` blocks, leaving cross-file and bounded blanket
///    blocks in `Facts::impl_blocks` for whole-view linking.
///
/// If `syn::parse_file` fails, returns [`Facts::broken`] (word-level fallback
/// hits and a coverage gap). Byte offsets are cast to `u32`, so `source` must
/// be smaller than 4 GiB.
///
/// Args:
/// - `source`: Decoded UTF-8 Rust buffer fitting in 32-bit byte offsets.
///
/// Returns:
/// Completed file-local [`Facts`], or [`Facts::broken`] if parsing fails.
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

/// Mutable AST traversal state for extracting [`Facts`] from a single Rust file.
///
/// Keeps review ownership (`owner`) distinct from lexical scope (`scope`, which
/// may be a `for` loop or closure), tracks inline module nesting (`module`) for
/// `self`/`super` resolution, and holds enclosing trait/impl context (`class`,
/// `contract`, `python_methods`, `impl_generics`) only while visiting direct
/// members of a `trait` or `impl` block.
struct Collector<'s> {
    /// Decoded UTF-8 source buffer used to slice exact AST spans.
    source: &'s str,
    /// Accumulated file-local facts being built.
    f: Facts,
    /// Unit index credited with executing recorded sites.
    owner: usize,
    /// Active lexical scope (a declaration unit or a loop/closure `Scope::Local`).
    scope: Scope,
    /// File-local dotted path of enclosing inline `mod` blocks (`""` at file root).
    module: String,
    /// File-local qualified name of the enclosing `trait` or `impl` target (`""` outside one).
    class: String,
    /// Raw trait path of an enclosing `impl Trait for Type` block, if any.
    contract: Option<String>,
    /// `true` while visiting items directly inside a `#[pymethods]` impl block.
    python_methods: bool,
    /// Deferred `(unit_index, inline_module, raw_trait)` entries for `traits::contracts`.
    implementations: Vec<(usize, String, String)>,
    /// Generics of the enclosing `impl` block so methods inherit its type bounds.
    impl_generics: Option<ast::Generics>,
}

/// Extract literal `#[doc = "..."]` comments (including `///` and `//!`) from
/// attributes without expanding macros or evaluating `include_str!`.
///
/// Args:
/// - `attrs`: Attributes attached to a Rust item.
///
/// Returns:
/// Trimmed literal doc strings joined by `\n`, or `""` if none exist.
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

/// Convert a Rust identifier to a lookup string with any leading raw-identifier
/// prefix (`r#`) stripped so `r#type` matches ordinary references.
///
/// Args:
/// - `name`: Parsed identifier token.
///
/// Returns:
/// Identifier spelling without leading `r#`.
fn id(name: &ast::Ident) -> String {
    name.to_string().trim_start_matches("r#").to_owned()
}
/// Flatten a syntactic Rust path into dot-separated segment identifiers,
/// ignoring any leading `::` and generic or turbofish arguments.
///
/// Args:
/// - `p`: Parsed Rust path.
///
/// Returns:
/// Dot-separated identifier segments (with `r#` stripped on each segment).
fn path_name(p: &ast::Path) -> String {
    p.segments
        .iter()
        .map(|s| id(&s.ident))
        .collect::<Vec<_>>()
        .join(".")
}

impl<'s> Collector<'s> {
    /// Slice the exact UTF-8 source text for a `proc_macro2::Span`.
    ///
    /// Panics if `span.byte_range()` is out of bounds or not on UTF-8 character
    /// boundaries in `self.source`.
    ///
    /// Args:
    /// - `span`: Span parsed from `self.source`.
    ///
    /// Returns:
    /// Borrowed substring of `self.source` covered by `span`.
    fn src(&self, span: Span) -> &'s str {
        &self.source[span.byte_range()]
    }
    /// Qualify a local identifier with the current lexical scope prefix.
    ///
    /// Args:
    /// - `n`: Bare identifier, or `""` to obtain just the current scope prefix.
    ///
    /// Returns:
    /// File-local qualified name under `self.scope`.
    fn name(&self, n: &str) -> String {
        join(self.f.scope_name(self.scope), n)
    }
    /// Record a candidate use site under `self.owner` while preserving
    /// `self.scope` for lexical resolution.
    ///
    /// Args:
    /// - `span`: Byte span of the syntax node in `self.source`.
    /// - `kind`: Operation kind (call, reference, read, import, macro, etc.).
    /// - `name`: Normalized lookup spelling.
    /// - `args`: Argument spellings in call order, or metadata (e.g. include macro name).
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
    /// Tag the most recently recorded site with `Access::Path` when `path` has
    /// more than one segment (`foo::bar`).
    ///
    /// In Rust, a multi-segment path resolves in the module/type namespace and
    /// cannot be shadowed by a local variable named `foo`. Must be called
    /// immediately after [`Self::site`]; panics if `self.f.sites` is empty.
    ///
    /// Args:
    /// - `path`: Parsed Rust path corresponding to the site just recorded.
    fn qualify(&mut self, path: &ast::Path) {
        if path.segments.len() > 1 {
            self.f
                .sites
                .last_mut()
                .expect("site before its path")
                .access = Access::Path;
        }
    }

    /// Translate a `self.*` or `super.*` path into a file-relative dotted path
    /// (`.` for the file's own module, `..` for its parent, etc.).
    ///
    /// Each `super.` pops one segment from `self.module` (enclosing inline
    /// `mod` blocks) until reaching file root, after which each additional
    /// `super.` adds another leading `.`. Keeping paths relative to the file
    /// allows single-file [`Facts`] to remain independent of where the file is
    /// mounted in a crate.
    ///
    /// Args:
    /// - `path`: Dotted path starting with `self.` or `super.`.
    ///
    /// Returns:
    /// File-relative dotted path with one or more leading dots.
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
    /// Normalize a syntactic Rust path for lookup before crate-level linking.
    ///
    /// Expands `Self` and `Self::...` to `self.class` when inside a trait or
    /// `impl` block, converts `self::...` and `super::...` via
    /// [`Self::relative`], and flattens all other paths with [`path_name`].
    ///
    /// Args:
    /// - `path`: Parsed Rust path in the current type and inline module context.
    ///
    /// Returns:
    /// Dotted lookup path with known `Self` expanded and relative prefixes normalized.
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

    /// Extract normalized trait paths from a list of Rust type parameter bounds,
    /// discarding lifetimes and non-trait bounds.
    ///
    /// Args:
    /// - `bounds`: Bounds from a generic parameter, `where` predicate, `dyn`, or `impl` type.
    ///
    /// Returns:
    /// Normalized trait paths in declaration order.
    fn bounds<'a>(&self, bounds: impl IntoIterator<Item = &'a ast::TypeParamBound>) -> Vec<String> {
        bounds
            .into_iter()
            .filter_map(|b| match b {
                ast::TypeParamBound::Trait(t) => Some(self.path(&t.path)),
                _ => None,
            })
            .collect()
    }
    /// Normalize a Rust type annotation into the cross-language type spelling
    /// used by `codalu-core` for member lookup.
    ///
    /// Looks through `&T`/`&mut T`, `Group`, `Paren`, and smart pointers
    /// (`Box<T>`, `Arc<T>`, `Rc<T>`, `Pin<T>` — unwrapping to their first type
    /// argument and dropping any allocator/extra arguments). Maps slices `[T]`
    /// and arrays `[T; N]` to `Vec[T]`, tuples to `tuple[A,B]`, `dyn`/`impl`
    /// trait bounds to `A|B`, generic paths to `Base[A,B]` (omitting lifetime
    /// and const arguments), and unsupported syntax (raw pointers, function
    /// pointers, `!`, `_`, macros) to `"?"`.
    ///
    /// Args:
    /// - `t`: Rust type AST node in the current scope.
    ///
    /// Returns:
    /// Normalized type spelling, or `"?"` for unsupported type forms.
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
    /// Recover the underlying type path of an `impl` target by recursively
    /// unwrapping references, grouping/parentheses, and `Box`/`Arc`/`Rc`/`Pin`
    /// wrappers (using the first type argument).
    ///
    /// Args:
    /// - `t`: Self type written on an inherent or trait `impl` block.
    ///
    /// Returns:
    /// Normalized dotted type path without generic arguments, or `None` for
    /// non-path targets (such as slices, tuples, trait objects, or raw pointers).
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

    /// Check whether an `impl` target is one of the `impl` block's own generic
    /// type parameters (a blanket impl such as `impl<T: Render> Helper for T`)
    /// and collect its deduplicated trait bounds from both inline bounds and
    /// `where` predicates.
    ///
    /// Args:
    /// - `generics`: Generic parameters and optional `where` clause on the `impl`.
    /// - `receiver`: Target type name recovered by [`Self::impl_target`].
    ///
    /// Returns:
    /// `Some(bounds)` when `receiver` is a type parameter of `generics` (empty
    /// vector if unbounded), or `None` for a concrete `impl`.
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

    /// Extract the explicit trait path from a Rust UFCS expression such as
    /// `<X as B>::run`.
    ///
    /// When `qself.position == 0` (e.g. `<Vec<T>>::new`), no trait is named and
    /// `None` is returned. Relative `self.`/`super.` trait paths are normalized
    /// via [`Self::relative`].
    ///
    /// Args:
    /// - `p`: Path expression that may carry a qualified self (`<Type as Trait>`).
    ///
    /// Returns:
    /// Dotted trait path in the current module scope, or `None` if no trait qualifier is present.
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

    /// Record type parameter bounds from a generic list and `where` clause into
    /// `self.f.type_bounds` under the current scope.
    ///
    /// Inline type parameters without trait bounds start as `"?"`. Each
    /// `where` type predicate with trait bounds merges into (or replaces `"?"`
    /// on) any existing entry for that bounded type; lifetime-only `where`
    /// predicates leave existing trait bounds intact.
    ///
    /// Args:
    /// - `g`: Generic parameters and optional `where` clause on a function or `impl`.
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
                if !bound.is_empty() {
                    let key = self.name(&self.ty(&t.bounded_ty));
                    let merged = match self.f.type_bounds.get(&key).map(String::as_str) {
                        Some(existing) if !existing.is_empty() && existing != "?" => {
                            format!("{existing}|{bound}")
                        }
                        _ => bound,
                    };
                    self.f.type_bounds.insert(key, merged);
                }
            }
        }
    }

    /// Register a review unit in `self.f`, queue trait-impl metadata for
    /// `traits::contracts`, and extract any PyO3 export metadata via
    /// `pyo3::record`.
    ///
    /// For `"method"` units inside an `impl Trait for Type` block, inserts the
    /// raw trait path into `self.f.impl_traits` and pushes `(index, module,
    /// contract)` onto `self.implementations` so `traits::contracts` can
    /// classify it after all imports in the file are seen. Panics if `span` or
    /// `end` are out of bounds, inverted, or not valid UTF-8 boundaries.
    ///
    /// Args:
    /// - `span`: Full byte span of the declaration in `self.source`.
    /// - `name`: File-local qualified name of the unit.
    /// - `kind`: Unit category (`"module"`, `"class"`, `"function"`, or `"method"`).
    /// - `attrs`: Attributes inspected for literal doc comments and PyO3 metadata.
    /// - `end`: Exclusive byte offset ending the declaration header/signature.
    /// - `bases`: Supertraits already known at declaration time.
    ///
    /// Returns:
    /// Index of the newly registered unit in `self.f.units`.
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
    /// Index a free function, nested function, trait method, or `impl` method.
    ///
    /// For methods (`!self.class.is_empty()`), inherits the enclosing `impl`'s
    /// generic bounds (`self.impl_generics`) before applying the method's own
    /// generics, binds `self` to `self.class`, and aliases `Self` inside the
    /// body. Temporarily clears `self.class` and `self.contract` while visiting
    /// `body` so any nested `fn helper()` inside a method is recorded as a
    /// local free function rather than another method on `self.class`.
    ///
    /// Args:
    /// - `span`: Complete span of the function or method item.
    /// - `attrs`: Attributes supplying doc comments and PyO3 metadata.
    /// - `sig`: Parsed signature with name, generics, parameters, and return type.
    /// - `body`: Function body block, or `None` for a required trait method.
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

    /// Recursively record named `use` imports and re-exports into `self.f.imports`
    /// and `self.f.sites`.
    ///
    /// Grouped `self` (`use a::b::{self, c}` or `use a::b::{self as x}`) strips
    /// `.self` and binds the parent module name (or alias). Glob imports
    /// (`use foo::*`) are skipped. `self.` and `super.` paths are normalized via
    /// [`Self::relative`], while `crate.` and external crate paths stay as
    /// written for crate-level linking. Emits `SiteKind::Alias` for renames and
    /// `SiteKind::Import` otherwise.
    ///
    /// Args:
    /// - `prefix`: Accumulated dotted path prefix from outer `UseTree::Path` nodes.
    /// - `tree`: Remaining `use` tree (path, group, glob, name, or rename).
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

    /// Convert an expression into a normalized lookup spelling for deferred
    /// type or call resolution.
    ///
    /// Unwraps borrows (`&expr`) and parentheses, encodes struct literals
    /// `Foo { ... }` as `"Foo()"` (matching constructor call syntax), collapses
    /// UFCS paths `<T as Trait>::item` to `<base_type>.<item>` (stripping
    /// generic brackets; assumes `p.path.segments` is non-empty), normalizes
    /// ordinary paths via [`Self::path`], and falls back to raw source with
    /// `::` replaced by `.`.
    ///
    /// Args:
    /// - `expr`: Rust expression in the current module scope.
    ///
    /// Returns:
    /// Normalized lookup spelling for `expr`.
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
    /// Bind pattern variables to a type or deferred value expression.
    ///
    /// Handles bare identifiers (`Pat::Ident`), reference patterns (`&x`),
    /// explicit type ascriptions (`x: Foo`, preferring the explicit type over
    /// `value`), and tuple destructuring (`(a, b)`, projecting `#0`, `#1`, ...).
    /// Struct, slice, wildcard, and other complex patterns are silently skipped.
    ///
    /// Args:
    /// - `pat`: Pattern introducing local bindings.
    /// - `value`: Candidate type or deferred value expression (`=expr`, `=iter#iter`, `"?"`).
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
    /// Index an inline `mod foo { ... }` block or delegate an out-of-line
    /// `mod foo;` declaration to `attributes::module_file` (for `#[path = "..."]`).
    ///
    /// Inline modules carrying `#[path = ...]` record a coverage gap because
    /// inline `#[path]` overrides change where nested out-of-line modules live.
    /// Otherwise creates a `"module"` unit, switches `owner`, `scope`, and
    /// `module` while visiting its items, and restores all three afterward.
    ///
    /// Args:
    /// - `x`: Inline or out-of-line Rust `mod` item.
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
    /// Record named imports and re-exports from a `use` item via [`Collector::import`].
    ///
    /// Args:
    /// - `x`: Private `use` or `pub use` item.
    fn visit_item_use(&mut self, x: &ast::ItemUse) {
        self.import("", &x.tree);
    }
    /// Record a `type Alias = Target;` declaration in `self.f.value_aliases`
    /// using the normalized right-hand type.
    ///
    /// Args:
    /// - `x`: Type alias item in the current scope.
    fn visit_item_type(&mut self, x: &ast::ItemType) {
        self.f.alias_value(self.name(&id(&x.ident)), self.ty(&x.ty));
    }
    /// Define a `"class"` unit for a struct, extract any container and field
    /// `#[serde(...)]` callback paths via `attributes::serde`, and bind each
    /// field (using `"0"`, `"1"`, ... for tuple structs) to its normalized type.
    ///
    /// Args:
    /// - `x`: Named, tuple, or unit struct declaration.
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
    /// Define a single `"class"` unit for an enum and extract any `#[serde(...)]`
    /// callback paths from the enum, its variants, and variant fields via
    /// `attributes::serde`.
    ///
    /// Args:
    /// - `x`: Enum declaration, including all variants and fields.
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
    /// Define a `"class"` unit for a trait with its supertraits as `bases`,
    /// then visit its required and default methods with `self.class` set to the
    /// trait name.
    ///
    /// Args:
    /// - `x`: Trait declaration with optional supertraits and items.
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
    /// Visit an inherent or trait `impl` block, recording its methods and
    /// pushing an [`ImplBlock`] for local fold-in or cross-file linking.
    ///
    /// Unwraps references and smart pointers on the target via
    /// [`Collector::impl_target`] (skipping non-path targets entirely). Detects
    /// blanket impls (`impl<T: Bound> Trait for T`) via
    /// [`Collector::blanket_bounds`]; an unbounded blanket impl (`impl<T> Trait for T`)
    /// records a coverage gap and omits pushing an `ImplBlock` so it can't collide
    /// with a concrete type named `T`. Propagates `impl`-level generics
    /// (`self.impl_generics`) and `#[pymethods]` status (`self.python_methods`)
    /// to all methods in the block, then restores all enclosing state.
    ///
    /// Args:
    /// - `x`: Inherent or trait `impl` block.
    fn visit_item_impl(&mut self, x: &ast::ItemImpl) {
        let Some(receiver) = self.impl_target(x.self_ty.as_ref()) else {
            return;
        };
        let mut unbounded_blanket = false;
        let blanket_bounds = match self.blanket_bounds(&x.generics, &receiver) {
            Some(bounds) if bounds.is_empty() => {
                self.f.gaps.push(format!(
                    "unbounded blanket Rust impl for {receiver} at line {}",
                    x.span().start().line
                ));
                unbounded_blanket = true;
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
        if !unbounded_blanket {
            self.f.impl_blocks.push(ImplBlock {
                scope,
                receiver,
                contract: self.contract.clone(),
                methods: indices,
                blanket_bounds,
            });
        }
        self.class = old;
        self.contract = before;
        self.impl_generics = prev_generics;
        self.python_methods = methods;
    }
    /// Delegate a free or nested function item to [`Collector::function`].
    ///
    /// Args:
    /// - `x`: Function item in the current module or block.
    fn visit_item_fn(&mut self, x: &ast::ItemFn) {
        self.function(x.span(), &x.attrs, &x.sig, Some(&x.block));
    }
    /// Delegate an `impl` method to [`Collector::function`] under the current
    /// `self.class` and optional `self.contract`.
    ///
    /// Args:
    /// - `x`: Method item inside an inherent or trait `impl` block.
    fn visit_impl_item_fn(&mut self, x: &ast::ImplItemFn) {
        self.function(x.span(), &x.attrs, &x.sig, Some(&x.block));
    }
    /// Delegate a required or default trait method to [`Collector::function`] under
    /// the current trait `self.class`.
    ///
    /// Args:
    /// - `x`: Method item inside a `trait` block.
    fn visit_trait_item_fn(&mut self, x: &ast::TraitItemFn) {
        self.function(x.span(), &x.attrs, &x.sig, x.default.as_ref());
    }
    /// Record a `SiteKind::Call` for a function, associated-function, or
    /// computed call, attaching any UFCS trait qualifier (`<X as T>::f`) and
    /// `Access::Path` for multi-segment path callees.
    ///
    /// Path callees are not re-visited as separate `Reference` sites; computed
    /// callees (such as `(get_fn())()`) and all call arguments are walked
    /// normally.
    ///
    /// Args:
    /// - `x`: Call expression (`f(...)`, `Type::new(...)`, `<X as T>::f(...)`).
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
    /// Record a dot-syntax method call with `Access::Method` so lookup resolves
    /// through the receiver's value type rather than colliding with a module of
    /// the same name, then visit the receiver and arguments.
    ///
    /// Args:
    /// - `x`: Dot-syntax method call expression (`recv.method(...)`).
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
    /// Record a struct literal (`Foo { a: 1, ..rest }`) as a `SiteKind::Call`
    /// on the struct path (with `Access::Path` when qualified), then walk field
    /// initializers and any struct-update base.
    ///
    /// Args:
    /// - `x`: Struct construction expression.
    fn visit_expr_struct(&mut self, x: &ast::ExprStruct) {
        self.site(x.span(), SiteKind::Call, &self.path(&x.path), vec![]);
        self.qualify(&x.path);
        visit::visit_expr_struct(self, x);
    }
    /// Record a path used as a value (such as a function passed as a callback
    /// or a UFCS associated item `<T as Trait>::item`) as `SiteKind::Reference`,
    /// attaching any UFCS trait qualifier and `Access::Path` for multi-segment
    /// paths.
    ///
    /// Args:
    /// - `x`: Path expression in value position.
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
    /// Record a field access (`s.field` or `tuple.0`) as `SiteKind::Read` and
    /// visit its base expression. Note: this visitor does not track assignment
    /// LHS context, so field writes (`s.field = v`) are also recorded as reads.
    ///
    /// Args:
    /// - `x`: Named or numbered field access expression.
    fn visit_expr_field(&mut self, x: &ast::ExprField) {
        self.site(
            x.span(),
            SiteKind::Read,
            &self.src(x.span()).replace("::", "."),
            vec![],
        );
        self.visit_expr(&x.base);
    }
    /// Visit a `let` binding, walking the initializer and any `else` diverging
    /// branch and binding the pattern via [`Collector::bind_pattern`] to `={value}`
    /// (or `"?"` when uninitialized).
    ///
    /// Args:
    /// - `x`: Local `let` statement, optionally uninitialized or `let ... else`.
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
    /// Visit a `for` loop: walk the iterable in the enclosing scope, then bind
    /// the loop pattern to `={iter}#iter` inside a fresh `Scope::Local` so the
    /// loop variable does not leak into sibling code while uses in the body
    /// remain owned by `self.owner`.
    ///
    /// Args:
    /// - `x`: `for pat in expr { body }` expression.
    fn visit_expr_for_loop(&mut self, x: &ast::ExprForLoop) {
        self.visit_expr(&x.expr);
        let old = self.scope;
        self.scope = self.f.local_scope(&self.name(""));
        self.bind_pattern(&x.pat, &format!("={}#iter", self.value(&x.expr)));
        self.visit_block(&x.body);
        self.scope = old;
    }
    /// Visit a closure inside a fresh `Scope::Local` (keeping `self.owner` at
    /// the enclosing function) so closure parameters do not shadow sibling
    /// code. Annotated parameters keep their explicit type via
    /// [`Collector::bind_pattern`]; unannotated parameters bind to `"?"`.
    ///
    /// Args:
    /// - `x`: Closure expression (`|args| body`).
    fn visit_expr_closure(&mut self, x: &ast::ExprClosure) {
        let old = self.scope;
        self.scope = self.f.local_scope(&self.name(""));
        for pat in &x.inputs {
            self.bind_pattern(pat, "?");
        }
        self.visit_expr(&x.body);
        self.scope = old;
    }
    /// Record `SiteKind::Implicit` sites for `<base>.into_future` and
    /// `<base>.poll` on an `.await` expression, then visit `x.base` once so
    /// calls constructing the future are also indexed.
    ///
    /// Args:
    /// - `x`: `.await` expression.
    fn visit_expr_await(&mut self, x: &ast::ExprAwait) {
        let value = self.value(&x.base);
        for method in ["into_future", "poll"] {
            self.site(x.span(), SiteKind::Implicit, &join(&value, method), vec![]);
        }
        self.visit_expr(&x.base);
    }

    /// Index unexpanded macro invocations and `macro_rules!` definitions
    /// without interpreting macro grammar.
    ///
    /// Recognizes `include!`, `include_str!`, and `include_bytes!` (bare or
    /// prefixed with `std::`/`core::`): a single string-literal argument emits
    /// `SiteKind::Include` with the macro name in `args`, while a non-literal
    /// `include!` (which embeds computed Rust code) records a coverage gap
    /// (computed `include_str!`/`include_bytes!` do not).
    ///
    /// Walks all token trees iteratively (avoiding recursion overflow on deeply
    /// nested delimiters), emitting `SiteKind::Macro` for every identifier and
    /// every identifier-like word inside literals (computing exact sub-literal
    /// byte offsets from `self.src(span)`).
    ///
    /// Args:
    /// - `node`: Macro invocation or `macro_rules!` body in the current unit.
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

    /// Emit `SiteKind::NameInText` for whitespace-free string literals
    /// containing `::` or `.` (normalizing `::` to `.`). Ignores non-string
    /// literals and strings containing whitespace.
    ///
    /// Args:
    /// - `x`: Literal expression in the current unit.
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
