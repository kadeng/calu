//! Extract qualified names, source paths, and Hydra `_target_` calls from YAML
//! and JSON configuration files without evaluating tags or interpolations.
//!
//! Non-tsconfig `.json` files are routed here alongside `.yaml`/`.yml` because
//! JSON is a subset of YAML 1.2. Parsing builds a bounded per-document node tree
//! from Saphyr streaming events so scalar and collection anchors/aliases (`*base`)
//! and YAML merge keys (`<<: *base` / `<<: [*a, *b]`) are resolved with cycle,
//! depth, and expansion-budget guards. Nested `${...}` interpolations under Hydra
//! `_target_` mappings are not resolved but recorded as gaps.
//!
//! Note: Multi-document YAML streams (`---`) preserve unprefixed key paths per
//! document so existing consumers and tests see consistent paths (`nested.job`).

use super::config;
use codalu_core::{Facts, join};
use saphyr_parser::{Event, Parser, Span};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

/// Maximum structural nesting depth permitted before falling back to [`config::broken`].
///
/// The same limit bounds [`Walker`], where only aliases can lead deeper than the
/// written nesting. There, a deeper subtree is skipped and an expansion-limit
/// gap is recorded, without the fallback.
const MAX_DEPTH: usize = 128;

/// Maximum total visited nodes per document during alias/merge expansion to
/// guard against billion-laughs anchor DAGs.
const MAX_EXPANDED_NODES: usize = 16_384;

/// Parsed YAML syntax node within one document, shared across aliases via [`Arc`].
enum YamlNode {
    /// Decoded scalar value and its original token span.
    Scalar {
        /// Decoded scalar text.
        value: String,
        /// Byte/char span in the source text.
        span: Span,
    },
    /// YAML alias referencing an anchor ID defined earlier in the same stream.
    /// An anchor of an earlier document does not resolve in [`Walker`].
    Alias {
        /// Anchor identifier assigned by Saphyr.
        id: usize,
        /// Span of the `*alias` token in source.
        span: Span,
    },
    /// YAML sequence of child nodes.
    Sequence {
        /// Sequence elements in source order.
        items: Vec<Arc<YamlNode>>,
    },
    /// YAML mapping of `(key_node, value_node)` pairs in source order.
    Mapping {
        /// Key/value pairs in source order.
        entries: Vec<(Arc<YamlNode>, Arc<YamlNode>)>,
    },
}

/// Active container being built while streaming Saphyr parser events.
enum BuildFrame {
    /// Open YAML sequence collecting child items.
    Sequence {
        /// Anchor ID attached to `SequenceStart`, or `0` if none.
        anchor: usize,
        /// Items collected so far.
        items: Vec<Arc<YamlNode>>,
    },
    /// Open YAML mapping alternating key and value nodes.
    Mapping {
        /// Anchor ID attached to `MappingStart`, or `0` if none.
        anchor: usize,
        /// Pending key awaiting its paired value node.
        pending_key: Option<Arc<YamlNode>>,
        /// Completed `(key, value)` pairs in source order.
        entries: Vec<(Arc<YamlNode>, Arc<YamlNode>)>,
    },
}

