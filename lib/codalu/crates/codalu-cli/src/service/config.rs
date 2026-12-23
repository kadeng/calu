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
//! A file that cannot be parsed or exceeds a limit is the exception: [`broken`]
//! records a coverage gap and also indexes bare words as uncertain `Text` sites.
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

/// Check whether the leading segment of a `::`-separated path is a valid
/// identifier or hyphenated crate prefix (such as `my-lib` in `my-lib::A::get`).
///
/// Args:
/// - `part`: First component before `::`.
///
/// Returns:
/// `true` when `part` starts with an alphabetic character, `_`, or `$`, does
/// not end with `-`, and contains only alphanumeric, `_`, `$`, or `-`.
fn crate_identifier(part: &str) -> bool {
    let mut chars = part.chars();
    chars
        .next()
        .is_some_and(|c| c.is_alphabetic() || matches!(c, '_' | '$'))
        && !part.ends_with('-')
        && chars.all(|c| c.is_alphanumeric() || matches!(c, '_' | '$' | '-'))
}

/// Strip trailing `:<digits>` line/column suffixes (such as `:42` or `:42:10`)
/// without disturbing `::` or colon-separated symbol names such as `app:run`.
///
/// Args:
/// - `raw`: Candidate token possibly suffixed with line or column numbers.
///
/// Returns:
/// Borrowed prefix with trailing numeric `:N` segments removed.
fn strip_line_suffix(mut raw: &str) -> &str {
    while let Some((head, tail)) = raw.rsplit_once(':') {
        if tail.is_empty() || !tail.bytes().all(|b| b.is_ascii_digit()) || head.ends_with(':') {
            break;
        }
        raw = head;
    }
    raw
}

/// Normalize a candidate qualified token into a dot-separated symbol name if
/// every segment is a valid identifier (allowing `-` only in the crate segment
/// before `::`).
///
/// Args:
/// - `seg`: Candidate token stripped of leading/trailing punctuation and numeric `:line` suffixes.
///
/// Returns:
/// `Some(dotted_name)` when `seg` contains at least one `.` or `:` separator and
/// all segments validate, or `None` otherwise.
fn qualified_name(seg: &str) -> Option<String> {
    if seg.contains("::") {
        let mut parts = seg.split("::");
        let first = parts.next()?;
        if !first.split('.').all(crate_identifier) {
            return None;
        }
        // Only allow hyphenated crate names in the leading segment before `::`
        // when the leading segment has no internal dots.
        if first.contains('-') && first.contains('.') {
            return None;
        }
        if !parts.all(|p| !p.is_empty() && p.split(['.', ':']).all(identifier)) {
            return None;
        }
        let name = seg.replace("::", ".").replace(':', ".");
        return name.contains('.').then_some(name);
    }
    let name = seg.replace(':', ".");
    (name.contains('.') && name.split('.').all(identifier)).then_some(name)
}

/// Split a scalar into slices outside `${...}` interpolations (respecting nested
/// braces), tagging each slice that immediately follows an interpolation so a
/// leading `/` or `\` separator (as in `${dir}/app.py`) is not treated as root.
/// An unterminated `${` hides nothing: the text after it is one more slice.
///
/// Args:
/// - `value`: Trimmed scalar string.
///
/// Returns:
/// Non-empty `(slice, after_interpolation)` pairs borrowed from `value`.
fn outside_interpolations(value: &str) -> Vec<(&str, bool)> {
    if !value.contains("${") {
        return vec![(value, false)];
    }
    let bytes = value.as_bytes();
    let mut out = vec![];
    let mut start = 0;
    let mut after_interp = false;
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i..].starts_with(b"${") {
            if i > start {
                out.push((&value[start..i], after_interp));
            }
            let mut depth = 1usize;
            let mut j = i + 2;
            while j < bytes.len() && depth > 0 {
                if bytes[j] == b'{' {
                    depth += 1;
                } else if bytes[j] == b'}' {
                    depth -= 1;
                }
                j += 1;
            }
            if depth > 0 {
                start = i + 2;
                after_interp = true;
                break;
            }
            start = j;
            i = j;
            after_interp = true;
        } else {
            i += 1;
        }
    }
    if start < bytes.len() {
        out.push((&value[start..], after_interp));
    }
    out
}

