//! Extract qualified symbol names, source paths, and lookup targets from configuration files.
//!
//! Configuration files (YAML, JSON, and XML) often reference code without naming
//! it in source files — for example Hydra `_target_` entries, entrypoint strings
//! like `pkg.mod:func`, or XML class tags. A bare word like `get` in an ordinary
//! config field is too noisy to treat as a reference, so this module indexes:
//! - qualified dotted/colon-separated names (`pkg.Reader.get`, `pkg.mod:fn`, `crate::a::b`),
//! - paths ending in a supported source-code extension, and
//! - bare identifiers only in explicit lookup slots (such as Hydra `_target_`).
//!
//! Referenced code is never loaded or executed here; matching candidates against
//! indexed definitions happens later at query time.

use codalu_core::{Facts, SiteKind};
use std::ops::Range;

/// Check whether a path has a configuration extension handled by the worker.
///
/// Args:
/// - `path`: Checkout-relative path (case-sensitive suffix check).
///
/// Returns:
/// `true` for `.yaml`, `.yml`, `.json`, and `.xml`.
pub(super) fn supported(path: &str) -> bool {
    path.ends_with(".yaml")
        || path.ends_with(".yml")
        || path.ends_with(".json")
        || path.ends_with(".xml")
}

/// Decide whether a config scalar looks like a path to an indexed source file.
///
/// Excludes configuration extensions (`.yaml`, `.yml`, `.json`, `.xml`) and
/// URLs containing `"://"`. Matching the path against actual files in a view
/// happens later during query resolution.
///
/// Args:
/// - `value`: Trimmed scalar string using either `/` or `\` path separators.
///
/// Returns:
/// `true` when `value` has a supported source-code extension and is not a URL.
fn source_path(value: &str) -> bool {
    let path = std::path::Path::new(value);
    super::supported(path) && !supported(value) && !value.contains("://")
}

/// Check whether a single segment of a qualified name is a valid identifier.
///
/// Allows Unicode alphabetic characters (for Python) as well as `_` and `$`
/// (for JavaScript/TypeScript).
///
/// Args:
/// - `part`: One component between `.` or `:` separators in a qualified name.
///
/// Returns:
/// `true` when `part` starts with an alphabetic character, `_`, or `$` and all
/// remaining characters are alphanumeric, `_`, or `$`.
fn identifier(part: &str) -> bool {
    let mut chars = part.chars();
    chars
        .next()
        .is_some_and(|c| c.is_alphabetic() || matches!(c, '_' | '$'))
        && chars.all(|c| c.is_alphanumeric() || matches!(c, '_' | '$'))
}

/// Split a scalar or raw document into maximal path/name tokens while trimming
/// trailing `.` and `:` punctuation (such as sentence-ending periods).
///
/// Keeping adjacent dotted or path-separated components in one token prevents
/// suffix matching from firing on individual fragments of a longer name.
///
/// Args:
/// - `value`: Scalar text or raw config document to scan.
///
/// Returns:
/// Iterator of non-empty slices borrowed from `value` in source order.
fn tokens(value: &str) -> impl Iterator<Item = &str> {
    value
        .split(|c: char| {
            !(c.is_alphanumeric() || matches!(c, '_' | '$' | '.' | ':' | '/' | '\\' | '-'))
        })
        .map(|s| s.trim_end_matches(['.', ':']))
        .filter(|s| !s.is_empty())
}

/// Build fallback spelling evidence when a config parser fails or hits a limit.
///
/// Qualified names (`pkg.Reader.get`) are extracted intact via [`scalar`] and
/// downgraded from `SiteKind::NameInText` to `SiteKind::Text` (while preserving
/// `SiteKind::SourcePath`), so strict mode can still match a full qualified
/// reference without admitting every bare component word. Tokens that yield no
/// qualified name or source path are split into plain `SiteKind::Text` words.
///
/// Args:
/// - `text`: Raw configuration text in the current view.
/// - `cause`: Parse error or limit diagnostic recorded in `facts.gaps`.
///
/// Returns:
/// `Facts` containing uncertain module-owned sites and a coverage gap; no site
/// here proves a definite call.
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
            // Downgrade structured name hits to uncertain text because the
            // surrounding document failed to parse and key paths are unknown.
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

/// Record candidate code-reference sites for one decoded configuration scalar.
///
/// Empty values and strings containing `"${"` (unresolved interpolations) are
/// skipped. When `value` appears literally inside `text[range]`, each matched
/// token keeps its exact sub-range; otherwise (for example, escaped scalars or
/// YAML aliases) the full token `range` is used. Recognizes:
/// - full source paths containing whitespace (`SiteKind::SourcePath`),
/// - bare identifiers when `lookup` is true (`SiteKind::Lookup`), and
/// - dotted or colon-separated tokens inside larger strings as `SourcePath`
///   and/or `NameInText` (normalizing `\` to `/` and `::`/`:` to `.`).
///
/// Args:
/// - `facts`: File facts receiving module-owned sites (owner `0`).
/// - `text`: Original configuration document.
/// - `range`: Byte range of the raw scalar token in `text`.
/// - `value`: Decoded scalar text (trimmed internally).
/// - `path`: Mapping or XML element path attached to each site for reviewers.
/// - `lookup`: `true` when this scalar sits in an explicit target slot (such as Hydra `_target_`).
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

/// Extract qualified names and source paths from an XML document without
/// allowing DTDs or external entity reads (`roxmltree` forbids DTDs by default).
///
/// Inspects dotted element tag names (such as qualified Java/Python class tags),
/// attribute names and values, and element text nodes while ignoring comments
/// and processing instructions. Nesting deeper than 128 elements or any XML
/// parse error falls back to [`broken`].
///
/// Args:
/// - `text`: UTF-8 XML document.
///
/// Returns:
/// Located module-owned sites with XML element/attribute paths, or [`broken`]
/// fallback word hits with a coverage gap on parse errors or nesting > 128.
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
