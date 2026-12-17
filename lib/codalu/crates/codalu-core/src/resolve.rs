//! Resolve names and review obligations for one version of a checkout.
//!
//! Suppose `draw(s: Shape)` calls `s.paint()` and a caller supplies a `Circle`.
//! [`View::impact`] can report that site as `covered` for `Circle.paint` only
//! when the view also records an obligation to honor `Shape.paint`. You can
//! inspect the evidence with [`View::bindings`]. The caller of this library
//! decides whether the implementation actually keeps that promise.
//!
//! Definitions use module-qualified names. A file's syntax, lexical scopes
//! and witness indices must all belong to this view. Rebuild or refresh the
//! view before querying edited files.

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

/// A file as seen from this checkout. Identical bytes can share [Facts] across
/// views even if a move or a new dependency changes how imports resolve.
#[derive(Clone)]
pub struct File {
    /// Syntax and byte ranges from the decoded file.
    pub facts: Arc<Facts>,
    /// Content identifier reported with locations. The worker hashes the original bytes.
    pub hash: String,
    /// Importable name, including the project prefix when configured.
    pub module: String,
    /// View-specific raw import to destination mapping, consulted before relative lookup.
    pub links: Map<String, String>,
    /// Names supplied by wildcard exports and their qualified destinations.
    pub star_exports: Map<String, String>,
    /// Whether sites in this file are in scope for impact and lint.
    pub review: bool,
    /// Whether the owning root was declared as a test root.
    pub is_test: bool,
}
/// The files in one view, sorted by path for deterministic query and witness order.
/// An unchanged file shares its module links as well as its syntax with the base.
pub type Files = Map<String, Arc<File>>;

/// Evidence that an implementation owes a declaration its contract.
/// Keep indices here and recover paths and byte spans from the queried
/// view so a body edit can move a definition without leaving stale locations.
#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd)]
enum Witness {
    /// Class whose lookup order selects the implementation.
    Inheritance(String),
    /// The adapter recognized a language-wide promise on this implementation.
    Convention,
    /// Explicit implementation of a known external trait whose callers also need review.
    External,
    /// Caller-supplied oracle verdict confirming `(provider, protocol)` is bound.
    Declared,
    /// Inline `# codalu: implements Proto` comment attached to a class.
    Comment { path: String, start: u32, end: u32 },
    /// Position in the sorted path list and index in that file's sites.
    Transfer { file: usize, site: usize },
    /// Unjudged structural match awaiting a one-shot LLM oracle decision.
    Structural(String),
}
/// Decide which question the evidence supports. A use can require compatible
/// behavior at the point of use without the class making a general promise,
/// and an unjudged structural match awaits a one-shot LLM oracle decision.
///
/// Args:
/// - `witnesses`: Nonempty evidence for one implementation and declaration.
///
/// Returns:
/// `potential` for unjudged structural matches, `compatibility` for direct hand-overs
/// alone, and `conformance` when an explicit contract (inheritance, comment, or
/// caller-declared binding) applies.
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

/// One entry per (implementation, declaration), regardless of the number of witnesses.
type Obligations = Map<(String, String), Vec<Witness>>;

