//! Checkout-wide name resolution, contract obligation tracking, and impact analysis.
//!
//! A [`View`] combines the linked [`File`] entries for one snapshot of a checkout so
//! callers can ask what an edit affects ([`View::changes`], [`View::impact`]), which
//! contract obligations exist ([`View::bindings`]), what a unit calls ([`View::callees`]),
//! and where annotations are missing ([`View::lint`], [`View::duck_types`]).
//!
//! # How obligations and `covered` work
//!
//! Suppose `draw(s: Shape)` calls `s.paint()` and a caller passes a `Circle`.
//! [`View::impact`] marks `s.paint()` as `covered` for `Circle.paint` only when the
//! view also records an obligation for `Circle.paint` to honor `Shape.paint` (viewable
//! via [`View::bindings`]). Codalu only establishes that the obligation exists; the
//! reviewer still decides whether `Circle.paint` actually satisfies `Shape.paint`'s contract.
//!
//! # Snapshot invariants
//!
//! All definition IDs are module-qualified (`pkg.mod.Class.method`). File tables, lexical
//! scopes, and witness indices belong to one consistent [`View`]; derive a new snapshot
//! with [`View::refresh`] or [`View::build`] rather than mutating tables in place.

mod calls;
mod duck_types;
mod exports;
mod indirect;
mod protocols;
mod python_exports;
mod transfers;
mod types;
use crate::{Access, Facts, LintKind, Site, SiteKind, Unit, join};
pub use duck_types::DuckTypeOptions;
pub use protocols::ProtocolConfig;
use rayon::prelude::*;
use serde_json::{Value, json};
use std::{
    borrow::Cow,
    collections::{BTreeMap as Map, BTreeSet as Set},
    sync::Arc,
};

/// One file linked into a specific checkout snapshot.
///
/// Unchanged source bytes can share the same `Arc<Facts>` across views even when
/// a file move, re-export edit, or dependency update changes `module`, `links`, or
/// `star_exports`.
#[derive(Clone)]
pub struct File {
    /// Syntax and file-local symbol tables extracted from the decoded file.
    pub facts: Arc<Facts>,
    /// Content hash of the original file bytes reported alongside query locations.
    pub hash: String,
    /// Importable module path, including a `project::` prefix when multi-project scoping is configured.
    pub module: String,
    /// View-specific map from raw import spellings (or Rust crate names) to resolved module
    /// paths, consulted before falling back to relative module lookup.
    pub links: Map<String, String>,
    /// Names brought into this file by wildcard re-exports (`export *` / `from m import *`),
    /// mapped to their qualified destinations.
    pub star_exports: Map<String, String>,
    /// True when sites in this file are in scope for `impact`, `lint`, and `duck_types`
    /// (false for dependency stubs and out-of-scope roots).
    pub review: bool,
    /// True when the owning source root was configured as a test root (used by callers
    /// when reporting file metadata and linking Rust test modules).
    pub is_test: bool,
}
/// All files in one checkout view, keyed by normalized checkout-relative path in sorted
/// order so queries and witness indices remain deterministic across runs.
/// Unchanged files can share the whole `Arc<File>` with an earlier view.
pub type Files = Map<String, Arc<File>>;

/// Evidence establishing why an implementation owes a declaration its contract.
///
/// Transfer witnesses store `(file, site)` indices into the current view rather than
/// copied paths and spans, so locations are recovered fresh from the queried view and
/// never go stale across body edits.
#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd)]
enum Witness {
    /// Class whose MRO selects this implementation for the base/trait declaration.
    Inheritance(String),
    /// Language-wide convention (such as iteration or equality) detected by the adapter.
    Convention,
    /// Explicit implementation of an external trait whose callers also need review.
    External,
    /// Caller-supplied oracle verdict from [`ProtocolConfig::declared`].
    Declared,
    /// Inline `codalu: implements Proto` comment attached to a class.
    Comment {
        /// Checkout-relative path of the file containing the comment.
        path: String,
        /// First UTF-8 byte offset of the comment.
        start: u32,
        /// Exclusive end UTF-8 byte offset of the comment.
        end: u32,
    },
    /// Direct typed hand-over site where a concrete value met a protocol slot.
    Transfer {
        /// Index into `View::paths`.
        file: usize,
        /// Index into that file's `Facts::sites`.
        site: usize,
    },
    /// Unjudged structural match awaiting a one-shot LLM oracle decision.
    Structural(String),
}
/// Classify the review question supported by an obligation's witnesses.
///
/// A direct typed hand-over alone only requires compatibility at the hand-over site,
/// whereas an explicit contract (inheritance, language convention, external trait,
/// inline comment, or caller-declared binding) binds the implementation generally.
/// Unjudged structural matches stay `"potential"` until confirmed or excluded.
///
/// Args:
/// - `witnesses`: Non-empty evidence list for one `(implementation, declaration)` pair.
///
/// Returns:
/// `"potential"` if every witness is `Structural`, `"compatibility"` if every witness
/// is `Transfer`, or `"conformance"` when any explicit contract witness is present.
fn check_kind(witnesses: &[Witness]) -> &'static str {
    if witnesses
        .iter()
        .all(|w| matches!(w, Witness::Structural(_)))
    {
        "potential"
    } else if witnesses
        .iter()
        .all(|w| matches!(w, Witness::Transfer { .. }))
    {
        "compatibility"
    } else {
        "conformance"
    }
}

/// Precomputed obligation table keyed by `(implementation_id, declaration_id)`.
type Obligations = Map<(String, String), Vec<Witness>>;

/// Resolved symbol tables, hierarchies, and contract obligations for one checkout snapshot.
///
/// Build a `View` with [`View::build`] (or derive an incremental update via [`View::refresh`]),
/// configure query options (`idioms`, `checkout`, `qualified_config_names`), and share it
/// read-only across queries. Do not mutate `files`, `defs`, or `bases` in place — internal
/// tables reference them by path and unit index, so desynchronizing them can panic.
#[derive(Clone)]
pub struct View {
    /// Call idioms known to invoke a member indirectly. Each `(function, member, arg_index)`
    /// names the callee, the invoked member, and the zero-based argument supplying the
    /// receiver (`None` uses the call's own receiver).
    pub idioms: Vec<(String, String, Option<usize>)>,
    /// Checkout root used to normalize absolute source paths found in configuration files.
    /// The resolver compares paths lexically and never accesses the filesystem.
    pub checkout: std::path::PathBuf,
    /// When true, ignore unqualified short names in configuration lookup/text sites.
    pub qualified_config_names: bool,
    /// Elapsed microseconds at [`View::build`] checkpoints (`"tables"`, `"roles"`, `"transfers"`,
    /// `"obligations"`). Some intervals nest; empty after an incremental [`View::refresh`].
    pub timings: Map<&'static str, u128>,
    /// All indexed files in sorted path order, including declaration-only `@deps/` files.
    pub files: Files,
    /// Coverage gaps (discovery, linking, syntax, duplicates, alias cycles, budget limits)
    /// that callers must weigh alongside query results.
    pub gaps: Vec<Value>,
    /// Discovery and linking gaps passed to [`View::build`], kept to detect changes on refresh.
    incoming_gaps: Arc<Vec<Value>>,
    /// Gaps accumulated before per-file transfer scans (discovery, linking, syntax, duplicates, cycles).
    base_gaps: Arc<Vec<Value>>,
    /// Inclusive-exclusive slice inside `base_gaps` occupied by `package_export_gaps`, refreshed
    /// incrementally whenever edited files change export consumers.
    export_gaps_span: (usize, usize),
    /// Inheritance, convention, and external-trait obligations before transfers and protocol analysis.
    base_obligations: Arc<Obligations>,
    /// Qualified unit ID to `(path, unit_index)`. Duplicate IDs emit a gap and keep the last path.
    pub defs: Arc<Map<String, (String, usize)>>,
    /// Qualified alias/re-export ID to raw target ID (empty string marks an ambiguous binding).
    aliases: Arc<Map<String, String>>,
    /// Rust glob-import targets (`scope.*` -> expanded module prefixes) for `resolve_name`.
    globs: Map<String, Vec<String>>,
    /// Bare method names supplied by Rust blanket `impl`s with external unindexed bounds.
    external_blanket_methods: Set<String>,
    /// Out-of-line Rust implementation method ID to its resolved receiver type ID.
    impl_owners: Arc<Map<String, String>>,
    /// Qualified Rust trait-impl method ID to the resolved trait ID it implements.
    impl_contracts: Arc<Map<String, String>>,
    /// `(type_id, trait_id, method_name)` to implementing method ID for Rust UFCS dispatch.
    trait_impl_methods: Arc<Map<(String, String, String), String>>,
    /// Indexed dataclass hooks, callback tables, and indirect/conditional binding change table.
    indirect: Arc<indirect::Indirect>,
    /// Direct base classes, interfaces, or traits in lookup order (with redundant Rust supertraits reduced).
    pub bases: Arc<Map<String, Vec<String>>>,
    /// Precomputed C3 method resolution orders for classes without hierarchy cycles or conflicts.
    linearizations: Arc<Map<String, Vec<String>>>,
    /// Final `(implementation, declaration)` contract obligations and their witnesses.
    obligations: Arc<Obligations>,
    /// Type/protocol ID to all concrete classes (and subtypes) that can provide it at runtime.
    providers: Arc<Map<String, Set<String>>>,
    /// Qualified IDs of named structural protocols (Python `Protocol` subclasses and TS interfaces).
    protocols: Set<String>,
    /// Caller-supplied oracle verdicts (declared and excluded `(provider, protocol)` pairs).
    protocol_config: ProtocolConfig,
    /// Named protocols with at least one non-optional member, mapped to their required member names.
    protocol_roles: Arc<protocols::Roles>,
    /// All `(class, protocol)` pairs that structurally satisfy required member names and call shapes.
    structural_matches: Arc<Set<(String, String)>>,
    /// `(class, protocol)` pairs bound by inheritance, inline comments, oracle verdicts, or direct transfers.
    bound_pairs: Arc<Set<(String, String)>>,
    /// `(class, protocol)` pairs excluded by [`ProtocolConfig::excluded`] without an explicit binding.
    excluded_pairs: Arc<Set<(String, String)>>,
    /// Structural matches neither explicitly bound nor excluded, awaiting a one-shot oracle verdict.
    pending_protocol_matches: Arc<Set<(String, String)>>,
    /// Additional qualified decorators trusted to preserve a function's declared return annotation.
    pub preserving_decorators: Set<String>,
    /// Reverse spelling index: resolved target ID to every alias basename used to import/re-export it.
    spellings: Arc<Map<String, Set<String>>>,
    /// Cached callee spellings for protocol-accepting parameter slots, reused by incremental refresh.
    transfer_names: Set<String>,
    /// Cached protocol, alias, and type-parameter spellings used to prefilter transfer annotations.
    role_names: Set<String>,
    /// Cached protocol-accepting parameter slots per function/constructor, reused by incremental refresh.
    transfer_slots: Arc<transfers::Slots>,
    /// Per-file transfer scan results aligned by index with `paths`.
    file_transfers: Arc<Vec<transfers::FileTransfers>>,
    /// Sorted file paths matching `files.keys()`, used for compact `Witness::Transfer` indices.
    paths: Arc<Vec<String>>,
}
/// Check whether a resolved declaration ID matches `target`, allowing `id` to match
/// a numbered conditional variant such as `Class.method#2`.
///
/// Args:
/// - `id`: Resolved member or definition ID (typically unnumbered).
/// - `target`: Target ID being queried, possibly carrying a `#N` disambiguation suffix.
///
/// Returns:
/// True when `id == target` or `target` starts with `"{id}#"`.
fn matches_target(id: &str, target: &str) -> bool {
    id == target
        || target
            .strip_prefix(id)
            .and_then(|suffix| suffix.strip_prefix('#'))
            .is_some_and(|digits| !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()))
}

/// Extract the bare identifier spelling used to look up a declaration.
///
/// Strips any `#N` numeric duplicate disambiguation suffix (e.g. `draw#2` or `#secret#2`)
/// when preceded by a non-empty name, preserving JS/TS private member names such as `#secret`.
///
/// Args:
/// - `name`: Dot-qualified ID or bare name, possibly carrying a `#N` suffix.
///
/// Returns:
/// Final dot-separated component without any trailing `#N` duplicate suffix.
pub fn last(name: &str) -> &str {
    let segment = name.rsplit('.').next().unwrap_or(name);
    if let Some((base, suffix)) = segment.rsplit_once('#')
        && !base.is_empty()
        && !suffix.is_empty()
        && suffix.bytes().all(|b| b.is_ascii_digit())
    {
        return base;
    }
    segment
}
/// Strip any multi-project `project::` prefix to recover the module-relative import spelling.
///
/// Use only for matching standard-library/third-party conventions (such as `torch.nn.Module`)
/// and for user-facing name completion. Distinct projects with identical module names still
/// keep distinct qualified unit IDs.
///
/// Args:
/// - `id`: Resolved name, possibly prefixed by `<project>::`.
///
/// Returns:
/// Substring after the first `::`, or `id` unchanged if no project prefix is present.
fn unscoped(id: &str) -> &str {
    id.split_once("::").map_or(id, |(_, name)| name)
}

/// Find the namespace that contains a declaration.
///
/// Args:
/// - `n`: File-local or qualified name.
///
/// Returns:
/// All components except the last, or the empty string for a bare name.
fn parent(n: &str) -> &str {
    n.rsplit_once('.').map_or("", |p| p.0)
}
/// Resolve an import's starting destination relative to `file`, before alias expansion.
///
/// Lookup order:
/// 1. Exact hit in `file.links` wins (for view-specific JS/TS specifiers or explicit crate links).
/// 2. For non-relative paths in `.rs` files (no leading `.`), check `file.links` for the first
///    segment (workspace/extern crates), and otherwise prefix non-stdlib paths (`std`/`core`/
///    `alloc`/`crate`) with the crate root.
/// 3. For leading-dot relative paths, step up enclosing packages from `file.module`. Package
///    initializers (`__init__.py`, `__init__.pyi`) and `.rs` files already represent their own
///    module/package directory, so one leading dot stays in `file.module` (0 parent steps);
///    ordinary `.py` files step up once per dot.
///
/// Args:
/// - `file`: Importing file with its assigned module name and view-specific `links`.
/// - `path`: Checkout-relative path, used to detect package initializers and `.rs` files.
/// - `raw`: Written import spelling or adapter link key.
///
/// Returns:
/// Qualified destination spelling before alias expansion. Excess leading dots stop at the root.
pub fn relative(file: &File, path: &str, raw: &str) -> String {
    if let Some(dest) = file.links.get(raw) {
        return dest.clone();
    }
    let count = raw.len() - raw.trim_start_matches('.').len();
    if count == 0 {
        if path.ends_with(".rs") && !raw.is_empty() {
            let (head, tail) = raw.split_once('.').unwrap_or((raw, ""));
            if let Some(root) = file.links.get(head) {
                return join(root, tail);
            }
            if !matches!(head, "std" | "core" | "alloc" | "crate") {
                return join(file.links.get("crate").map_or("crate", String::as_str), raw);
            }
        }
        return raw.into();
    }
    let mut root = file.module.as_str();
    for _ in usize::from(
        path.ends_with("__init__.py") || path.ends_with("__init__.pyi") || path.ends_with(".rs"),
    )..count
    {
        root = parent(root);
    }
    join(root, raw.trim_start_matches('.'))
}
/// Resolve a literal path against an indexed directory without accessing
/// the filesystem. A path may refer to an overlay that exists only in memory.
///
/// Args:
/// - `root`: Canonical checkout path, or empty for an in-memory view.
/// - `directory`: Checkout-relative directory containing the reference.
/// - `literal`: Absolute or relative path from the referencing file.
///
/// Returns:
/// A slash-separated checkout key, or `None` for paths outside the root or
/// unrepresentable in UTF-8. No symlinks are followed.
pub fn indexed_path(
    root: &std::path::Path,
    directory: &std::path::Path,
    literal: &str,
) -> Option<String> {
    use std::path::Component;
    let mut path = std::path::PathBuf::new();
    for part in root.join(directory).join(literal).components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir => {
                if !path.pop() {
                    return None;
                }
            }
            _ => path.push(part),
        }
    }
    let key = path.strip_prefix(root).ok()?.to_str()?;
    Some(if cfg!(windows) {
        key.replace('\\', "/")
    } else {
        key.to_owned()
    })
}

/// Extract the part of a type spelling used to look up a base class.
///
/// Args:
/// - `t`: Possibly quoted or parameterized type.
///
/// Returns:
/// Trimmed unquoted prefix before `[` or `<`.
fn bare(t: &str) -> &str {
    t.trim()
        .trim_matches(['\'', '"'])
        .split(['[', '<'])
        .next()
        .unwrap_or("")
}
/// Recognize nominal Python built-in values, including standard spelling
/// variants for the collection types. Abstract mappings and protocols
/// are deliberately outside this set.
///
/// Args:
/// - `ty`: Resolved type spelling, possibly with arguments.
///
/// Returns:
/// True when the outer type names a supported built-in.
fn python_builtin(ty: &str) -> bool {
    matches!(
        bare(ty),
        "str"
            | "bytes"
            | "int"
            | "float"
            | "bool"
            | "dict"
            | "list"
            | "tuple"
            | "set"
            | "frozenset"
            | "typing.Dict"
            | "typing.List"
            | "typing.Tuple"
            | "typing.Set"
            | "typing.FrozenSet"
            | "builtins.str"
            | "builtins.bytes"
            | "builtins.int"
            | "builtins.float"
            | "builtins.bool"
            | "builtins.dict"
            | "builtins.list"
            | "builtins.tuple"
            | "builtins.set"
            | "builtins.frozenset"
    )
}

/// Check whether two files agree on all externally visible type bindings
/// (module globals and class attributes), ignoring function-local variables.
///
/// Args:
/// - `a`: Previous file facts with the same unit declarations as `b`.
/// - `b`: Updated file facts.
///
/// Returns:
/// True when every module-level and class-level entry in `types` is identical.
fn visible_types_equal(a: &Facts, b: &Facts) -> bool {
    let classes: Set<&str> = a
        .units
        .iter()
        .filter(|u| u.kind == "class")
        .map(|u| u.name.as_str())
        .collect();
    let is_visible = |key: &str| {
        !key.contains('.')
            || classes.contains(parent(key))
            || a.imports.contains_key(key)
            || b.imports.contains_key(key)
            || a.value_aliases.contains_key(key)
            || b.value_aliases.contains_key(key)
            || a.type_aliases.contains_key(key)
            || b.type_aliases.contains_key(key)
    };
    let mut left = a.types.iter().filter(|(k, _)| is_visible(k));
    let mut right = b.types.iter().filter(|(k, _)| is_visible(k));
    loop {
        match (left.next(), right.next()) {
            (Some(x), Some(y)) if x == y => {}
            (None, None) => return true,
            _ => return false,
        }
    }
}

/// Check whether two units have identical interface-level signatures for
/// incremental refresh (ignoring body hashes, docstrings and byte offsets).
///
/// Args:
/// - `x`: Previous unit declaration.
/// - `y`: Updated unit declaration.
///
/// Returns:
/// True when all signature, decorator, base and overload details match.
fn unit_interface_equal(x: &Unit, y: &Unit) -> bool {
    x.name == y.name
        && x.kind == y.kind
        && x.signature == y.signature
        && x.params == y.params
        && x.bound_arity == y.bound_arity
        && x.call_shape == y.call_shape
        && x.decorators == y.decorators
        && x.convention == y.convention
        && x.returns == y.returns
        && x.bases == y.bases
        && x.optional == y.optional
        && x.overloads.len() == y.overloads.len()
        && x.overloads
            .iter()
            .zip(&y.overloads)
            .all(|(ox, oy)| unit_interface_equal(ox, oy))
}

