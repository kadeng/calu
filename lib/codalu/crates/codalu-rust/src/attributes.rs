//! Extract source-level dependencies written inside Rust attributes without
//! expanding procedural macros.
//!
//! Two attribute patterns carry real code dependencies that plain AST traversal
//! would miss:
//! - `#[path = "..."] mod foo;` loads a module from a file whose path does not
//!   follow Rust's default module layout.
//! - `#[serde(default = "...", with = "...", serialize_with = "...", ...)]`
//!   generates calls to Rust functions named only inside quoted string literals.
//!
//! The predicate of `#[cfg_attr(predicate, ...)]` is not evaluated. Serde options
//! inside it count like plain ones, and a module path inside it is a coverage gap.

use codalu_core::{Facts, SiteKind, join};
use proc_macro2::TokenTree;
use syn::{
    Attribute, Expr, Lit, LitStr, Meta, Token, parse::ParseStream, punctuated::Punctuated,
    spanned::Spanned,
};

/// Extract a string literal from a `key = "value"` attribute meta item.
///
/// Args:
/// - `item`: Parsed attribute meta item (for example `default = "one"`).
///
/// Returns:
/// The [`struct@LitStr`] value with its source span, or `None` for bare flags,
/// nested lists, or non-string/computed expressions.
fn literal(item: &Meta) -> Option<&LitStr> {
    if let Meta::NameValue(pair) = item
        && let Expr::Lit(expr) = &pair.value
        && let Lit::Str(lit) = &expr.lit
    {
        Some(lit)
    } else {
        None
    }
}

/// List attributes together with those written inside `#[cfg_attr(predicate, ...)]`,
/// also when nested, in source order and without evaluating any predicate.
///
/// Records a coverage gap with its line number for a `cfg_attr` whose attributes
/// cannot be read.
///
/// Args:
/// - `facts`: File-local [`Facts`] table receiving the gaps.
/// - `attrs`: Attributes of one item, variant, or field.
///
/// Returns:
/// Content of every attribute other than `cfg_attr` itself.
fn unwrapped<'a>(facts: &mut Facts, attrs: impl IntoIterator<Item = &'a Attribute>) -> Vec<Meta> {
    /// Append `meta` to `out`, or the attributes inside it when it is a `cfg_attr`.
    ///
    /// Args:
    /// - `facts`: Receives a gap for an unreadable `cfg_attr`.
    /// - `meta`: Attribute content to unwrap.
    /// - `out`: Receives the attributes in source order.
    fn unwrap(facts: &mut Facts, meta: &Meta, out: &mut Vec<Meta>) {
        if !meta.path().is_ident("cfg_attr") {
            out.push(meta.clone());
            return;
        }
        let nested = meta.require_list().and_then(|list| {
            list.parse_args_with(|input: ParseStream| {
                // The predicate is skipped as plain tokens because it can also be `true`.
                while !input.peek(Token![,]) {
                    input.parse::<TokenTree>()?;
                }
                input.parse::<Token![,]>()?;
                Punctuated::<Meta, Token![,]>::parse_terminated(input)
            })
        });
        match nested {
            Ok(items) => {
                for item in &items {
                    unwrap(facts, item, out);
                }
            }
            Err(_) => facts.gaps.push(format!(
                "unreadable cfg_attr at line {}",
                meta.span().start().line
            )),
        }
    }
    let mut out = vec![];
    for attr in attrs {
        unwrap(facts, &attr.meta, &mut out);
    }
    out
}

/// Record a coverage gap for a module whose `#[path = "..."]` override is written
/// inside `#[cfg_attr(...)]` and therefore applies only in some builds.
///
/// Args:
/// - `facts`: File-local [`Facts`] table receiving the gap, and one for each
///   `cfg_attr` that cannot be read.
/// - `name`: File-local qualified name of the module.
/// - `attrs`: Attributes attached to the inline or out-of-line `mod` item.
pub(super) fn conditional_path(facts: &mut Facts, name: &str, attrs: &[Attribute]) {
    let conditional = attrs.iter().filter(|a| a.path().is_ident("cfg_attr"));
    if unwrapped(facts, conditional)
        .iter()
        .any(|m| m.path().is_ident("path"))
    {
        facts
            .gaps
            .push(format!("conditional Rust module path for {name}"));
    }
}

