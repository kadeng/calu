//! Find complete names and source paths in configuration scalars.
//!
//! A key called `get` says little about a method with the same name.
//! Keep `pkg.Reader.get` wherever it occurs and let the view check the
//! whole name, including its module. Reserve bare names for explicit
//! lookup slots such as Hydra's `_target_`. Never load the referenced code.

use codalu_core::{Facts, SiteKind};
use std::ops::Range;

/// Identify configuration formats covered by the worker.
///
/// Args:
/// - `path`: Checkout-relative file name.
///
/// Returns:
/// True when the file has a configuration reader.
pub(super) fn supported(path: &str) -> bool {
    path.ends_with(".yaml")
        || path.ends_with(".yml")
        || path.ends_with(".json")
        || path.ends_with(".xml")
}

/// Decide whether a path could identify a file in the source index.
/// Matching the entire path against a view happens at query time.
///
/// Args:
/// - `value`: Trimmed scalar with either kind of path separator.
///
/// Returns:
/// True for a literal with a supported source extension.
fn source_path(value: &str) -> bool {
    let path = std::path::Path::new(value);
    super::supported(path) && !supported(value) && !value.contains("://")
}

/// Recognize a complete identifier component, including Python Unicode names
/// and the dollar sign used in JavaScript.
///
/// Args:
/// - `part`: One component between path separators in a qualified name.
///
/// Returns:
/// True for an alphabetic, underscore or dollar start followed by identifier characters.
fn identifier(part: &str) -> bool {
    let mut chars = part.chars();
    chars
        .next()
        .is_some_and(|c| c.is_alphabetic() || matches!(c, '_' | '$'))
        && chars.all(|c| c.is_alphanumeric() || matches!(c, '_' | '$'))
}

/// Split a scalar into maximal path or name tokens. Keeping adjacent
/// components together prevents suffix matches on longer names.
///
/// Args:
/// - `value`: Scalar or raw document to scan.
///
/// Returns:
/// Nonempty slices of the original text in source order.
fn tokens(value: &str) -> impl Iterator<Item = &str> {
    value
        .split(|c: char| {
            !(c.is_alphanumeric() || matches!(c, '_' | '$' | '.' | ':' | '/' | '\\' | '-'))
        })
        .map(|s| s.trim_end_matches(['.', ':']))
        .filter(|s| !s.is_empty())
}

/// Keep spelling evidence when a config parser can't supply key paths.
/// Preserve qualified names as a unit so the strict mode can still locate
/// a real match without admitting all occurrences of its final word.
///
/// Args:
/// - `text`: The malformed configuration as it appears in the new view.
/// - `cause`: Parser failure or unsupported feature to disclose.
///
/// Returns:
/// Module-owned text and path candidates with a coverage gap. No candidate
/// in this result can prove that the configuration actually uses a definition.
pub(super) fn broken(text: &str, cause: String) -> Facts {
    let mut facts = Facts::new(text);
    facts.gaps.push(cause);
    for token in tokens(text) {
        let offset = token.as_ptr() as usize - text.as_ptr() as usize;
        let before = facts.sites.len();
        if token.contains(['.', ':']) {
            scalar(
                &mut facts,
                text,
                offset..offset + token.len(),
                token,
                "",
                false,
            );
        }
        if facts.sites.len() != before {
            for site in &mut facts.sites[before..] {
                if site.kind == SiteKind::NameInText {
                    site.kind = SiteKind::Text;
                }
            }
            continue;
        }
        for word in token
            .split(|c: char| !c.is_alphanumeric() && c != '_')
            .filter(|s| !s.is_empty())
        {
            let start = (word.as_ptr() as usize - text.as_ptr() as usize) as u32;
            facts.site(
                0,
                start,
                start + word.len() as u32,
                SiteKind::Text,
                word,
                vec![],
            );
        }
    }
    facts
}

/// Add candidate sites for one decoded scalar. Look at both keys and values,
/// including qualified names in larger strings. Do not index individual
/// components of a longer name. Keep the spelling's exact range when possible,
/// or the whole token for an escape or alias.
///
/// Args:
/// - `facts`: File to receive sites under its module owner.
/// - `text`: Original configuration document.
/// - `range`: Byte range of the token in `text`.
/// - `value`: Decoded scalar, before trimming.
/// - `path`: Mapping or element path identifying the use to a reviewer.
/// - `lookup`: Whether this field explicitly names a target.
pub(super) fn scalar(
    facts: &mut Facts,
    text: &str,
    range: Range<usize>,
    value: &str,
    path: &str,
    lookup: bool,
) {
    let value = value.trim();
    if value.is_empty() || value.contains("${") {
        return;
    }
    let literal = text[range.clone()].find(value).map(|i| i + range.start);
    let mut record = |token: &str, kind, name: &str| {
        let span = if let Some(start) = literal {
            let first = start + (token.as_ptr() as usize - value.as_ptr() as usize);
            first..first + token.len()
        } else {
            range.clone()
        };
        if !span.is_empty() {
            facts.site(
                0,
                span.start as u32,
                span.end as u32,
                kind,
                name,
                vec![path.to_owned()],
            );
        }
    };
    if value.contains(char::is_whitespace) && source_path(value) {
        record(value, SiteKind::SourcePath, &value.replace('\\', "/"));
    }
    if lookup && identifier(value) {
        record(value, SiteKind::Lookup, value);
        return;
    }
    if !value.contains(['.', ':']) {
        return;
    }
    for token in tokens(value) {
        if !token.contains(['.', ':']) {
            continue;
        }
        if source_path(token) {
            record(token, SiteKind::SourcePath, &token.replace('\\', "/"));
        }
        let name = token.replace("::", ".").replace(':', ".");
        if name.contains('.') && name.split('.').all(identifier) {
            record(token, SiteKind::NameInText, &name);
        }
    }
}

/// Read XML attributes and text. A tag name can itself be a qualified
/// class name. Ignore comments and processing instructions. The parser's
/// default options forbid DTDs, so no external entity is read.
///
/// Args:
/// - `text`: UTF-8 XML document.
///
/// Returns:
/// Located configuration uses, or word hits and a gap for invalid or unsupported XML.
pub(super) fn xml(text: &str) -> Facts {
    let doc = match roxmltree::Document::parse(text) {
        Ok(doc) => doc,
        Err(error) => return broken(text, error.to_string()),
    };
    let mut facts = Facts::new(text);
    for node in doc.descendants().filter(|n| n.is_element()) {
        let mut parts: Vec<_> = node
            .ancestors()
            .filter(|n| n.is_element())
            .map(|n| n.tag_name().name())
            .take(129)
            .collect();
        if parts.len() > 128 {
            return broken(text, "XML nesting limit exceeded".into());
        }
        parts.reverse();
        let path = parts.join("/");
        let tag = node.tag_name().name();
        if tag.contains('.') {
            let start = node.range().start + 1;
            if let Some(i) = text[start..].find(tag) {
                scalar(
                    &mut facts,
                    text,
                    start + i..start + i + tag.len(),
                    tag,
                    &path,
                    false,
                );
            }
        }
        for attribute in node.attributes() {
            let key = format!("{path}/@{}", attribute.name());
            scalar(
                &mut facts,
                text,
                attribute.range_qname(),
                attribute.name(),
                &key,
                false,
            );
            scalar(
                &mut facts,
                text,
                attribute.range_value(),
                attribute.value(),
                &key,
                false,
            );
        }
        for child in node.children().filter(|n| n.is_text()) {
            scalar(
                &mut facts,
                text,
                child.range(),
                child.text().unwrap_or_default(),
                &path,
                false,
            );
        }
    }
    facts
}