impl View {
    /// Derive an updated view after an edit without mutating `self`.
    ///
    /// When the file set, module links, declarations, imports, visible types, and I/O gap status
    /// are unchanged (for example, edits confined to function bodies or updated `protocol_config`),
    /// reuses all shared symbol/hierarchy tables and only rescans direct transfers for the edited
    /// files. Otherwise falls back to a full [`View::build`].
    ///
    /// Preserved options:
    /// - Both paths preserve `preserving_decorators`, `checkout`, and `qualified_config_names`.
    /// - Incremental reuse also preserves `idioms` and leaves `timings` empty.
    /// - A full rebuild leaves `idioms` empty (callers must re-apply `idioms` after `refresh`).
    ///
    /// Args:
    /// - `files`: Complete linked file set after the edit, with accurate content hashes.
    /// - `gaps`: Discovery and linking gaps for the new snapshot.
    /// - `protocol_config`: Caller-supplied protocol bindings and exclusions for the new snapshot.
    ///
    /// Returns:
    /// A new view with tables matching a cold [`View::build`] for the same inputs.
    pub fn refresh(&self, files: Files, gaps: Vec<Value>, protocol_config: ProtocolConfig) -> Self {
        let mut changed_indices = vec![];
        // Any I/O gap indicates an incomplete read, so force a full rebuild rather than
        // carrying potentially partial tables across an I/O error or recovery.
        let reusable = gaps == *self.incoming_gaps
            && !gaps.iter().any(|g| g.get("io").is_some())
            && !self.gaps.iter().any(|g| g.get("io").is_some())
            && files.len() == self.files.len()
            && files.iter().zip(&self.files).enumerate().all(
                |(idx, ((path, file), (old_path, previous)))| {
                    if path != old_path {
                        return false;
                    }
                    if Arc::ptr_eq(file, previous) {
                        return true;
                    }
                    if file.module != previous.module
                        || file.review != previous.review
                        || file.links != previous.links
                        || file.star_exports != previous.star_exports
                    {
                        return false;
                    }
                    if file.hash == previous.hash {
                        return true;
                    }
                    let (a, b) = (&previous.facts, &file.facts);
                    if !a.gaps.is_empty()
                        || !b.gaps.is_empty()
                        || a.imports != b.imports
                        || a.alternatives != b.alternatives
                        || a.exports != b.exports
                        || a.python_exports != b.python_exports
                        || a.external_contracts != b.external_contracts
                        || a.impl_blocks != b.impl_blocks
                        || a.impl_traits != b.impl_traits
                        || a.export_all != b.export_all
                        || a.specifiers != b.specifiers
                        || a.value_aliases != b.value_aliases
                        || a.decorator_keywords != b.decorator_keywords
                        || a.constructor_fields != b.constructor_fields
                        || a.callback_tables != b.callback_tables
                        || !visible_types_equal(a, b)
                        || a.type_bounds != b.type_bounds
                        || a.type_aliases != b.type_aliases
                        || a.dynamic != b.dynamic
                        || a.declared_bindings != b.declared_bindings
                        || a.units.len() != b.units.len()
                        || a.units
                            .iter()
                            .zip(&b.units)
                            .any(|(x, y)| !unit_interface_equal(x, y))
                    {
                        return false;
                    }
                    changed_indices.push(idx);
                    true
                },
            );
        if !reusable {
            let mut view = Self::build(
                files,
                gaps,
                self.preserving_decorators.clone(),
                protocol_config,
            );
            view.checkout.clone_from(&self.checkout);
            view.qualified_config_names = self.qualified_config_names;
            return view;
        }
        let config_changed = self.protocol_config != protocol_config;
        let mut next = Self {
            files,
            timings: Map::new(),
            gaps: self.gaps.clone(),
            incoming_gaps: self.incoming_gaps.clone(),
            base_gaps: self.base_gaps.clone(),
            export_gaps_span: self.export_gaps_span,
            base_obligations: self.base_obligations.clone(),
            defs: self.defs.clone(),
            aliases: self.aliases.clone(),
            globs: self.globs.clone(),
            external_blanket_methods: self.external_blanket_methods.clone(),
            impl_owners: self.impl_owners.clone(),
            impl_contracts: self.impl_contracts.clone(),
            trait_impl_methods: self.trait_impl_methods.clone(),
            indirect: self.indirect.clone(),
            bases: self.bases.clone(),
            linearizations: self.linearizations.clone(),
            obligations: self.obligations.clone(),
            providers: self.providers.clone(),
            protocols: self.protocols.clone(),
            protocol_config,
            protocol_roles: self.protocol_roles.clone(),
            structural_matches: self.structural_matches.clone(),
            bound_pairs: self.bound_pairs.clone(),
            excluded_pairs: self.excluded_pairs.clone(),
            pending_protocol_matches: self.pending_protocol_matches.clone(),
            preserving_decorators: self.preserving_decorators.clone(),
            spellings: self.spellings.clone(),
            transfer_names: self.transfer_names.clone(),
            role_names: self.role_names.clone(),
            transfer_slots: self.transfer_slots.clone(),
            file_transfers: self.file_transfers.clone(),
            paths: self.paths.clone(),
            idioms: self.idioms.clone(),
            checkout: self.checkout.clone(),
            qualified_config_names: self.qualified_config_names,
        };
        let mut transfers_changed = false;
        let mut transfer_pairs_changed = false;
        let mut gaps_changed = false;
        if !changed_indices.is_empty() {
            let fresh_export_gaps = next.package_export_gaps();
            let (start, end) = next.export_gaps_span;
            if next.base_gaps[start..end] != fresh_export_gaps[..] {
                let fresh_len = fresh_export_gaps.len();
                Arc::make_mut(&mut next.base_gaps).splice(start..end, fresh_export_gaps);
                next.export_gaps_span = (start, start + fresh_len);
                gaps_changed = true;
            }
        }
        if !changed_indices.is_empty() && !next.protocol_roles.is_empty() {
            let mut updated = Vec::with_capacity(changed_indices.len());
            for &idx in &changed_indices {
                let path = &next.paths[idx];
                let fresh = next.scan_file_transfers(
                    path,
                    &next.files[path],
                    &next.protocol_roles,
                    &next.transfer_slots,
                    &next.transfer_names,
                    &next.role_names,
                );
                let prev = &self.file_transfers[idx];
                if fresh.0 != prev.0 {
                    transfers_changed = true;
                    let old_pairs: Set<(&str, &str)> = prev
                        .0
                        .iter()
                        .map(|(p, r, _)| (p.as_str(), r.as_str()))
                        .collect();
                    let new_pairs: Set<(&str, &str)> = fresh
                        .0
                        .iter()
                        .map(|(p, r, _)| (p.as_str(), r.as_str()))
                        .collect();
                    if old_pairs != new_pairs {
                        transfer_pairs_changed = true;
                    }
                }
                if fresh.1 != prev.1 {
                    gaps_changed = true;
                }
                updated.push((idx, fresh));
            }
            if transfers_changed || gaps_changed {
                let table = Arc::make_mut(&mut next.file_transfers);
                for (idx, fresh) in updated {
                    table[idx] = fresh;
                }
            }
        }
        if transfer_pairs_changed || config_changed {
            next.assemble_obligations();
        } else {
            if transfers_changed {
                // Only site indices shifted inside unchanged (provider, role) pairs:
                // refresh those transfer witnesses in place without re-running protocol analysis.
                let changed_set: Set<usize> = changed_indices.iter().copied().collect();
                let mut obs = (*next.obligations).clone();
                for witnesses in obs.values_mut() {
                    witnesses.retain(|w| !matches!(w, Witness::Transfer { file, .. } if changed_set.contains(file)));
                }
                for &file in &changed_indices {
                    for (t, r, site) in &next.file_transfers[file].0 {
                        let Some(members) = next.protocol_roles.get(r) else {
                            continue;
                        };
                        let witness = Witness::Transfer { file, site: *site };
                        for k in next.providers.get(t).into_iter().flatten() {
                            if next.protocols.contains(k) {
                                continue;
                            }
                            for role in members.values() {
                                if role.attr_only {
                                    if protocols::has_attribute(&next, k, last(&role.decl_id))
                                        || next
                                            .readable_member(k, last(&role.decl_id))
                                            .and_then(|id| next.unit(&id))
                                            .is_some_and(|u| u.kind == "get")
                                    {
                                        continue;
                                    }
                                    let entry =
                                        obs.entry((k.clone(), role.decl_id.clone())).or_default();
                                    if !entry.contains(&witness) {
                                        entry.push(witness.clone());
                                    }
                                    continue;
                                }
                                let decl = &role.decl_id;
                                let m = last(decl);
                                let id = match next.corresponding(k, decl) {
                                    Some(id) => id,
                                    None if next.unit(decl).is_some_and(|u| u.kind == "get")
                                        && protocols::has_attribute(&next, k, m) =>
                                    {
                                        continue;
                                    }
                                    None => k.clone(),
                                };
                                if id != *decl {
                                    let entry = obs.entry((id, decl.clone())).or_default();
                                    if !entry.contains(&witness) {
                                        entry.push(witness.clone());
                                    }
                                }
                            }
                        }
                    }
                }
                // Keep witness order identical to `assemble_obligations`:
                // base (inheritance/convention/external), then transfers in (file, site) order,
                // then explicit comment/declared/structural witnesses.
                for witnesses in obs.values_mut() {
                    witnesses.sort_by_key(|w| match w {
                        Witness::Inheritance(_) | Witness::Convention | Witness::External => {
                            (0_u8, 0, 0)
                        }
                        Witness::Transfer { file, site } => (1_u8, *file, *site),
                        Witness::Declared | Witness::Comment { .. } | Witness::Structural(_) => {
                            (2_u8, 0, 0)
                        }
                    });
                }
                next.obligations = Arc::new(obs);
            }
            if gaps_changed {
                let mut rebuilt = (*next.base_gaps).clone();
                for (_, gap) in next.file_transfers.iter() {
                    rebuilt.extend(gap.clone());
                }
                next.gaps = rebuilt;
            }
        }
        next
    }

