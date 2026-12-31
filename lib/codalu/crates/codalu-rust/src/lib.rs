//! Parse and extract file-local review facts from Rust source without invoking
//! `cargo`, expanding macros, or compiling project code.
//!
//! Call [`module`] to map a crate-relative `.rs` path into the `crate`
//! namespace (workspace callers prefix the crate name during linking), [`check`]
//! for a quick syntax parse, or [`extract`] to build file-local [`Facts`]:
//! - Structs, unions, enums, and traits are all modeled as `"class"` units in the shared
//!   cross-language index.
//! - After visiting a file, [`extract`] folds same-file concrete `impl` blocks
//!   into their local type definitions (adding trait contracts to `unit.bases`,
//!   even when the `impl` precedes the type), while retaining cross-file and
//!   blanket `impl` blocks in `Facts::impl_blocks` for linked-view
//!   resolution.
//! - Tokens inside macro invocations and `macro_rules!` definitions are indexed
//!   as uncertain `SiteKind::Macro` hits without expanding macros or evaluating
//!   `#[cfg(...)]`. Parse errors fall back to [`Facts::broken`] (word hits plus
//!   a coverage gap).

mod attributes;
mod pyo3;

use codalu_core::{Access, Facts, ImplBlock, LocalKind, Scope, SiteKind, Unit, join};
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
/// After walking the AST with `Collector`, folds same-file non-blanket
/// `impl Trait for Type` contracts onto `unit.bases` (so item order within the
/// file does not matter) and drops resolved same-file concrete `impl` blocks,
/// leaving cross-file and blanket blocks in `Facts::impl_blocks` for
/// whole-view linking. PyO3 `#[new]` constructor renames against
/// `#[pyclass(name = "...")]` and standard-library/external Rust trait
/// contracts are resolved post-link in `codalu-core`.
///
/// A `#!` line at the start is no code and counts for the offsets.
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
    // `parse_file` cuts a shebang line off before it counts. Spaces in its place keep the offsets.
    let parsed = syn::parse_file(source).and_then(|file| match &file.shebang {
        Some(line) => syn::parse_file(&(" ".repeat(line.len()) + &source[line.len()..])),
        None => Ok(file),
    });
    let file = match parsed {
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
        impl_generics: None,
    };
    c.visit_file(&file);
    let local: BTreeMap<_, _> =
        c.f.units
            .iter()
            .enumerate()
            .filter(|(_, u)| u.kind == "class")
            .map(|(i, u)| (u.name.clone(), i))
            .collect();
    c.f.impl_blocks.retain(|block| {
        if block.blanket_bounds.is_some() {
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

/// Extract the normalized name of a struct/tuple-struct member (`field` or `"0"`).
///
/// Args:
/// - `member`: Named identifier or unnamed tuple index member.
///
/// Returns:
/// Identifier string without `r#`, or the decimal tuple index.
fn member_name(member: &ast::Member) -> String {
    match member {
        ast::Member::Named(ident) => id(ident),
        ast::Member::Unnamed(index) => index.index.to_string(),
    }
}

/// Check whether a pattern is a rest-bound identifier (`rest @ ..`), which
/// matches a subslice rather than a single element.
///
/// Args:
/// - `pat`: Pattern element inside a tuple, tuple-struct, or slice pattern.
///
/// Returns:
/// `true` when `pat` binds a slice/rest subpattern via `@ ..`.
fn is_rest_ident(pat: &Pat) -> bool {
    matches!(
        pat,
        Pat::Ident(p) if p.subpat.as_ref().is_some_and(|(_, sub)| matches!(sub.as_ref(), Pat::Rest(_)))
    )
}

/// Unwrap reference, parenthesized, and grouped wrappers around a Rust `Type`.
///
/// Args:
/// - `t`: Rust type node to unwrap.
///
/// Returns:
/// Innermost non-reference, non-grouped `Type`.
fn unwrap_type(mut t: &Type) -> &Type {
    loop {
        match t {
            Type::Reference(r) => t = &r.elem,
            Type::Group(g) => t = &g.elem,
            Type::Paren(p) => t = &p.elem,
            _ => return t,
        }
    }
}

/// Extract the inner element `Type` when matching `Some(x)` against
/// `Option<T>`, `Ok(x)` against `Result<T, E>`, or `Err(e)` against
/// `Result<T, E>` in a typed pattern.
///
/// Args:
/// - `ts`: Tuple-struct pattern (`Some(...)`, `Ok(...)`, or `Err(...)`).
/// - `ty`: Unwrapped type annotation paired with `ts`.
///
/// Returns:
/// Matching generic type argument (`T` for `Some`/`Ok`, `E` for `Err`) when the
/// outer type and variant match, or `None`.
fn unwrap_option_result_type<'t>(ts: &ast::PatTupleStruct, ty: &'t Type) -> Option<&'t Type> {
    if ts.elems.len() != 1 || matches!(ts.elems[0], Pat::Rest(_)) || is_rest_ident(&ts.elems[0]) {
        return None;
    }
    let variant = ts.path.segments.last().map(|s| id(&s.ident))?;
    let (expected_type, arg_index) = match variant.as_str() {
        "Some" => ("Option", 0),
        "Ok" => ("Result", 0),
        "Err" => ("Result", 1),
        _ => return None,
    };
    let Type::Path(tp) = ty else {
        return None;
    };
    let seg = tp.path.segments.last()?;
    if id(&seg.ident) != expected_type {
        return None;
    }
    let ast::PathArguments::AngleBracketed(args) = &seg.arguments else {
        return None;
    };
    args.args
        .iter()
        .filter_map(|arg| match arg {
            ast::GenericArgument::Type(inner) => Some(inner),
            _ => None,
        })
        .nth(arg_index)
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

    /// Record the path of a variant, struct, or union in a pattern.
    ///
    /// Gives it `Access::Path` also for one segment: a pattern never names a
    /// local variable's value.
    ///
    /// Args:
    /// - `path`: Path as written in the pattern.
    fn pattern_path(&mut self, path: &ast::Path) {
        let name = self.path(path);
        self.site(path.span(), SiteKind::Reference, &name, vec![]);
        self.f.sites.last_mut().unwrap().access = Access::Path;
    }

    /// Translate a `self`, `super`, `self.*`, or `super.*` path into a
    /// file-relative dotted path (`.` for the file's own module, `..` for its
    /// parent, etc.).
    ///
    /// A leading `self` names the current module and may precede `super`
    /// (`self::super::x` is `super::x`). Each `super` segment pops one segment
    /// from `self.module` (enclosing inline `mod` blocks) until reaching file
    /// root, after which each additional `super` adds another leading `.`.
    /// Keeping paths relative to the file allows single-file [`Facts`] to remain
    /// independent of where the file is mounted in a crate.
    ///
    /// Args:
    /// - `path`: Dotted path equal to or starting with `self` or `super`.
    ///
    /// Returns:
    /// File-relative dotted path with one or more leading dots.
    fn relative(&self, path: &str) -> String {
        let mut tail = path.strip_prefix("self.").unwrap_or(path);
        let mut scope = self.module.as_str();
        let mut levels = 1;
        loop {
            if let Some(rest) = tail.strip_prefix("super.") {
                tail = rest;
            } else if tail == "super" {
                tail = "";
            } else {
                break;
            }
            if scope.is_empty() {
                levels += 1;
            } else {
                scope = scope.rsplit_once('.').map_or("", |p| p.0);
            }
            if tail.is_empty() {
                break;
            }
        }
        let suffix = if tail == "self" { "" } else { tail };
        format!("{}{}", ".".repeat(levels), join(scope, suffix))
    }
    /// Normalize a syntactic Rust path for lookup before crate-level linking.
    ///
    /// Expands `Self` and `Self::...` to `self.class` while that is set, which
    /// covers the signatures and direct members of a trait or `impl` block.
    /// Inside a method body `self.class` is empty and `Self` stays as written;
    /// [`Self::function`] records it there as a value alias of the type.
    /// Converts `self::...` and `super::...` via [`Self::relative`] and
    /// flattens all other paths with [`path_name`].
    ///
    /// Args:
    /// - `path`: Parsed Rust path in the current type and inline module context.
    ///
    /// Returns:
    /// Dotted lookup path, with `Self` expanded if `self.class` is set and
    /// relative prefixes normalized.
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
    /// Also discards relaxed bounds such as `?Sized`: they permit more types
    /// instead of requiring a trait, so `T: ?Sized` alone counts as unbounded.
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
                ast::TypeParamBound::Trait(t)
                    if !matches!(t.modifier, ast::TraitBoundModifier::Maybe(_)) =>
                {
                    Some(self.path(&t.path))
                }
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
    /// Recursively unwrap references, grouping/parentheses, and
    /// `Box`/`Arc`/`Rc`/`Pin` wrappers (via the first type argument) around an
    /// `impl` self type.
    ///
    /// Args:
    /// - `t`: Self type written on an inherent or trait `impl` block.
    ///
    /// Returns:
    /// Innermost unwrapped `Type`.
    fn unwrap_impl_type<'t>(&self, mut t: &'t Type) -> &'t Type {
        loop {
            match t {
                Type::Reference(r) => t = &r.elem,
                Type::Group(g) => t = &g.elem,
                Type::Paren(g) => t = &g.elem,
                Type::Path(p) => {
                    if let Some(seg) = p.path.segments.last()
                        && matches!(seg.ident.to_string().as_str(), "Box" | "Arc" | "Rc" | "Pin")
                        && let ast::PathArguments::AngleBracketed(a) = &seg.arguments
                        && let Some(inner) = a.args.iter().find_map(|arg| match arg {
                            ast::GenericArgument::Type(ty) => Some(ty),
                            _ => None,
                        })
                    {
                        t = inner;
                        continue;
                    }
                    return t;
                }
                _ => return t,
            }
        }
    }

    /// Recover the underlying type path of an `impl` target by unwrapping
    /// references, grouping/parentheses, and `Box`/`Arc`/`Rc`/`Pin` wrappers.
    ///
    /// Args:
    /// - `t`: Self type written on an inherent or trait `impl` block.
    ///
    /// Returns:
    /// Normalized dotted type path without generic arguments, or `None` for
    /// non-path targets (such as slices, tuples, trait objects, or raw pointers).
    fn impl_target(&self, t: &Type) -> Option<String> {
        match self.unwrap_impl_type(t) {
            Type::Path(p) => Some(self.path(&p.path)),
            _ => None,
        }
    }

    /// Sanitize an arbitrary Rust `Type` into an identifier-safe tag containing
    /// only alphanumerics (Unicode included) and underscores for synthetic `impl`
    /// target names.
    ///
    /// Includes array lengths, `const`/`mut` pointer qualifiers, function-pointer
    /// parameter/return tags, and `dyn` trait bounds. The tag is deterministic but
    /// not unique: it leaves out references, lifetimes, and generic arguments, so
    /// `[Vec<u8>]` and `[Vec<u16>]` share the tag `slice_Vec`.
    ///
    /// Args:
    /// - `t`: Rust type node to summarize.
    ///
    /// Returns:
    /// Identifier-safe string with no `.`, `#`, or bracket delimiters.
    fn type_tag(&self, t: &Type) -> String {
        let clean = |s: &str| {
            s.chars()
                .map(|c| if c.is_alphanumeric() { c } else { '_' })
                .collect::<String>()
        };
        match unwrap_type(t) {
            Type::Path(p) => clean(&self.path(&p.path)),
            Type::Slice(s) => format!("slice_{}", self.type_tag(&s.elem)),
            Type::Array(a) => format!(
                "array_{}_{}",
                self.type_tag(&a.elem),
                clean(self.src(a.len.span()))
            ),
            Type::Tuple(t) if t.elems.is_empty() => "unit".into(),
            Type::Tuple(t) => format!(
                "tuple_{}",
                t.elems
                    .iter()
                    .map(|e| self.type_tag(e))
                    .collect::<Vec<_>>()
                    .join("_")
            ),
            Type::TraitObject(t) => {
                let bounds = self.bounds(&t.bounds);
                if bounds.is_empty() {
                    "dyn".into()
                } else {
                    format!("dyn_{}", bounds.join("_").replace('.', "_"))
                }
            }
            Type::BareFn(f) => {
                let inputs = f
                    .inputs
                    .iter()
                    .map(|a| self.type_tag(&a.ty))
                    .collect::<Vec<_>>()
                    .join("_");
                let ret = match &f.output {
                    ast::ReturnType::Default => "unit".into(),
                    ast::ReturnType::Type(_, r) => self.type_tag(r),
                };
                format!("fn_{inputs}_ret_{ret}")
            }
            Type::Ptr(p) => format!(
                "ptr_{}_{}",
                if p.mutability.is_some() {
                    "mut"
                } else {
                    "const"
                },
                self.type_tag(&p.elem)
            ),
            Type::Never(_) => "never".into(),
            Type::Macro(m) => format!("macro_{}", path_name(&m.mac.path).replace('.', "_")),
            _ => "impl".into(),
        }
    }

    /// Synthesize a deterministic, dot-free receiver unit prefix for a non-path
    /// `impl` target (such as `[u8]`, `(u32, u32)`, `dyn Trait`, `fn()`, or `*const T`).
    ///
    /// Starts with `@` and avoids `.`, `#`, `[`, `]`, `<`, `>`, `(`, and `)`
    /// so `codalu-core` never mistakes it for a module hierarchy, generic type,
    /// or duplicate suffix.
    ///
    /// Args:
    /// - `t`: Self type written on a non-path `impl` block.
    ///
    /// Returns:
    /// Synthetic receiver identifier starting with `@`.
    fn non_path_impl_target(&self, t: &Type) -> String {
        format!("@{}", self.type_tag(self.unwrap_impl_type(t)))
    }

    /// Extract a plain non-generic path string from a `type` alias RHS when
    /// it can double as a value/constructor path alias.
    ///
    /// The path is normalized with [`Self::path`], so a `crate.` prefix and the
    /// leading dots of a relative path are kept.
    ///
    /// Args:
    /// - `t`: Right-hand side `Type` of a non-generic `type` alias item.
    ///
    /// Returns:
    /// Dotted path string for an unparameterized `Type::Path`, or `None`.
    fn simple_path_alias(&self, mut t: &Type) -> Option<String> {
        loop {
            match t {
                Type::Group(g) => t = &g.elem,
                Type::Paren(p) => t = &p.elem,
                Type::Path(p)
                    if p.qself.is_none()
                        && p.path.segments.iter().all(|s| s.arguments.is_empty()) =>
                {
                    return Some(self.path(&p.path));
                }
                _ => return None,
            }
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
    /// vector if unbounded or only `?Sized`), or `None` for a concrete `impl`.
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

    /// Register a review unit in `self.f`, record any trait-impl metadata in
    /// `Facts::impl_traits`, and extract any PyO3 export metadata via
    /// `pyo3::record`.
    ///
    /// For `"method"` units inside an `impl Trait for Type` block, inserts
    /// `(enclosing_scope, raw_trait)` into `self.f.impl_traits` so `codalu-core`
    /// can resolve project traits and classify standard/external trait contracts
    /// post-link. Panics if `span` or `end` are out of bounds, inverted, or not
    /// valid UTF-8 boundaries.
    ///
    /// Args:
    /// - `span`: Full byte span of the declaration in `self.source`.
    /// - `name`: File-local qualified name of the unit.
    /// - `kind`: Unit category (`"module"`, `"class"`, `"function"`, `"method"`, or
    ///   `"get"`/`"set"` for the accessors of a PyO3 field).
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
                leaves_scope: attrs.iter().any(|a| !a.path().is_ident("doc")),
                ..Default::default()
            },
            self.source,
        );
        if kind == "method"
            && let Some(contract) = &self.contract
        {
            let unit_name = self.f.units[index].name.clone();
            let scope = self.f.scope_name(self.scope).to_owned();
            self.f
                .impl_traits
                .insert(unit_name, (scope, contract.clone()));
        }
        pyo3::record(&mut self.f, index, attrs, self.python_methods);
        index
    }
    /// Index a free function, nested function, trait method, or `impl` method.
    ///
    /// For methods (`!self.class.is_empty()`), inherits the enclosing `impl`'s
    /// generic bounds (`self.impl_generics`) before applying the method's own
    /// generics, binds `self` to `self.class`, and aliases `Self` inside the
    /// body. Temporarily clears `self.class`, `self.contract`,
    /// `self.python_methods` and `self.impl_generics` while visiting `body`, so
    /// any nested `fn helper()` inside a method is recorded as a local free
    /// function rather than another method on `self.class`, and the methods of
    /// a nested trait are neither PyO3 exports nor given the outer `impl`'s
    /// generic bounds.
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
            match param {
                ast::FnArg::Receiver(_) => {
                    let n = "self".to_owned();
                    let ty = self.class.clone();
                    self.f.bind(self.name(&n), ty.clone());
                    self.f.units[i].params.push((n, ty));
                }
                ast::FnArg::Typed(v) => {
                    self.visit_pat(&v.pat);
                    let ty = self.ty(&v.ty);
                    let n = match v.pat.as_ref() {
                        Pat::Ident(p) if p.subpat.is_none() => {
                            let name = id(&p.ident);
                            self.f.bind(self.name(&name), ty.clone());
                            name
                        }
                        other => {
                            self.bind_typed_pattern(other, &v.ty, None);
                            self.src(other.span()).to_owned()
                        }
                    };
                    self.f.units[i].params.push((n, ty));
                }
            }
        }
        if let ast::ReturnType::Type(_, t) = &sig.output {
            self.f.units[i].returns = self.ty(t);
        }
        let class = std::mem::take(&mut self.class);
        let contract = self.contract.take();
        let python_methods = std::mem::take(&mut self.python_methods);
        let impl_generics = self.impl_generics.take();
        if let Some(block) = body {
            if method {
                self.f.alias_value(self.name("Self"), class.clone());
            }
            self.visit_block(block);
        }
        self.class = class;
        self.contract = contract;
        self.python_methods = python_methods;
        self.impl_generics = impl_generics;
        (self.scope, self.owner) = before;
    }

    /// Recursively record `use` imports, re-exports, and glob imports into
    /// `self.f.imports` and `self.f.sites`.
    ///
    /// Grouped `self` (`use a::b::{self, c}` or `use a::b::{self as x}`) strips
    /// `.self` and binds the parent module name (or alias). Glob imports
    /// (`use foo::*`) record `"*"` under the current scope so wildcard imports
    /// remain visible to resolution and impact queries. `self` and `super`
    /// paths are normalized via [`Self::relative`], while `crate.` and external
    /// crate paths stay as written for crate-level linking. Emits
    /// `SiteKind::Alias` for renames and `SiteKind::Import` otherwise.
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
            ast::UseTree::Glob(_) => (join(prefix, "*"), "*".to_owned(), false),
            ast::UseTree::Name(n) => (join(prefix, &id(&n.ident)), id(&n.ident), false),
            ast::UseTree::Rename(n) => (join(prefix, &id(&n.ident)), id(&n.rename), true),
        };
        if let Some(module) = full.strip_suffix(".self") {
            if !alias {
                local = module.rsplit('.').next().unwrap_or(module).to_owned();
            }
            full = module.into();
        }
        let dst = if matches!(full.as_str(), "super" | "self")
            || full.starts_with("super.")
            || full.starts_with("self.")
        {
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
    /// Unwraps borrows (`&expr`), dereferences (`*expr`), groups, and
    /// parentheses; strips turbofish arguments and normalizes `self`/`super`
    /// paths across calls, method calls, fields, indexing, `?`, and `.await`;
    /// encodes struct literals `Foo { ... }` as `"Foo()"`; collapses UFCS paths
    /// `<T as Trait>::item` to `<base_type>.<item>`; and falls back to raw
    /// source with `::` replaced by `.`. Standard smart-pointer `new(...)`
    /// unwrapping is deferred to post-link resolution in `codalu-core` so local
    /// or later-declared types with the same name are never misclassified.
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
            Expr::Group(g) => self.value(&g.expr),
            Expr::Unary(u) if matches!(u.op, ast::UnOp::Deref(_)) => self.value(&u.expr),
            Expr::Struct(s) => format!("{}()", self.path(&s.path)),
            Expr::Path(p) if p.qself.is_some() => {
                let raw = self.ty(&p.qself.as_ref().unwrap().ty);
                let base = raw.split('[').next().unwrap_or(&raw);
                join(base, &id(&p.path.segments.last().unwrap().ident))
            }
            Expr::Path(p) => self.path(&p.path),
            Expr::Call(c) => {
                let args = c
                    .args
                    .iter()
                    .map(|a| self.value(a))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("{}({args})", self.value(&c.func))
            }
            Expr::MethodCall(m) => {
                let args = m
                    .args
                    .iter()
                    .map(|a| self.value(a))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("{}.{}({args})", self.value(&m.receiver), id(&m.method))
            }
            Expr::Field(f) => join(&self.value(&f.base), &member_name(&f.member)),
            Expr::Index(ix) => format!("{}[{}]", self.value(&ix.expr), self.value(&ix.index)),
            Expr::Try(t) => format!("{}?", self.value(&t.expr)),
            Expr::Await(a) => format!("{}.await", self.value(&a.base)),
            _ => self.src(expr.span()).replace("::", "."),
        }
    }

    /// Bind pattern variables using an explicit Rust type AST (`ty`) and an
    /// optional deferred RHS value expression (`value`).
    ///
    /// Extracts element types for tuples, slices/arrays, and `Some`/`Ok`/`Err`
    /// on `Option<T>`/`Result<T, E>`. For struct and non-option tuple-struct
    /// patterns (`let Boxed { x }: Boxed = b`), falls back to field projections
    /// on `value` when available instead of discarding `value`, and taints any
    /// remaining unprojectable bindings with `"?"` so shadowed outer bindings
    /// never falsely rule out callers.
    ///
    /// Args:
    /// - `pat`: Pattern introducing local bindings.
    /// - `ty`: Explicit Rust type annotation matched against `pat`.
    /// - `value`: Optional deferred RHS value (`=scope\0expr`) when `pat` comes from `let`.
    fn bind_typed_pattern(&mut self, pat: &Pat, ty: &Type, value: Option<&str>) {
        let unwrapped = unwrap_type(ty);
        match pat {
            Pat::Ident(p) => {
                self.f.bind(self.name(&id(&p.ident)), self.ty(ty));
                if let Some((_, sub)) = &p.subpat {
                    self.bind_typed_pattern(sub, ty, value);
                }
            }
            Pat::Reference(p) => self.bind_typed_pattern(&p.pat, ty, value),
            Pat::Paren(p) => self.bind_typed_pattern(&p.pat, ty, value),
            Pat::Type(t) => self.bind_typed_pattern(&t.pat, &t.ty, value),
            Pat::Tuple(t) => {
                let elems = match unwrapped {
                    Type::Tuple(tt) => Some(&tt.elems),
                    _ => None,
                };
                let mut saw_rest = false;
                for (i, p) in t.elems.iter().enumerate() {
                    if matches!(p, Pat::Rest(_)) {
                        saw_rest = true;
                        continue;
                    }
                    if !saw_rest
                        && !is_rest_ident(p)
                        && let Some(elem_ty) = elems.and_then(|e| e.get(i))
                    {
                        let projected = value
                            .filter(|v| v.starts_with('='))
                            .map(|v| format!("{v}#{i}"));
                        self.bind_typed_pattern(p, elem_ty, projected.as_deref());
                    } else {
                        self.bind_pattern(p, "?");
                    }
                }
            }
            Pat::Slice(s) => {
                let elem_ty = match unwrapped {
                    Type::Slice(ts) => Some(ts.elem.as_ref()),
                    Type::Array(ta) => Some(ta.elem.as_ref()),
                    _ => None,
                };
                for p in &s.elems {
                    if matches!(p, Pat::Rest(_)) {
                        continue;
                    }
                    if !is_rest_ident(p)
                        && let Some(et) = elem_ty
                    {
                        let projected = value
                            .filter(|v| v.starts_with('='))
                            .map(|v| format!("{v}#iter"));
                        self.bind_typed_pattern(p, et, projected.as_deref());
                    } else {
                        self.bind_pattern(p, "?");
                    }
                }
            }
            Pat::TupleStruct(ts) => {
                if let Some(inner_ty) = unwrap_option_result_type(ts, unwrapped) {
                    self.bind_typed_pattern(&ts.elems[0], inner_ty, None);
                } else if let Some(v) = value.filter(|v| v.starts_with('=')) {
                    self.bind_pattern(pat, v);
                } else {
                    for p in &ts.elems {
                        self.bind_pattern(p, "?");
                    }
                }
            }
            Pat::Struct(ps) => {
                if let Some(v) = value.filter(|v| v.starts_with('=')) {
                    self.bind_pattern(pat, v);
                } else {
                    for fp in &ps.fields {
                        self.bind_pattern(&fp.pat, "?");
                    }
                }
            }
            Pat::Or(o) => {
                for case in &o.cases {
                    self.bind_typed_pattern(case, ty, value);
                }
            }
            _ => self.bind_pattern(pat, "?"),
        }
    }

    /// Bind pattern variables to a deferred value expression (`=scope\0expr`)
    /// or `"?"`.
    ///
    /// Recursively handles identifiers (including `x @ pat`), references,
    /// parenthesized patterns, type ascriptions (delegating to
    /// [`Self::bind_typed_pattern`]), tuples (`#i`), `Some`/`Ok` (`#0`),
    /// `Err` (`#1`), other tuple-structs (`.i`), named struct patterns
    /// (`.field`), slices (`#iter`), and `or` patterns. Unknown or rest-shifted
    /// subpatterns receive `"?"` so shadowed identifiers never inherit an
    /// unrelated outer type.
    ///
    /// Args:
    /// - `pat`: Pattern introducing local bindings.
    /// - `value`: Deferred value expression (`=scope\0expr`) or `"?"`.
    fn bind_pattern(&mut self, pat: &Pat, value: &str) {
        match pat {
            Pat::Ident(p) => {
                self.f.bind(self.name(&id(&p.ident)), value.into());
                if let Some((_, sub)) = &p.subpat {
                    self.bind_pattern(sub, value);
                }
            }
            Pat::Reference(p) => self.bind_pattern(&p.pat, value),
            Pat::Paren(p) => self.bind_pattern(&p.pat, value),
            Pat::Type(t) => self.bind_typed_pattern(&t.pat, &t.ty, Some(value)),
            Pat::Tuple(t) => {
                let mut saw_rest = false;
                for (i, p) in t.elems.iter().enumerate() {
                    if matches!(p, Pat::Rest(_)) {
                        saw_rest = true;
                        continue;
                    }
                    if !saw_rest && !is_rest_ident(p) && value.starts_with('=') {
                        self.bind_pattern(p, &format!("{value}#{i}"));
                    } else {
                        self.bind_pattern(p, "?");
                    }
                }
            }
            Pat::TupleStruct(ts) => {
                let unwrap_slot = (ts.elems.len() == 1)
                    .then(|| {
                        ts.path
                            .segments
                            .last()
                            .and_then(|s| match id(&s.ident).as_str() {
                                "Some" | "Ok" => Some(0),
                                "Err" => Some(1),
                                _ => None,
                            })
                    })
                    .flatten();
                let mut saw_rest = false;
                for (i, p) in ts.elems.iter().enumerate() {
                    if matches!(p, Pat::Rest(_)) {
                        saw_rest = true;
                        continue;
                    }
                    if !saw_rest && !is_rest_ident(p) && value.starts_with('=') {
                        if let Some(slot) = unwrap_slot {
                            self.bind_pattern(p, &format!("{value}#{slot}"));
                        } else {
                            self.bind_pattern(p, &format!("{value}.{i}"));
                        }
                    } else {
                        self.bind_pattern(p, "?");
                    }
                }
            }
            Pat::Struct(ps) => {
                for fp in &ps.fields {
                    if value.starts_with('=') {
                        let field = member_name(&fp.member);
                        self.bind_pattern(&fp.pat, &format!("{value}.{field}"));
                    } else {
                        self.bind_pattern(&fp.pat, "?");
                    }
                }
            }
            Pat::Slice(s) => {
                for p in &s.elems {
                    if matches!(p, Pat::Rest(_)) {
                        continue;
                    }
                    if !is_rest_ident(p) && value.starts_with('=') {
                        self.bind_pattern(p, &format!("{value}#iter"));
                    } else {
                        self.bind_pattern(p, "?");
                    }
                }
            }
            Pat::Or(o) => {
                for case in &o.cases {
                    self.bind_pattern(case, value);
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
    /// Inline modules carrying `#[path = ...]`, also inside `#[cfg_attr(...)]`,
    /// record a coverage gap because inline `#[path]` overrides change where
    /// nested out-of-line modules live. Uses through those nested modules resolve
    /// as if the override were not there.
    ///
    /// For every inline module, creates a `"module"` unit, switches `owner`,
    /// `scope`, and `module` while visiting its items, and restores all three
    /// afterward.
    ///
    /// Args:
    /// - `x`: Inline or out-of-line Rust `mod` item.
    fn visit_item_mod(&mut self, x: &ast::ItemMod) {
        let name = self.name(&id(&x.ident));
        let Some((_, items)) = &x.content else {
            if self.f.scope_name(self.scope) == self.module {
                self.f.submodules.insert(name.clone());
            }
            attributes::module_file(&mut self.f, self.owner, &self.module, name, &x.attrs);
            return;
        };
        if x.attrs.iter().any(|a| a.path().is_ident("path")) {
            self.f
                .gaps
                .push(format!("path override on inline Rust module {name}"));
        }
        attributes::conditional_path(&mut self.f, &name, &x.attrs);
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
    /// Record a `type Alias = Target;` declaration in `self.f.type_aliases`
    /// (storing `"?"` for generic aliases) and, for simple non-generic paths,
    /// also in `self.f.value_aliases` so path-alias diffs and constructors
    /// track reassignments.
    ///
    /// Args:
    /// - `x`: Type alias item in the current scope.
    fn visit_item_type(&mut self, x: &ast::ItemType) {
        let name = self.name(&id(&x.ident));
        if x.generics.type_params().next().is_some() {
            self.f.type_aliases.insert(name, "?".into());
            return;
        }
        let ty = self.ty(&x.ty);
        self.f.type_aliases.insert(name.clone(), ty);
        if let Some(simple) = self.simple_path_alias(&x.ty) {
            self.f.alias_value(name, simple);
        }
    }
    /// Record a `const NAME: Type = ...;` item's declared type in `self.f.types`
    /// and descend into its initializer expression.
    ///
    /// Args:
    /// - `x`: Module- or block-level constant item.
    fn visit_item_const(&mut self, x: &ast::ItemConst) {
        self.f.bind(self.name(&id(&x.ident)), self.ty(&x.ty));
        visit::visit_item_const(self, x);
    }
    /// Record a `static NAME: Type = ...;` item's declared type in `self.f.types`
    /// and descend into its initializer expression.
    ///
    /// Args:
    /// - `x`: Module- or block-level static item.
    fn visit_item_static(&mut self, x: &ast::ItemStatic) {
        self.f.bind(self.name(&id(&x.ident)), self.ty(&x.ty));
        visit::visit_item_static(self, x);
    }
    /// Record an associated `const NAME: Type = ...;` inside an `impl` block
    /// under `self.class` and descend into its initializer expression.
    ///
    /// Args:
    /// - `x`: Associated constant item inside an `impl` block.
    fn visit_impl_item_const(&mut self, x: &ast::ImplItemConst) {
        let key = if self.class.is_empty() {
            self.name(&id(&x.ident))
        } else {
            join(&self.class, &id(&x.ident))
        };
        self.f.bind(key, self.ty(&x.ty));
        visit::visit_impl_item_const(self, x);
    }
    /// Record an associated `const NAME: Type;` inside a `trait` block under
    /// `self.class` and descend into any default initializer expression.
    ///
    /// Args:
    /// - `x`: Associated constant declaration inside a `trait` block.
    fn visit_trait_item_const(&mut self, x: &ast::TraitItemConst) {
        let key = if self.class.is_empty() {
            self.name(&id(&x.ident))
        } else {
            join(&self.class, &id(&x.ident))
        };
        self.f.bind(key, self.ty(&x.ty));
        visit::visit_trait_item_const(self, x);
    }
    /// Define a `"class"` unit for a struct, extract any container and field
    /// `#[serde(...)]` callback paths via `attributes::serde`, bind each field
    /// (using `"0"`, `"1"`, ... for tuple structs) to its normalized type, and
    /// register PyO3 field getter/setter units for `#[pyclass(get_all, set_all)]`
    /// or `#[pyo3(get, set)]`, on tuple fields as on named ones. When PyO3's
    /// `rename_all` leaves a field's Python name unknown, records a coverage
    /// gap and exports the accessors under the Rust name.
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
            let field_ty = self.ty(&field.ty);
            self.f.bind(join(&name, &n), field_ty.clone());
            let (get, set, py_name) = pyo3::field_accessors(&x.attrs, &field.attrs, &n);
            if (get || set) && py_name.is_none() {
                self.f.gaps.push(format!(
                    "unknown Python name of PyO3 field {name}.{n} (rename_all) at line {}",
                    field.span().start().line
                ));
            }
            let py_name = py_name.unwrap_or_else(|| n.clone());
            if get {
                let u = self.declaration(
                    field.span(),
                    join(&name, &n),
                    "get",
                    &field.attrs,
                    field.span().byte_range().end,
                    vec![],
                );
                self.f.units[u].returns = field_ty.clone();
                pyo3::export_field(
                    &mut self.f,
                    u,
                    py_name.clone(),
                    codalu_core::PythonOperation::Getter,
                );
            }
            if set {
                let u = self.declaration(
                    field.span(),
                    join(&name, &n),
                    "set",
                    &field.attrs,
                    field.span().byte_range().end,
                    vec![],
                );
                self.f.units[u].params.push(("value".to_owned(), field_ty));
                pyo3::export_field(
                    &mut self.f,
                    u,
                    py_name,
                    codalu_core::PythonOperation::Setter,
                );
            }
        }
    }
    /// Define a single `"class"` unit for an enum, register file-relative
    /// `<Enum>.<Variant>` aliases pointing back to the enum so variant paths and
    /// constructors in expressions and patterns resolve on `impact(<Enum>)`, and
    /// extract any `#[serde(...)]` callback paths from the enum, its variants, and
    /// variant fields via `attributes::serde`. Uses in explicit discriminants
    /// (`Low = base()`) belong to the enum.
    ///
    /// Args:
    /// - `x`: Enum declaration, including all variants and fields.
    fn visit_item_enum(&mut self, x: &ast::ItemEnum) {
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
        let target = format!(".{name}");
        for variant in &x.variants {
            let vname = id(&variant.ident);
            self.f.alias(join(&name, &vname), target.clone());
            attributes::serde(&mut self.f, index, &variant.attrs);
            for field in &variant.fields {
                attributes::serde(&mut self.f, index, &field.attrs);
            }
            if let Some((_, value)) = &variant.discriminant {
                let owner = std::mem::replace(&mut self.owner, index);
                self.visit_expr(value);
                self.owner = owner;
            }
        }
    }
    /// Define a `"class"` unit for a union and bind each field to its normalized
    /// type. Uses in the field types, such as an array's length, belong to the union.
    ///
    /// Args:
    /// - `x`: Union declaration.
    fn visit_item_union(&mut self, x: &ast::ItemUnion) {
        let name = self.name(&id(&x.ident));
        let index = self.declaration(
            x.span(),
            name.clone(),
            "class",
            &x.attrs,
            x.span().byte_range().end,
            vec![],
        );
        let owner = std::mem::replace(&mut self.owner, index);
        for field in &x.fields.named {
            if let Some(ident) = &field.ident {
                self.f.bind(join(&name, &id(ident)), self.ty(&field.ty));
            }
            self.visit_type(&field.ty);
        }
        self.owner = owner;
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
        let idx = self.declaration(
            x.span(),
            name.clone(),
            "class",
            &x.attrs,
            x.brace_token.span.open().byte_range().start,
            bases,
        );
        self.f.units[idx].is_trait = true;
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
    /// [`Collector::impl_target`]. For non-path targets (such as slices, tuples,
    /// `dyn Trait`, fn pointers, or raw pointers), records a coverage gap and
    /// uses a synthetic dot-free target via [`Collector::non_path_impl_target`]
    /// so inner calls and trait obligations are still extracted instead of
    /// silently dropped. Detects blanket impls (`impl<T: Bound> Trait for T`)
    /// via [`Collector::blanket_bounds`]; an unbounded blanket impl
    /// (`impl<T> Trait for T` or `impl<T: ?Sized> Trait for T`) also records a
    /// coverage gap, because it is not linked to the types it covers.
    /// Propagates `impl`-level generics (`self.impl_generics`) and `#[pymethods]`
    /// status (`self.python_methods`) to all methods in the block, then restores
    /// all enclosing state.
    ///
    /// Args:
    /// - `x`: Inherent or trait `impl` block.
    fn visit_item_impl(&mut self, x: &ast::ItemImpl) {
        let (receiver, non_path) = match self.impl_target(x.self_ty.as_ref()) {
            Some(receiver) => (receiver, false),
            None => {
                self.f.gaps.push(format!(
                    "non-path Rust impl target at line {}",
                    x.span().start().line
                ));
                (self.non_path_impl_target(x.self_ty.as_ref()), true)
            }
        };
        let blanket_bounds = if non_path {
            None
        } else {
            self.blanket_bounds(&x.generics, &receiver)
        };
        if blanket_bounds.as_ref().is_some_and(Vec::is_empty) {
            self.f.gaps.push(format!(
                "unbounded blanket Rust impl for {receiver} at line {}",
                x.span().start().line
            ));
        }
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
        if !non_path {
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
            &join(&self.value(&x.base), &member_name(&x.member)),
            vec![],
        );
        self.visit_expr(&x.base);
    }
    /// Record the variant or struct a pattern such as `Status::Done(n)` names as
    /// `SiteKind::Reference`, then visit the patterns inside.
    ///
    /// The visitors of `match`, `let`, `for`, closures, and functions call
    /// `visit_pat` for these sites and bind the variables on their own. Paths
    /// without fields come to [`Self::visit_expr_path`], and literals, ranges, and
    /// macros in a pattern are visited like those in an expression.
    ///
    /// Args:
    /// - `x`: Tuple-struct pattern.
    fn visit_pat_tuple_struct(&mut self, x: &ast::PatTupleStruct) {
        self.pattern_path(&x.path);
        visit::visit_pat_tuple_struct(self, x);
    }
    /// Record the variant, struct, or union a pattern such as `Point { x, .. }`
    /// names as `SiteKind::Reference`, then visit the patterns of its fields.
    ///
    /// Args:
    /// - `x`: Struct pattern.
    fn visit_pat_struct(&mut self, x: &ast::PatStruct) {
        self.pattern_path(&x.path);
        visit::visit_pat_struct(self, x);
    }
    /// Record a bare name in a pattern that may be a variant or a unit struct
    /// (`Active` after `use Status::*`) as `SiteKind::Reference`, then visit the
    /// pattern after `@`.
    ///
    /// The syntax does not tell such a name from a new variable, so only names that
    /// start with a capital letter are recorded, as Rust's naming rules ask for. The
    /// name is bound as a variable too.
    ///
    /// Args:
    /// - `x`: Identifier pattern.
    fn visit_pat_ident(&mut self, x: &ast::PatIdent) {
        if x.by_ref.is_none()
            && x.mutability.is_none()
            && x.subpat.is_none()
            && id(&x.ident).starts_with(char::is_uppercase)
        {
            self.pattern_path(&x.ident.clone().into());
        }
        visit::visit_pat_ident(self, x);
    }
    /// Visit a `let` binding, walking the initializer and any `else` diverging
    /// branch before binding the pattern via [`Collector::bind_pattern`] to
    /// `={scope}\0{value}` (or `"?"` when uninitialized).
    ///
    /// Args:
    /// - `x`: Local `let` statement, optionally uninitialized or `let ... else`.
    fn visit_local(&mut self, x: &ast::Local) {
        if let Some(init) = &x.init {
            self.visit_expr(&init.expr);
            if let Some((_, e)) = &init.diverge {
                self.visit_expr(e);
            }
            self.visit_pat(&x.pat);
            let value = format!(
                "={}\0{}",
                self.f.scope_name(self.scope),
                self.value(&init.expr)
            );
            self.bind_pattern(&x.pat, &value);
        } else {
            self.visit_pat(&x.pat);
            self.bind_pattern(&x.pat, "?");
        }
    }
    /// Visit an `if let` or `while let` pattern-matching expression, evaluating
    /// its scrutinee in the current scope and introducing a fresh `Scope::Local`
    /// for the bound pattern variables so chained `let` conditions and the
    /// following branch body see them without leaking to sibling branches.
    ///
    /// Args:
    /// - `x`: `let pat = expr` condition expression.
    fn visit_expr_let(&mut self, x: &ast::ExprLet) {
        let prev = self.scope;
        let origin = self.f.scope_name(prev).to_owned();
        self.visit_expr(&x.expr);
        let parent = self.f.scope_name(prev).to_owned();
        self.scope = self.f.local_scope(&parent, "let", LocalKind::Block);
        let value = format!("={origin}\0{}", self.value(&x.expr));
        self.visit_pat(&x.pat);
        self.bind_pattern(&x.pat, &value);
    }
    /// Visit an `if` / `if let` expression with isolated `Scope::Local` scopes
    /// for its `then` and `else` branches so condition and block bindings do not
    /// escape to sibling code.
    ///
    /// Args:
    /// - `x`: Conditional expression, optionally with `let` bindings or an `else` branch.
    fn visit_expr_if(&mut self, x: &ast::ExprIf) {
        let old = self.scope;
        self.visit_expr(&x.cond);
        let cond_scope = self.scope;
        let then_parent = self.f.scope_name(cond_scope).to_owned();
        self.scope = self.f.local_scope(&then_parent, "then", LocalKind::Block);
        self.visit_block(&x.then_branch);
        self.scope = old;
        if let Some((_, else_branch)) = &x.else_branch {
            let else_parent = self.f.scope_name(old).to_owned();
            self.scope = self.f.local_scope(&else_parent, "else", LocalKind::Block);
            self.visit_expr(else_branch);
            self.scope = old;
        }
    }
    /// Visit a `while` / `while let` loop with isolated condition and body
    /// scopes so pattern and local bindings stay confined to the loop.
    ///
    /// Args:
    /// - `x`: Conditional loop expression.
    fn visit_expr_while(&mut self, x: &ast::ExprWhile) {
        let old = self.scope;
        self.visit_expr(&x.cond);
        let cond_scope = self.scope;
        let body_parent = self.f.scope_name(cond_scope).to_owned();
        self.scope = self.f.local_scope(&body_parent, "while", LocalKind::Block);
        self.visit_block(&x.body);
        self.scope = old;
    }
    /// Visit an unconditional `loop` inside a fresh `Scope::Local` so bindings
    /// inside the loop body do not leak outward.
    ///
    /// Args:
    /// - `x`: Infinite `loop { ... }` expression.
    fn visit_expr_loop(&mut self, x: &ast::ExprLoop) {
        let old = self.scope;
        self.scope = self.f.local_scope(&self.name(""), "loop", LocalKind::Block);
        self.visit_block(&x.body);
        self.scope = old;
    }
    /// Visit a nested block expression `{ ... }` inside a fresh `Scope::Local`
    /// so inner `let` bindings do not shadow outer variables after the block.
    ///
    /// `unsafe` and `async` blocks are other node types of `syn` and do not come
    /// here: their `let` bindings are recorded in the enclosing scope.
    ///
    /// Args:
    /// - `x`: Block expression, optionally labeled.
    fn visit_expr_block(&mut self, x: &ast::ExprBlock) {
        let old = self.scope;
        self.scope = self
            .f
            .local_scope(&self.name(""), "block", LocalKind::Block);
        self.visit_block(&x.block);
        self.scope = old;
    }
    /// Visit a `match` expression: evaluate the scrutinee in the enclosing
    /// scope, then bind each arm's pattern inside its own fresh `Scope::Local`
    /// before visiting any guard and arm body.
    ///
    /// Args:
    /// - `x`: Pattern-matching expression and its arms.
    fn visit_expr_match(&mut self, x: &ast::ExprMatch) {
        self.visit_expr(&x.expr);
        let old = self.scope;
        let origin = self.f.scope_name(old).to_owned();
        let value = format!("={origin}\0{}", self.value(&x.expr));
        for arm in &x.arms {
            self.scope = self.f.local_scope(&origin, "arm", LocalKind::Block);
            self.visit_pat(&arm.pat);
            self.bind_pattern(&arm.pat, &value);
            if let Some((_, guard)) = &arm.guard {
                self.visit_expr(guard);
            }
            self.visit_expr(&arm.body);
            self.scope = old;
        }
    }
    /// Visit a `for` loop: walk the iterable in the enclosing scope, then bind
    /// the loop pattern to `={scope}\0{iter}#iter` inside a fresh
    /// `Scope::Local` so the loop variable does not leak into sibling code while
    /// uses in the body remain owned by `self.owner`.
    ///
    /// Args:
    /// - `x`: `for pat in expr { body }` expression.
    fn visit_expr_for_loop(&mut self, x: &ast::ExprForLoop) {
        self.visit_expr(&x.expr);
        let old = self.scope;
        let origin = self.f.scope_name(old).to_owned();
        self.scope = self.f.local_scope(&origin, "for", LocalKind::Block);
        self.visit_pat(&x.pat);
        self.bind_pattern(&x.pat, &format!("={origin}\0{}#iter", self.value(&x.expr)));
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
        self.scope = self
            .f
            .local_scope(&self.name(""), "closure", LocalKind::Function);
        for pat in &x.inputs {
            self.visit_pat(pat);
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
    /// nested delimiters), emitting `SiteKind::Macro` for identifier tokens
    /// while skipping string, char, byte, and numeric literal tokens so prose
    /// inside formatting or logging macros does not generate noisy false hits.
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
                Some(TokenTree::Literal(_) | TokenTree::Punct(_)) => {}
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

#[cfg(test)]
mod tests {
    use super::extract;

    /// Verifies `type_aliases` and `value_aliases` emission for path, generic,
    /// and relative Rust `type` aliases.
    #[test]
    fn extracts_type_aliases_and_value_aliases() {
        let src = r#"
            type CrateAlias = crate::store::Local;
            type SuperAlias = super::store::Local;
            type Boxed = Box<Item>;
            type Wrapped = Wrapper<Item>;
            type Param<T> = Wrapper<T>;
        "#;
        let facts = extract(src);
        assert_eq!(
            facts.type_aliases.get("CrateAlias").map(String::as_str),
            Some("crate.store.Local")
        );
        assert_eq!(
            facts.type_aliases.get("SuperAlias").map(String::as_str),
            Some("..store.Local")
        );
        assert_eq!(
            facts.type_aliases.get("Boxed").map(String::as_str),
            Some("Item")
        );
        assert_eq!(
            facts.type_aliases.get("Wrapped").map(String::as_str),
            Some("Wrapper[Item]")
        );
        assert_eq!(
            facts.type_aliases.get("Param").map(String::as_str),
            Some("?")
        );
        assert_eq!(
            facts.value_aliases.get("CrateAlias"),
            Some(&vec!["crate.store.Local".to_string()])
        );
        assert_eq!(
            facts.value_aliases.get("SuperAlias"),
            Some(&vec!["..store.Local".to_string()])
        );
        assert!(!facts.value_aliases.contains_key("Boxed"));
        assert!(!facts.value_aliases.contains_key("Wrapped"));
        assert!(!facts.value_aliases.contains_key("Param"));
    }

    /// Verifies glob imports and `super::{self as ...}` / `self::{self as ...}` aliases
    /// are recorded cleanly in `facts.imports`.
    #[test]
    fn extracts_glob_and_self_alias_imports() {
        let src = r#"
            use crate::prelude::*;
            use super::{self as root_mod};
            mod bg {
                use super::io::*;
                use self::{self as me};
            }
        "#;
        let facts = extract(src);
        assert_eq!(
            facts.imports.get("*").map(String::as_str),
            Some("crate.prelude.*")
        );
        assert_eq!(
            facts.imports.get("root_mod").map(String::as_str),
            Some("..")
        );
        assert_eq!(facts.imports.get("bg.*").map(String::as_str), Some(".io.*"));
        assert_eq!(facts.imports.get("bg.me").map(String::as_str), Some(".bg"));
    }

    /// A shebang line keeps its place: units and sites after it point at their own
    /// text, also behind letters of several bytes. An inner attribute is no shebang.
    #[test]
    fn a_shebang_line_counts_for_the_offsets() {
        for first in [
            "#!/usr/bin/env -S cargo -Zscript # é",
            "#![allow(unused)]",
            "",
        ] {
            let source = format!("{first}\n// ü\nfn save() {{}}\nfn main() {{ save(); }}\n");
            let facts = extract(&source);
            let texts: Vec<_> = facts.units[1..]
                .iter()
                .map(|u| &source[u.start as usize..u.end as usize])
                .collect();
            assert_eq!(texts, ["fn save() {}", "fn main() { save(); }"], "{first}");
            let sites: Vec<_> = facts
                .sites
                .iter()
                .map(|s| &source[s.start as usize..s.end as usize])
                .collect();
            assert_eq!(sites, ["save()"], "{first}");
        }
        assert_eq!(extract("#!/usr/bin/env cargo").units.len(), 1);
    }

    /// A trait inside a method starts without the generics of the outer `impl`,
    /// and the next method of that `impl` still inherits them.
    #[test]
    fn local_trait_does_not_inherit_impl_generics() {
        let facts = extract(
            "impl<T: Render> Page<T> {
                fn show(&self) { trait Step { fn go<U: Render>(&self); } }
                fn hide(&self) {}
            }",
        );
        let bounds: Vec<_> = facts.type_bounds.keys().map(String::as_str).collect();
        assert_eq!(
            bounds,
            ["Page.hide.T", "Page.show.Step.go.U", "Page.show.T"]
        );
    }
}
