//! Dependencies written in Rust attributes.
//!
//! A Serde derive can call a function whose only mention is a quoted
//! attribute. A module can come from a file with a completely different
//! name. Both are source evidence, even without expanding any macros.

use codalu_core::{Facts, SiteKind, join};
use syn::{Attribute, Expr, Lit, LitStr, Meta, Token, punctuated::Punctuated, spanned::Spanned};

/// Read a literal string assigned to an attribute option.
///
/// Args:
/// - `item`: Single meta item, for example `default = "one"`.
///
/// Returns:
/// The string and its span, or `None` for a flag, list or computed value.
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

/// Record a file-backed module whose name differs from its source path.
/// Keep the inline module directory separate from the file's own directory
/// until the worker assigns the file to a crate.
///
/// Args:
/// - `facts`: Syntax table to receive the alias, import site or a gap.
/// - `owner`: Unit containing the module declaration.
/// - `module`: File-local path to enclosing inline modules.
/// - `name`: Local name introduced by `mod`, including its lexical parents.
/// - `attrs`: Attributes on the out-of-line declaration.
pub(super) fn module_file(
    facts: &mut Facts,
    owner: usize,
    module: &str,
    name: String,
    attrs: &[Attribute],
) {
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

/// Keep possible callback paths from Serde field, variant and container
/// attributes. Renaming a data field doesn't call code. `with` selects a
/// module that may provide both serialization and deserialization.
///
/// Args:
/// - `facts`: Syntax table to receive uncertain macro sites.
/// - `owner`: Struct or enum whose generated implementation uses these names.
/// - `attrs`: Attributes on the type or one of its variants or fields.
pub(super) fn serde(facts: &mut Facts, owner: usize, attrs: &[Attribute]) {
    for attr in attrs.iter().filter(|a| a.path().is_ident("serde")) {
        let Ok(items) = attr.parse_args_with(Punctuated::<Meta, Token![,]>::parse_terminated)
        else {
            facts.gaps.push(format!(
                "unreadable Serde options at line {}",
                attr.span().start().line
            ));
            continue;
        };
        for item in items {
            let Some(option) = item.path().get_ident() else {
                continue;
            };
            let Some(lit) = literal(&item) else { continue };
            let names: &[&str] = match option.to_string().as_str() {
                "default" | "serialize_with" | "deserialize_with" | "skip_serializing_if" => &[""],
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