    /// Build a complete view over linked checkout files, resolving cross-file aliases,
    /// class/trait hierarchies, indirect hooks, and contract obligations.
    ///
    /// Uses Rayon's global thread pool when scanning per-file transfers. This establishes
    /// which implementations owe which contracts, but never judges whether an implementation
    /// actually honors its contract. After building, set query options (`idioms`, `checkout`,
    /// `qualified_config_names`) on the returned `View`.
    ///
    /// Args:
    /// - `files`: Complete set of linked files in sorted checkout path order.
    /// - `gaps`: Discovery and linking failures to carry forward into `View::gaps`.
    /// - `preserving_decorators`: Qualified decorators trusted to leave return annotations intact.
    /// - `protocol_config`: Caller-supplied protocol bindings and exclusions for this view.
    ///
    /// Returns:
    /// An indexed view containing any additional syntax, duplicate-definition, hierarchy,
    /// export, and budget gaps. When two files define the same qualified ID, a gap is
    /// recorded and the last entry in path order wins.
    pub fn build(
        files: Files,
        mut gaps: Vec<Value>,
        preserving_decorators: Set<String>,
        protocol_config: ProtocolConfig,
    ) -> Self {
        let now = std::time::Instant::now();
        let incoming_gaps = Arc::new(gaps.clone());
        let mut defs = Map::new();
        let mut aliases = Map::new();
        let mut alternatives = Map::new();
        let paths = Arc::new(files.keys().cloned().collect());
        for (path, file) in &files {
            let f = &file.facts;
            for cause in &f.gaps {
                gaps.push(json!({"path":path,"cause":cause}));
            }
            for (idx, u) in f.units.iter().enumerate() {
                let id = join(&file.module, &u.name);
                if defs.insert(id.clone(), (path.clone(), idx)).is_some() {
                    gaps.push(json!({"path":path,"cause":"duplicate definition","id":id}));
                }
            }
            exports::collect(path, file, &mut aliases, &mut alternatives);
        }
        let mut v = Self {
            files,
            gaps,
            incoming_gaps,
            base_gaps: Arc::default(),
            export_gaps_span: (0, 0),
            base_obligations: Arc::default(),
            defs: Arc::new(defs),
            aliases: Arc::new(aliases),
            globs: Map::new(),
            external_blanket_methods: Set::new(),
            impl_owners: Arc::default(),
            impl_contracts: Arc::default(),
            trait_impl_methods: Arc::default(),
            indirect: Arc::default(),
            bases: Arc::default(),
            linearizations: Arc::default(),
            obligations: Arc::default(),
            providers: Arc::default(),
            protocols: Set::new(),
            protocol_config,
            protocol_roles: Arc::default(),
            structural_matches: Arc::default(),
            bound_pairs: Arc::default(),
            excluded_pairs: Arc::default(),
            pending_protocol_matches: Arc::default(),
            preserving_decorators,
            spellings: Arc::default(),
            transfer_names: Set::new(),
            role_names: Set::new(),
            transfer_slots: Arc::default(),
            file_transfers: Arc::default(),
            paths,
            timings: Map::new(),
            idioms: vec![],
            checkout: std::path::PathBuf::new(),
            qualified_config_names: false,
        };
        for (n, (p, i)) in v.defs.iter() {
            let f = &v.files[p];
            let u = &f.facts.units[*i];
            if u.kind == "class" {
                let b = u
                    .bases
                    .iter()
                    .map(|s| v.resolve(f, parent(&u.name), bare(s)))
                    .collect();
                Arc::make_mut(&mut v.bases).insert(n.clone(), b);
            }
        }
        // Promote runtime generic class aliases (e.g. `StrQueue = ChangeQueue[str]`)
        // into value aliases so importing and calling `StrQueue()` resolves to `ChangeQueue`.
        // Checking `facts.types` skips type-only aliases (`type Alias = Generic[T]`) that
        // cannot be instantiated as runtime values.
        let mut generic_aliases = vec![];
        for file in v.files.values() {
            for (name, rhs) in &file.facts.type_aliases {
                if !file.facts.types.contains_key(name) {
                    continue;
                }
                if let Some((base, _)) = types::generic(rhs) {
                    let class_id = v.resolve(file, parent(name), base);
                    if v.bases.contains_key(&class_id) {
                        let key = join(&file.module, name);
                        if !v.aliases.contains_key(&key) {
                            generic_aliases.push((key, class_id));
                        }
                    }
                }
            }
        }
        if !generic_aliases.is_empty() {
            Arc::make_mut(&mut v.aliases).extend(generic_aliases);
        }
        // Populate expanded Rust glob targets (`use foo::*;` -> `"foo.*"`) before
        // `link_impls` so cross-file `impl Trait for Type` blocks resolve through globs.
        for (path, file) in &v.files {
            if !path.ends_with(".rs") {
                continue;
            }
            for (name, raw) in &file.facts.imports {
                if last(name) != "*" {
                    continue;
                }
                let entries: Vec<&str> = if let Some(alts) = file.facts.alternatives.get(name) {
                    alts.iter().map(String::as_str).collect()
                } else {
                    vec![raw.as_str()]
                };
                let mut resolved = Vec::new();
                for entry in entries {
                    if let Some(base) = relative(file, path, entry).strip_suffix(".*") {
                        let expanded = v.expand(base);
                        let target = if expanded == "?" {
                            base.to_owned()
                        } else {
                            expanded
                        };
                        if !resolved.contains(&target) {
                            resolved.push(target);
                        }
                    }
                }
                if !resolved.is_empty() {
                    v.globs.insert(join(&file.module, name), resolved);
                }
            }
        }
        v.link_impls();
        let conditional = v.index_exports(&alternatives);
        v.timings.insert("tables", now.elapsed().as_micros());
        // Rust `impl` blocks can appear in any order across files, so a type implementing
        // both `Super` and `Sub: Super` can end up with `bases = [Super, Sub]`. That order
        // conflicts with `Sub`'s own C3 order `[Sub, Super]`. Dropping any direct base already
        // reachable through another direct base keeps C3 linearization order-independent.
        let mut reduced = Map::new();
        for (class, bases) in v.bases.iter().filter(|(_, b)| b.len() > 1) {
            if v.defs[class].0.ends_with(".rs") {
                let mut direct = bases.clone();
                direct.retain(|b| {
                    !bases
                        .iter()
                        .any(|other| b != other && v.ancestors(other).contains(b))
                });
                reduced.insert(class.clone(), direct);
            }
        }
        if !reduced.is_empty() {
            Arc::make_mut(&mut v.bases).extend(reduced);
        }
        // Python structural protocols require resolved `typing.Protocol` or
        // `typing_extensions.Protocol` (never `asyncio.Protocol`), whereas TypeScript
        // interfaces and object-type aliases carry synthetic `"Protocol"` directly.
        v.protocols = v
            .bases
            .iter()
            .filter(|(id, bases)| {
                let Some((p, _)) = v.defs.get(*id) else {
                    return false;
                };
                if p.ends_with(".py") || p.ends_with(".pyi") {
                    bases.iter().any(|b| {
                        matches!(
                            v.library_name(b),
                            Some("typing.Protocol" | "typing_extensions.Protocol")
                        )
                    })
                } else if !p.ends_with(".rs") {
                    bases.iter().any(|b| b == "Protocol")
                } else {
                    false
                }
            })
            .map(|(id, _)| id.clone())
            .collect();
        let mut orders = Map::new();
        for class in v.bases.keys() {
            if linearize(class, &v.bases, &mut orders, 0).is_none() {
                v.gaps.push(json!({"path":v.defs[class].0,"cause":"cyclic, inconsistent or excessively deep hierarchy","class":class}));
            }
        }
        v.linearizations = Arc::new(orders);
        v.indirect = Arc::new(indirect::Indirect::collect(&v, conditional));
        let timer = std::time::Instant::now();
        v.collect_obligations();
        v.timings.insert("obligations", timer.elapsed().as_micros());
        v
    }
    /// Return the type that supplies a method. An out-of-line implementation
    /// keeps its source ID even if the receiver was imported under another name.
    ///
    /// Args:
    /// - `id`: Source-qualified declaration ID.
    ///
    /// Returns:
    /// Linked receiver type or the lexical parent for an ordinary declaration.
    fn declaring_type<'a>(&'a self, id: &'a str) -> &'a str {
        self.impl_owners
            .get(id)
            .map_or_else(|| parent(id), String::as_str)
    }
    /// Look up an indexed declaration without suffix matching or alias expansion.
    ///
    /// Args:
    /// - `id`: Exact qualified unit ID.
    ///
    /// Returns:
    /// The unit in this view, or `None` if absent.
    pub fn unit(&self, id: &str) -> Option<&Unit> {
        let (p, i) = self.defs.get(id)?;
        self.files[p].facts.units.get(*i)
    }
    /// Supply the evidence a reviewer needs to read a definition in context.
    ///
    /// Args:
    /// - `id`: Exact qualified unit ID.
    ///
    /// Returns:
    /// Path, file hash, unit and immediate enclosing class, or JSON null if absent.
    pub fn describe(&self, id: &str) -> Value {
        let Some((p, _)) = self.defs.get(id) else {
            return Value::Null;
        };
        let enclosing = self
            .unit(self.declaring_type(id))
            .filter(|u| u.kind == "class");
        json!({"id":id,"path":p,"content_hash":self.files[p].hash,"unit":self.unit(id),"enclosing_class":enclosing})
    }
    /// Walk one step outward in lexical scope.
    ///
    /// In Python (LEGB), methods and nested functions inside a class body do not close
    /// over class-scope attributes, so bare-name lookups skip enclosing class namespaces
    /// straight to the outer function or module.
    ///
    /// Args:
    /// - `f`: File whose language determines lexical scoping rules.
    /// - `scope`: Current file-local lexical scope name.
    ///
    /// Returns:
    /// Next enclosing scope name, or `""` once module scope is reached.
    fn outer<'a>(&self, f: &File, scope: &'a str) -> &'a str {
        let mut next = parent(scope);
        if self
            .defs
            .get(&f.module)
            .is_some_and(|(p, _)| p.ends_with(".py") || p.ends_with(".pyi"))
        {
            while !next.is_empty() && self.bases.contains_key(&join(&f.module, next)) {
                next = parent(next);
            }
        }
        next
    }

    /// Resolve an expression's name, allowing local values to shadow imports.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: File-relative scope where lookup starts.
    /// - `n`: A name or dotted expression.
    ///
    /// Returns:
    /// Expanded spelling, possibly external or `?`. Check `defs` for a definition.
    fn resolve(&self, f: &File, scope: &str, n: &str) -> String {
        self.resolve_name(f, scope, n, false)
    }

    /// Resolve the first component in the appropriate namespace and retain
    /// any suffix. In Rust, `let id = id::new()` still calls the imported module.
    ///
    /// Args:
    /// - `f`: File in which the name occurs.
    /// - `scope`: Starting scope, relative to the file.
    /// - `n`: Name, including any Rust module prefix.
    /// - `qualified_path`: Whether to ignore local values when resolving a module or type path.
    ///
    /// Returns:
    /// The resolved spelling, an external name or `?` for an ambiguous alias.
    fn resolve_name(&self, f: &File, mut scope: &str, n: &str, qualified_path: bool) -> String {
        let is_rs = self
            .defs
            .get(&f.module)
            .is_some_and(|(p, _)| p.ends_with(".rs"));
        if n.starts_with('.') && is_rs {
            return self.expand(&relative(f, &self.defs[&f.module].0, n));
        }
        if let Some(rest) = n.strip_prefix("crate.")
            && let Some(root) = f.links.get("crate")
        {
            return self.expand(&join(root, rest));
        }
        let first = n.split('.').next().unwrap_or("");
        loop {
            let local = join(scope, first);
            let id = join(&f.module, &local);
            if self.defs.contains_key(&id)
                || self.aliases.contains_key(&id)
                || !qualified_path
                    && (f.facts.types.contains_key(&local)
                        || f.facts.type_aliases.contains_key(&local))
            {
                return self.expand(&join(&f.module, &join(scope, n)));
            }
            if is_rs
                && let Some(matched) = self.resolve_glob_name(f, scope, first, n, qualified_path)
            {
                return matched;
            }
            if scope.is_empty()
                || (is_rs
                    && self
                        .unit(&join(&f.module, scope))
                        .is_some_and(|u| u.kind == "module"))
            {
                break;
            }
            scope = self.outer(f, scope);
        }
        if f.links.contains_key("crate")
            && let Some(root) = f.links.get(first)
            && let Some((_, suffix)) = n.split_once('.')
        {
            return self.expand(&join(root, suffix));
        }
        if self.defs.contains_key(n) {
            n.into()
        } else {
            self.expand(n)
        }
    }

    /// Search Rust glob imports (`use foo::*;`) active in `scope`, following transitive
    /// glob re-exports (`pub use bar::*;`) up to 8 hops.
    ///
    /// Args:
    /// - `f`: File in which the lookup occurs.
    /// - `scope`: File-local lexical scope whose glob imports to inspect.
    /// - `first`: Leading segment of `n`.
    /// - `n`: Written dotted name being resolved.
    /// - `qualified_path`: True when local values should be ignored.
    ///
    /// Returns:
    /// Unique resolved target if found in indexed globs, `"?"` when ambiguous or shadowed by
    /// an unindexed external glob (except explicit crate/stdlib/linked roots), else `None`.
    fn resolve_glob_name(
        &self,
        f: &File,
        scope: &str,
        first: &str,
        n: &str,
        qualified_path: bool,
    ) -> Option<String> {
        let initial = self.globs.get(&join(&f.module, &join(scope, "*")))?;
        let mut queue: Vec<String> = initial.clone();
        let mut visited: Set<String> = Set::new();
        let mut matches: Set<String> = Set::new();
        let mut has_unindexed = false;
        let mut hops = 0_usize;
        while let Some(glob_mod) = queue.pop() {
            if !visited.insert(glob_mod.clone()) || hops >= 64 {
                continue;
            }
            hops += 1;
            let indexed = self.defs.contains_key(&glob_mod)
                || self.files.values().any(|other| other.module == glob_mod);
            if !indexed {
                has_unindexed = true;
                continue;
            }
            let cand = join(&glob_mod, first);
            let exists = self.defs.contains_key(&cand)
                || self.aliases.contains_key(&cand)
                || (!qualified_path
                    && self.defs.get(&glob_mod).is_some_and(|(p, _)| {
                        let mf = &self.files[p].facts;
                        mf.types.contains_key(first) || mf.type_aliases.contains_key(first)
                    }));
            if exists {
                matches.insert(self.expand(&join(&glob_mod, n)));
            }
            if let Some(nested) = self.globs.get(&join(&glob_mod, "*")) {
                queue.extend(nested.iter().cloned());
            }
        }
        if matches.len() == 1 {
            return matches.into_iter().next();
        }
        if matches.len() > 1 {
            return Some("?".into());
        }
        if has_unindexed
            && !matches!(first, "crate" | "std" | "core" | "alloc")
            && !f.links.contains_key(first)
            && !self.defs.contains_key(n)
        {
            return Some("?".into());
        }
        None
    }

    /// Find the nearest type evidence for a variable or field.
    ///
    /// Args:
    /// - `f`: File holding the lexical bindings.
    /// - `scope`: Starting lexical name relative to the file.
    /// - `n`: Whole spelling to look up, including any field suffix.
    ///
    /// Returns:
    /// The local key and candidate types, or `None` if no scope binds it.
    fn binding<'a>(
        &self,
        f: &'a File,
        mut scope: &str,
        n: &str,
    ) -> Option<(&'a String, &'a Vec<String>)> {
        let is_rs = self
            .defs
            .get(&f.module)
            .is_some_and(|(p, _)| p.ends_with(".rs"));
        loop {
            let key = join(scope, n);
            if let Some(pair) = f.facts.types.get_key_value(&key) {
                return Some(pair);
            }
            if scope.is_empty()
                || (is_rs
                    && self
                        .unit(&join(&f.module, scope))
                        .is_some_and(|u| u.kind == "module"))
            {
                return None;
            }
            scope = self.outer(f, scope);
        }
    }

    /// Find the enclosing class ID around `scope` (walking past nested functions, lambdas,
    /// and comprehensions).
    ///
    /// Args:
    /// - `f`: File containing `scope`.
    /// - `scope`: Starting file-local scope string.
    ///
    /// Returns:
    /// Qualified class ID, or `""` when `scope` is not inside a class.
    fn enclosing_class(&self, f: &File, mut scope: &str) -> String {
        while !scope.is_empty() {
            let cand = join(&f.module, scope);
            if self.bases.contains_key(&cand) {
                return cand;
            }
            scope = parent(scope);
        }
        String::new()
    }

    /// Resolve `super()` / `super` / `super(Cls, obj)` to every next base class in any known
    /// linearization of the enclosing (or specified) class and its subclasses (cooperative MRO).
    ///
    /// Args:
    /// - `f`: File containing the `super` expression.
    /// - `scope`: Lexical scope of the expression.
    /// - `expr`: Normalized expression text without whitespace.
    ///
    /// Returns:
    /// Candidate base class IDs when `expr` is a `super` form, otherwise `None`.
    pub(super) fn super_candidates(
        &self,
        f: &File,
        scope: &str,
        expr: &str,
    ) -> Option<Vec<String>> {
        let start_class = if expr == "super()" || expr == "super" {
            self.enclosing_class(f, scope)
        } else {
            let inner = expr
                .strip_prefix("super(")
                .and_then(|s| s.strip_suffix(')'))?;
            let args = types::parts(inner, ',');
            let first = args.first().copied()?.trim();
            if first.is_empty() {
                self.enclosing_class(f, scope)
            } else {
                self.resolve(f, scope, first)
            }
        };
        if start_class.is_empty() || !self.bases.contains_key(&start_class) {
            return Some(vec!["?".into()]);
        }
        let mut out = vec![];
        let mut push_from = |receiver: &str| {
            if let Some(order) = self.linearizations.get(receiver)
                && let Some(pos) = order.iter().position(|c| c == &start_class)
            {
                for base in &order[pos + 1..] {
                    if !out.contains(base) {
                        out.push(base.clone());
                    }
                }
            }
        };
        push_from(&start_class);
        for provider in self.providers.get(&start_class).into_iter().flatten() {
            push_from(provider);
        }
        if out.is_empty()
            && let Some(direct) = self.bases.get(&start_class)
        {
            out.extend(direct.iter().cloned());
        }
        Some(if out.is_empty() {
            vec!["?".into()]
        } else {
            out
        })
    }

    /// Look up type/initializer evidence for a local name, enclosing-method `self.<field>`,
    /// or imported/module-level typed global variable.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: Local lexical scope at the site.
    /// - `expr`: Local identifier, `self.<field>`, or imported/module-global spelling.
    ///
    /// Returns:
    /// Matching binding key and its recorded type/initializer entries, if any.
    fn value_binding<'a>(
        &'a self,
        f: &'a File,
        scope: &str,
        expr: &str,
    ) -> Option<(&'a String, &'a Vec<String>)> {
        if let Some(pair) = self.binding(f, scope, expr) {
            return Some(pair);
        }
        if let Some(field) = expr.strip_prefix("self.")
            && !field.contains('.')
        {
            let class_id = self.enclosing_class(f, scope);
            if !class_id.is_empty() {
                for owner in self.ancestors(&class_id).iter() {
                    if let Some((path, i)) = self.defs.get(owner) {
                        let owner_file = &self.files[path];
                        let owner_name = &owner_file.facts.units[*i].name;
                        if let Some(pair) = owner_file
                            .facts
                            .types
                            .get_key_value(&join(owner_name, field))
                        {
                            return Some(pair);
                        }
                    }
                }
            }
        }
        let resolved = self.resolve(f, scope, expr);
        if let Some((path, i)) = self.defs.get(parent(&resolved)) {
            let decl_file = &self.files[path];
            let decl_scope = &decl_file.facts.units[*i].name;
            if let Some(pair) = decl_file
                .facts
                .types
                .get_key_value(&join(decl_scope, last(&resolved)))
            {
                return Some(pair);
            }
        }
        None
    }

    /// Check whether a local binding in `f` at `scope` is conditionally shadowed by an import
    /// of the same name at that variable's declaring scope.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: Local lexical scope at the site.
    /// - `expr`: Identifier expression to check.
    ///
    /// Returns:
    /// True if an import overlaps with the resolved binding of `expr`.
    fn import_shadows_binding(&self, f: &File, scope: &str, expr: &str) -> bool {
        if expr.contains('.') {
            return false;
        }
        if let Some((key, _)) = self.binding(f, scope, expr) {
            return f.facts.imports.contains_key(key) || f.facts.alternatives.contains_key(key);
        }
        false
    }
    /// Determine member precedence. When a C3 order isn't available,
    /// fall back to left-to-right depth-first order with duplicates removed.
    ///
    /// Args:
    /// - `c`: Qualified class or leaf type name.
    ///
    /// Returns:
    /// Borrowed precomputed linearization when available, or a computed ancestor list.
    fn ancestors(&self, c: &str) -> Cow<'_, [String]> {
        if let Some(order) = self.linearizations.get(c) {
            return Cow::Borrowed(order.as_slice());
        }
        let mut todo = vec![c.to_string()];
        let mut result = vec![];
        while let Some(n) = todo.pop() {
            if result.contains(&n) {
                continue;
            }
            if let Some(b) = self.bases.get(&n) {
                todo.extend(b.iter().rev().cloned());
            }
            result.push(n);
        }
        Cow::Owned(result)
    }
    /// Find the declaration a lookup on a type selects before distinguishing accessors.
    ///
    /// Args:
    /// - `c`: Qualified receiver class.
    /// - `m`: Bare member name.
    ///
    /// Returns:
    /// First indexed ID in lookup order, or `None` even if a dynamic fallback exists.
    fn member(&self, c: &str, m: &str) -> Option<String> {
        self.ancestors(c)
            .iter()
            .map(|n| join(n, m))
            .map(|id| {
                if self.aliases.contains_key(&id) {
                    self.expand(&id)
                } else {
                    id
                }
            })
            .find(|id| self.defs.contains_key(id))
    }
    /// Find a directly declared member on a single `owner` matching `target`'s name and
    /// accessor kind (never walking further ancestors).
    ///
    /// Args:
    /// - `owner`: Qualified class or trait ID.
    /// - `target`: Reference declaration ID supplying member name and optional accessor kind.
    ///
    /// Returns:
    /// Member ID declared directly on `owner`, or `None`.
    fn own_corresponding(&self, owner: &str, target: &str) -> Option<String> {
        let name = last(target);
        if let Some(kind @ ("get" | "set" | "delete")) = self.unit(target).map(|u| u.kind) {
            let id = join(owner, name);
            if self.unit(&id).is_some_and(|u| u.kind == kind) {
                return Some(id);
            }
            let prefix = format!("{id}#");
            return self
                .defs
                .range(prefix.clone()..)
                .take_while(|(n, _)| n.starts_with(&prefix))
                .find(|(n, _)| self.unit(n).is_some_and(|u| u.kind == kind))
                .map(|(n, _)| n.clone());
        }
        let raw = join(owner, name);
        let id = if self.aliases.contains_key(&raw) {
            self.expand(&raw)
        } else {
            raw
        };
        self.defs.contains_key(&id).then_some(id)
    }

    /// Find the first readable member (`kind != "set" && kind != "delete"`) on `class` across
    /// its ancestors, skipping setter-before-getter declarations or setter-only subclass overrides.
    ///
    /// Args:
    /// - `class`: Qualified receiver class.
    /// - `m`: Bare member name.
    ///
    /// Returns:
    /// First non-mutating member ID in lookup order, or `None`.
    pub(super) fn readable_member(&self, class: &str, m: &str) -> Option<String> {
        let readable = |kind: &str| !matches!(kind, "set" | "delete");
        for owner in self.ancestors(class).iter() {
            let raw = join(owner, m);
            let id = if self.aliases.contains_key(&raw) {
                self.expand(&raw)
            } else {
                raw.clone()
            };
            if self.unit(&id).is_some_and(|u| readable(u.kind)) {
                return Some(id);
            }
            let prefix = format!("{raw}#");
            if let Some((name, _)) = self
                .defs
                .range(prefix.clone()..)
                .take_while(|(n, _)| n.starts_with(&prefix))
                .find(|(n, _)| self.unit(n).is_some_and(|u| readable(u.kind)))
            {
                return Some(name.clone());
            }
        }
        None
    }

    /// Find the member on `class` that implements the same operation as `target`.
    ///
    /// For property accessors (`"get"`, `"set"`, `"delete"`), matches by both bare name
    /// and accessor kind across `class`'s ancestors (scanning `#N` duplicate suffixes too,
    /// because getter/setter declaration order can assign different suffixes in different
    /// classes). For all other targets, delegates to [`View::member`].
    ///
    /// Args:
    /// - `class`: Qualified class to search.
    /// - `target`: Declaration ID supplying the member name and accessor kind.
    ///
    /// Returns:
    /// First matching member ID in ancestor order, or `None` if not declared.
    fn corresponding(&self, class: &str, target: &str) -> Option<String> {
        let name = last(target);
        let Some("get" | "set" | "delete") = self.unit(target).map(|u| u.kind) else {
            return self.member(class, name);
        };
        for owner in self.ancestors(class).iter() {
            if let Some(id) = self.own_corresponding(owner, target) {
                return Some(id);
            }
        }
        None
    }

    /// Identify the exact evidence behind a reported use, including a module-owned
    /// use inside a declaration such as a decorator.
    ///
    /// Args:
    /// - `path`: Indexed path containing the site.
    /// - `s`: Site belonging to this file and owner table.
    ///
    /// Returns:
    /// JSON with the owner, file hash, byte range, inclusive one-based lines
    /// and zero-based UTF-8 byte columns. The end column is just past the use.
    /// The range distinguishes calls with the same starting line or receiver.
    fn location(&self, path: &str, s: &Site) -> Value {
        let f = &self.files[path];
        let line = |offset| f.facts.newlines.partition_point(|n| *n < offset) + 1;
        let first = line(s.start);
        let last = line(s.end.saturating_sub(1));
        let line_start = |n: usize| {
            if n == 1 {
                0
            } else {
                f.facts.newlines[n - 2] + 1
            }
        };
        let mut location = json!({"path":path,"content_hash":f.hash,"start":s.start,"end":s.end,
            "line":first,"column":s.start-line_start(first),
            "end_line":last,"end_column":s.end-line_start(last),
            "owner":join(&f.module,&f.facts.units[s.owner].name)});
        if s.owner == 0
            && let Some(unit) = f
                .facts
                .units
                .iter()
                .skip(1)
                .rev()
                .find(|u| u.start <= s.start && u.end >= s.end)
        {
            location["on_definition"] = json!(join(&f.module, &unit.name));
        }
        location
    }
    /// Collect all contract obligations from inheritance, language conventions, external
    /// traits, direct typed hand-overs, explicit protocol bindings, and structural matches.
    ///
    /// Runs once during [`View::build`] after class, alias, and linearization tables are
    /// ready. Snapshots `base_obligations` and `base_gaps`, computes per-file transfers,
    /// and finishes by calling [`View::assemble_obligations`]. Constructors (`__init__`,
    /// `__new__`, `constructor`) are excluded here because constructor contracts are checked
    /// at construction sites rather than inherited as polymorphic methods.
    fn collect_obligations(&mut self) {
        let timer = std::time::Instant::now();
        let mut obs = Obligations::new();
        let mut roles: protocols::Roles = Map::new();
        for (n, (path, i)) in self.defs.iter() {
            let u = &self.files[path].facts.units[*i];
            if let Some(contract) = self.files[path].facts.external_contracts.get(&u.name) {
                obs.entry((n.clone(), contract.clone()))
                    .or_default()
                    .push(Witness::External);
            }
            if let Some(contract) = &u.convention {
                obs.entry((n.clone(), contract.clone()))
                    .or_default()
                    .push(Witness::Convention);
                continue;
            }
            let c = self.declaring_type(n);
            if !self.bases.contains_key(c) {
                // Handle Rust `impl Trait for ExternalType` where the receiver type is not
                // defined in this checkout (so absent from `bases`), but the trait is local.
                if let Some(contract) = self.impl_contracts.get(n)
                    && let Some(d) = self.corresponding(contract, n)
                {
                    obs.entry((n.clone(), d))
                        .or_default()
                        .push(Witness::Inheritance(contract.clone()));
                }
                continue;
            }
            let m = last(n);
            if matches!(m, "__init__" | "__new__" | "constructor") {
                continue;
            }
            if self.protocols.contains(c) {
                roles.entry(c.into()).or_default().insert(
                    (m.into(), protocols::role_kind_key(u.kind)),
                    protocols::RoleDecl {
                        decl_id: n.clone(),
                        optional: u.optional,
                        attr_only: false,
                    },
                );
            }
            let own_contract = self.impl_contracts.get(n);
            // In Rust, inherent methods (`own_contract.is_none()`) never implement traits
            // via type inheritance; only explicit `impl Trait for Type` methods carry trait obligations.
            if own_contract.is_some() || !path.ends_with(".rs") {
                for base in self.ancestors(c).iter().skip(1) {
                    if let Some(contract) = own_contract
                        && !self.ancestors(contract).iter().any(|a| a == base)
                    {
                        continue;
                    }
                    if let Some(d) = self.corresponding(base, n)
                        && self.declaring_type(&d) == base
                    {
                        obs.entry((n.clone(), d))
                            .or_default()
                            .push(Witness::Inheritance(c.to_owned()));
                    }
                }
            }
        }
        // Register PEP 544 attribute-only fields (`name: str`) declared directly in protocol bodies.
        for role in &self.protocols {
            if let Some((path, idx)) = self.defs.get(role) {
                let facts = &self.files[path].facts;
                let local = &facts.units[*idx].name;
                let prefix = format!("{local}.");
                for key in facts
                    .types
                    .range(prefix.clone()..)
                    .map(|(k, _)| k)
                    .take_while(|k| k.starts_with(&prefix))
                {
                    let attr = &key[prefix.len()..];
                    if attr.is_empty() || attr.contains('.') {
                        continue;
                    }
                    let entry = roles.entry(role.clone()).or_default();
                    if !entry.keys().any(|(m, _)| m == attr) {
                        entry.insert(
                            (attr.to_owned(), "attr"),
                            protocols::RoleDecl {
                                decl_id: join(role, attr),
                                optional: false,
                                attr_only: true,
                            },
                        );
                    }
                }
            }
        }
        // Inherited protocols require their parent protocols' members as well.
        for role in &self.protocols {
            for parent_role in self.ancestors(role).iter().skip(1) {
                if let Some(parent_decls) = roles.get(parent_role).cloned() {
                    let entry = roles.entry(role.clone()).or_default();
                    for (key, decl) in parent_decls {
                        entry.entry(key).or_insert(decl);
                    }
                }
            }
        }
        // Multiple-inheritance mixin shadowing (e.g. Python `class C(Mixin, Base)`):
        // when `Mixin` and `Base` are unrelated but both define `save()`, `C`'s MRO picks
        // `Mixin.save` ahead of `Base.save`, so `Mixin.save` owes `Base.save`'s contract
        // on instances of `C`. Skip Rust because traits do not shadow each other via MRO.
        for (c, bases) in self.bases.iter() {
            if bases.len() < 2
                || self
                    .defs
                    .get(c)
                    .is_some_and(|(path, _)| path.ends_with(".rs"))
            {
                continue;
            }
            let mut picked = Map::new();
            for a in self.ancestors(c).iter() {
                let prefix = format!("{a}.");
                for d in self
                    .defs
                    .range(prefix.clone()..)
                    .map(|p| p.0)
                    .take_while(|n| n.starts_with(&prefix))
                {
                    let m = last(d);
                    if parent(d) != a || matches!(m, "__init__" | "__new__" | "constructor") {
                        continue;
                    }
                    let kind = self.unit(d).map(|u| u.kind);
                    let first = picked.entry((m, kind)).or_insert(d);
                    if **first != *d {
                        obs.entry(((*first).clone(), d.clone()))
                            .or_default()
                            .push(Witness::Inheritance(c.clone()));
                    }
                }
            }
        }
        self.base_obligations = Arc::new(obs);
        self.base_gaps = Arc::new(self.gaps.clone());
        self.timings.insert("roles", timer.elapsed().as_micros());
        self.compute_transfers(&roles);
        self.protocol_roles = Arc::new(roles);
        self.timings
            .insert("transfers", timer.elapsed().as_micros());
        self.assemble_obligations();
    }

    /// Combine cached `base_obligations` and per-file transfer evidence with structural
    /// protocol analysis and caller verdicts, rebuilding `gaps`, `providers`, `obligations`,
    /// and protocol match tables.
    ///
    /// Safe to re-run during an incremental [`View::refresh`] whenever transfer pairs or
    /// `protocol_config` changed without touching base hierarchies.
    fn assemble_obligations(&mut self) {
        let mut obs = (*self.base_obligations).clone();
        let mut gaps = (*self.base_gaps).clone();
        let mut transfers = vec![];
        for (file, (pairs, gap)) in self.file_transfers.iter().enumerate() {
            gaps.extend(gap.clone());
            for (provider, role, site) in pairs {
                transfers.push((
                    provider.clone(),
                    role.clone(),
                    Witness::Transfer { file, site: *site },
                ));
            }
        }
        self.gaps = gaps;
        let mut providers: Map<String, Set<String>> = Map::new();
        for c in self.bases.keys() {
            for b in self.ancestors(c).iter() {
                providers.entry(b.clone()).or_default().insert(c.clone());
            }
        }
        let roles = self.protocol_roles.clone();
        let analysis = self.analyze_protocols(&roles, &mut providers, &transfers);
        self.gaps.extend(analysis.gaps);
        // Add obligations from direct typed hand-overs, matching accessor kinds via
        // `corresponding`. When a protocol requires a read-only `@property` (`kind == "get"`)
        // or PEP 544 attribute annotation and the class supplies a plain attribute, skip
        // rather than flagging an unresolved member.
        let bind_role_member = |obs: &mut Obligations,
                                class: &str,
                                role: &protocols::RoleDecl,
                                witness: Option<&Witness>| {
            let m = last(&role.decl_id);
            if role.attr_only {
                if let Some(id) = self
                    .readable_member(class, m)
                    .filter(|id| self.unit(id).is_some_and(|u| u.kind == "get"))
                {
                    if id != role.decl_id
                        && let Some(w) = witness
                    {
                        obs.entry((id, role.decl_id.clone()))
                            .or_default()
                            .push(w.clone());
                    }
                    return;
                }
                if protocols::has_attribute(self, class, m) {
                    return;
                }
                if let Some(w) = witness {
                    obs.entry((class.to_owned(), role.decl_id.clone()))
                        .or_default()
                        .push(w.clone());
                }
                return;
            }
            let decl = &role.decl_id;
            let id = match self.corresponding(class, decl) {
                Some(id) => id,
                None if self.unit(decl).is_some_and(|u| u.kind == "get")
                    && protocols::has_attribute(self, class, m) =>
                {
                    return;
                }
                None => class.to_owned(),
            };
            if id != *decl
                && let Some(w) = witness
            {
                obs.entry((id, decl.clone())).or_default().push(w.clone());
            }
        };
        for (t, r, witness) in transfers {
            let Some(members) = roles.get(&r) else {
                continue;
            };
            for k in providers.get(&t).into_iter().flatten() {
                if self.protocols.contains(k) {
                    continue;
                }
                for role in members.values() {
                    bind_role_member(&mut obs, k, role, Some(&witness));
                }
            }
        }
        // Add obligations from `ProtocolConfig::declared` and inline `codalu: implements` comments.
        for ((class, protocol), witnesses) in &analysis.explicit_witnesses {
            let Some(members) = roles.get(protocol) else {
                continue;
            };
            for role in members.values() {
                for w in witnesses {
                    bind_role_member(&mut obs, class, role, Some(w));
                }
            }
        }
        // Add `potential` obligations for unjudged structural matches so protocol calls
        // classify as `covered` pending a one-shot oracle check. Only attach `Structural`
        // when no stronger witness already binds the pair.
        for (class, protocol) in &analysis.pending_matches {
            let Some(members) = roles.get(protocol) else {
                continue;
            };
            for role in members.values() {
                if role.optional || role.attr_only {
                    continue;
                }
                let decl = &role.decl_id;
                let Some(id) = self.corresponding(class, decl) else {
                    continue;
                };
                if id != *decl {
                    let entry = obs.entry((id, decl.clone())).or_default();
                    if entry.is_empty() {
                        entry.push(Witness::Structural(class.clone()));
                    }
                }
            }
        }
        for witnesses in obs.values_mut() {
            let mut seen = Set::new();
            witnesses.retain(|w| seen.insert(w.clone()));
        }
        self.structural_matches = Arc::new(analysis.structural_matches);
        self.bound_pairs = Arc::new(analysis.bound_pairs);
        self.excluded_pairs = Arc::new(analysis.excluded_pairs);
        self.pending_protocol_matches = Arc::new(analysis.pending_matches);
        self.providers = Arc::new(providers);
        self.obligations = Arc::new(obs);
    }
}