/// Lookup tables for a consistent set of linked files. Build once, set the
/// query options, then share across readers. Changing file or definition
/// tables in place invalidates the indices and can cause a panic.
#[derive(Clone)]
pub struct View {
    /// Calls known to invoke a member. Each tuple names the function, member
    /// and zero-based argument supplying the receiver (`None` for the call receiver).
    pub idioms: Vec<(String, String, Option<usize>)>,
    /// Root for comparing absolute source paths in configuration. Never opened by the resolver.
    pub checkout: std::path::PathBuf,
    /// Ignore short names even in designated configuration lookup fields.
    pub qualified_config_names: bool,
    /// Elapsed microseconds at build checkpoints. Some intervals overlap.
    pub timings: Map<&'static str, u128>,
    /// Files in path order, including declaration-only dependencies.
    pub files: Files,
    /// Failures and ambiguities the caller must consider alongside query results.
    pub gaps: Vec<Value>,
    /// Discovery and linking gaps passed into `View::build`, retained for refresh checks.
    incoming_gaps: Arc<Vec<Value>>,
    /// Gaps before per-file transfer scans (discovery, linking, syntax, duplicates, cycles).
    base_gaps: Arc<Vec<Value>>,
    /// Inheritance, convention and external obligations before transfers and protocol analysis.
    base_obligations: Arc<Obligations>,
    /// Qualified unit ID to (path, local unit index). Duplicate IDs also produce gaps.
    pub defs: Arc<Map<String, (String, usize)>>,
    aliases: Arc<Map<String, String>>,
    /// Source-qualified implementation method to its imported receiver type.
    impl_owners: Arc<Map<String, String>>,
    /// Qualified Rust trait-impl method to the resolved trait it implements.
    impl_contracts: Arc<Map<String, String>>,
    /// `(class_id, trait_id, method_name)` to the implementing method unit ID for UFCS lookup.
    trait_impl_methods: Arc<Map<(String, String, String), String>>,
    indirect: Arc<indirect::Indirect>,
    /// Direct bases in lookup order after resolving imports and reducing Rust supertraits.
    pub bases: Arc<Map<String, Vec<String>>>,
    linearizations: Arc<Map<String, Vec<String>>>,
    obligations: Arc<Obligations>,
    providers: Arc<Map<String, Set<String>>>,
    protocols: Set<String>,
    protocol_config: ProtocolConfig,
    protocol_roles: Arc<protocols::Roles>,
    structural_matches: Arc<Set<(String, String)>>,
    bound_pairs: Arc<Set<(String, String)>>,
    excluded_pairs: Arc<Set<(String, String)>>,
    pending_protocol_matches: Arc<Set<(String, String)>>,
    /// Additional decorators trusted to preserve a function's declared return type.
    pub preserving_decorators: Set<String>,
    spellings: Arc<Map<String, Set<String>>>,
    transfer_names: Set<String>,
    role_names: Set<String>,
    transfer_slots: Arc<transfers::Slots>,
    file_transfers: Arc<Vec<transfers::FileTransfers>>,
    paths: Arc<Vec<String>>,
}
/// Check whether a resolved declaration ID matches `target`, including
/// numbered conditional definitions such as `Class.method#2`.
///
/// Args:
/// - `id`: Resolved member or definition ID.
/// - `target`: Target ID being queried, possibly with a `#N` suffix.
///
/// Returns:
/// True if `id` equals `target` or is the unnumbered base of `target`.
fn matches_target(id: &str, target: &str) -> bool {
    id == target
        || target
            .strip_prefix(id)
            .is_some_and(|suffix| suffix.starts_with('#'))
}

