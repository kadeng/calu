//! Extract qualified names, source paths, and Hydra `_target_` calls from YAML
//! and JSON configuration files without evaluating tags or interpolations.
//!
//! Non-tsconfig `.json` files are routed here alongside `.yaml`/`.yml` because
//! JSON is a subset of YAML 1.2. Streaming Saphyr parser events let us track
//! each scalar's structural key path and source byte span so duplicate targets
//! in one file stay distinct review sites. Because Hydra's `_target_` key can
//! appear before or after its sibling argument keys in a mapping, sibling
//! argument names and interpolation gaps are buffered on the enclosing mapping
//! frame and attached when the mapping closes.

use super::config;
use codalu_core::{Facts, join};
use saphyr_parser::{Event, Parser, Span};
use std::collections::BTreeMap;

/// Active state for an open YAML sequence or mapping frame on the parser stack.
enum Collection {
    /// Open sequence tracking the zero-based index of its next element.
    Sequence {
        /// Index assigned to the next sequence item.
        next: usize,
    },
    /// Open mapping alternating between key events and value events.
    Mapping {
        /// Most recently read scalar key awaiting its value event.
        pending: Option<String>,
        /// Non-`_`-prefixed keys in source order, attached as Hydra arguments if the mapping contains `_target_`.
        arguments: Vec<String>,
        /// Indices in `facts.sites` produced by `_target_` values in this mapping.
        targets: Vec<usize>,
        /// Key paths of non-`_target_` sibling scalars containing `"${"`, reported as gaps only if the mapping has a `_target_`.
        interpolations: Vec<String>,
    },
}

/// One open YAML sequence or mapping together with the path assigned by its parent.
struct Frame {
    /// Structural path from the document root to this collection (empty at the root).
    path: String,
    /// Element or key/value state for this collection's direct children.
    children: Collection,
}

impl Frame {
    /// Advance this collection for the next child event and compute its path.
    ///
    /// In a mapping, a key event stores `pending` (recording keys that do not
    /// start with `_` as candidate Hydra arguments, excluding directives such
    /// as `_target_` and `_partial_`) and returns `Ok(None)`. The following
    /// value event pairs with `pending`, notes any `"${"` interpolation on
    /// non-`_target_` siblings, and returns the child's path and whether its
    /// key was `"_target_"`.
    ///
    /// Args:
    /// - `scalar`: Decoded scalar text for the event, or `None` for a nested collection or unresolved alias.
    ///
    /// Returns:
    /// `Ok(None)` when the event consumed a mapping key, `Ok(Some((path, is_target)))`
    /// for a sequence item or mapping value, or `Err` for a non-scalar (complex) mapping key.
    fn child(&mut self, scalar: Option<&str>) -> Result<Option<(String, bool)>, String> {
        match &mut self.children {
            Collection::Sequence { next } => {
                let path = format!("{}[{next}]", self.path);
                *next += 1;
                Ok(Some((path, false)))
            }
            Collection::Mapping {
                pending,
                arguments,
                interpolations,
                ..
            } => {
                let Some(key) = pending.take() else {
                    let key =
                        scalar.ok_or_else(|| format!("complex mapping key at {}", self.path))?;
                    if !key.starts_with('_') {
                        arguments.push(key.to_owned());
                    }
                    *pending = Some(key.to_owned());
                    return Ok(None);
                };
                let path = join(&self.path, &key);
                if key != "_target_" && scalar.is_some_and(|s| s.contains("${")) {
                    interpolations.push(path.clone());
                }
                Ok(Some((path, key == "_target_")))
            }
        }
    }

    /// Finalize a closing mapping frame: if it contained any `_target_` sites,
    /// attach all collected sibling argument names and emit any buffered
    /// interpolation gaps.
    ///
    /// Args:
    /// - `facts`: File facts holding the sites emitted while inside this mapping.
    fn finish(self, facts: &mut Facts) {
        if let Collection::Mapping {
            targets,
            arguments,
            interpolations,
            ..
        } = self.children
            && !targets.is_empty()
        {
            for site in targets {
                facts.sites[site]
                    .args
                    .extend(arguments.iter().map(|name| name.as_str().into()));
            }
            for path in interpolations {
                facts.gaps.push(format!("interpolation at {path}"));
            }
        }
    }
}

/// Convert a Saphyr character-index [`Span`] into a UTF-8 byte range in `text`.
///
/// When `value` appears literally at the start of the token (after stripping an
/// optional opening `'` or `"` quote), returns the exact unquoted byte range of
/// `value`; otherwise (for escaped scalars, folded/block scalars, or `*alias`
/// tokens) falls back to the full written token span.
///
/// Args:
/// - `text`: Original UTF-8 document.
/// - `positions`: Table mapping character index to byte offset (including EOF), or empty for pure ASCII where indices match bytes.
/// - `span`: Saphyr start/end character span for the scalar or alias token.
/// - `value`: Decoded scalar content reported by the parser.
///
/// Returns:
/// Non-empty `(start, end)` byte offsets inside `text`, or `None` if `span` is empty or out of bounds.
fn range(text: &str, positions: &[u32], span: Span, value: &str) -> Option<(u32, u32)> {
    let byte = |i: usize| {
        if positions.is_empty() {
            u32::try_from(i).ok()
        } else {
            positions.get(i).copied()
        }
    };
    let start = byte(span.start.index())?;
    let end = byte(span.end.index())?;
    let raw = text.get(start as usize..end as usize)?;
    if raw.is_empty() {
        return None;
    }
    let prefix = usize::from(raw.starts_with(['\'', '"']));
    if raw[prefix..].starts_with(value) {
        let first = start + prefix as u32;
        return Some((first, first + value.len() as u32));
    }
    Some((start, end))
}