impl View {
    /// Match built-in idioms against a dependency's normal import path.
    /// A checkout implementation such as a local copy.py can define its
    /// own behavior. Stubs may be supplied in the project or a search root.
    ///
    /// Args:
    /// - `id`: Fully resolved function or class name.
    ///
    /// Returns:
    /// The unprefixed name for an external or stubbed definition. None for
    /// definitions implemented in project source.
    fn library_name<'a>(&self, id: &'a str) -> Option<&'a str> {
        if self
            .defs
            .get(id)
            .is_some_and(|(path, _)| !path.starts_with("@deps/") && !path.ends_with(".pyi"))
        {
            return None;
        }
        Some(unscoped(id))
    }

    /// Recognize the base class behind the common PyTorch module re-exports.
    ///
    /// Args:
    /// - `class`: Resolved class ID in this view.
    ///
    /// Returns:
    /// True for a supported PyTorch Module spelling from a library or stub.
    fn torch_module(&self, class: &str) -> bool {
        matches!(
            self.library_name(class),
            Some("torch.nn.Module" | "torch.nn.modules.Module" | "torch.nn.modules.module.Module")
        )
    }

    /// Accept the shortest unambiguous spelling a client can supply.
    ///
    /// Args:
    /// - `name`: Exact ID or dotted suffix. Exact matches take precedence.
    ///
    /// Returns:
    /// The full ID, or a diagnostic for an unknown or ambiguous query.
    pub fn target(&self, name: &str) -> Result<String, String> {
        if self.defs.contains_key(name) {
            return Ok(name.into());
        }
        let suffix = format!(".{name}");
        let mut found = self
            .defs
            .keys()
            .filter(|n| n.ends_with(&suffix) || unscoped(n) == name);
        let id = found.next().ok_or_else(|| format!("unknown unit {name}"))?;
        if found.next().is_some() {
            return Err(format!("ambiguous unit {name}, include the module"));
        }
        Ok(id.clone())
    }
    /// Measure how many distinct contract questions this view poses.
    ///
    /// Returns:
    /// Number of implementation/declaration pairs, including conventions.
    pub fn obligation_count(&self) -> usize {
        self.obligations.len()
    }

    /// Recover evidence for a structural hand-over from this view's syntax.
    ///
    /// Args:
    /// - `file`: Index in the sorted path list.
    /// - `site`: Site index in that file. Both indices must be valid or indexing panics.
    ///
    /// Returns:
    /// The expression and its location. For a named call, include the callee
    /// when known. A change to its parameter can bind an unchanged argument.
    fn transfer_location(&self, file: usize, site: usize) -> Value {
        let path = &self.paths[file];
        let f = &self.files[path];
        let s = &f.facts.sites[site];
        let mut location = self.location(path, s);
        location["expression"] = json!(s.expr);
        if s.kind == SiteKind::Call {
            let callee = self.direct(path, f, s);
            if self.defs.contains_key(&callee) {
                location["callee"] = json!(callee);
            }
        }
        location
    }

    /// Format one `(implementation, declaration)` obligation and its witnesses as JSON.
    ///
    /// Reporting `"documented": true` only indicates that `d` has a non-empty docstring;
    /// it says nothing about whether `i` actually honors that contract. Panics if `i` or
    /// any class referenced by `Inheritance`/`Structural` witnesses is absent from `defs`.
    ///
    /// Args:
    /// - `i`: Indexed implementation ID (or class ID when the required member is missing).
    /// - `d`: Declaration or language-convention ID.
    /// - `witnesses`: Non-empty witness list for `(i, d)` in this view.
    ///
    /// Returns:
    /// JSON object with `implementation`, `declaration`, `check`, `documented`, `witnesses`,
    /// and (when `i` is a class missing the member on a non-`potential` obligation)
    /// `unresolved_member`.
    fn obligation(&self, i: &str, d: &str, witnesses: &[Witness]) -> Value {
        let w=witnesses.iter().map(|w|match w {
            Witness::Inheritance(c)=>{
                let (path,_) = &self.defs[c];
                let u=self.unit(c).unwrap();
                json!({"kind":"inheritance","class":c,"path":path,"content_hash":self.files[path].hash,"start":u.start,"end":u.end})
            }
            Witness::Convention=>json!({"kind":"convention","path":self.defs[i].0}),
            Witness::External=>json!({"kind":"external_trait","path":self.defs[i].0}),
            Witness::Declared=>json!({"kind":"declared","path":self.defs[i].0}),
            Witness::Comment{path,start,end}=>json!({"kind":"comment","path":path,"content_hash":self.files[path].hash,"start":start,"end":end}),
            Witness::Transfer{file,site}=>json!({"kind":SiteKind::HandOver,"location":self.transfer_location(*file,*site)}),
            Witness::Structural(c)=>{
                let (path,_) = &self.defs[c];
                let u=self.unit(c).unwrap();
                json!({"kind":"structural","class":c,"path":path,"content_hash":self.files[path].hash,"start":u.start,"end":u.end})
            }
        }).collect::<Vec<_>>();
        let kind = check_kind(witnesses);
        let mut result = json!({"implementation":i,"declaration":d,"check":kind,
               "documented":self.unit(d).is_some_and(|u|!u.doc.is_empty()),"witnesses":w});
        if self.bases.contains_key(i) && kind != "potential" {
            result["unresolved_member"] = json!(last(d));
        }
        result
    }
    /// List the contracts to inspect when either endpoint changes.
    ///
    /// Args:
    /// - `target`: Optional exact ID on either side. Omit it to inspect every pair.
    ///
    /// Returns:
    /// One entry per matching pair with all its witnesses, in pair order.
    pub fn bindings(&self, target: Option<&str>) -> Vec<Value> {
        self.obligations
            .iter()
            .filter(|((i, d), _)| target.is_none_or(|t| t == i || t == d))
            .map(|((i, d), w)| self.obligation(i, d, w))
            .collect()
    }
    /// Follow member names through a redirected module or class. Re-exporting
    /// a different `Writer` can change `writer.save()` in an unchanged caller.
    ///
    /// Args:
    /// - `id`: ID of the exported definition.
    ///
    /// Returns:
    /// Immediate names and destinations in lookup order, empty for other unit kinds.
    fn visible_members(&self, id: &str) -> Map<String, String> {
        let mut members = Map::new();
        if !matches!(self.unit(id).map(|u| u.kind), Some("module" | "class")) {
            return members;
        }
        for owner in self.ancestors(id).iter() {
            let prefix = format!("{owner}.");
            for name in self
                .defs
                .range(prefix.clone()..)
                .map(|p| p.0)
                .take_while(|n| n.starts_with(&prefix))
                .chain(
                    self.aliases
                        .range(prefix.clone()..)
                        .map(|p| p.0)
                        .take_while(|n| n.starts_with(&prefix)),
                )
            {
                let suffix = &name[prefix.len()..];
                if !suffix.contains('.') {
                    members
                        .entry(suffix.to_owned())
                        .or_insert_with(|| self.expand(name));
                }
            }
        }
        members
    }

    /// Diff this snapshot against `old` to identify changed units, redirected bindings,
    /// changed contract obligations, and structural protocol transitions.
    ///
    /// Detects affected targets even when neither endpoint's body was edited (for example,
    /// when a re-export, base class list, callback table, or Python export changed).
    /// Moving a transfer witness without changing the obligation's `check` kind does not
    /// churn obligations, whereas changing `check` (e.g. `"conformance"` to `"compatibility"`)
    /// reports the old form in `removed_obligations` and the new form in `added_obligations`.
    ///
    /// Args:
    /// - `old`: Earlier view of the same checkout (`self` is the newer snapshot).
    ///
    /// Returns:
    /// JSON object with `units`, `bindings`, sorted `candidates` (filtered to IDs present
    /// in at least one view), `added_obligations`, `removed_obligations`,
    /// `protocol_matches`, and `protocol_unmatches`. Missing units serialize as JSON `null`.
    /// Inspect both views' `gaps` separately for coverage caveats.
    pub fn changes(&self, old: &Self) -> Value {
        let mut units = vec![];
        let mut bindings = vec![];
        let mut targets = Set::new();
        let shared = Arc::ptr_eq(&self.defs, &old.defs);
        let ids: Set<_> = if shared {
            self.files
                .values()
                .zip(old.files.values())
                .filter(|(f, prev)| !Arc::ptr_eq(f, prev) && f.hash != prev.hash)
                .flat_map(|(f, _)| f.facts.units.iter().map(|u| join(&f.module, &u.name)))
                .collect()
        } else {
            self.defs.keys().chain(old.defs.keys()).cloned().collect()
        };
        for id in &ids {
            if self.unit(id).map(|u| &u.hash) != old.unit(id).map(|u| &u.hash) {
                units.push(json!({"id":id,"old":old.describe(id),"new":self.describe(id)}));
                targets.insert(id.clone());
            }
        }
        if !shared {
            self.indirect
                .changes(&old.indirect, &mut bindings, &mut targets);
            let mut swapped = vec![];
            for n in self
                .aliases
                .keys()
                .chain(old.aliases.keys())
                .collect::<Set<_>>()
            {
                let a = old.expand(n);
                let b = self.expand(n);
                if a != b {
                    targets.extend([a.clone(), b.clone()]);
                    bindings.push(json!({"name":n,"old":a,"new":b}));
                    if old.aliases.contains_key(n) && self.aliases.contains_key(n) {
                        swapped.push((n.clone(), a, b));
                    }
                }
            }
            // Follow nested exports once per pair. Two packages may re-export
            // each other or offer several public spellings for the same class.
            let mut visited = Set::new();
            while let Some((name, a, b)) = swapped.pop() {
                if !visited.insert((a.clone(), b.clone())) {
                    continue;
                }
                let before = old.visible_members(&a);
                let after = self.visible_members(&b);
                for key in before.keys().chain(after.keys()).collect::<Set<_>>() {
                    let (left, right) = (before.get(key), after.get(key));
                    if left == right {
                        continue;
                    }
                    let child = join(&name, key);
                    targets.extend(left.into_iter().chain(right).cloned());
                    bindings.push(json!({"name":child,"old":left,"new":right}));
                    if let (Some(left), Some(right)) = (left, right) {
                        swapped.push((child, left.clone(), right.clone()));
                    }
                }
            }
            for c in self
                .bases
                .keys()
                .chain(old.bases.keys())
                .collect::<Set<_>>()
            {
                if old.ancestors(c) == self.ancestors(c) {
                    continue;
                }
                let mut members = Set::new();
                for view in [old, self] {
                    for base in view.ancestors(c).iter() {
                        let prefix = format!("{base}.");
                        for n in view
                            .defs
                            .range(prefix.clone()..)
                            .map(|p| p.0)
                            .take_while(|n| n.starts_with(&prefix))
                        {
                            members.insert(last(n));
                        }
                    }
                }
                for m in members {
                    let a = old.member(c, m);
                    let b = self.member(c, m);
                    if a != b {
                        targets.extend(a.iter().chain(&b).cloned());
                        bindings.push(json!({"name":join(c,m),"old":a,"new":b}));
                    }
                }
            }
        }
        targets.retain(|id| old.defs.contains_key(id) || self.defs.contains_key(id));
        // Moving a witness preserves the question. Dropping an explicit
        // promise while a structural use remains changes the question.
        let difference = |view: &View, other: &View| {
            view.obligations
                .iter()
                .filter(|(pair, witnesses)| {
                    other
                        .obligations
                        .get(*pair)
                        .is_none_or(|before| check_kind(before) != check_kind(witnesses))
                })
                .map(|((i, d), w)| view.obligation(i, d, w))
                .collect::<Vec<_>>()
        };
        let (protocol_matches, protocol_unmatches) = self.protocol_diffs(old);
        json!({"units":units,"bindings":bindings,"candidates":targets,
               "added_obligations":difference(self,old),"removed_obligations":difference(old,self),
               "protocol_matches":protocol_matches,"protocol_unmatches":protocol_unmatches})
    }
    /// Resolve a site's spelling directly without inferring a value receiver.
    ///
    /// Imports, aliases, and textual names start at the file's linked module (outside local
    /// variable scopes); non-path calls use [`View::callee`] to unwrap Python generic class
    /// specializations; everything else uses [`View::resolve_name`] with `qualified_path`
    /// set for [`Access::Path`].
    ///
    /// Args:
    /// - `path`: Indexed path of the file containing `s`.
    /// - `f`: File at `path`.
    /// - `s`: Site originating in `f`.
    ///
    /// Returns:
    /// Expanded definition ID or an unresolved spelling.
    fn direct(&self, path: &str, f: &File, s: &Site) -> String {
        let scope = f.facts.scope_name(s.scope);
        if matches!(
            s.kind,
            SiteKind::Alias | SiteKind::Import | SiteKind::NameInText | SiteKind::Text
        ) {
            self.expand(&relative(f, path, &s.expr))
        } else if s.kind == SiteKind::Call && s.access != Access::Path {
            self.callee(f, scope, &s.expr)
        } else {
            self.resolve_name(f, scope, &s.expr, s.access == Access::Path)
        }
    }
    /// Check whether the indexed hierarchy can exclude a member. Dynamic
    /// fallbacks, open protocols and unresolved providers prevent exclusion.
    ///
    /// Args:
    /// - `k`: Candidate receiver type.
    /// - `m`: Bare member spelling.
    ///
    /// Returns:
    /// True only when every known provider and base can be checked and lacks it.
    fn lacks(&self, k: &str, m: &str) -> bool {
        if self.protocols.contains(k) || self.external_blanket_methods.contains(m) {
            return false;
        }
        self.providers.get(k).is_some_and(|providers| {
            providers.iter().all(|c| {
                // Ambiguous Rust multi-trait collision (`aliases[member] == ""`) means
                // multiple trait impls provide `m`, so `c` definitely does not lack it.
                if self.aliases.get(&join(c, m)).is_some_and(String::is_empty) {
                    return false;
                }
                self.member(c, m).is_none()
                    && self.ancestors(c).iter().all(|base| {
                        if matches!(
                            base.as_str(),
                            "object" | "builtins.object" | "typing.Generic" | "typing.Protocol"
                        ) {
                            return true;
                        }
                        self.defs.get(base).is_some_and(|(path, i)| {
                            let facts = &self.files[path].facts;
                            let u = &facts.units[*i];
                            u.kind == "class"
                                && !facts.dynamic.contains(&u.name)
                                && !facts.types.contains_key(&join(&u.name, m))
                        })
                    })
            })
        })
    }

    /// Determine what a cooperative `super` call can select. A subclass may
    /// insert another implementation between the lexical class and its base.
    ///
    /// Args:
    /// - `class`: Class containing the call.
    /// - `target`: Qualified method being investigated.
    ///
    /// Returns:
    /// Answer and reason. A match possible only in some instance orders stays unknown.
    fn super_dispatch(&self, class: &str, target: &str) -> (&'static str, String) {
        let select = |receiver: &str| {
            let order = self.linearizations.get(receiver)?;
            let start = order.iter().position(|c| c == class)?;
            order[start + 1..]
                .iter()
                .find_map(|base| self.own_corresponding(base, target))
        };
        if select(class)
            .as_deref()
            .is_some_and(|id| matches_target(id, target))
        {
            return ("reaches", "next declaration in lookup order".into());
        }
        if self.providers.get(class).is_none_or(|providers| {
            providers
                .iter()
                .any(|c| select(c).is_none_or(|id| matches_target(&id, target)))
        }) {
            return ("unknown", "cooperative super".into());
        }
        (
            "ruled_out",
            "another declaration follows the class in every known lookup order".into(),
        )
    }

    /// Check that a Python annotation describes an ordinary instance.
    /// A protocol can admit a free function by its shape. An unknown base
    /// might also supply a callable or an open-ended interface.
    ///
    /// Args:
    /// - `ty`: One resolved candidate for a local value.
    ///
    /// Returns:
    /// True for a simple built-in value or a concrete Python hierarchy
    /// with no unresolved base or structural contract.
    fn python_instance(&self, ty: &str) -> bool {
        matches!(ty, "None" | "NoneType")
            || python_builtin(ty)
            || self.linearizations.get(ty).is_some_and(|order| {
                order.iter().all(|c| {
                    matches!(c.as_str(), "object" | "builtins.object")
                        || (!self.protocols.contains(c)
                            && self.bases.contains_key(c)
                            && self.defs[c].0.ends_with(".py"))
                })
            })
    }

    /// Decide whether a single candidate receiver type `k` can dispatch to `target`.
    ///
    /// Returns one of four answers paired with a human-readable explanation:
    /// - `"reaches"`: `k` resolves directly to `target`, reaches `target` without a covering
    ///   declaration, or (in Rust) selects a concrete implementation of trait method `target`.
    /// - `"covered"`: `k` resolves to a base/trait/protocol declaration `id` that `target`
    ///   has an obligation to honor; the explanation string is that declaration `id`.
    /// - `"ruled_out"`: `k` is null, an unrelated concrete/built-in type, an unrelated Rust
    ///   trait, or a protocol that `target`'s class is excluded from or does not match.
    /// - `"unknown"`: lookup budget ran out, `k` has no resolvable member and cannot be
    ///   excluded, `target` is a numbered conditional duplicate (`#N`), `target` could be
    ///   reached without an obligation, or `target`'s class is dynamic against a protocol.
    ///
    /// Args:
    /// - `k`: Candidate receiver type, including `"?"` and `"?budget"` markers.
    /// - `target`: Qualified member ID being investigated.
    ///
    /// Returns:
    /// `(answer, reason)` where `reason` is the declaration ID when `answer == "covered"`.
    fn dispatch(&self, k: &str, target: &str) -> (&'static str, String) {
        self.dispatch_member(k, target, last(target))
    }

    /// Resolve member dispatch using a specific called member name `site_member` (allowing
    /// class member aliases such as `Canvas.draw = _draw` to match `d.draw()` against protocols
    /// and unrelated classes).
    ///
    /// Args:
    /// - `k`: Candidate receiver type, including `"?"` and `"?budget"` markers.
    /// - `target`: Qualified member or aliased function ID being investigated.
    /// - `site_member`: Member identifier written at the call/access site.
    ///
    /// Returns:
    /// `(answer, reason)` where `reason` is the declaration ID when `answer == "covered"`.
    fn dispatch_member(&self, k: &str, target: &str, site_member: &str) -> (&'static str, String) {
        if matches!(k, "None" | "null" | "undefined" | "NoneType") {
            return ("ruled_out", "null receiver".into());
        }
        let class = self.declaring_type(target);
        let m = site_member;
        // Python built-ins (e.g. `dict`, `str`) can be subclassed in project code, so
        // only rule out a built-in receiver when every known provider of `class.m` is a
        // concrete non-builtin Python class with no built-in ancestor.
        if python_builtin(k)
            && self.providers.get(class).is_some_and(|types| {
                !types.is_empty()
                    && types.iter().all(|ty| {
                        self.python_instance(ty)
                            && !python_builtin(ty)
                            && self.ancestors(ty).iter().all(|base| !python_builtin(base))
                    })
            })
        {
            return (
                "ruled_out",
                format!("no provider of {class}.{m} inherits from {}", bare(k)),
            );
        }
        if k == types::BUDGET {
            return ("unknown", "receiver lookup budget exhausted".into());
        }
        let lookup_member = |owner: &str| {
            if m == last(target) {
                self.corresponding(owner, target)
            } else {
                self.member(owner, m)
            }
        };
        let id = lookup_member(k);
        if id.as_deref() == Some(target) {
            return (
                "reaches",
                if m == last(target) {
                    target.into()
                } else {
                    format!("member alias of {target}")
                },
            );
        }
        let target_trait = self.impl_contracts.get(target);
        let is_rust_trait = self.defs.get(k).is_some_and(|(p, i)| {
            let u = &self.files[p].facts.units[*i];
            p.ends_with(".rs")
                && u.kind == "class"
                && (u.signature.split_whitespace().any(|w| w == "trait")
                    || self.impl_contracts.values().any(|tr| tr == k))
        });
        let possible = self.providers.get(k).is_some_and(|providers| {
            providers.iter().any(|n| {
                if is_rust_trait {
                    if let Some(impl_id) =
                        self.trait_impl_methods
                            .get(&(n.clone(), k.to_owned(), m.to_owned()))
                    {
                        return matches_target(impl_id, target);
                    }
                    for anc in self.ancestors(k).iter().skip(1) {
                        if let Some(impl_id) =
                            self.trait_impl_methods
                                .get(&(n.clone(), anc.clone(), m.to_owned()))
                        {
                            return matches_target(impl_id, target);
                        }
                    }
                    return target_trait
                        .is_some_and(|tr| tr == k || self.ancestors(k).iter().any(|a| a == tr));
                }
                lookup_member(n).is_some_and(|c| matches_target(&c, target))
                    || target_trait.is_some_and(|tr| {
                        self.trait_impl_methods
                            .get(&(n.clone(), tr.clone(), m.to_owned()))
                            .is_some_and(|c| matches_target(c, target))
                    })
            })
        }) || ((target_trait.is_some() || m != last(target))
            && !self.bases.contains_key(class)
            && id
                .as_ref()
                .is_some_and(|d| self.obligations.contains_key(&(target.into(), d.clone()))));
        let Some(id) = id else {
            if possible && self.bases.contains_key(k) {
                return ("reaches", format!("{class} supplies {m}"));
            }
            if self.lacks(k, m) {
                return ("ruled_out", format!("no {m} on {k} or its providers"));
            }
            return ("unknown", format!("unresolved member on {k}"));
        };
        // In Rust, two unrelated traits can define methods with the same name. A call on
        // an unrelated trait/type `k` cannot dispatch to `impl target_trait for class`.
        if let Some(target_trait) = target_trait
            && k != class
            && self.bases.contains_key(k)
            && !self.ancestors(k).iter().any(|a| a == target_trait)
            && !self.ancestors(target_trait).iter().any(|a| a == k)
        {
            return (
                "ruled_out",
                format!("{target} implements {target_trait}, not {k}"),
            );
        }
        if target
            .strip_prefix(&id)
            .is_some_and(|suffix| suffix.starts_with('#'))
        {
            return ("unknown", format!("multiple definitions of {id}"));
        }
        if self
            .defs
            .get(target)
            .is_some_and(|(path, _)| path.ends_with(".rs"))
            && self.obligations.contains_key(&(id.clone(), target.into()))
        {
            // In Rust, a concrete receiver can invoke a trait method by name. When the
            // queried target is the trait method itself, that call depends on the trait's
            // contract even though static lookup lands on the concrete impl `id`.
            return ("reaches", format!("{id} implements {target}"));
        }
        if possible && self.obligations.contains_key(&(target.into(), id.clone())) {
            return ("covered", id);
        }
        if possible {
            return ("unknown", format!("possible provider of {id}"));
        }
        if self.protocols.contains(k) {
            if self
                .excluded_pairs
                .contains(&(class.to_owned(), k.to_owned()))
            {
                return ("ruled_out", format!("excluded protocol {k}"));
            }
            // Any protocol whose declared members are all optional (`onClose?()`) cannot be
            // ruled out merely by absence of an explicit binding if `class` wasn't excluded.
            if self
                .protocol_roles
                .get(k)
                .is_some_and(|roles| roles.values().all(|role| role.optional))
            {
                return (
                    "unknown",
                    format!("{class} may match optional protocol {k}"),
                );
            }
            // A class, any ancestor, or any concrete subclass with `__getattr__` or an index
            // signature might satisfy a protocol dynamically even without static members.
            let is_dynamic = |c: &str| {
                self.defs.get(c).is_some_and(|(path, i)| {
                    let f = &self.files[path].facts;
                    f.dynamic.contains(&f.units[*i].name)
                })
            };
            let dynamic = self.ancestors(class).iter().any(|a| is_dynamic(a))
                || self
                    .providers
                    .get(class)
                    .is_some_and(|ps| ps.iter().any(|p| is_dynamic(p)));
            if dynamic {
                return ("unknown", format!("dynamic class {class} may satisfy {k}"));
            }
            return ("ruled_out", format!("{class} does not match protocol {k}"));
        }
        ("ruled_out", format!("different member {id}"))
    }
    /// Identify files that can possibly produce or hold an expression typed as one of
    /// `target_types` (including through properties, return annotations, class fields,
    /// module globals, type aliases, `TypeVar` bounds, or transitive chains). Iterates to
    /// a fixed point so multi-hop aliases, factories, and globals never depend on file order.
    ///
    /// Args:
    /// - `target_types`: Qualified class or protocol IDs of interest for this query.
    /// - `extra_tokens`: Additional initial tokens (such as `"Module"` or PyO3 class names).
    /// - `include_unannotated_factories`: Include unannotated functions calling into `tokens`.
    ///
    /// Returns:
    /// Boolean mask aligned with `self.paths`; true means the file must be scanned.
    fn relevant_files_for_types(
        &self,
        target_types: &Set<&str>,
        extra_tokens: &Set<&str>,
        include_unannotated_factories: bool,
    ) -> Vec<bool> {
        if target_types.is_empty() && extra_tokens.is_empty() {
            return vec![false; self.paths.len()];
        }
        let mut tokens: Set<String> = Set::new();
        for &ty in target_types {
            tokens.insert(last(ty).to_owned());
            if let Some(aliases) = self.spellings.get(ty) {
                tokens.extend(aliases.iter().cloned());
            }
        }
        for &tok in extra_tokens {
            tokens.insert(tok.to_owned());
            if let Some(aliases) = self.spellings.get(tok) {
                tokens.extend(aliases.iter().cloned());
            }
        }
        // Check whether a resolved type string mentions one of `target_types`
        // (either directly or inside a container/union such as `list[Console]`).
        let hits_target = |resolved: &str| {
            let b = bare(resolved);
            target_types.contains(b)
                || target_types.iter().any(|&ty| resolved.contains(ty))
                || extra_tokens.contains(last(b))
        };
        let add_unit_tokens = |tokens: &mut Set<String>, file: &File, unit_name: &str| -> bool {
            let mut changed = false;
            let name = last(unit_name);
            if !name.is_empty() {
                changed |= tokens.insert(name.to_owned());
                let id = join(&file.module, unit_name);
                if let Some(aliases) = self.spellings.get(&id) {
                    for a in aliases {
                        changed |= tokens.insert(a.clone());
                    }
                }
            }
            changed
        };
        // Pass 1 (fixed point): functions/properties returning a target type (or `Self` on a
        // target type), plus type aliases and type bounds resolving to a target type.
        for _ in 0..32 {
            let mut changed = false;
            for file in self.files.values() {
                for (unit_idx, u) in file.facts.units.iter().enumerate() {
                    let mentions_any = transfers::mentions(&u.returns, &tokens)
                        || u.overloads
                            .iter()
                            .any(|o| transfers::mentions(&o.returns, &tokens));
                    if mentions_any {
                        let resolved_match = self
                            .declared(file, &u.name, &u.returns)
                            .iter()
                            .any(|t| hits_target(t))
                            || u.overloads.iter().any(|o| {
                                self.declared(file, &o.name, &o.returns)
                                    .iter()
                                    .any(|t| hits_target(t))
                            });
                        let self_match = (u.returns.contains("Self")
                            || u.overloads.iter().any(|o| o.returns.contains("Self")))
                            && target_types
                                .contains(self.declaring_type(&join(&file.module, &u.name)));
                        if resolved_match || self_match {
                            changed |= add_unit_tokens(&mut tokens, file, &u.name);
                        }
                    } else if include_unannotated_factories
                        && u.returns.is_empty()
                        && u.overloads.is_empty()
                        && u.kind == "function"
                        && file
                            .facts
                            .sites
                            .iter()
                            .any(|s| s.owner == unit_idx && transfers::mentions(&s.expr, &tokens))
                    {
                        changed |= add_unit_tokens(&mut tokens, file, &u.name);
                    }
                }
                for (alias, rhs) in file
                    .facts
                    .type_aliases
                    .iter()
                    .chain(&file.facts.type_bounds)
                {
                    if transfers::mentions(rhs, &tokens)
                        && self
                            .declared(file, parent(alias), rhs)
                            .iter()
                            .any(|t| hits_target(t))
                    {
                        changed |= add_unit_tokens(&mut tokens, file, alias);
                    }
                }
            }
            if !changed {
                break;
            }
        }
        // Pass 2 (fixed point): module globals, class fields, and aliased globals reaching targets.
        for _ in 0..32 {
            let mut changed = false;
            for file in self.files.values() {
                for (k, vals) in &file.facts.types {
                    let cross_file =
                        !k.contains('.') || self.bases.contains_key(&join(&file.module, parent(k)));
                    if cross_file && vals.iter().any(|v| transfers::mentions(v, &tokens)) {
                        let scope = parent(k);
                        let var = last(k);
                        let hits = self.types(file, scope, var).iter().any(|t| hits_target(t))
                            || vals.iter().any(|v| {
                                v.strip_prefix('=')
                                    .is_some_and(|rhs| tokens.contains(last(rhs)))
                            });
                        if hits {
                            changed |= add_unit_tokens(&mut tokens, file, k);
                        }
                    }
                }
            }
            if !changed {
                break;
            }
        }
        self.paths
            .iter()
            .map(|path| {
                let f = &self.files[path];
                f.review
                    && (f.facts.imports.contains_key("*")
                        || tokens.iter().any(|t| f.facts.uses.contains_key(t.as_str()))
                        || f.facts
                            .types
                            .values()
                            .flatten()
                            .any(|v| transfers::mentions(v, &tokens))
                        || f.facts
                            .imports
                            .values()
                            .any(|v| transfers::mentions(v, &tokens)))
            })
            .collect()
    }
}