/// Attach a completed child node to the enclosing open container (or `roots` at top level).
///
/// Args:
/// - `stack`: Open container build stack.
/// - `roots`: Document root nodes when `stack` is empty.
/// - `node`: Completed scalar, alias, sequence, or mapping node.
///
/// Returns:
/// `Ok(())` on success, or `Err` if a sequence or mapping appears as a mapping key.
fn attach_node(
    stack: &mut [BuildFrame],
    roots: &mut Vec<Arc<YamlNode>>,
    node: Arc<YamlNode>,
) -> Result<(), String> {
    match stack.last_mut() {
        None => {
            roots.push(node);
            Ok(())
        }
        Some(BuildFrame::Sequence { items, .. }) => {
            items.push(node);
            Ok(())
        }
        Some(BuildFrame::Mapping {
            pending_key,
            entries,
            ..
        }) => {
            if let Some(key) = pending_key.take() {
                entries.push((key, node));
                Ok(())
            } else if matches!(
                node.as_ref(),
                YamlNode::Sequence { .. } | YamlNode::Mapping { .. }
            ) {
                Err("complex mapping key".into())
            } else {
                *pending_key = Some(node);
                Ok(())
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
/// `(start, end)` byte offsets inside `text`, or `None` if `span` is empty or out of bounds.
/// The range is empty only when `value` is empty and `span` is not (such as `""`).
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

/// A resolved mapping entry ready to walk, carrying its key name, key span,
/// value node, and optional alias span override for merged entries.
type MappingEntry = (String, Span, Arc<YamlNode>, Option<Span>);

/// Stateful traversal context for one parsed YAML document, expanding scalar
/// and collection aliases and `<<` merge keys under cycle, depth, and node-budget
/// guards.
struct Walker<'a> {
    /// Original UTF-8 YAML/JSON document.
    text: &'a str,
    /// Character-to-byte offset table (empty when `text` is pure ASCII).
    positions: &'a [u32],
    /// Anchors defined within the current document.
    anchors: &'a BTreeMap<usize, Arc<YamlNode>>,
    /// Output facts receiving extracted sites and coverage gaps.
    facts: &'a mut Facts,
    /// Stack of currently active alias IDs for cycle detection.
    active_aliases: Vec<usize>,
    /// Nodes visited in this document while expanding aliases and merge keys
    /// (bounded by [`MAX_EXPANDED_NODES`]). Other nodes are not counted.
    expanded_nodes: usize,
    /// Ensures the expansion-limit gap is recorded at most once per document.
    expansion_gap_emitted: bool,
}

impl Walker<'_> {
    /// Resolve a mapping key node (which may be a scalar or a scalar alias) into
    /// its string key and effective source span.
    ///
    /// Args:
    /// - `node`: Mapping key node (`Scalar` or `Alias`).
    /// - `override_span`: Alias token span inherited from an enclosing collection alias, if any.
    ///
    /// Returns:
    /// `Ok(Some((key, span)))` for a scalar key, `Ok(None)` for an unresolved/cyclic
    /// scalar alias (after recording a gap), or `Err` if the alias resolves to a collection.
    fn resolve_key(
        &mut self,
        node: &YamlNode,
        override_span: Option<Span>,
    ) -> Result<Option<(String, Span)>, String> {
        match node {
            YamlNode::Scalar { value, span } => {
                Ok(Some((value.clone(), override_span.unwrap_or(*span))))
            }
            YamlNode::Alias { id, span } => {
                if self.active_aliases.contains(id) {
                    self.facts.gaps.push("cyclic YAML key alias".into());
                    return Ok(None);
                }
                let Some(target) = self.anchors.get(id).cloned() else {
                    self.facts.gaps.push("unresolved YAML key alias".into());
                    return Ok(None);
                };
                self.active_aliases.push(*id);
                let res = self.resolve_key(&target, Some(override_span.unwrap_or(*span)));
                self.active_aliases.pop();
                res
            }
            _ => Err("complex mapping key".into()),
        }
    }

    /// Expand a YAML merge key value (`<<: *base` or `<<: [*a, *b]`) into
    /// mapping entries not already present in `seen_keys`.
    ///
    /// Args:
    /// - `node`: Value attached to `<<`.
    /// - `path`: Structural path of the enclosing mapping for gap reporting.
    /// - `override_span`: Span of the enclosing alias token, if any.
    /// - `depth`: Current alias/nesting depth.
    /// - `seen_keys`: Keys already claimed by explicit fields or earlier merges.
    /// - `out`: Accumulator receiving merged entries in precedence order.
    ///
    /// Returns:
    /// `Ok(())` on completion, or `Err` if a complex mapping key inside the merged
    /// mapping requires falling back to [`config::broken`].
    fn expand_merge(
        &mut self,
        node: &YamlNode,
        path: &str,
        override_span: Option<Span>,
        depth: usize,
        seen_keys: &mut BTreeSet<String>,
        out: &mut Vec<MappingEntry>,
    ) -> Result<(), String> {
        if depth > MAX_DEPTH || self.expanded_nodes >= MAX_EXPANDED_NODES {
            if !self.expansion_gap_emitted {
                self.facts
                    .gaps
                    .push(format!("YAML alias expansion limit exceeded at {path}"));
                self.expansion_gap_emitted = true;
            }
            return Ok(());
        }
        self.expanded_nodes += 1;
        match node {
            YamlNode::Alias { id, span } => {
                if self.active_aliases.contains(id) {
                    self.facts
                        .gaps
                        .push(format!("cyclic YAML alias at {}", join(path, "<<")));
                    return Ok(());
                }
                let Some(target) = self.anchors.get(id).cloned() else {
                    self.facts
                        .gaps
                        .push(format!("unresolved YAML merge at {}", join(path, "<<")));
                    return Ok(());
                };
                self.active_aliases.push(*id);
                let res = self.expand_merge(
                    &target,
                    path,
                    Some(override_span.unwrap_or(*span)),
                    depth + 1,
                    seen_keys,
                    out,
                );
                self.active_aliases.pop();
                res
            }
            YamlNode::Sequence { items } => {
                for item in items {
                    self.expand_merge(item, path, override_span, depth + 1, seen_keys, out)?;
                }
                Ok(())
            }
            YamlNode::Mapping { entries } => {
                let mut local_merges = vec![];
                for (k_node, v_node) in entries {
                    let Some((k, k_span)) = self.resolve_key(k_node, override_span)? else {
                        continue;
                    };
                    if k == "<<" {
                        local_merges.push(v_node.clone());
                    } else if seen_keys.insert(k.clone()) {
                        out.push((k, k_span, v_node.clone(), override_span));
                    }
                }
                for m_node in local_merges {
                    self.expand_merge(&m_node, path, override_span, depth + 1, seen_keys, out)?;
                }
                Ok(())
            }
            YamlNode::Scalar { .. } => {
                self.facts
                    .gaps
                    .push(format!("unresolved YAML merge at {}", join(path, "<<")));
                Ok(())
            }
        }
    }

    /// Walk one YAML node, expanding aliases and `<<` merges, recording sites
    /// and Hydra `_target_` calls, and propagating nested `${...}` interpolations
    /// up to the nearest enclosing `_target_` mapping.
    ///
    /// A node deeper than [`MAX_DEPTH`] is skipped with its subtree. Once
    /// `expanded_nodes` exceeds [`MAX_EXPANDED_NODES`], every remaining node of
    /// the document is skipped, also outside aliases. The first skip in a
    /// document records an expansion-limit gap.
    ///
    /// Args:
    /// - `node`: Node to traverse.
    /// - `path`: Structural key path from the document root.
    /// - `is_target`: `true` when this node is the value of a `_target_` key.
    /// - `override_span`: Alias token span inherited from an active collection alias, if any.
    /// - `depth`: Current traversal/alias depth.
    /// - `parent_interps`: Buffer collecting nested interpolation key paths for the enclosing mapping.
    /// - `parent_targets`: Buffer collecting `_target_` site indices when inside a mapping.
    ///
    /// Returns:
    /// `Ok(())` on completion or after a skip, or `Err` if a complex mapping key forces fallback to [`config::broken`].
    #[allow(clippy::too_many_arguments)]
    fn walk(
        &mut self,
        node: &YamlNode,
        path: &str,
        is_target: bool,
        override_span: Option<Span>,
        depth: usize,
        parent_interps: &mut Vec<String>,
        parent_targets: Option<&mut Vec<usize>>,
    ) -> Result<(), String> {
        if !self.active_aliases.is_empty() || override_span.is_some() {
            self.expanded_nodes += 1;
        }
        if depth > MAX_DEPTH || self.expanded_nodes > MAX_EXPANDED_NODES {
            if !self.expansion_gap_emitted {
                self.facts
                    .gaps
                    .push(format!("YAML alias expansion limit exceeded at {path}"));
                self.expansion_gap_emitted = true;
            }
            return Ok(());
        }
        match node {
            YamlNode::Alias { id, span } => {
                if self.active_aliases.contains(id) {
                    self.facts.gaps.push(format!("cyclic YAML alias at {path}"));
                    if is_target {
                        self.facts.gaps.push(format!("unresolved target at {path}"));
                    }
                    return Ok(());
                }
                let Some(target) = self.anchors.get(id).cloned() else {
                    if is_target {
                        self.facts.gaps.push(format!("unresolved target at {path}"));
                    } else {
                        self.facts
                            .gaps
                            .push(format!("unresolved YAML alias at {path}"));
                    }
                    return Ok(());
                };
                self.active_aliases.push(*id);
                let res = self.walk(
                    &target,
                    path,
                    is_target,
                    Some(override_span.unwrap_or(*span)),
                    depth + 1,
                    parent_interps,
                    parent_targets,
                );
                self.active_aliases.pop();
                res
            }
            YamlNode::Scalar { value, span } => {
                let use_span = override_span.unwrap_or(*span);
                if !is_target && value.contains("${") {
                    parent_interps.push(path.to_owned());
                }
                let unresolved = is_target
                    && (value.trim().is_empty()
                        || value.contains("${")
                        || value.trim().contains(char::is_whitespace));
                if unresolved {
                    self.facts.gaps.push(format!("unresolved target at {path}"));
                }
                if !is_target && !value.contains(['.', ':']) {
                    return Ok(());
                }
                let Some((start, end)) = range(self.text, self.positions, use_span, value) else {
                    self.facts
                        .gaps
                        .push(format!("invalid scalar location at {path}"));
                    return Ok(());
                };
                let first = self.facts.sites.len();
                config::scalar(
                    self.facts,
                    self.text,
                    start as usize..end as usize,
                    value,
                    path,
                    is_target,
                );
                // A value such as `my-pkg.mod.run` or `42` is no name `scalar` records.
                if is_target && !unresolved && self.facts.sites.len() == first {
                    self.facts.gaps.push(format!("unresolved target at {path}"));
                }
                if is_target && let Some(targets) = parent_targets {
                    targets.extend(first..self.facts.sites.len());
                }
                Ok(())
            }
            YamlNode::Sequence { items } => {
                if is_target {
                    self.facts.gaps.push(format!("unresolved target at {path}"));
                }
                for (idx, item) in items.iter().enumerate() {
                    let child_path = format!("{path}[{idx}]");
                    self.walk(
                        item,
                        &child_path,
                        false,
                        override_span,
                        depth + 1,
                        parent_interps,
                        None,
                    )?;
                }
                Ok(())
            }
            YamlNode::Mapping { entries } => {
                if is_target {
                    self.facts.gaps.push(format!("unresolved target at {path}"));
                }
                let mut explicit_entries: Vec<MappingEntry> = vec![];
                let mut seen_keys = BTreeSet::new();
                let mut merge_nodes = vec![];
                for (k_node, v_node) in entries {
                    let Some((key_str, key_span)) = self.resolve_key(k_node, override_span)? else {
                        continue;
                    };
                    if key_str == "<<" {
                        merge_nodes.push(v_node.clone());
                    } else {
                        seen_keys.insert(key_str.clone());
                        explicit_entries.push((key_str, key_span, v_node.clone(), override_span));
                    }
                }
                for m_node in merge_nodes {
                    self.expand_merge(
                        &m_node,
                        path,
                        override_span,
                        depth + 1,
                        &mut seen_keys,
                        &mut explicit_entries,
                    )?;
                }
                let mut arguments = vec![];
                let mut targets = vec![];
                let mut local_interps = vec![];
                for (key_str, key_span, val_node, val_override) in explicit_entries {
                    if !key_str.starts_with('_') {
                        arguments.push(key_str.clone());
                    }
                    let child_path = join(path, &key_str);
                    if key_str.contains(['.', ':'])
                        && let Some((start, end)) =
                            range(self.text, self.positions, key_span, &key_str)
                    {
                        config::scalar(
                            self.facts,
                            self.text,
                            start as usize..end as usize,
                            &key_str,
                            &child_path,
                            false,
                        );
                    }
                    self.walk(
                        &val_node,
                        &child_path,
                        key_str == "_target_",
                        val_override,
                        depth + 1,
                        &mut local_interps,
                        Some(&mut targets),
                    )?;
                }
                if !targets.is_empty() {
                    for site in targets {
                        self.facts.sites[site]
                            .args
                            .extend(arguments.iter().map(|name| name.as_str().into()));
                    }
                    for interp_path in local_interps {
                        self.facts
                            .gaps
                            .push(format!("interpolation at {interp_path}"));
                    }
                } else {
                    parent_interps.extend(local_interps);
                }
                Ok(())
            }
        }
    }
}

/// Stream-parse a YAML or JSON document and extract code-reference sites
/// without evaluating tags, executing code, or resolving `${...}` interpolations.
///
/// Indexes dotted/colon-separated mapping keys and scalar values, and treats
/// `_target_` values as Hydra lookup slots whose sibling non-`_` keys become
/// call arguments. Resolves both scalar and collection YAML anchors/aliases
/// (`*base`) and merge keys (`<<: *base`, `<<: [*a, *b]`) within each document,
/// with depth, cycle, and node-expansion guards. Propagates nested `${...}`
/// interpolations inside mappings or sequences up to an enclosing `_target_`
/// mapping so nested argument interpolations are still surfaced as gaps.
///
/// Args:
/// - `text`: UTF-8 YAML/JSON stream whose byte length fits in `u32`.
///
/// Returns:
/// Module-owned sites with structural key paths. Parse errors (including an alias
/// to an anchor not defined earlier in the stream), complex mapping keys, or
/// collection nesting deeper than 128 levels discard partial sites and fall back
/// to [`config::broken`].
///
/// These cases append to `facts.gaps` while keeping all other valid sites:
/// - a `_target_` value that is empty, contains whitespace or `${`, yields no site
///   (such as `my-pkg.mod.run`, `my-func` or `42`), is a collection, or is an alias
///   that does not resolve,
/// - cyclic aliases, aliases to an anchor of an earlier document, and merge
///   values that are not mappings,
/// - invalid scalar spans, and
/// - interpolations in the arguments of a mapping with a `_target_` site.
///
/// Exceeding an expansion guard records one gap per document and loses sites: too
/// great a depth skips that subtree, and more than [`MAX_EXPANDED_NODES`] expanded
/// nodes skip the rest of the document.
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
    let mut build_stack: Vec<BuildFrame> = vec![];
    let mut roots: Vec<Arc<YamlNode>> = vec![];
    let mut anchors: BTreeMap<usize, Arc<YamlNode>> = BTreeMap::new();

    let flush_doc = |roots: &mut Vec<Arc<YamlNode>>,
                     anchors: &mut BTreeMap<usize, Arc<YamlNode>>,
                     facts: &mut Facts|
     -> Result<(), String> {
        if !roots.is_empty() {
            let mut walker = Walker {
                text,
                positions: &positions,
                anchors,
                facts,
                active_aliases: vec![],
                expanded_nodes: 0,
                expansion_gap_emitted: false,
            };
            let mut root_interps = vec![];
            for root in roots.drain(..) {
                walker.walk(&root, "", false, None, 0, &mut root_interps, None)?;
            }
        }
        anchors.clear();
        Ok(())
    };

    for entry in Parser::new_from_str(text) {
        let (event, span) = match entry {
            Ok(event) => event,
            Err(error) => return config::broken(text, error.to_string()),
        };
        match event {
            Event::DocumentStart(_) | Event::DocumentEnd | Event::StreamEnd => {
                if build_stack.is_empty()
                    && let Err(cause) = flush_doc(&mut roots, &mut anchors, &mut facts)
                {
                    return config::broken(text, cause);
                }
            }
            Event::Scalar(value, _, anchor, _) => {
                let node = Arc::new(YamlNode::Scalar {
                    value: value.into_owned(),
                    span,
                });
                if anchor != 0 {
                    anchors.insert(anchor, node.clone());
                }
                if let Err(cause) = attach_node(&mut build_stack, &mut roots, node) {
                    return config::broken(text, cause);
                }
            }
            Event::Alias(id) => {
                let node = Arc::new(YamlNode::Alias { id, span });
                if let Err(cause) = attach_node(&mut build_stack, &mut roots, node) {
                    return config::broken(text, cause);
                }
            }
            Event::SequenceStart(anchor, _) => {
                if build_stack.len() == MAX_DEPTH {
                    return config::broken(text, "YAML nesting limit exceeded".into());
                }
                build_stack.push(BuildFrame::Sequence {
                    anchor,
                    items: vec![],
                });
            }
            Event::MappingStart(anchor, _) => {
                if build_stack.len() == MAX_DEPTH {
                    return config::broken(text, "YAML nesting limit exceeded".into());
                }
                build_stack.push(BuildFrame::Mapping {
                    anchor,
                    pending_key: None,
                    entries: vec![],
                });
            }
            Event::SequenceEnd | Event::MappingEnd => {
                let Some(frame) = build_stack.pop() else {
                    continue;
                };
                let (anchor, node) = match frame {
                    BuildFrame::Sequence { anchor, items } => {
                        (anchor, Arc::new(YamlNode::Sequence { items }))
                    }
                    BuildFrame::Mapping {
                        anchor, entries, ..
                    } => (anchor, Arc::new(YamlNode::Mapping { entries })),
                };
                if anchor != 0 {
                    anchors.insert(anchor, node.clone());
                }
                if let Err(cause) = attach_node(&mut build_stack, &mut roots, node) {
                    return config::broken(text, cause);
                }
            }
            Event::Nothing | Event::StreamStart => {}
        }
    }
    if let Err(cause) = flush_doc(&mut roots, &mut anchors, &mut facts) {
        return config::broken(text, cause);
    }
    facts
}