/// Stream-parse a YAML or JSON document and extract code-reference sites
/// without evaluating tags, executing code, or resolving `${...}` interpolations.
///
/// Indexes dotted/colon-separated mapping keys and scalar values, and treats
/// `_target_` values as Hydra lookup slots whose sibling non-`_` keys become
/// call arguments. Resolves scalar YAML anchors/aliases within the current
/// document only; collection anchors are not expanded (a collection alias in a
/// `_target_` slot adds an `"unresolved target"` gap, and one in a mapping key
/// triggers the complex-key fallback).
///
/// Args:
/// - `text`: UTF-8 YAML/JSON stream whose byte length fits in `u32`.
///
/// Returns:
/// Module-owned sites with structural key paths. Parse errors, complex mapping
/// keys, or collection nesting deeper than 128 levels discard partial sites and
/// fall back to [`config::broken`]. Unresolved `_target_` values, invalid
/// scalar spans, and Hydra sibling interpolations append to `facts.gaps` while
/// keeping all other valid sites.
pub(super) fn extract(text: &str) -> Facts {
    let mut facts = Facts::new(text);
    let positions = if text.is_ascii() {
        vec![]
    } else {
        text.char_indices()
            .map(|(i, _)| i as u32)
            .chain([text.len() as u32])
            .collect()
    };
    let mut stack: Vec<Frame> = vec![];
    let mut anchors = BTreeMap::new();
    for entry in Parser::new_from_str(text) {
        let (event, span) = match entry {
            Ok(event) => event,
            Err(error) => return config::broken(text, error.to_string()),
        };
        let scalar = match &event {
            Event::DocumentStart(_) => {
                anchors.clear();
                continue;
            }
            Event::MappingEnd | Event::SequenceEnd => {
                if let Some(frame) = stack.pop() {
                    frame.finish(&mut facts);
                }
                continue;
            }
            Event::Scalar(value, _, anchor, _) => {
                if *anchor != 0 {
                    anchors.insert(*anchor, value.clone());
                }
                Some(value.as_ref())
            }
            // Only scalar anchors are tracked; collection aliases resolve to `None`
            // and are skipped below (unless used as a key or `_target_`).
            Event::Alias(id) => anchors.get(id).map(|s| s.as_ref()),
            Event::MappingStart(..) | Event::SequenceStart(..) => None,
            _ => continue,
        };
        let (path, target) = match stack.last_mut() {
            None => (String::new(), false),
            Some(parent) => match parent.child(scalar) {
                Ok(Some(child)) => child,
                Ok(None) => {
                    if let Some(key) = scalar
                        && key.contains(['.', ':'])
                        && let Some((start, end)) = range(text, &positions, span, key)
                    {
                        config::scalar(
                            &mut facts,
                            text,
                            start as usize..end as usize,
                            key,
                            &join(&parent.path, key),
                            false,
                        );
                    }
                    continue;
                }
                Err(cause) => return config::broken(text, cause),
            },
        };
        if target
            && scalar.is_none_or(|s| {
                s.trim().is_empty() || s.contains("${") || s.trim().contains(char::is_whitespace)
            })
        {
            facts.gaps.push(format!("unresolved target at {path}"));
        }
        if let Some(value) = scalar {
            if !target && !value.contains(['.', ':']) {
                continue;
            }
            let Some((start, end)) = range(text, &positions, span, value) else {
                facts
                    .gaps
                    .push(format!("invalid scalar location at {path}"));
                continue;
            };
            let first = facts.sites.len();
            config::scalar(
                &mut facts,
                text,
                start as usize..end as usize,
                value,
                &path,
                target,
            );
            if target
                && let Some(Frame {
                    children: Collection::Mapping { targets, .. },
                    ..
                }) = stack.last_mut()
            {
                targets.extend(first..facts.sites.len());
            }
        } else if !matches!(event, Event::Alias(_)) {
            if stack.len() == 128 {
                return config::broken(text, "YAML nesting limit exceeded".into());
            }
            let children = if matches!(event, Event::SequenceStart(..)) {
                Collection::Sequence { next: 0 }
            } else {
                Collection::Mapping {
                    pending: None,
                    arguments: vec![],
                    targets: vec![],
                    interpolations: vec![],
                }
            };
            stack.push(Frame { path, children });
        }
    }
    facts
}