/// Precomputed query plan shared across per-file parallel evaluation in [`View::impact`].
struct ImpactPlan<'a> {
    /// Exact qualified target ID being queried.
    target: &'a str,
    /// Unit metadata from `self` (or `other` when the target was removed in `self`).
    unit: &'a Unit,
    /// True when `target` exists in `self` (false when present only in the comparison view).
    present: bool,
    /// Bare member or symbol name (`last(target)`).
    member: &'a str,
    /// Declaring type of `target` (in `self` if present, otherwise `other`).
    class: &'a str,
    /// True when `target` is a method/member of a class, interface, or Rust trait impl.
    member_target: bool,
    /// True when `target` is a constructor (`__init__`, `__new__`, or `constructor`).
    ctor: bool,
    /// True when `target` is a member `__call__` operation on a class.
    is_call_op: bool,
    /// True when concrete selections of classes implementing `target` should be emitted.
    select: bool,
    /// Identifier spellings (including aliases, hooks, and idioms) to pull from `Facts::uses`.
    names: Set<&'a str>,
    /// Concrete classes whose construction or selection can reach `target`.
    classes: Set<&'a str>,
    /// Python functions/classes decorated by a callable class implementing `target.__call__`.
    decorated_callables: Set<&'a str>,
    /// Python classes whose `metaclass=...` implements `target.__call__`.
    metaclass_targets: Set<&'a str>,
    /// Dataclass IDs whose generated constructor invokes `target` (as `__post_init__`).
    hooks: Set<&'a str>,
    /// True when `target` is `forward` on a `torch.nn.Module` subclass (invoked via `model(x)`).
    module_call: bool,
    /// True when `target` is a module-level Python `__getattr__` function.
    module_getattr: bool,
    /// True when `target` is `run` on a `threading.Thread` subclass (invoked via `t.start()`).
    thread_start: bool,
    /// `contextlib.closing` or `contextlib.aclosing` when `target` is `close` or `aclose`.
    closing: Option<&'static str>,
    /// True when `target` can be invoked via `obj(...)` (`__call__` or `torch.nn.Module.forward`).
    callable: bool,
    /// True when `target` is an implicit Python hook (`__call__`, `forward`, attribute hooks).
    implicit: bool,
    /// Callback table IDs that register `target` in a literal initializer.
    tables: Set<&'a str>,
    /// Exported Python names and aliases when `target` is a native extension export (e.g. PyO3).
    python: python_exports::PythonNames,
    /// Source file paths defining `target` in either view (for config `SourcePath` / `Include` hits).
    sources: Set<&'a str>,
    /// Per-file relevance mask (aligned with `View::paths`) for typed selector/operation scans.
    file_relevant: Vec<bool>,
}

/// Resolved metadata for a single candidate site inside [`View::classify_member_site`].
struct SiteContext<'a> {
    /// Checkout-relative path of the file containing `site`.
    path: &'a str,
    /// Linked file at `path`.
    file: &'a File,
    /// File-local lexical scope name at `site`.
    scope: &'a str,
    /// Candidate site under classification.
    site: &'a Site,
    /// Direct resolution of `site.expr` without receiver inference.
    direct: &'a str,
    /// Receiver prefix before the final `.` in `site.expr`, if any.
    recv: Option<&'a str>,
    /// True when `site` calls `contextlib.closing` / `aclosing` matching `plan.closing`.
    closes_argument: bool,
}