/// Record a `#[path = "..."]` override on an out-of-line `mod name;` item.
///
/// Standard `mod name;` declarations without `#[path]` are left untouched here
/// and follow Rust's default file layout during crate linking. When `#[path]`
/// is present with a non-literal expression (such as `concat!(...)`), records a
/// coverage gap instead of guessing.
///
/// An override inside `#[cfg_attr(...)]` applies only in some builds. It records a
/// coverage gap and no alias, so uses through the module resolve as if the
/// override were not there.
///
/// Paths inside inline `mod` blocks are tagged with `@inline/<mod>/<lit>` while
/// file-level overrides use `@path/<lit>`, because Rust resolves an inline
/// module's `#[path]` relative to a subdirectory named after the inline module
/// whereas file-level `#[path]` resolves relative to the containing file's
/// directory. Keeping that prefix lets single-file extraction stay independent
/// of the file's crate path.
///
/// Args:
/// - `facts`: File-local [`Facts`] table receiving the alias and `SiteKind::Import`
///   site (or a coverage gap on non-literal and conditional paths).
/// - `owner`: Review unit index containing the out-of-line `mod` declaration.
/// - `module`: File-local dotted path of enclosing inline `mod` blocks, or `""` at file root.
/// - `name`: File-local qualified name introduced by `mod`.
/// - `attrs`: Attributes attached to the out-of-line `mod` item.
pub(super) fn module_file(
    facts: &mut Facts,
    owner: usize,
    module: &str,
    name: String,
    attrs: &[Attribute],
) {
    conditional_path(facts, &name, attrs);
    let Some(attr) = attrs.iter().find(|a| a.path().is_ident("path")) else {
        return;
    };
    let Some(lit) = literal(&attr.meta) else {
        facts
            .gaps
            .push(format!("nonliteral Rust module path for {name}"));
        return;
    };
    let key = if module.is_empty() {
        format!("@path/{}", lit.value())
    } else {
        format!("@inline/{}/{}", module.replace('.', "/"), lit.value())
    };
    let span = lit.span().byte_range();
    facts.alias(name, key.clone());
    facts.site(
        owner,
        span.start as u32,
        span.end as u32,
        SiteKind::Import,
        &key,
        vec![],
    );
}

/// Extract function, type, and module callback paths from `#[serde(...)]`
/// attributes on a struct, enum, variant, or field.
///
/// Recognizes only path-referencing string options:
/// - `default = "fn"`, `serialize_with = "fn"`, `deserialize_with = "fn"`,
///   `skip_serializing_if = "fn"`, `getter = "fn"`, `from = "Type"`,
///   `try_from = "Type"`, `into = "Type"`, and `remote = "Type"` emit one
///   `SiteKind::Macro` for the path.
/// - `with = "mod"` emits `SiteKind::Macro` for `mod`, `mod.serialize`, and
///   `mod.deserialize`, because Serde's `with` targets a module supplying both
///   hooks.
///
/// Data-only options (such as `rename` or `tag`) and bare flag `default`
/// (which uses `Default::default` rather than a named function) are ignored.
/// Options inside `#[cfg_attr(predicate, serde(...))]` count like plain ones,
/// because the predicate is not evaluated.
/// If a `#[serde(...)]` attribute cannot be parsed as comma-separated meta
/// items, records a coverage gap with its line number and continues.
///
/// Args:
/// - `facts`: File-local [`Facts`] table receiving `SiteKind::Macro` sites or gaps.
/// - `owner`: Unit index of the struct or enum whose derived code invokes these paths.
/// - `attrs`: Attributes on the container, one of its variants, or one of its fields.
pub(super) fn serde(facts: &mut Facts, owner: usize, attrs: &[Attribute]) {
    for meta in unwrapped(facts, attrs) {
        if !meta.path().is_ident("serde") {
            continue;
        }
        let Ok(items) = meta
            .require_list()
            .and_then(|list| list.parse_args_with(Punctuated::<Meta, Token![,]>::parse_terminated))
        else {
            facts.gaps.push(format!(
                "unreadable Serde options at line {}",
                meta.span().start().line
            ));
            continue;
        };
        for item in items {
            let Some(option) = item.path().get_ident() else {
                continue;
            };
            let Some(lit) = literal(&item) else { continue };
            let names: &[&str] = match option.to_string().as_str() {
                "default"
                | "serialize_with"
                | "deserialize_with"
                | "skip_serializing_if"
                | "getter"
                | "from"
                | "try_from"
                | "into"
                | "remote" => &[""],
                "with" => &["", "serialize", "deserialize"],
                _ => continue,
            };
            let span = lit.span().byte_range();
            let path = lit.value().trim_start_matches("::").replace("::", ".");
            for suffix in names {
                let target = if suffix.is_empty() {
                    path.clone()
                } else {
                    join(&path, suffix)
                };
                facts.site(
                    owner,
                    span.start as u32,
                    span.end as u32,
                    SiteKind::Macro,
                    &target,
                    vec![format!("serde({option})")],
                );
            }
        }
    }
}