/// Split a scalar or raw document into maximal path/name tokens while trimming
/// trailing `.`, `:`, and `-` punctuation (such as sentence-ending periods).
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
        .map(|s| s.trim_end_matches(['.', ':', '-']))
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
/// Text inside `${...}` interpolations is skipped without dropping surrounding
/// qualified names or source paths in the same scalar; the text after an
/// unterminated `${` is not skipped. When `value` appears
/// literally inside `text[range]`, each matched token keeps its exact
/// sub-range; otherwise (for example, YAML block scalars `|`/`>`) each token
/// is searched sequentially inside `text[range]` with identifier-boundary checks
/// before falling back to the full token `range` (as for escaped strings or
/// YAML aliases). Recognizes:
/// - full source paths containing whitespace (`SiteKind::SourcePath`),
/// - a bare identifier that is the whole scalar when `lookup` is true
///   (`SiteKind::Lookup`), and
/// - dotted or colon-separated tokens inside larger strings as `SourcePath`
///   and/or `NameInText` (normalizing `\` to `/`, stripping numeric `:line`
///   suffixes and leading punctuation, splitting `/` path prefixes, and
///   normalizing `::`/`:` to `.`). Tokens containing `://` are ignored.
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
    if value.is_empty() {
        return;
    }
    let has_interp = value.contains("${");
    let literal = text[range.clone()].find(value).map(|i| i + range.start);
    let mut cursor = range.start;
    let mut span_for = |token: &str, advance: bool| -> (Range<usize>, bool) {
        if let Some(start) = literal {
            let first = start + (token.as_ptr() as usize - value.as_ptr() as usize);
            return (first..first + token.len(), true);
        }
        let mut pos = cursor;
        while let Some(rel) = text[pos..range.end].find(token) {
            let start = pos + rel;
            let end = start + token.len();
            let left_ok = !token
                .chars()
                .next()
                .is_some_and(|c| c.is_alphanumeric() || matches!(c, '_' | '$'))
                || text[range.start..start]
                    .chars()
                    .next_back()
                    .is_none_or(|c| !(c.is_alphanumeric() || matches!(c, '_' | '$' | '.')));
            let right_ok = !token
                .chars()
                .next_back()
                .is_some_and(|c| c.is_alphanumeric() || matches!(c, '_' | '$'))
                || text[end..range.end]
                    .chars()
                    .next()
                    .is_none_or(|c| !(c.is_alphanumeric() || matches!(c, '_' | '$' | '.')));
            if left_ok && right_ok {
                if advance {
                    cursor = end;
                }
                return (start..end, true);
            }
            pos = end;
        }
        (range.clone(), false)
    };
    let sub_span =
        |outer: &str, outer_span: &Range<usize>, exact: bool, sub: &str| -> Range<usize> {
            if exact {
                let delta = sub.as_ptr() as usize - outer.as_ptr() as usize;
                outer_span.start + delta..outer_span.start + delta + sub.len()
            } else {
                range.clone()
            }
        };
    let mut push_site = |span: Range<usize>, kind, name: &str| {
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

    for (chunk, after_interp) in outside_interpolations(value) {
        let trimmed = chunk.trim();
        if trimmed.is_empty() {
            continue;
        }
        let path_candidate = strip_line_suffix(if after_interp {
            trimmed.trim_start_matches(['/', '\\'])
        } else {
            trimmed
        });
        if path_candidate.contains(char::is_whitespace) && source_path(path_candidate) {
            let (span, _) = span_for(path_candidate, false);
            push_site(
                span,
                SiteKind::SourcePath,
                &path_candidate.replace('\\', "/"),
            );
        }
        if lookup && !has_interp && identifier(trimmed) {
            let (span, _) = span_for(trimmed, true);
            push_site(span, SiteKind::Lookup, trimmed);
            return;
        }
        if !trimmed.contains(['.', ':']) {
            continue;
        }
        for raw_tok in tokens(trimmed) {
            if !raw_tok.contains(['.', ':']) {
                continue;
            }
            let (tok_span, tok_exact) = span_for(raw_tok, true);
            let path_tok = strip_line_suffix(if after_interp {
                raw_tok.trim_start_matches(['/', '\\'])
            } else {
                raw_tok
            });
            if !path_tok.is_empty() && source_path(path_tok) {
                push_site(
                    sub_span(raw_tok, &tok_span, tok_exact, path_tok),
                    SiteKind::SourcePath,
                    &path_tok.replace('\\', "/"),
                );
                if raw_tok.contains(['/', '\\']) {
                    continue;
                }
            }
            if raw_tok.contains("://") {
                continue;
            }
            for part in raw_tok.split(['/', '\\']) {
                let seg = strip_line_suffix(part.trim_matches(['.', ':', '-']));
                if !seg.contains(['.', ':']) {
                    continue;
                }
                if let Some(name) = qualified_name(seg) {
                    push_site(
                        sub_span(raw_tok, &tok_span, tok_exact, seg),
                        SiteKind::NameInText,
                        &name,
                    );
                }
            }
        }
    }
}