impl View {
    /// Precompute names, implementing classes, decorators, hooks, tables and
    /// relevant files for one [`View::impact`] query.
    ///
    /// Args:
    /// - `target`: Exact target ID present in at least one view.
    /// - `selectors`: Include concrete selections even when a declaration is documented.
    /// - `other`: Comparison view, or this view again for a single-version query.
    ///
    /// Returns:
    /// Query plan, or `None` when the target is absent from both views or handled by a convention.
    fn plan_impact<'a>(
        &'a self,
        target: &'a str,
        selectors: bool,
        other: &'a Self,
    ) -> Option<ImpactPlan<'a>> {
        let present = self.unit(target);
        let unit = present.or_else(|| other.unit(target))?;
        if unit.convention.is_some() {
            return None;
        }
        let m = last(target);
        let class = if present.is_some() { self } else { other }.declaring_type(target);
        let has_member_alias = unit.kind == "function"
            && (self.obligations.keys().any(|(i, _)| i == target)
                || self
                    .aliases
                    .keys()
                    .any(|a| self.bases.contains_key(parent(a)) && self.expand(a) == target));
        let member_target = self.bases.contains_key(class)
            || self.impl_contracts.contains_key(target)
            || has_member_alias
            || present.is_none()
                && (other.bases.contains_key(class) || other.impl_contracts.contains_key(target));
        let pyo3_export = self
            .python_export(target)
            .or_else(|| other.python_export(target));
        let pyo3_ctor = pyo3_export
            .as_ref()
            .is_some_and(|e| e.operation == crate::PythonOperation::Constructor);
        let pyo3_callable = pyo3_export.as_ref().is_some_and(|e| {
            e.operation == crate::PythonOperation::Callable && e.name == "__call__"
        });
        let ctor = matches!(m, "__init__" | "__new__" | "constructor") || pyo3_ctor;
        let is_call_op = (m == "__call__" || pyo3_callable) && member_target;
        let select = is_call_op
            || (unit.kind != "class"
                && self.obligations.keys().any(|(i, d)| {
                    i == target && (selectors || self.unit(d).is_some_and(|u| u.doc.is_empty()))
                }));
        let mut names = Set::from([m]);
        let mut classes = Set::new();
        let mut decorated_callables = Set::new();
        let mut metaclass_targets = Set::new();
        if ctor || select {
            let hierarchy = if present.is_some() { self } else { other };
            for c in hierarchy.bases.keys() {
                if hierarchy
                    .corresponding(c, target)
                    .is_some_and(|id| matches_target(&id, target))
                    || pyo3_ctor && c == class
                {
                    names.insert(last(c));
                    classes.insert(c.as_str());
                }
            }
            if pyo3_ctor {
                classes.insert(class);
            }
        }
        if is_call_op {
            // A callable class used as a decorator (`@Cached def f()`) or metaclass
            // (`class C(metaclass=Meta)`) invokes `__call__` whenever `f(...)` or `C()` runs.
            let mut explicit_other_meta = Set::new();
            for (id, (p, idx)) in self.defs.iter() {
                if !p.ends_with(".py") && !p.ends_with(".pyi") {
                    continue;
                }
                let f = &self.files[p];
                let u = &f.facts.units[*idx];
                if u.decorators.iter().any(|dec| {
                    let resolved = self.resolve(f, parent(&u.name), dec);
                    classes.contains(resolved.as_str())
                        || self
                            .types(f, parent(&u.name), dec)
                            .iter()
                            .any(|t| classes.contains(t.as_str()))
                }) {
                    decorated_callables.insert(id.as_str());
                    names.insert(last(id));
                }
                if let Some(meta_raw) = calls::class_metaclass(u) {
                    let resolved = self.resolve(f, parent(&u.name), meta_raw);
                    if classes.contains(resolved.as_str()) {
                        metaclass_targets.insert(id.as_str());
                        names.insert(last(id));
                    } else {
                        explicit_other_meta.insert(id.as_str());
                    }
                }
            }
            // Subclasses inherit their base class's metaclass unless overridden.
            if !metaclass_targets.is_empty() {
                let direct_meta = metaclass_targets.clone();
                for c in self.bases.keys() {
                    if !explicit_other_meta.contains(c.as_str())
                        && self
                            .ancestors(c)
                            .iter()
                            .skip(1)
                            .any(|base| direct_meta.contains(base.as_str()))
                    {
                        metaclass_targets.insert(c.as_str());
                        names.insert(last(c));
                    }
                }
            }
        }
        let hooks: Set<_> = self
            .indirect
            .hooks
            .iter()
            .filter_map(|(id, hook)| (hook.target == target).then_some(id.as_str()))
            .collect();
        names.extend(hooks.iter().map(|id| last(id)));
        for dest in classes
            .iter()
            .chain(&hooks)
            .chain(&decorated_callables)
            .chain(&metaclass_targets)
            .copied()
            .chain([target])
        {
            if let Some(aliases) = other.spellings.get(dest) {
                names.extend(aliases.iter().map(String::as_str));
            }
            if let Some(aliases) = self.spellings.get(dest) {
                names.extend(aliases.iter().map(String::as_str));
            }
        }
        let module_call =
            m == "forward" && self.ancestors(class).iter().any(|b| self.torch_module(b));
        let module_getattr = m == "__getattr__"
            && unit.kind == "function"
            && self
                .unit(parent(target))
                .is_some_and(|u| u.kind == "module");
        let thread_start = m == "run"
            && self
                .ancestors(class)
                .iter()
                .any(|b| self.library_name(b) == Some("threading.Thread"));
        let closing = match m {
            "close" => Some("contextlib.closing"),
            "aclose" => Some("contextlib.aclosing"),
            _ => None,
        };
        match m {
            "forward" if module_call => {
                names.insert("__call__");
            }
            "run" if thread_start => {
                names.insert("start");
            }
            _ => {}
        }
        let callable = is_call_op || m == "__call__" || module_call;
        let implicit = module_call
            || is_call_op
            || matches!(
                m,
                "__call__" | "__getattr__" | "__getattribute__" | "__setattr__" | "__delattr__"
            );
        for (function, member, _) in &self.idioms {
            if member == m {
                names.insert(last(function));
                for (id, aliases) in self.spellings.iter() {
                    if id == function || unscoped(id) == function {
                        names.extend(aliases.iter().map(String::as_str));
                    }
                }
            }
        }
        if let Some(wrapper) = closing {
            names.insert(last(wrapper));
            for (id, aliases) in self.spellings.iter() {
                if unscoped(id) == wrapper {
                    names.extend(aliases.iter().map(String::as_str));
                }
            }
        }
        let tables: Set<_> = self
            .indirect
            .tables
            .iter()
            .filter_map(|(id, callbacks)| callbacks.contains(target).then_some(id.as_str()))
            .collect();
        let python = self.python_names(target, other);
        let sources: Set<_> = [self, other]
            .into_iter()
            .filter_map(|view| view.defs.get(target).map(|(path, _)| path.as_str()))
            .collect();
        let file_relevant = if callable || select {
            let mut target_types: Set<&str> = classes.clone();
            if callable {
                target_types.insert(class);
                for (imp, decl) in self.obligations.keys() {
                    if imp == target {
                        target_types.insert(self.declaring_type(decl));
                    }
                }
                if module_call {
                    for c in self.bases.keys() {
                        let anc = self.ancestors(c);
                        if anc.iter().any(|b| self.torch_module(b)) {
                            target_types.insert(c.as_str());
                            for b in anc.iter() {
                                if self.torch_module(b) {
                                    // Leak-free lifetime: reference stored inside `self.bases`
                                    if let Some(found) = self
                                        .bases
                                        .get(c)
                                        .into_iter()
                                        .flatten()
                                        .find(|base| base.as_str() == b.as_str())
                                    {
                                        target_types.insert(found.as_str());
                                    }
                                }
                            }
                        }
                    }
                }
            }
            let mut extra_tokens: Set<&str> = Set::new();
            if module_call {
                extra_tokens.insert("Module");
            }
            if is_call_op {
                for py_cls in python.class_names() {
                    extra_tokens.insert(py_cls.as_str());
                }
            }
            self.relevant_files_for_types(&target_types, &extra_tokens, module_call)
        } else {
            vec![false; self.paths.len()]
        };
        Some(ImpactPlan {
            target,
            unit,
            present: present.is_some(),
            member: m,
            class,
            member_target,
            ctor,
            is_call_op,
            select,
            names,
            classes,
            decorated_callables,
            metaclass_targets,
            hooks,
            module_call,
            module_getattr,
            thread_start,
            closing,
            callable,
            implicit,
            tables,
            python,
            sources,
            file_relevant,
        })
    }

    /// Collect and classify all candidate impact sites inside one file.
    ///
    /// Args:
    /// - `plan`: Precomputed query plan.
    /// - `index`: Index of the file in `self.paths`.
    ///
    /// Returns:
    /// Classified JSON site rows for this file in site order.
    fn impact_file(&self, plan: &ImpactPlan<'_>, index: usize) -> Vec<Value> {
        let path = &self.paths[index];
        let f = &self.files[path];
        if !f.review {
            return vec![];
        }
        let mut indexed = Map::new();
        let mut work = Set::new();
        if !plan.tables.is_empty() {
            for (j, raw) in &f.facts.indexed_calls {
                let scope = f.facts.scope_name(f.facts.sites[*j].scope);
                let table = self.resolve(f, scope, raw);
                if plan.tables.contains(table.as_str()) {
                    indexed.insert(*j, table);
                    work.insert(*j);
                }
            }
        }
        let mut search = |n: &str| {
            if let Some(entries) = f.facts.uses.get(n) {
                work.extend(entries.iter().map(|j| *j as usize));
            }
        };
        if unscoped(&f.module).starts_with("@config/") || path.ends_with(".rs") {
            for source in &plan.sources {
                search(source.rsplit('/').next().unwrap_or(source));
            }
        }
        if let Some(public) = plan.python.in_file(path) {
            public.for_each(search);
        } else {
            plan.names.iter().copied().for_each(&mut search);
        }
        let scan_typed = plan.file_relevant[index];
        let pkg_mod = parent(plan.target);
        let touches_pkg = plan.module_getattr
            && (f.module == pkg_mod
                || f.facts.imports.values().any(|raw| {
                    let resolved = relative(f, path, raw);
                    resolved == pkg_mod
                        || resolved
                            .strip_prefix(pkg_mod)
                            .is_some_and(|rest| rest.starts_with('.'))
                }));
        if (plan.implicit && !plan.callable && !plan.module_getattr)
            || ((plan.callable || plan.select) && scan_typed)
            || plan.unit.kind == "module"
            || touches_pkg
            || plan.ctor
        {
            let is_py = path.ends_with(".py") || path.ends_with(".pyi");
            let value_call = plan.callable && is_py && scan_typed;
            let attributes = plan.implicit && !plan.callable && !plan.module_getattr && is_py;
            let constructor = plan.ctor && (plan.member == "constructor" || is_py);
            let scan_select = plan.select && scan_typed;
            for (j, s) in f.facts.sites.iter().enumerate() {
                let site_scope = f.facts.scope_name(s.scope);
                let direct_pkg = touches_pkg
                    && (matches!(s.kind, SiteKind::Import | SiteKind::Alias)
                        || matches!(s.kind, SiteKind::Read | SiteKind::Call)
                            && (parent(&self.direct(path, f, s)) == pkg_mod
                                || s.expr.rsplit_once('.').is_some_and(|(r, _)| {
                                    self.resolve(f, site_scope, r) == pkg_mod
                                })
                                || matches!(
                                    self.direct(path, f, s).as_str(),
                                    "getattr" | "hasattr" | "builtins.getattr" | "builtins.hasattr"
                                )));
                if s.kind == SiteKind::Call
                    && (attributes
                        || value_call
                        || constructor
                            && (plan.member == "constructor" && s.expr == "super"
                                || (s.expr.starts_with("super(") && s.expr.ends_with(')'))
                                || self.value_binding(f, site_scope, &s.expr).is_some()
                                || is_py
                                    && s.expr.contains(['.', '[', '('])
                                    && !self.defs.contains_key(&self.direct(path, f, s))))
                    || attributes
                        && matches!(s.kind, SiteKind::Read | SiteKind::Write | SiteKind::Delete)
                    || scan_select
                        && matches!(s.kind, SiteKind::Reference | SiteKind::Read)
                        && (s.expr.contains('.') || self.binding(f, site_scope, &s.expr).is_some())
                    || plan.unit.kind == "module"
                        && matches!(s.kind, SiteKind::Import | SiteKind::Alias)
                    || direct_pkg
                {
                    work.insert(j);
                }
            }
        }
        let mut query_cache = types::QueryCache::default();
        let mut file_out = vec![];
        for j in work {
            let s = &f.facts.sites[j];
            if let Some(row) =
                self.classify_site(plan, path, f, s, indexed.get(&j), &mut query_cache)
            {
                file_out.push(row);
            }
        }
        file_out
    }

    /// Classify a member access or Operation `__call__` site by resolving its
    /// receiver evidence, dispatching across candidate types and checking guards.
    ///
    /// Args:
    /// - `plan`: Precomputed query plan.
    /// - `ctx`: Resolved metadata for the candidate site.
    /// - `query_cache`: Per-file type lookup cache.
    ///
    /// Returns:
    /// `(answer, reason, claims, origins)`, or `None` when the site doesn't apply.
    fn classify_member_site(
        &self,
        plan: &ImpactPlan<'_>,
        ctx: &SiteContext<'_>,
        query_cache: &mut types::QueryCache,
    ) -> Option<(&'static str, String, Vec<Value>, Vec<Value>)> {
        let m = plan.member;
        let s = ctx.site;
        let custom = self.idioms.iter().find(|(fun, member, _)| {
            member == m && (fun == ctx.direct || fun == unscoped(ctx.direct))
        });
        let mut operation_call = false;
        let operand = match (m, last(&s.expr), s.kind) {
            (_, _, SiteKind::Call) if custom.is_some() => match custom.unwrap().2 {
                Some(index) => s.args.get(index).map(|a| a.as_str()),
                None => ctx.recv,
            },
            (_, _, SiteKind::Call) if ctx.closes_argument => s.args.first().map(|a| a.as_str()),
            ("__getattribute__" | "__getattr__", _, SiteKind::Call)
                if matches!(
                    ctx.direct,
                    "getattr" | "hasattr" | "builtins.getattr" | "builtins.hasattr"
                ) =>
            {
                s.args.first().map(|a| a.as_str())
            }
            ("__setattr__", _, SiteKind::Call)
                if matches!(ctx.direct, "setattr" | "builtins.setattr") =>
            {
                s.args.first().map(|a| a.as_str())
            }
            ("__delattr__", _, SiteKind::Call)
                if matches!(ctx.direct, "delattr" | "builtins.delattr") =>
            {
                s.args.first().map(|a| a.as_str())
            }
            ("__getattr__" | "__getattribute__", _, SiteKind::Read | SiteKind::Call)
            | ("__setattr__", _, SiteKind::Write)
            | ("__delattr__", _, SiteKind::Delete) => ctx.recv,
            ("forward", "__call__", SiteKind::Call) if plan.module_call => ctx.recv,
            ("run", "start", SiteKind::Call) if plan.thread_start => ctx.recv,
            (_, n, _)
                if (n == m
                    && (self.bases.contains_key(plan.class)
                        || self.impl_contracts.contains_key(plan.target)))
                    || self
                        .spellings
                        .get(plan.target)
                        .is_some_and(|a| a.contains(n)) =>
            {
                ctx.recv
            }
            (_, _, SiteKind::Call)
                if (matches!(m, "__call__" | "forward") || plan.is_call_op)
                    && plan.callable
                    && !self.defs.contains_key(ctx.direct)
                    && ctx.path.ends_with(".py") =>
            {
                operation_call = true;
                Some(s.expr.as_str())
            }
            _ => return None,
        };
        let x = operand?;
        // Under the Operation rule, `__call__` (and PyTorch `model(x)`) only matches
        // calls whose callee resolves to a known type (target class, subclass, bound
        // named protocol, unstubbed `nn.Module`, PyO3 exported class, or unannotated `nn.Module`
        // receiver). Use the fast type cache to skip untyped anonymous `fn(...)` calls before
        // building full `Evidence`.
        let matches_pyo3_class = |ty: &str| {
            !plan.python.class_names().is_empty()
                && plan.python.class_names().contains(last(bare(ty)))
                && !self
                    .defs
                    .get(bare(ty))
                    .is_some_and(|(p, _)| p.ends_with(".py"))
        };
        if operation_call {
            let cached = self.types_cached(query_cache, ctx.file, ctx.scope, x);
            let root = x.split('.').next().unwrap_or(x);
            let relevant = cached.iter().any(|t| {
                if plan.module_call && self.torch_module(t) {
                    return true;
                }
                if plan.module_call
                    && (types::is_top_scalar(t) || matches!(t.as_str(), "None" | "NoneType"))
                    && (self.binding(ctx.file, ctx.scope, root).is_some()
                        || x.contains(['.', '[', '(']))
                {
                    return true;
                }
                if matches_pyo3_class(t) {
                    return true;
                }
                if !self.bases.contains_key(t) {
                    return false;
                }
                let ans = self.dispatch(t, plan.target).0;
                matches!(ans, "reaches" | "covered")
                    || (plan.module_call && self.ancestors(t).iter().any(|b| self.torch_module(b)))
            }) || (cached.iter().any(|t| t == "?")
                && types::suffix(x, '(', ')').is_some_and(|(callee_expr, _)| {
                    let callee_id = self.resolve(ctx.file, ctx.scope, callee_expr);
                    self.defs.get(&callee_id).is_some_and(|(cf, ci)| {
                        let cfile = &self.files[cf];
                        let cu = &cfile.facts.units[*ci];
                        !cu.decorators.is_empty()
                            && !cu.returns.is_empty()
                            && self
                                .declared(cfile, &cu.name, &cu.returns)
                                .iter()
                                .any(|dt| {
                                    matches!(
                                        self.dispatch(dt, plan.target).0,
                                        "reaches" | "covered"
                                    )
                                })
                    })
                }));
            if !relevant {
                return None;
            }
        }
        let evidence = self.evidence(ctx.file, ctx.scope, x);
        let mut types = evidence.types;
        let claims = evidence.claims;
        let origins = evidence.origins;
        // In Rust, intersection bounds (`dyn Draw + Send + Sync`, `<T: Draw + Clone>`) emit
        // untracked auto/derivable marker traits alongside the local trait; ignore those markers
        // when at least one non-marker type is known so `+ Send` doesn't degrade `covered`.
        if ctx.path.ends_with(".rs") {
            let is_rust_marker = |t: &str| {
                !self.bases.contains_key(t)
                    && (matches!(
                        last(bare(t)),
                        "Send"
                            | "Sync"
                            | "Unpin"
                            | "Sized"
                            | "Copy"
                            | "Clone"
                            | "Debug"
                            | "PartialEq"
                            | "Eq"
                            | "PartialOrd"
                            | "Ord"
                            | "Hash"
                            | "Default"
                    ) || t.starts_with("std.marker.")
                        || t.starts_with("core.marker."))
            };
            if types.iter().any(|t| t != "?" && !is_rust_marker(t)) {
                types.retain(|t| !is_rust_marker(t));
            }
        }
        let mut best = ("unknown", "no receiver information".into());
        // In Python, attributes and locals are often initialized to `None` and populated
        // later without a type annotation. If `None` is the *only* recorded binding, keep
        // the site `unknown` rather than letting `dispatch` rule it out as dead code.
        let null_only = (ctx.path.ends_with(".py") || ctx.path.ends_with(".pyi"))
            && !types.is_empty()
            && types
                .iter()
                .all(|t| matches!(t.as_str(), "None" | "NoneType"));
        if null_only {
            best = ("unknown", "null-only receiver evidence".into());
        } else {
            let mut first = true;
            for t in types {
                let mut result = if operation_call && matches_pyo3_class(&t) {
                    (
                        "unknown",
                        format!("possible PyO3 export {} in Python", last(bare(&t))),
                    )
                } else if last(&s.expr) != m
                    && self
                        .spellings
                        .get(plan.target)
                        .is_some_and(|a| a.contains(last(&s.expr)))
                {
                    self.dispatch_member(&t, plan.target, last(&s.expr))
                } else {
                    self.dispatch(&t, plan.target)
                };
                if plan.module_call
                    && last(&s.expr) != "forward"
                    && !matches!(result.0, "ruled_out")
                    && self
                        .member(&t, "__call__")
                        .is_some_and(|d| !self.torch_module(parent(&d)))
                {
                    result = (
                        "unknown",
                        "override of Module.__call__ may bypass forward".into(),
                    );
                }
                if first || rank(result.0) > rank(best.0) {
                    best = result;
                }
                first = false;
            }
        }
        if best.0 == "covered"
            && let Some(guards) = ctx.file.facts.guards.get(&(s.owner, x.to_string()))
        {
            for guard in guards {
                let narrowed = self.resolve(ctx.file, ctx.scope, guard);
                if narrowed == plan.class
                    || self.member(&narrowed, m).as_deref() == Some(plan.target)
                {
                    best = ("reaches", "concrete type guard".into());
                    break;
                } else if !self.bases.contains_key(&narrowed) {
                    best = ("unknown", "unresolved type guard".into());
                }
            }
        }
        if let Some(super_cls) = self.super_target_class(ctx.file, ctx.scope, x) {
            best = self.super_dispatch(&super_cls, plan.target);
        }
        Some((best.0, best.1, claims, origins))
    }

    /// Parse a `super` receiver expression (`super()`, `super`, or `super(Cls, self)`) into
    /// the qualified class whose subsequent MRO entries are searched.
    ///
    /// Args:
    /// - `f`: File containing the `super` call.
    /// - `scope`: Local lexical scope at the call site (possibly inside a comprehension).
    /// - `expr`: Written receiver or callee expression.
    ///
    /// Returns:
    /// Qualified class ID starting the `super` lookup, or `None` when `expr` is not `super`.
    fn super_target_class(&self, f: &File, scope: &str, expr: &str) -> Option<String> {
        if expr == "super()" || expr == "super" {
            let cls = self.enclosing_class(f, scope);
            return (!cls.is_empty()).then_some(cls);
        }
        let inner = expr.strip_prefix("super(")?.strip_suffix(')')?;
        let args = types::parts(inner, ',');
        let first = args.first().copied()?.trim();
        let cls = if first.is_empty() {
            self.enclosing_class(f, scope)
        } else {
            self.resolve(f, scope, first)
        };
        (!cls.is_empty() && self.bases.contains_key(&cls)).then_some(cls)
    }

    /// Check whether a Python module member resolved to `raw` already exists statically in
    /// `pkg_mod` (either as a unit, alias/re-export, module variable, type alias, or export)
    /// so PEP 562 module `__getattr__` won't run for that access.
    ///
    /// Args:
    /// - `pkg_mod`: Qualified module ID defining `__getattr__`.
    /// - `raw`: Resolved module-relative candidate (`pkg_mod.<attr>`).
    ///
    /// Returns:
    /// True if `pkg_mod` defines, aliases, or exports `last(raw)`.
    fn is_defined_in_module(&self, pkg_mod: &str, raw: &str) -> bool {
        if self.defs.contains_key(raw) || self.aliases.contains_key(raw) {
            return true;
        }
        let attr = last(raw);
        let Some((p, _)) = self.defs.get(pkg_mod) else {
            return false;
        };
        let pkg_facts = &self.files[p].facts;
        pkg_facts.types.contains_key(attr)
            || pkg_facts.type_aliases.contains_key(attr)
            || pkg_facts.type_bounds.contains_key(attr)
            || pkg_facts.exports.iter().any(|e| e == attr)
    }

    /// Check whether a resolved type string represents a class object wrapping one of
    /// `classes` (`type[C]`, `Type[C]`, `typing.Type[C]`, etc., including unions inside `type[...]`).
    ///
    /// Args:
    /// - `t`: Resolved candidate type string.
    /// - `classes`: Set of implementing classes for the queried constructor.
    ///
    /// Returns:
    /// `(exact_match, is_any_type_wrapper)` tuple.
    fn classify_type_wrapper(&self, t: &str, classes: &Set<&str>) -> (bool, bool) {
        let Some((base, args)) = types::generic(t) else {
            return (false, false);
        };
        let lib = self.library_name(base).unwrap_or(base);
        if !matches!(
            lib,
            "type" | "builtins.type" | "typing.Type" | "typing_extensions.Type"
        ) {
            return (false, false);
        }
        let arms = types::parts(args, '|');
        let exact = arms.iter().any(|a| classes.contains(bare(a)));
        let is_any = arms.iter().any(|a| types::contains_top_type(a));
        (exact, is_any)
    }

    /// Resolve a config `SourcePath` or Rust `Include` literal against the file's directory,
    /// ancestor project/source directories (for config files), and module-derived source roots.
    ///
    /// Args:
    /// - `path`: Path of the file containing the site.
    /// - `config`: True for `@config/` entries, false for code `include_str!` sites.
    /// - `expr`: Raw written path literal.
    /// - `sources`: Candidate defining file paths for the queried target.
    ///
    /// Returns:
    /// Matched checkout-relative file path inside `sources`, if any.
    fn resolve_source_path(
        &self,
        path: &str,
        config: bool,
        expr: &str,
        sources: &Set<&str>,
    ) -> Option<String> {
        use std::path::Path;
        let directory = Path::new(path).parent().unwrap_or(Path::new(""));
        if let Some(found) =
            indexed_path(&self.checkout, directory, expr).filter(|p| sources.contains(p.as_str()))
        {
            return Some(found);
        }
        if !config {
            return None;
        }
        // Walk ancestors from the config directory toward checkout root (covering project root
        // and parent source directories).
        let mut anc = directory;
        while let Some(parent_dir) = anc.parent() {
            if let Some(found) = indexed_path(&self.checkout, parent_dir, expr)
                .filter(|p| sources.contains(p.as_str()))
            {
                return Some(found);
            }
            anc = parent_dir;
        }
        if let Some(found) = indexed_path(&self.checkout, Path::new(""), expr)
            .filter(|p| sources.contains(p.as_str()))
        {
            return Some(found);
        }
        // Also try source roots inferred from `(src_path, file.module)` when the config lives in a
        // sibling directory (e.g. `app/conf/job.yaml` referencing `mod.py` in `app/src/mod.py`).
        for &src_path in sources {
            let Some(file) = self.files.get(src_path) else {
                continue;
            };
            let (project_scoped, rel_mod) = match file.module.split_once("::") {
                Some((_, tail)) => (true, tail),
                None => (false, file.module.as_str()),
            };
            if rel_mod.starts_with("@") || rel_mod.is_empty() {
                continue;
            }
            let is_pkg_init = matches!(
                src_path.rsplit('/').next(),
                Some("__init__.py" | "__init__.pyi" | "mod.rs" | "lib.rs" | "main.rs")
            );
            let segments = rel_mod.split('.').count() + usize::from(is_pkg_init);
            let mut src_root = Path::new(src_path);
            let mut ok = true;
            for _ in 0..segments {
                match src_root.parent() {
                    Some(p) => src_root = p,
                    None => {
                        ok = false;
                        break;
                    }
                }
            }
            if !ok {
                continue;
            }
            if project_scoped {
                let project_root = src_root.parent().unwrap_or(src_root);
                if !project_root.as_os_str().is_empty()
                    && !Path::new(path).starts_with(project_root)
                {
                    continue;
                }
            }
            if let Some(found) = indexed_path(&self.checkout, src_root, expr)
                .filter(|p| sources.contains(p.as_str()))
            {
                return Some(found);
            }
        }
        None
    }

    /// Classify one candidate site into an impact result row.
    ///
    /// Args:
    /// - `plan`: Precomputed query plan.
    /// - `path`: Indexed path of the file containing `s`.
    /// - `f`: File at `path`.
    /// - `s`: Candidate site to classify.
    /// - `indexed_table`: Callback table ID if `s` is a matched indexed call.
    /// - `query_cache`: Per-file type lookup cache.
    ///
    /// Returns:
    /// Formatted JSON row for the site, or `None` when the site is irrelevant.
    fn classify_site(
        &self,
        plan: &ImpactPlan<'_>,
        path: &str,
        f: &File,
        s: &Site,
        indexed_table: Option<&String>,
        query_cache: &mut types::QueryCache,
    ) -> Option<Value> {
        let scope = f.facts.scope_name(s.scope);
        if matches!(s.kind, SiteKind::Assign | SiteKind::Return) {
            return None;
        }
        let direct = self.direct(path, f, s);
        let mut kind = if s.kind == SiteKind::Receiver {
            SiteKind::Reference
        } else {
            s.kind
        };
        let recv = s.expr.rsplit_once('.').map(|p| p.0);
        let mut claims = vec![];
        let mut origins = vec![];
        if (plan.unit.kind == "set" && kind != SiteKind::Write)
            || (plan.unit.kind == "delete" && kind != SiteKind::Delete)
            || (plan.unit.kind == "get" && matches!(kind, SiteKind::Write | SiteKind::Delete))
        {
            return None;
        }
        let closes_argument = plan.closing.is_some() && plan.closing == self.library_name(&direct);
        let config = unscoped(&f.module).starts_with("@config/");
        let (answer, reason) = if matches!(s.kind, SiteKind::SourcePath | SiteKind::Include) {
            let source = self.resolve_source_path(path, config, &s.expr, &plan.sources)?;
            let reason = if s.kind == SiteKind::Include {
                format!("{}! embeds {source}", s.args[0])
            } else {
                format!("configuration names source file {source}")
            };
            ("unknown", reason)
        } else if config
            && self.qualified_config_names
            && (s.kind == SiteKind::Lookup
                || s.kind == SiteKind::Text
                    && (!s.expr.contains('.')
                        || direct != plan.target && !plan.classes.contains(direct.as_str())))
        {
            return None;
        } else if plan.python.in_file(path).is_some()
            && let Some((export, operation)) = plan.python.candidate(&s.expr, &direct, s.kind)
        {
            kind = operation;
            if self
                .defs
                .get(&direct)
                .is_some_and(|(p, _)| p.ends_with(".py"))
                && self.binding(f, scope, &s.expr).is_none()
                && !matches!(
                    s.kind,
                    SiteKind::Text | SiteKind::Lookup | SiteKind::NameInText
                )
            {
                (
                    "ruled_out",
                    format!("resolves to Python definition {direct}"),
                )
            } else if s.access != Access::Path
                && !matches!(
                    operation,
                    SiteKind::Construct
                        | SiteKind::Select
                        | SiteKind::Import
                        | SiteKind::Text
                        | SiteKind::Lookup
                        | SiteKind::NameInText
                )
                && let Some(recv_expr) = recv
                && {
                    let ev = self.evidence(f, scope, recv_expr);
                    !ev.types.is_empty()
                        && ev.types.iter().all(|ty| {
                            self.python_instance(ty)
                                && !plan.python.class_names().contains(last(bare(ty)))
                                && (self.member(ty, last(&s.expr)).is_some()
                                    || self.lacks(ty, last(&s.expr)))
                        })
                }
            {
                (
                    "ruled_out",
                    format!(
                        "receiver resolves to pure-Python type for {}",
                        last(&s.expr)
                    ),
                )
            } else {
                (
                    "unknown",
                    format!(
                        "possible {} export {} in Python",
                        export.library, export.name
                    ),
                )
            }
        } else if s.kind == SiteKind::Macro {
            let reason = s.args.first().map_or_else(
                || "name in unexpanded macro input".to_owned(),
                |source| format!("possible callback in #[{source}]"),
            );
            ("unknown", reason)
        } else if s.kind == SiteKind::Text || s.kind == SiteKind::Lookup {
            ("unknown", "text candidate".into())
        } else if plan.unit.kind == "module" && s.kind != SiteKind::NameInText {
            if !matches!(s.kind, SiteKind::Import | SiteKind::Alias) {
                return None;
            }
            let raw = relative(f, path, &s.expr);
            if raw != plan.target
                && !raw
                    .strip_prefix(plan.target)
                    .is_some_and(|tail| tail.starts_with('.'))
                && direct != plan.target
                && parent(&direct) != plan.target
            {
                return None;
            }
            (
                "reaches",
                if path.ends_with(".rs") {
                    "Rust import names module"
                } else {
                    "import executes module"
                }
                .into(),
            )
        } else if plan.module_getattr
            && matches!(
                s.kind,
                SiteKind::Import | SiteKind::Alias | SiteKind::Read | SiteKind::Call
            )
            && {
                let raw = if matches!(s.kind, SiteKind::Import | SiteKind::Alias) {
                    relative(f, path, &s.expr)
                } else {
                    direct.clone()
                };
                parent(&raw) == parent(plan.target)
                    && !self.is_defined_in_module(parent(plan.target), &raw)
            }
        {
            (
                "reaches",
                format!("module __getattr__ for {}", last(&s.expr)),
            )
        } else if plan.module_getattr
            && matches!(s.kind, SiteKind::Read | SiteKind::Call)
            && ((parent(&direct) == parent(plan.target)
                && self.is_defined_in_module(parent(plan.target), &direct))
                || recv.is_some_and(|r| {
                    self.resolve(f, scope, r) == parent(plan.target)
                        && self.is_defined_in_module(
                            parent(plan.target),
                            &join(parent(plan.target), last(&s.expr)),
                        )
                }))
        {
            ("ruled_out", format!("resolves to module member {direct}"))
        } else if plan.module_getattr
            && matches!(s.kind, SiteKind::Read | SiteKind::Call)
            && matches!(
                direct.as_str(),
                "getattr" | "hasattr" | "builtins.getattr" | "builtins.hasattr"
            )
            && s.args
                .first()
                .is_some_and(|arg| self.resolve(f, scope, arg) == parent(plan.target))
        {
            (
                "unknown",
                format!("dynamic attribute lookup on {}", parent(plan.target)),
            )
        } else if plan.module_getattr || s.kind == SiteKind::Import {
            return None;
        } else if let Some(table) = indexed_table {
            (
                "unknown",
                format!("callback registered in mutable table {table}"),
            )
        } else if s.kind == SiteKind::Call && plan.hooks.contains(direct.as_str()) {
            kind = SiteKind::Implicit;
            let answer = if self.indirect.hooks[&direct].definite {
                "reaches"
            } else {
                "unknown"
            };
            (answer, format!("dataclass initializer of {direct}"))
        } else if let Some(raw_trait) = &s.qualifier
            && let Some(raw_recv) = recv
        {
            let resolved_trait = self.resolve_name(f, scope, raw_trait, true);
            let resolved_recv = self.resolve_name(f, scope, raw_recv, true);
            let method_name = last(&s.expr);
            if !self.bases.contains_key(&resolved_recv) {
                if self.bases.contains_key(&resolved_trait) {
                    self.dispatch(&resolved_trait, plan.target)
                } else {
                    (
                        "unknown",
                        format!("unresolved UFCS <{raw_recv} as {raw_trait}>"),
                    )
                }
            } else {
                let selected = self
                    .trait_impl_methods
                    .get(&(
                        resolved_recv.clone(),
                        resolved_trait.clone(),
                        method_name.to_owned(),
                    ))
                    .cloned()
                    .or_else(|| self.member(&resolved_trait, method_name));
                if selected.as_deref() == Some(plan.target) {
                    (
                        "reaches",
                        format!("<{resolved_recv} as {resolved_trait}>::{method_name}"),
                    )
                } else if plan.class == resolved_trait
                    && last(plan.target) == method_name
                    && let Some(ref impl_id) = selected
                    && self
                        .obligations
                        .contains_key(&(impl_id.clone(), plan.target.to_owned()))
                {
                    (
                        "reaches",
                        format!("UFCS calls {impl_id} implementing {}", plan.target),
                    )
                } else if let Some(other_id) = selected {
                    ("ruled_out", format!("UFCS selects {other_id}"))
                } else if self.bases.contains_key(&resolved_trait) {
                    (
                        "ruled_out",
                        format!("UFCS selects {resolved_trait}::{method_name}"),
                    )
                } else {
                    (
                        "unknown",
                        format!("unresolved UFCS <{raw_recv} as {raw_trait}>"),
                    )
                }
            }
        } else if matches_target(&direct, plan.target) {
            if kind == SiteKind::Alias {
                kind = SiteKind::Import;
            }
            if plan.unit.kind == "class" && kind == SiteKind::Call {
                kind = SiteKind::Construct;
            }
            ("reaches", direct)
        } else if plan.is_call_op
            && s.kind == SiteKind::Call
            && plan.decorated_callables.contains(direct.as_str())
        {
            ("reaches", format!("callable decorator on {direct}"))
        } else if plan.is_call_op
            && s.kind == SiteKind::Call
            && let Some(recv_expr) = recv
            && plan
                .decorated_callables
                .iter()
                .any(|dc| last(dc) == last(&s.expr))
            && let Some(dec_res) = {
                let ev = self.evidence(f, scope, recv_expr);
                let mut best: Option<(&'static str, String)> = None;
                for t in &ev.types {
                    let cand = if let Some(id) = self.member(t, last(&s.expr)) {
                        if plan.decorated_callables.contains(id.as_str()) {
                            Some(("reaches", format!("callable decorator on {id}")))
                        } else {
                            None
                        }
                    } else if self.providers.get(t).is_some_and(|ps| {
                        ps.iter().any(|c| {
                            self.member(c, last(&s.expr))
                                .is_some_and(|id| plan.decorated_callables.contains(id.as_str()))
                        })
                    }) {
                        Some(("covered", format!("callable decorator via {t}")))
                    } else if types::is_top_scalar(t) {
                        Some(("unknown", "possible callable decorator on receiver".into()))
                    } else {
                        None
                    };
                    if let Some(c) = cand
                        && best.as_ref().is_none_or(|b| rank(c.0) > rank(b.0))
                    {
                        best = Some(c);
                    }
                }
                if best.is_some() {
                    claims = ev.claims;
                    origins = ev.origins;
                }
                best
            }
        {
            dec_res
        } else if plan.is_call_op
            && s.kind == SiteKind::Call
            && plan.metaclass_targets.contains(direct.as_str())
        {
            kind = SiteKind::Construct;
            ("reaches", format!("metaclass construction of {direct}"))
        } else if plan.classes.contains(direct.as_str())
            && (!plan.ctor
                || matches!(
                    s.kind,
                    SiteKind::Call
                        | SiteKind::NameInText
                        | SiteKind::Reference
                        | SiteKind::Read
                        | SiteKind::Decorate
                ))
        {
            if s.kind != SiteKind::NameInText {
                kind = if plan.ctor && s.kind == SiteKind::Call {
                    SiteKind::Construct
                } else if s.kind == SiteKind::Decorate {
                    SiteKind::Decorate
                } else {
                    SiteKind::Select
                };
            }
            ("reaches", direct)
        } else if s.access == Access::Path && self.defs.contains_key(&direct) {
            if self
                .obligations
                .contains_key(&(direct.clone(), plan.target.into()))
            {
                ("reaches", format!("{direct} implements {}", plan.target))
            } else if self
                .obligations
                .contains_key(&(plan.target.into(), direct.clone()))
            {
                // Trait::method(receiver) names the declaration. It does
                // not select the default body over an implementation.
                ("covered", direct)
            } else {
                ("ruled_out", format!("qualified path resolves to {direct}"))
            }
        } else if s.access == Access::Method
            && plan.unit.kind == "function"
            && self
                .defs
                .get(plan.target)
                .is_some_and(|(p, _)| p.ends_with(".rs"))
        {
            (
                "ruled_out",
                "Rust method syntax cannot call a free function".into(),
            )
        } else if s.kind == SiteKind::NameInText {
            return None;
        } else if plan.select
            && matches!(s.kind, SiteKind::Reference | SiteKind::Read)
            && self
                .types_cached(query_cache, f, scope, &s.expr)
                .iter()
                .any(|k| plan.classes.contains(k.as_str()))
        {
            kind = SiteKind::Select;
            ("reaches", "concrete value".into())
        } else if plan.member == "constructor"
            && s.kind == SiteKind::Call
            && s.expr == "super"
            && !path.ends_with(".py")
        {
            kind = SiteKind::Construct;
            self.super_dispatch(&join(&f.module, parent(scope)), plan.target)
        } else if plan.ctor
            && s.kind == SiteKind::Call
            && let Some(super_cls) = self.super_target_class(f, scope, &s.expr)
        {
            kind = SiteKind::Construct;
            self.super_dispatch(&super_cls, plan.target)
        } else if plan.ctor
            && s.kind == SiteKind::Call
            && let Some((_, bindings)) = self.value_binding(f, scope, &s.expr)
        {
            kind = SiteKind::Construct;
            let types = self.types_cached(query_cache, f, scope, &s.expr);
            let shadowed_import = self.import_shadows_binding(f, scope, &s.expr)
                && !self.binding(f, scope, &s.expr).is_some_and(|(key, _)| {
                    let mut any = false;
                    let all_non_ctor = f
                        .facts
                        .imports
                        .get(key)
                        .into_iter()
                        .chain(f.facts.alternatives.get(key).into_iter().flatten())
                        .all(|raw| {
                            any = true;
                            let dest = self.expand(&relative(f, path, raw));
                            !plan.classes.contains(dest.as_str())
                                && self.unit(&dest).is_some_and(|u| {
                                    u.kind != "class" && !self.bases.contains_key(&dest)
                                })
                                && !plan.python.class_names().contains(last(&dest))
                        });
                    any && all_non_ctor
                });
            if path.ends_with(".py")
                && !shadowed_import
                && self.instance_only(&s.expr, bindings, &types)
            {
                return None;
            }
            if path.ends_with(".py")
                && plan.python.class_names().is_empty()
                && !shadowed_import
                && !calls::accepts(plan.unit, s)
                && last(&s.expr) != "cls"
                && types.iter().all(|t| {
                    !plan.classes.contains(t.as_str()) && !matches!(last(bare(t)), "type" | "Type")
                })
                && plan.classes.iter().all(|c| self.plain_constructor(c))
            {
                return None;
            }
            let pyo3_match = !plan.python.class_names().is_empty()
                && (types.iter().any(|t| {
                    matches!(self.classify_type_wrapper(t, &plan.classes), (_, true))
                        || types::generic(t).is_some_and(|(base, a)| {
                            let lib = self.library_name(base).unwrap_or(base);
                            matches!(
                                lib,
                                "type" | "builtins.type" | "typing.Type" | "typing_extensions.Type"
                            ) && types::parts(a, '|')
                                .into_iter()
                                .any(|arm| plan.python.class_names().contains(last(bare(arm))))
                        })
                        || ((last(&s.expr) == "cls" || bindings.iter().any(|b| b.starts_with('=')))
                            && plan.python.class_names().contains(last(bare(t))))
                }) || bindings.iter().any(|b| {
                    b.starts_with('=') && plan.python.spellings().any(|sp| b.contains(sp))
                }));
            if !plan.python.class_names().is_empty() {
                if pyo3_match || shadowed_import {
                    (
                        "unknown",
                        format!("possible PyO3 export {} in Python", plan.class),
                    )
                } else {
                    return None;
                }
            } else if types.iter().any(|t| {
                self.classify_type_wrapper(t, &plan.classes).0
                    || (s.expr == "cls" && plan.classes.contains(t.as_str()))
            }) {
                ("reaches", "declared class value".into())
            } else {
                ("unknown", "construction through value".into())
            }
        } else if plan.ctor
            && s.kind == SiteKind::Call
            && (path.ends_with(".py") || path.ends_with(".pyi"))
            && s.expr.contains(['.', '[', '('])
            && !self.defs.contains_key(&direct)
            && let Some(ctor_hit) = {
                let types = self.types_cached(query_cache, f, scope, &s.expr);
                let exact_type = types
                    .iter()
                    .any(|t| self.classify_type_wrapper(t, &plan.classes).0);
                let pyo3_wrap = !plan.python.class_names().is_empty()
                    && types.iter().any(|t| {
                        types::generic(t).is_some_and(|(_, a)| {
                            types::parts(a, '|')
                                .into_iter()
                                .any(|arm| plan.python.class_names().contains(last(bare(arm))))
                        })
                    });
                let any_type_wrap = types
                    .iter()
                    .any(|t| self.classify_type_wrapper(t, &plan.classes).1);
                let from_class_field = s.expr.rsplit_once('.').is_some_and(|(recv_expr, field)| {
                    self.types_cached(query_cache, f, scope, recv_expr)
                        .iter()
                        .any(|rt| {
                            self.ancestors(rt).iter().any(|anc| {
                                self.defs.get(anc).is_some_and(|(p, i)| {
                                    let anc_facts = &self.files[p].facts;
                                    anc_facts
                                        .types
                                        .get(&join(&anc_facts.units[*i].name, field))
                                        .is_some_and(|vals| {
                                            !self.instance_only(field, vals, &types)
                                        })
                                })
                            }) || self.readable_member(rt, field).is_some_and(|m_id| {
                                self.unit(&m_id).is_some_and(|u| u.kind == "get")
                                    && types.iter().any(|t| types::is_top_scalar(t))
                            })
                        })
                });
                let from_class_list = s.expr.ends_with(']') && {
                    let root = s.expr.split(['[', '.']).next().unwrap_or("");
                    self.binding(f, scope, root)
                        .is_some_and(|(_, bs)| bs.iter().any(|b| b.starts_with('=')))
                        && types.iter().any(|t| plan.classes.contains(t.as_str()))
                };
                if exact_type && plan.python.class_names().is_empty() {
                    Some(("reaches", "declared class value".into()))
                } else if pyo3_wrap {
                    Some((
                        "unknown",
                        format!("possible PyO3 export {} in Python", plan.class),
                    ))
                } else if any_type_wrap || from_class_field || from_class_list {
                    Some(("unknown", "construction through value".into()))
                } else {
                    None
                }
            }
        {
            kind = SiteKind::Construct;
            ctor_hit
        } else if plan.ctor
            && plan.python.in_file(path).is_none()
            && s.kind == SiteKind::Call
            && plan.names.contains(calls::spelling(&s.expr))
            && calls::spelling(&s.expr) != plan.member
            && !self.defs.contains_key(&direct)
        {
            kind = SiteKind::Construct;
            ("unknown", format!("unresolved constructor {direct}"))
        } else if plan.python.in_file(path).is_some() && !plan.callable {
            return None;
        } else if plan.member_target {
            let ctx = SiteContext {
                path,
                file: f,
                scope,
                site: s,
                direct: &direct,
                recv,
                closes_argument,
            };
            let (ans, rsn, c, o) = self.classify_member_site(plan, &ctx, query_cache)?;
            claims = c;
            origins = o;
            (ans, rsn)
        } else if plan.python.in_file(path).is_some() {
            return None;
        } else if self.defs.contains_key(&direct) && self.binding(f, scope, &s.expr).is_none() {
            ("ruled_out", format!("resolves to {direct}"))
        } else {
            // A parameter called `run` could hold the target function.
            // Its *value type*, when concrete, can tell us otherwise (unless shadowed by an import).
            let concrete = if plan.unit.kind == "function"
                && plan.unit.decorators.is_empty()
                && path.ends_with(".py")
                && self
                    .defs
                    .get(plan.target)
                    .is_some_and(|(p, _)| p.ends_with(".py"))
                && (recv.is_some()
                    || (self.binding(f, scope, &s.expr).is_some()
                        && !self.import_shadows_binding(f, scope, &s.expr)))
            {
                let evidence = self.evidence(f, scope, recv.unwrap_or(&s.expr));
                claims = evidence.claims;
                origins = evidence.origins;
                !evidence.types.is_empty()
                    && !evidence
                        .types
                        .iter()
                        .all(|ty| matches!(ty.as_str(), "None" | "NoneType"))
                    && evidence.types.iter().all(|ty| match recv {
                        Some(_) => self.bound_method(ty, last(&s.expr)),
                        None => self.python_instance(ty),
                    })
            } else {
                false
            };
            if concrete {
                (
                    "ruled_out",
                    if recv.is_some() {
                        "receiver selects a bound method"
                    } else {
                        "local value has an instance type incompatible with a free function"
                    }
                    .into(),
                )
            } else {
                (
                    "unknown",
                    format!("cannot establish destination of {}", s.expr),
                )
            }
        };
        let (answer, reason) = if !plan.present && matches!(answer, "covered" | "reaches") {
            (
                "unknown",
                "target exists only in the comparison view".into(),
            )
        } else {
            (answer, reason)
        };
        let mut row = self.location(path, s);
        row["target"] = json!(plan.target);
        row["kind"] = json!(kind);
        row["answer"] = json!(answer);
        row["reason"] = json!(reason);
        row["expression"] = json!(s.expr);
        if !claims.is_empty() {
            row["claim"] = claims[0].clone();
            row["claims"] = json!(claims);
        }
        if answer == "unknown" && !origins.is_empty() {
            row["origins"] = json!(origins);
        }
        if answer == "covered" {
            row["declaration"] = json!(reason);
        }
        if !s.args.is_empty()
            && matches!(
                s.kind,
                SiteKind::NameInText | SiteKind::Lookup | SiteKind::SourcePath
            )
        {
            row["key_path"] = json!(s.args[0]);
            row["arguments"] = json!(s.args[1..]);
            row["owner"] = json!({"path":path,"key_path":s.args[0]});
        }
        Some(row)
    }

    /// Find all candidate impact sites for `target` across review-scope files in this view.
    ///
    /// Uses Rayon's global thread pool to scan files in parallel, preserving `View::paths`
    /// order in the returned rows. For a diff between two snapshots, call `impact` in both
    /// directions (`new.impact(t, .., &old)` and `old.impact(t, .., &new)`) and keep each
    /// result paired with its own view.
    ///
    /// Key behaviors:
    /// - Language conventions (e.g. `__iter__`) return an empty list because they are
    ///   reviewed once per implementation via [`View::bindings`], not at every call site.
    /// - When `target` exists only in `other` (removed in `self`), any `"reaches"` or
    ///   `"covered"` hit is downgraded to `"unknown"`.
    /// - When `selectors` is true (or `target` implements an undocumented declaration, or
    ///   is a member `__call__`), concrete class selections and direct transfer hand-overs
    ///   are included as `select` rows.
    /// - A class referenced from configuration keeps its textual location and `key_path`
    ///   even when the queried target is its constructor.
    ///
    /// Args:
    /// - `target`: Exact qualified target ID present in at least one of `self` or `other`.
    /// - `selectors`: Include concrete class selections even when the declaration is documented.
    /// - `other`: Companion snapshot for cross-edit lookups, or `self` for a single-view query.
    ///
    /// Returns:
    /// Classified JSON rows (`target`, `kind`, `answer`, `reason`, `expression`, location,
    /// and optional `declaration`, `claim`/`claims`, `origins`, `key_path`/`arguments`).
    /// An empty list does not clear any coverage gaps in `View::gaps`.
    pub fn impact(&self, target: &str, selectors: bool, other: &Self) -> Vec<Value> {
        let Some(plan) = self.plan_impact(target, selectors, other) else {
            return vec![];
        };
        let per_file: Vec<Vec<Value>> = (0..self.paths.len())
            .into_par_iter()
            .map(|i| self.impact_file(&plan, i))
            .collect();
        let mut out = vec![];
        for rows in per_file {
            out.extend(rows);
        }
        if plan.select {
            for ((implementation, decl), witnesses) in self.obligations.iter() {
                if implementation != target
                    || !selectors && self.unit(decl).is_some_and(|u| !u.doc.is_empty())
                {
                    continue;
                }
                for w in witnesses {
                    let Witness::Transfer { file, site } = w else {
                        continue;
                    };
                    let mut row = self.transfer_location(*file, *site);
                    let Some(path) = row["path"].as_str() else {
                        continue;
                    };
                    if !self.files[path].review
                        || out.iter().any(|s| {
                            s["kind"] == "select" && s["path"] == path && s["start"] == row["start"]
                        })
                    {
                        continue;
                    }
                    row["target"] = json!(target);
                    row["kind"] = json!(SiteKind::Select);
                    row["answer"] = json!("reaches");
                    row["reason"] = json!(format!("hand-over to {decl}"));
                    out.push(row);
                }
            }
        }
        out
    }
}

