//! Find qualified names and Hydra calls in YAML without evaluating the file.
//!
//! A configuration can select a constructor without spelling its name in
//! source code. Keep the path to each scalar and use the parser's location
//! so two identical targets in one file remain separate review sites.
//! A Hydra target needs its siblings too, including keys written after it.
//! Attach those argument names when the containing mapping ends.

use super::config;
use codalu_core::{Facts, join};
use saphyr_parser::{Event, Parser, Span};
use std::collections::BTreeMap;

/// The part of a YAML collection we need to identify its next child.
/// An object alternates between reading a key and reading its value.
enum Collection {
    Sequence {
        next: usize,
    },
    Mapping {
        pending: Option<String>,
        arguments: Vec<String>,
        targets: Vec<usize>,
        interpolations: Vec<String>,
    },
}

/// One open sequence or mapping. Its path has already been assigned by its parent.
struct Frame {
    path: String,
    children: Collection,
}

impl Frame {
    /// Assign a key path to one child and advance the position in its parent.
    /// Keep public mapping keys as potential Hydra arguments in source order.
    ///
    /// Args:
    /// - `scalar`: Decoded child value, absent for a nested collection.
    ///
    /// Returns:
    /// The child's path and whether it fills a Hydra target slot. A key
    /// itself produces no value. Complex keys yield an error.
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

    /// Complete the argument list and report interpolations only for
    /// mappings that actually contained a Hydra target.
    ///
    /// Args:
    /// - `facts`: File whose target sites were collected in this mapping.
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

/// Translate Saphyr character offsets to UTF-8 byte ranges. Prefer the
/// literal spelling without quotes when possible. Escaped scalars and
/// aliases use their written token as evidence.
///
/// Args:
/// - `text`: Original decoded document.
/// - `positions`: Character boundaries including EOF, or empty for ASCII.
/// - `span`: Location reported for this scalar or alias.
/// - `value`: Decoded scalar content, before normalizing a colon separator.
///
/// Returns:
/// A nonempty byte range inside the source, or `None` for an invalid span.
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

/// Index literal references and distinguish a bare name in a Hydra target
/// from a word in an ordinary string. Never evaluate tags or interpolations.
/// Scalar aliases refer to the anchor in the current document only.
///
/// Args:
/// - `text`: YAML stream in UTF-8 with byte length representable as `u32`.
///
/// Returns:
/// Module-owned sites with their key paths. Invalid syntax, complex keys
/// and nesting beyond 128 levels give word hits and a gap. An unresolved
/// target or interpolation adds a gap without discarding other valid sites.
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