/// Extract the raw XML element qualified name (preserving any `ns:` prefix) and
/// its byte range in `text`.
///
/// Args:
/// - `node`: XML element node.
/// - `text`: Original UTF-8 XML document.
///
/// Returns:
/// `(qname, byte_range)` sliced right after the opening `<`.
fn xml_qname<'a>(node: roxmltree::Node<'_, '_>, text: &'a str) -> (&'a str, Range<usize>) {
    let start = node.range().start + 1;
    let end = text[start..node.range().end]
        .find(|c: char| c.is_whitespace() || matches!(c, '>' | '/'))
        .map_or(node.range().end, |i| start + i);
    (&text[start..end], start..end)
}

/// Locate the namespace declarations written in an element's start tag, which
/// `roxmltree` leaves out of the element's attributes.
///
/// Args:
/// - `text`: Original XML document, already accepted by the parser.
/// - `start`: Byte offset right after the element's tag name.
///
/// Returns:
/// `(qname, value_range)` for each `xmlns` or `xmlns:prefix` declaration in
/// source order, with the range excluding the quotes.
fn xml_namespace_declarations(text: &str, start: usize) -> Vec<(&str, Range<usize>)> {
    let mut out = vec![];
    let mut at = start;
    while !text[at..].trim_start().starts_with(['>', '/']) {
        let Some((name, rest)) = text[at..].split_once('=') else {
            break;
        };
        let name = name.trim();
        let Some(quote) = rest.trim_start().chars().next() else {
            break;
        };
        let open = text.len() - rest.trim_start().len() + quote.len_utf8();
        let Some(len) = text[open..].find(quote) else {
            break;
        };
        if name == "xmlns" || name.starts_with("xmlns:") {
            out.push((name, open..open + len));
        }
        at = open + len + quote.len_utf8();
    }
    out
}

/// Extract qualified names and source paths from an XML document without
/// allowing DTDs or external entity reads (`roxmltree` forbids DTDs by default).
///
/// Inspects dotted or namespaced element tag names (such as qualified Python
/// class tags or `<app:run />`), attribute qnames and values, the values of
/// namespace declarations (`xmlns="..."`, `xmlns:p="..."`), and element text
/// nodes while ignoring comments and processing instructions. Nesting deeper
/// than 128 elements or any XML parse error falls back to [`broken`].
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
            .map(|n| xml_qname(n, text).0)
            .take(129)
            .collect();
        if parts.len() > 128 {
            return broken(text, "XML nesting limit exceeded".into());
        }
        parts.reverse();
        let path = parts.join("/");
        let (tag, tag_range) = xml_qname(node, text);
        for (qname, range) in xml_namespace_declarations(text, tag_range.end) {
            let uri = node.lookup_namespace_uri(qname.strip_prefix("xmlns:"));
            let key = format!("{path}/@{qname}");
            scalar(
                &mut facts,
                text,
                range,
                uri.unwrap_or_default(),
                &key,
                false,
            );
        }
        if tag.contains(['.', ':']) {
            scalar(&mut facts, text, tag_range, tag, &path, false);
        }
        for attribute in node.attributes() {
            let qname = text
                .get(attribute.range_qname())
                .unwrap_or(attribute.name());
            let key = format!("{path}/@{qname}");
            scalar(
                &mut facts,
                text,
                attribute.range_qname(),
                qname,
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