impl View {
    /// List the definitions that `target` directly calls, reads, decorates, or invokes
    /// implicitly (such as dataclass `__post_init__` hooks or literal callback tables).
    ///
    /// Explicit [`Access::Path`] sites never dispatch on a same-named local variable.
    /// Write, delete, and plain reference sites are omitted, and dynamic/indirect dispatch
    /// that cannot be statically resolved leaves `definitions` empty.
    ///
    /// Args:
    /// - `target`: Exact qualified ID of the enclosing review unit.
    ///
    /// Returns:
    /// One JSON row (`site`, `expression`, `definitions`) per `Call`, `Read`, `Decorate`,
    /// or `Implicit` site owned by `target`, or an empty list if `target` is not in `defs`.
    pub fn callees(&self, target: &str) -> Vec<Value> {
        let Some((p, i)) = self.defs.get(target) else {
            return vec![];
        };
        let f = &self.files[p];
        let mut results = vec![];
        for (index, s) in f.facts.sites.iter().enumerate() {
            if s.owner != *i
                || !matches!(
                    s.kind,
                    SiteKind::Call | SiteKind::Read | SiteKind::Decorate | SiteKind::Implicit
                )
            {
                continue;
            }
            let mut ids = Set::new();
            let d = self.direct(p, f, s);
            if s.kind == SiteKind::Call {
                if let Some(hook) = self.indirect.hooks.get(&d) {
                    ids.insert(hook.target.clone());
                }
                if let Ok(slot) = f
                    .facts
                    .indexed_calls
                    .binary_search_by_key(&index, |(j, _)| *j)
                {
                    let raw = &f.facts.indexed_calls[slot].1;
                    let table = self.resolve(f, f.facts.scope_name(s.scope), raw);
                    if let Some(callbacks) = self.indirect.tables.get(&table) {
                        ids.extend(callbacks.iter().cloned());
                    }
                }
            }
            if self.defs.contains_key(&d) {
                ids.insert(d);
            }
            if s.access != Access::Path
                && let Some((x, m)) = s.expr.rsplit_once('.')
            {
                for t in self.types(f, f.facts.scope_name(s.scope), x) {
                    let resolved = if s.kind == SiteKind::Read {
                        self.readable_member(&t, m)
                    } else {
                        self.member(&t, m)
                    };
                    if let Some(id) = resolved {
                        ids.insert(id);
                    }
                }
            }
            results.push(json!({"site":self.location(p,s),"expression":s.expr,"definitions":ids.iter().map(|id|self.describe(id)).collect::<Vec<_>>()}));
        }
        results
    }
    /// Collect annotation diagnostics across all files in review scope.
    ///
    /// Reports adapter lint diagnostics (`Boundary` as `"error"`, `DynamicLookup` as
    /// `"warning"`), explicit type claims (`"type_claim"` as `"warning"`), and dotted
    /// method calls to project member names whose receiver type cannot be resolved to a
    /// known class, null, or Python built-in (`"receiver"` as `"suggestion"`, including
    /// upstream `origins` such as an unannotated factory in another file).
    ///
    /// Returns:
    /// JSON diagnostic objects in file and site order. Origin locations may point into
    /// declaration-only files outside review scope.
    pub fn lint(&self) -> Vec<Value> {
        let mut result = vec![];
        let names: Set<_> = self
            .defs
            .iter()
            .filter(|(_, (path, _))| !path.starts_with("@deps/"))
            .map(|(name, _)| last(name))
            .collect();
        for (path, f) in &self.files {
            if !f.review {
                continue;
            }
            for (offset, kind, msg) in &f.facts.lint {
                let severity = if *kind == LintKind::Boundary {
                    "error"
                } else {
                    "warning"
                };
                result.push(json!({"path":path,"content_hash":f.hash,"start":offset,
                    "kind":kind,"severity":severity,"message":msg}));
            }
            for (key, offset) in &f.facts.claims {
                result.push(json!({"path":path,"content_hash":f.hash,"start":offset,
                    "kind":"type_claim","severity":"warning","message":format!("check declared type of {key}")}));
            }
            for s in &f.facts.sites {
                if s.kind != SiteKind::Call || s.access == Access::Path {
                    continue;
                }
                let Some((x, m)) = s.expr.rsplit_once('.') else {
                    continue;
                };
                if !names.contains(m) || self.defs.contains_key(&self.direct(path, f, s)) {
                    continue;
                }
                let evidence = self.evidence(f, f.facts.scope_name(s.scope), x);
                if !evidence.types.iter().any(|k| {
                    !self.bases.contains_key(k)
                        && !matches!(k.as_str(), "None" | "NoneType" | "null" | "undefined")
                        && !(path.ends_with(".py") && python_builtin(k))
                }) {
                    continue;
                }
                let mut message = format!("unknown receiver {x} for {m}");
                if let Some(origin) = evidence.origins.first() {
                    message.push_str(&format!(
                        " ({}, {})",
                        origin["name"].as_str().unwrap_or_default(),
                        origin["cause"].as_str().unwrap_or_default()
                    ));
                }
                result.push(json!({"site":self.location(path,s),"kind":"receiver",
                    "severity":"suggestion","origins":evidence.origins,"message":message}));
            }
        }
        result
    }
}
/// Compute the C3 linearization (method resolution order) of `class`, preserving
/// local base precedence and treating unindexed external classes as leaf nodes.
///
/// Successful results are cached in `memo` for reuse across subclasses.
///
/// Args:
/// - `class`: Qualified class or trait ID whose lookup order is requested.
/// - `bases`: Direct base classes/traits in declaration order.
/// - `memo`: Shared memoization cache populated on successful merges.
/// - `depth`: Current recursion depth, starting at 0.
///
/// Returns:
/// Class-first MRO list, or `None` on C3 order conflicts, cycles, or depth exceeding 128.
fn linearize(
    class: &str,
    bases: &Map<String, Vec<String>>,
    memo: &mut Map<String, Vec<String>>,
    depth: usize,
) -> Option<Vec<String>> {
    if let Some(order) = memo.get(class) {
        return Some(order.clone());
    }
    if depth > 128 {
        return None;
    }
    let Some(parents) = bases.get(class) else {
        return Some(vec![class.into()]);
    };
    let mut sequences = vec![];
    for p in parents {
        sequences.push(linearize(p, bases, memo, depth + 1)?);
    }
    sequences.push(parents.clone());
    let mut order = vec![class.to_owned()];
    loop {
        sequences.retain(|s| !s.is_empty());
        if sequences.is_empty() {
            break;
        }
        let next = sequences
            .iter()
            .map(|s| &s[0])
            .find(|n| !sequences.iter().any(|s| s[1..].contains(n)))?
            .clone();
        for s in &mut sequences {
            if s[0] == next {
                s.remove(0);
            }
        }
        order.push(next);
    }
    memo.insert(class.into(), order.clone());
    Some(order)
}
/// Rank competing receiver dispatch answers so a conservative reason to review
/// a site always wins over a narrower exclusion (`reaches > unknown > covered > ruled_out`).
///
/// Args:
/// - `s`: Dispatch answer string for one candidate receiver type.
///
/// Returns:
/// Priority from 3 (`"reaches"`) down to 0 (`"ruled_out"` or any unrecognized string).
fn rank(s: &str) -> u8 {
    match s {
        "reaches" => 3,
        "unknown" => 2,
        "covered" => 1,
        _ => 0,
    }
}