/// Use the same lookup spelling for repeated definitions such as a getter and setter.
///
/// Args:
/// - `name`: Dot-qualified ID, possibly carrying a `#2` suffix.
///
/// Returns:
/// Final component before its first `#`.
pub fn last(name: &str) -> &str {
    name.rsplit('.')
        .next()
        .unwrap_or(name)
        .split('#')
        .next()
        .unwrap_or(name)
}
/// Recover the import spelling a package uses inside its project.
/// Use only for matching library conventions and for client name completion.
/// Two projects with the same import spelling still have distinct unit IDs.
///
/// Args:
/// - `id`: Resolved name, possibly prefixed by a project and `::`.
///
/// Returns:
/// The name following the project prefix, or the original spelling.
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
/// Locate the starting point for an import. A link established for this view
/// wins. Otherwise the first dot names the containing package, or the
/// module itself for a package initializer or Rust module.
///
/// Args:
/// - `file`: Importing file with its assigned module and links.
/// - `path`: Checkout path, used to distinguish package initializers and Rust.
/// - `raw`: Written import or an adapter's link key.
///
/// Returns:
/// Destination spelling before alias expansion. Extra parent steps stop at the root.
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
    let is_visible = |key: &str| !key.contains('.') || classes.contains(parent(key));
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
        && x.params == y.params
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
    /// Derive the next view without changing this one. Reuse index tables when
    /// only function bodies or protocol config changed, recomputing transfer
    /// evidence solely for edited files. As with [`View::build`], set query
    /// options on the result.
    ///
    /// Args:
    /// - `files`: Complete linked file set after the edit, with accurate content hashes.
    /// - `gaps`: Discovery and linking failures for the new contents.
    /// - `protocol_config`: Caller-supplied protocol bindings and exclusions for this view.
    ///
    /// Returns:
    /// A consistent view matching a cold [`View::build`]. On a full rebuild `idioms` starts empty.
    pub fn refresh(&self, files: Files, gaps: Vec<Value>, protocol_config: ProtocolConfig) -> Self {
        let mut changed_indices = vec![];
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
            base_obligations: self.base_obligations.clone(),
            defs: self.defs.clone(),
            aliases: self.aliases.clone(),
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
                            for m in members {
                                let decl = next.member(r, m).unwrap_or_else(|| join(r, m));
                                let id = next.member(k, m).unwrap_or_else(|| k.clone());
                                if id != decl {
                                    let entry = obs.entry((id, decl)).or_default();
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

    /// Connect names across files and infer which implementations owe which
    /// contracts. This step can use Rayon's worker pool. It never decides
    /// whether an implementation actually honors a contract.
    ///
    /// Args:
    /// - `files`: Complete set of linked files in checkout path order.
    /// - `gaps`: Failures to carry forward from discovery and linking.
    /// - `preserving_decorators`: Qualified decorators trusted to leave result annotations valid.
    /// - `protocol_config`: Caller-supplied protocol bindings and exclusions for this view.
    ///
    /// Returns:
    /// The indexed view with any additional syntax and hierarchy gaps.
    /// Duplicate IDs produce gaps and use the last entry in path order.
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
            base_obligations: Arc::default(),
            defs: Arc::new(defs),
            aliases: Arc::new(aliases),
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
        // Promote assigned generic class aliases such as `StrQueue = ChangeQueue[str]`
        // into value aliases so importing and calling `StrQueue()` resolves to `ChangeQueue`.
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
        v.link_impls();
        let conditional = v.index_exports(&alternatives);
        v.timings.insert("tables", now.elapsed().as_micros());
        // Rust impl blocks are unordered. A supertrait may be implemented
        // before or after its subtrait. Keep it once, via that subtrait.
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
        v.protocols = v
            .bases
            .iter()
            .filter(|(_, bases)| bases.iter().any(|b| last(b) == "Protocol"))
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
    /// Find the next lexical scope. Python methods skip enclosing class
    /// namespaces because a method doesn't close over its class attributes.
    ///
    /// Args:
    /// - `f`: File that determines the scope rules.
    /// - `scope`: Current lexical name relative to the file.
    ///
    /// Returns:
    /// Next outer scope or the empty string for module lookup.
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
        if n.starts_with('.')
            && let Some((path, _)) = self.defs.get(&f.module)
            && path.ends_with(".rs")
        {
            return self.expand(&relative(f, path, n));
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
            if scope.is_empty() {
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
        loop {
            let key = join(scope, n);
            if let Some(pair) = f.facts.types.get_key_value(&key) {
                return Some(pair);
            }
            if scope.is_empty() {
                return None;
            }
            scope = self.outer(f, scope);
        }
    }
    /// Look up a local binding or an attribute stored on `self` within the
    /// enclosing class hierarchy.
    ///
    /// Args:
    /// - `f`: File containing the expression.
    /// - `scope`: Local lexical scope at the site.
    /// - `expr`: Local name or `self.<field>` expression.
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
            let class_local = parent(scope);
            if !class_local.is_empty() {
                let class_id = join(&f.module, class_local);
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
        None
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
    /// Find a possible implementation of the same operation. Getter, setter
    /// and deleter suffixes can differ by source order between classes.
    ///
    /// Args:
    /// - `class`: Qualified class to search.
    /// - `target`: ID defining the requested name and accessor kind.
    ///
    /// Returns:
    /// First matching member ID, or `None` if the operation isn't declared.
    fn corresponding(&self, class: &str, target: &str) -> Option<String> {
        let name = last(target);
        let Some(kind @ ("get" | "set" | "delete")) = self.unit(target).map(|u| u.kind) else {
            return self.member(class, name);
        };
        for owner in self.ancestors(class).iter() {
            let id = join(owner, name);
            if self.unit(&id).is_some_and(|u| u.kind == kind) {
                return Some(id);
            }
            let prefix = format!("{id}#");
            if let Some((name, _)) = self
                .defs
                .range(prefix.clone()..)
                .take_while(|(name, _)| name.starts_with(&prefix))
                .find(|(name, _)| self.unit(name).is_some_and(|u| u.kind == kind))
            {
                return Some(name.clone());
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
    /// Populate obligations and provider sets from the current hierarchy and
    /// structural hand-overs. Propagate providers and unresolved inputs across
    /// Collect obligations from inheritance, conventions, direct typed hand-overs,
    /// caller/comment protocol declarations, and structural protocol matches.
    ///
    /// Run once after building the class and alias tables. A convention gets
    /// one obligation, and constructors are handled at their call sites.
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
            if self.protocols.contains(c) && !u.optional {
                roles.entry(c.into()).or_default().insert(m.into());
            }
            let own_contract = self.impl_contracts.get(n);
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
        for role in &self.protocols {
            for parent in self.ancestors(role).iter().skip(1) {
                if let Some(names) = roles.get(parent).cloned() {
                    roles.entry(role.clone()).or_default().extend(names);
                }
            }
        }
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

    /// Combine cached base obligations and per-file transfer evidence with
    /// structural protocol analysis and caller verdicts. Safe to re-run on an
    /// incremental refresh when only transfers or `protocol_config` changed.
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
        // Add obligations from direct typed hand-overs.
        for (t, r, witness) in transfers {
            let Some(members) = roles.get(&r) else {
                continue;
            };
            for k in providers.get(&t).into_iter().flatten() {
                if self.protocols.contains(k) {
                    continue;
                }
                for m in members {
                    let decl = self.member(&r, m).unwrap_or_else(|| join(&r, m));
                    let id = match self.member(k, m) {
                        Some(id) => id,
                        None if self.unit(&decl).is_some_and(|u| u.kind == "get")
                            && protocols::has_attribute(self, k, m) =>
                        {
                            continue;
                        }
                        None => k.clone(),
                    };
                    if id != decl {
                        obs.entry((id, decl)).or_default().push(witness.clone());
                    }
                }
            }
        }
        // Add obligations from caller-supplied `declared_bindings` and inline comments.
        for ((class, protocol), witnesses) in &analysis.explicit_witnesses {
            let Some(members) = roles.get(protocol) else {
                continue;
            };
            for m in members {
                let decl = self
                    .member(protocol, m)
                    .unwrap_or_else(|| join(protocol, m));
                let id = match self.member(class, m) {
                    Some(id) => id,
                    None if self.unit(&decl).is_some_and(|u| u.kind == "get")
                        && protocols::has_attribute(self, class, m) =>
                    {
                        continue;
                    }
                    None => class.clone(),
                };
                if id != decl {
                    obs.entry((id, decl))
                        .or_default()
                        .extend(witnesses.iter().cloned());
                }
            }
        }
        // Add `potential` obligations for unjudged structural matches so calls through
        // the protocol are `covered` pending a single LLM oracle check.
        for (class, protocol) in &analysis.pending_matches {
            let Some(members) = roles.get(protocol) else {
                continue;
            };
            for m in members {
                let decl = self
                    .member(protocol, m)
                    .unwrap_or_else(|| join(protocol, m));
                let Some(id) = self.member(class, m) else {
                    continue;
                };
                if id != decl {
                    let entry = obs.entry((id, decl)).or_default();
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

    /// Explain why one implementation depends on one contract. Documentation
    /// presence alone says nothing about whether the contract is met.
    ///
    /// Args:
    /// - `i`: Indexed implementation ID.
    /// - `d`: Declaration or language convention ID.
    /// - `witnesses`: Evidence for this pair in the current view.
    ///
    /// Returns:
    /// JSON with both endpoints, documentation presence and the supporting sites.
    /// If the member can't be found, identify its class and the unresolved name.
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

    /// Identify review candidates even when imports or bases changed without
    /// edits to either endpoint. Moving a witness alone preserves the obligation.
    ///
    /// Args:
    /// - `old`: Previous view of this checkout. The receiver is the newer version.
    ///
    /// Returns:
    /// Changed units, binding destinations, added or removed obligations and
    /// sorted indexed candidates. A missing unit is JSON null. Inspect both
    /// views' coverage gaps separately.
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
    /// Resolve a site's spelling without inferring a receiver. Imports and
    /// qualified literals start at the linked module, outside local scopes. Explicit paths use their language's namespace rules.
    ///
    /// Args:
    /// - `path`: Indexed path of the use.
    /// - `f`: File at that path.
    /// - `s`: Site originating in the file.
    ///
    /// Returns:
    /// Expanded ID or an unresolved spelling.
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
        if self.protocols.contains(k) {
            return false;
        }
        self.providers.get(k).is_some_and(|providers| {
            providers.iter().all(|c| {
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
                .map(|base| join(base, last(target)))
                .find(|id| self.defs.contains_key(id))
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

    /// Decide whether one possible receiver can reach a changed implementation.
    /// Coverage requires a matching provider and an obligation to its declaration.
    ///
    /// Args:
    /// - `k`: Candidate receiver type, including unknown and budget markers.
    /// - `target`: Qualified member being investigated.
    ///
    /// Returns:
    /// Answer and explanation. For `covered` and the internal `via_declaration`
    /// case the explanation is a declaration ID. The latter becomes an
    /// `unknown` site with no caller review unless another receiver wins.
    fn dispatch(&self, k: &str, target: &str) -> (&'static str, String) {
        if matches!(k, "None" | "null" | "undefined" | "NoneType") {
            return ("ruled_out", "null receiver".into());
        }
        let class = self.declaring_type(target);
        let m = last(target);
        // Built-ins may have user-defined subclasses. Without stubs, keep
        // the use open if any provider of this method could be such a subclass.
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
        let id = self.corresponding(k, target);
        if id.as_deref() == Some(target) {
            return ("reaches", target.into());
        }
        let possible = self.providers.get(k).is_some_and(|providers| {
            providers.iter().any(|n| {
                self.corresponding(n, target)
                    .is_some_and(|c| matches_target(&c, target))
            })
        }) || (self.impl_contracts.contains_key(target)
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
        if let Some(target_trait) = self.impl_contracts.get(target)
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
            // In Rust, a concrete receiver can select a trait method by
            // name. Its call depends on the declaration as well as the body.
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
            let dynamic = self.defs.get(class).is_some_and(|(path, i)| {
                let f = &self.files[path].facts;
                f.dynamic.contains(&f.units[*i].name)
            });
            if dynamic {
                return ("unknown", format!("dynamic class {class} may satisfy {k}"));
            }
            return ("ruled_out", format!("{class} does not match protocol {k}"));
        }
        ("ruled_out", format!("different member {id}"))
    }
    /// Identify files that can possibly produce or hold an expression typed as one of
    /// `target_types` (including through properties, return annotations, class fields,
    /// module globals, type aliases, or aliased imports). Files outside this set cannot
    /// yield any `target_types` value from `Lookup::infer`, so selector and Operation
    /// scans can skip them safely.
    ///
    /// Args:
    /// - `target_types`: Qualified class or protocol IDs of interest for this query.
    ///
    /// Returns:
    /// Boolean mask aligned with `self.paths`; true means the file must be scanned.
    fn relevant_files_for_types(&self, target_types: &Set<&str>) -> Vec<bool> {
        if target_types.is_empty() {
            return vec![false; self.paths.len()];
        }
        let mut tokens: Set<String> = Set::new();
        for &ty in target_types {
            tokens.insert(last(ty).to_owned());
            if let Some(aliases) = self.spellings.get(ty) {
                tokens.extend(aliases.iter().cloned());
            }
        }
        // Check whether a resolved type string mentions one of `target_types`
        // (either directly or inside a container/union such as `list[Console]`).
        let hits_target = |resolved: &str| {
            let b = bare(resolved);
            target_types.contains(b) || target_types.iter().any(|&ty| resolved.contains(ty))
        };
        // Find functions/properties returning a target type, module globals/class fields
        // holding one, and type aliases/bounds resolving to one — resolving against
        // `target_types` so unrelated same-named classes (e.g. `rich.console.Console`)
        // don't pollute the token set.
        let mut producer_tokens: Set<String> = Set::new();
        for file in self.files.values() {
            for u in &file.facts.units {
                let mentions_any = transfers::mentions(&u.returns, &tokens)
                    || u.overloads
                        .iter()
                        .any(|o| transfers::mentions(&o.returns, &tokens));
                if !mentions_any {
                    continue;
                }
                let resolved_match = self
                    .declared(file, &u.name, &u.returns)
                    .iter()
                    .any(|t| hits_target(t))
                    || u.overloads.iter().any(|o| {
                        self.declared(file, &o.name, &o.returns)
                            .iter()
                            .any(|t| hits_target(t))
                    });
                if resolved_match {
                    let name = last(&u.name);
                    if !name.is_empty() {
                        producer_tokens.insert(name.to_owned());
                        let id = join(&file.module, &u.name);
                        if let Some(aliases) = self.spellings.get(&id) {
                            producer_tokens.extend(aliases.iter().cloned());
                        }
                    }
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
                    producer_tokens.insert(last(alias).to_owned());
                    let id = join(&file.module, alias);
                    if let Some(aliases) = self.spellings.get(&id) {
                        producer_tokens.extend(aliases.iter().cloned());
                    }
                }
            }
        }
        tokens.extend(producer_tokens);
        // Also include module globals and class fields whose inferred type hits `target_types`.
        let mut global_tokens: Set<String> = Set::new();
        for file in self.files.values() {
            for (k, vals) in &file.facts.types {
                let cross_file =
                    !k.contains('.') || self.bases.contains_key(&join(&file.module, parent(k)));
                if cross_file && vals.iter().any(|v| transfers::mentions(v, &tokens)) {
                    let scope = parent(k);
                    let var = last(k);
                    if self.types(file, scope, var).iter().any(|t| hits_target(t)) {
                        global_tokens.insert(var.to_owned());
                    }
                }
            }
        }
        tokens.extend(global_tokens);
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
    target: &'a str,
    unit: &'a Unit,
    present: bool,
    member: &'a str,
    class: &'a str,
    member_target: bool,
    ctor: bool,
    is_call_op: bool,
    select: bool,
    names: Set<&'a str>,
    classes: Set<&'a str>,
    decorated_callables: Set<&'a str>,
    metaclass_targets: Set<&'a str>,
    hooks: Set<&'a str>,
    module_call: bool,
    module_getattr: bool,
    thread_start: bool,
    closing: Option<&'static str>,
    callable: bool,
    implicit: bool,
    tables: Set<&'a str>,
    python: python_exports::PythonNames,
    sources: Set<&'a str>,
    file_relevant: Vec<bool>,
}

/// Resolved metadata for a single candidate site inside [`View::classify_site`].
struct SiteContext<'a> {
    path: &'a str,
    file: &'a File,
    scope: &'a str,
    site: &'a Site,
    direct: &'a str,
    recv: Option<&'a str>,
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
        let member_target = self.bases.contains_key(class)
            || self.impl_contracts.contains_key(target)
            || present.is_none()
                && (other.bases.contains_key(class) || other.impl_contracts.contains_key(target));
        let ctor = matches!(m, "__init__" | "__new__" | "constructor");
        let is_call_op = m == "__call__" && member_target;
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
                {
                    names.insert(last(c));
                    classes.insert(c.as_str());
                }
            }
        }
        if is_call_op {
            // A callable class used as a decorator (`@Cached def f()`) or metaclass
            // (`class C(metaclass=Meta)`) invokes `__call__` whenever `f(...)` or `C()` runs.
            for (id, (p, idx)) in self.defs.iter() {
                if !p.ends_with(".py") && !p.ends_with(".pyi") {
                    continue;
                }
                let f = &self.files[p];
                let u = &f.facts.units[*idx];
                if u.decorators.iter().any(|dec| {
                    let resolved = self.resolve(f, parent(&u.name), dec);
                    classes.contains(resolved.as_str())
                }) {
                    decorated_callables.insert(id.as_str());
                    names.insert(last(id));
                }
                if u.kind == "class"
                    && let Some((_, rest)) = u.signature.split_once("metaclass")
                    && let Some((_, rhs)) = rest.split_once('=')
                {
                    let meta_raw = rhs.split([',', ')', ':']).next().unwrap_or("").trim();
                    if !meta_raw.is_empty() {
                        let resolved = self.resolve(f, parent(&u.name), meta_raw);
                        if classes.contains(resolved.as_str()) {
                            metaclass_targets.insert(id.as_str());
                            names.insert(last(id));
                        }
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
        let callable = m == "__call__" || module_call;
        let implicit = module_call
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
                        if self.ancestors(c).iter().any(|b| self.torch_module(b)) {
                            target_types.insert(c.as_str());
                        }
                    }
                }
            }
            self.relevant_files_for_types(&target_types)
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
        if (plan.implicit && !plan.callable)
            || ((plan.callable || plan.select) && scan_typed)
            || plan.unit.kind == "module"
            || plan.module_getattr
            || plan.ctor
        {
            let is_py = path.ends_with(".py") || path.ends_with(".pyi");
            let value_call = plan.callable && is_py && scan_typed;
            let attributes = plan.implicit && !plan.callable && is_py;
            let constructor = plan.ctor && (plan.member == "constructor" || is_py);
            let scan_select = plan.select && scan_typed;
            for (j, s) in f.facts.sites.iter().enumerate() {
                let site_scope = f.facts.scope_name(s.scope);
                if s.kind == SiteKind::Call
                    && (attributes
                        || value_call
                            && (s.expr.contains('.')
                                || self.binding(f, site_scope, &s.expr).is_some()
                                || f.facts.imports.contains_key(s.expr.as_str())
                                || f.facts.imports.contains_key("*"))
                        || constructor
                            && (plan.member == "constructor" && s.expr == "super"
                                || self.value_binding(f, site_scope, &s.expr).is_some()))
                    || attributes
                        && matches!(s.kind, SiteKind::Read | SiteKind::Write | SiteKind::Delete)
                    || scan_select
                        && matches!(s.kind, SiteKind::Reference | SiteKind::Read)
                        && (s.expr.contains('.') || self.binding(f, site_scope, &s.expr).is_some())
                    || (plan.unit.kind == "module" || plan.module_getattr)
                        && matches!(s.kind, SiteKind::Import | SiteKind::Alias)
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
                if n == m
                    || self
                        .spellings
                        .get(plan.target)
                        .is_some_and(|a| a.contains(n)) =>
            {
                ctx.recv
            }
            ("__call__" | "forward", _, SiteKind::Call)
                if plan.callable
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
        // named protocol, or sibling Module). Skip untyped anonymous `fn(...)` calls.
        if operation_call {
            let cached = self.types_cached(query_cache, ctx.file, ctx.scope, x);
            let relevant = cached.iter().any(|t| {
                if !self.bases.contains_key(t) {
                    return false;
                }
                let ans = self.dispatch(t, plan.target).0;
                matches!(ans, "reaches" | "covered")
                    || (plan.module_call && self.ancestors(t).iter().any(|b| self.torch_module(b)))
            });
            if !relevant {
                return None;
            }
        }
        let evidence = self.evidence(ctx.file, ctx.scope, x);
        let types = evidence.types;
        let claims = evidence.claims;
        let origins = evidence.origins;
        let mut best = ("unknown", "no receiver information".into());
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
                let result = if plan.module_call
                    && last(&s.expr) != "forward"
                    && self
                        .member(&t, "__call__")
                        .is_some_and(|d| !self.torch_module(parent(&d)))
                {
                    (
                        "unknown",
                        "override of Module.__call__ may bypass forward".into(),
                    )
                } else if last(&s.expr) != m
                    && self
                        .spellings
                        .get(plan.target)
                        .is_some_and(|a| a.contains(last(&s.expr)))
                {
                    match self.member(&t, last(&s.expr)) {
                        Some(id) if id == plan.target => {
                            ("reaches", format!("member alias of {id}"))
                        }
                        _ => ("unknown", "ambiguous member alias".into()),
                    }
                } else {
                    self.dispatch(&t, plan.target)
                };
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
        if matches!(x, "super()" | "super") {
            best = self.super_dispatch(&join(&ctx.file.module, parent(ctx.scope)), plan.target);
        }
        Some((best.0, best.1, claims, origins))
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
            use std::path::Path;
            let directory = Path::new(path).parent().unwrap_or(Path::new(""));
            let found = indexed_path(&self.checkout, directory, &s.expr)
                .filter(|p| plan.sources.contains(p.as_str()))
                .or_else(|| {
                    if config {
                        indexed_path(&self.checkout, Path::new(""), &s.expr)
                            .filter(|p| plan.sources.contains(p.as_str()))
                    } else {
                        None
                    }
                });
            let source = found?;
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
        } else if plan.python.in_file(path).is_some() {
            let (export, operation) = plan.python.candidate(&s.expr, &direct, s.kind)?;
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
                parent(&raw) == parent(plan.target) && !self.defs.contains_key(&raw)
            }
        {
            (
                "reaches",
                format!("module __getattr__ for {}", last(&s.expr)),
            )
        } else if s.kind == SiteKind::Import {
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
            let resolved_trait = self.resolve(f, scope, raw_trait);
            let resolved_recv = self.resolve(f, scope, raw_recv);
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
            && let Some((_, bindings)) = self.value_binding(f, scope, &s.expr)
        {
            kind = SiteKind::Construct;
            let types = self.types_cached(query_cache, f, scope, &s.expr);
            if path.ends_with(".py") && self.instance_only(&s.expr, bindings, &types) {
                return None;
            }
            // Only filter indirect calls to an ordinary class. A value
            // declared as type[Base] might be a subclass with a different
            // signature. An explicit class alias is useful evidence even
            // when an edit made the call invalid.
            if path.ends_with(".py")
                && !calls::accepts(plan.unit, s)
                && last(&s.expr) != "cls"
                && types.iter().all(|t| {
                    !plan.classes.contains(t.as_str()) && !matches!(last(bare(t)), "type" | "Type")
                })
                && plan.classes.iter().all(|c| self.plain_constructor(c))
            {
                return None;
            }
            if types.iter().any(|t| {
                plan.classes.iter().any(|c| {
                    t == &format!("type[{c}]")
                        || t == &format!("Type[{c}]")
                        || s.expr == "cls" && t == c
                })
            }) {
                ("reaches", "declared class value".into())
            } else {
                ("unknown", "construction through value".into())
            }
        } else if plan.ctor
            && s.kind == SiteKind::Call
            && plan.names.contains(calls::spelling(&s.expr))
            && calls::spelling(&s.expr) != plan.member
            && !self.defs.contains_key(&direct)
        {
            kind = SiteKind::Construct;
            ("unknown", format!("unresolved constructor {direct}"))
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
        } else if self.defs.contains_key(&direct) && self.binding(f, scope, &s.expr).is_none() {
            ("ruled_out", format!("resolves to {direct}"))
        } else {
            // A parameter called `run` could hold the target function.
            // Its *value type*, when concrete, can tell us otherwise.
            let concrete = if plan.unit.kind == "function"
                && plan.unit.decorators.is_empty()
                && path.ends_with(".py")
                && self
                    .defs
                    .get(plan.target)
                    .is_some_and(|(p, _)| p.ends_with(".py"))
                && (recv.is_some() || self.binding(f, scope, &s.expr).is_some())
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

    /// Find review sites in this view. Query both directions for a change and
    /// keep each row with its source version. Language conventions contribute
    /// obligations separately. Rust module paths stay distinct from method calls.
    /// A class selected by configuration keeps its textual location and
    /// key path even when the requested target is the constructor.
    ///
    /// Args:
    /// - `target`: Exact target ID present in at least one view.
    /// - `selectors`: Include concrete selections even when a declaration is documented.
    /// - `other`: Comparison view, or this view again for a single-version query.
    ///
    /// Returns:
    /// Candidate rows with answers, reasons and locations in review scope.
    /// An empty list doesn't clear any coverage gap.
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
    /// Find definitions to read when reviewing a caller. An explicit module
    /// path never dispatches on a same-named value. Indirect dispatch can be missing.
    ///
    /// Args:
    /// - `target`: Exact ID of the enclosing review unit.
    ///
    /// Returns:
    /// One row per call, read, decorator or implicit site. Unresolved uses
    /// keep an empty definition list. A missing caller yields no rows.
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
                    if let Some(id) = self.member(&t, m) {
                        ids.insert(id);
                    }
                }
            }
            results.push(json!({"site":self.location(p,s),"expression":s.expr,"definitions":ids.iter().map(|id|self.describe(id)).collect::<Vec<_>>()}));
        }
        results
    }
    /// Ask for missing boundary types and suggest where an annotation could
    /// resolve a call to a project member. When the receiver comes from a
    /// factory, include the missing declaration in the factory's file.
    ///
    /// Returns:
    /// Errors for required boundary annotations, warnings for computed lookups
    /// and type claims, and suggestions for uncertain member calls in review
    /// scope. Origins can be in a declaration-only file.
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
/// Calculate C3 lookup order, preserving local base precedence and treating
/// unknown classes as leaves. Cache successful orders for later queries.
///
/// Args:
/// - `class`: Class whose lookup order is needed.
/// - `bases`: Direct bases in declaration order.
/// - `memo`: Shared cache populated by successful merges.
/// - `depth`: Current recursion depth, initially zero.
///
/// Returns:
/// The class-first order, or `None` for conflicts, cycles or depth above 128.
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
/// Combine competing receiver answers without dropping a reason to review a site.
///
/// Args:
/// - `s`: One site's answer for a single possible receiver.
///
/// Returns:
/// A priority from 3 to 0 (`reaches > unknown > covered > ruled_out`).
fn rank(s: &str) -> u8 {
    match s {
        "reaches" => 3,
        "unknown" => 2,
        "covered" => 1,
        _ => 0,
    }
}
