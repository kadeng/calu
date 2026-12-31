//! Match concrete project classes structurally against named protocols and apply oracle verdicts.
//!
//! Rather than chasing arbitrary indirect dataflow across Python or TypeScript, this module
//! compares each concrete project class's methods and attributes against every non-empty
//! named protocol's required members and relaxed [`CallShape`] signatures (ignoring
//! parameter/return type variance).
//!
//! Precedence of bindings (all propagated to concrete subclasses):
//! 1. Explicit bindings — inheritance, inline `codalu: implements Proto` comments
//!    (`Facts::declared_bindings`), caller verdicts ([`ProtocolConfig::declared`]), and
//!    direct typed hand-overs (`transfers`) — always take precedence.
//! 2. Explicit exclusions ([`ProtocolConfig::excluded`]) apply only when no explicit binding
//!    exists for the `(class, protocol)` pair.
//! 3. Remaining structural matches stay in `pending_matches` so the caller can query an
//!    LLM oracle once per `(class, protocol)` pair and feed the verdict back via [`ProtocolConfig`].

use super::{Map, Set, View, Witness, bare, join, last, parent};
use crate::CallShape;
use serde_json::{Value, json};

/// Caller-supplied protocol oracle verdicts for a view.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ProtocolConfig {
    /// Pairs `(provider, protocol)` confirmed as bound by the caller or LLM oracle.
    pub declared: Vec<(String, String)>,
    /// Pairs `(provider, protocol)` confirmed as unrelated by the LLM oracle.
    pub excluded: Vec<(String, String)>,
}

/// One required or optional member slot on a named protocol.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct RoleDecl {
    /// Qualified protocol declaration ID (or synthetic `<protocol>.<attr>` for attribute-only fields).
    pub decl_id: String,
    /// True when the protocol marks this member optional (e.g. `onClose?()`).
    pub optional: bool,
    /// True when declared via a PEP 544 attribute annotation without a backing `Unit`.
    pub attr_only: bool,
}

/// Map an accession kind string (`"get"`, `"set"`, `"delete"`, or method/function) into
/// a canonical [`Roles`] key so getters, setters, deleters, and methods stay distinct.
///
/// Args:
/// - `kind`: Declaration `Unit::kind`.
///
/// Returns:
/// `"get"`, `"set"`, `"delete"`, or `""` for callable/method members.
pub(super) fn role_kind_key(kind: &str) -> &'static str {
    match kind {
        "get" => "get",
        "set" => "set",
        "delete" => "delete",
        _ => "",
    }
}

/// Qualified protocol ID to its declared `(member_name, kind_key) -> RoleDecl`.
pub(super) type Roles = Map<String, Map<(String, &'static str), RoleDecl>>;

/// Check whether a candidate member satisfies a protocol member's kind and relaxed signature.
///
/// Allows a `"function"` unit (such as a static/plain function member) to satisfy a
/// `"method"` protocol declaration, while rejecting kind mismatches such as a property
/// getter against a regular method. Missing units or absent `call_shape` (from overloads
/// or unrecognized wrappers) match permissively so a decorator never hides a real candidate.
///
/// Args:
/// - `view`: Linked snapshot containing both unit declarations.
/// - `decl_id`: Qualified protocol member ID.
/// - `impl_id`: Qualified candidate class member ID.
///
/// Returns:
/// True when both member kinds and (if present) relaxed call shapes are compatible.
fn method_compatible(view: &View, decl_id: &str, impl_id: &str) -> bool {
    let (Some(decl), Some(implementation)) = (view.unit(decl_id), view.unit(impl_id)) else {
        return true;
    };
    if implementation.is_static && !decl.is_static {
        return false;
    }
    let decl_kind = view.unit_kind(decl_id).unwrap_or(decl.kind);
    let impl_kind = view.unit_kind(impl_id).unwrap_or(implementation.kind);
    if decl_kind != impl_kind && !(decl_kind == "method" && impl_kind == "function") {
        return false;
    }
    match (&decl.call_shape, &implementation.call_shape) {
        (Some(d), Some(i)) => {
            if decl_kind == "method"
                && impl_kind == "function"
                && view
                    .defs
                    .get(impl_id)
                    .is_some_and(|(p, _)| view.files[p].language.is_python())
                && !implementation.decorators.iter().any(|dec| {
                    view.defs.get(impl_id).is_some_and(|(p, _)| {
                        let f = &view.files[p];
                        let resolved = view.resolve(f, parent(&implementation.name), dec);
                        matches!(
                            view.library_name(&resolved),
                            Some("staticmethod" | "builtins.staticmethod")
                        )
                    })
                })
            {
                if i.max_pos == Some(0) {
                    return false;
                }
                let mut bound = i.clone();
                bound.min_pos = bound.min_pos.saturating_sub(1);
                bound.max_pos = bound.max_pos.map(|m| m.saturating_sub(1));
                CallShape::matches_protocol(d, &bound)
            } else {
                CallShape::matches_protocol(d, i)
            }
        }
        _ => true,
    }
}

/// Check whether a concrete class or any of its ancestors declares an attribute
/// (class annotation, dataclass field or `self.<attr>` assignment) named `m`.
/// Under Python's PEP 544, a plain attribute satisfies a read-only `@property`
/// requirement on a `Protocol`.
///
/// Args:
/// - `view`: Linked snapshot with class hierarchies and file facts.
/// - `class`: Qualified class ID to inspect.
/// - `m`: Bare attribute name.
///
/// Returns:
/// True when `class` or an ancestor records a type/value binding for `m`.
pub(super) fn has_attribute(view: &View, class: &str, m: &str) -> bool {
    view.ancestors(class).iter().any(|owner| {
        view.defs.get(owner).is_some_and(|(path, idx)| {
            let facts = &view.files[path].facts;
            let local = &facts.units[*idx].name;
            facts.types.contains_key(&join(local, m))
        })
    })
}

/// Collect the required members of `protocol` that `class` lacks or implements incompatibly.
///
/// Under PEP 544, a read-only `@property` (`kind == "get"`) or attribute annotation
/// (`attr_only == true`) on `protocol` is satisfied when `class` or an ancestor records a
/// plain attribute via [`has_attribute`] or defines a `@property` getter.
///
/// Args:
/// - `view`: Linked snapshot with class hierarchies and declarations.
/// - `class`: Concrete project class ID.
/// - `members`: Protocol member slots for `protocol`.
///
/// Returns:
/// Sorted names of required members that are missing or have incompatible kinds/signatures.
pub(super) fn mismatches(
    view: &View,
    class: &str,
    members: &Map<(String, &'static str), RoleDecl>,
) -> Vec<String> {
    let mut bad = Set::new();
    for ((m, _), role) in members {
        if role.optional {
            continue;
        }
        if role.attr_only {
            let has_prop = view
                .readable_member(class, m)
                .is_some_and(|id| view.unit_kind(&id) == Some("get"));
            if !has_prop && !has_attribute(view, class, m) {
                bad.insert(m.clone());
            }
            continue;
        }
        let decl_id = &role.decl_id;
        let Some(impl_id) = view.corresponding(class, decl_id) else {
            if view.unit_kind(decl_id) == Some("get") && has_attribute(view, class, m) {
                continue;
            }
            bad.insert(m.clone());
            continue;
        };
        if !method_compatible(view, decl_id, &impl_id) {
            bad.insert(m.clone());
        }
    }
    bad.into_iter().collect()
}

/// Resolve a class or protocol spelling from [`ProtocolConfig`] while surfacing
/// ambiguous spellings as coverage gaps (ignoring unknown stale cache entries).
///
/// Args:
/// - `view`: Snapshot whose definitions to search.
/// - `name`: Qualified ID or unique suffix from [`ProtocolConfig::declared`] or [`ProtocolConfig::excluded`].
/// - `gaps`: Sink for coverage gaps when `name` matches multiple definitions.
///
/// Returns:
/// Qualified ID if present and unambiguous in this view, otherwise `None`.
fn resolve_config_id(view: &View, name: &str, gaps: &mut Vec<Value>) -> Option<String> {
    match view.target(name) {
        Ok(id) => Some(id),
        Err(msg) if msg.starts_with("ambiguous unit ") => {
            // The entry comes from the caller's configuration, not from a file.
            gaps.push(json!({"path": null, "name": name, "cause": msg}));
            None
        }
        Err(_) => None,
    }
}

/// Output of [`View::analyze_protocols`] covering structural matches, explicit bindings,
/// exclusions, and unjudged pending pairs.
pub(super) struct ProtocolAnalysis {
    /// All concrete `(class, protocol)` pairs whose required members and call shapes match.
    pub structural_matches: Set<(String, String)>,
    /// Pairs `(class, protocol)` bound by inheritance, inline comments, [`ProtocolConfig::declared`], or direct transfers.
    pub bound_pairs: Set<(String, String)>,
    /// Pairs `(class, protocol)` excluded by [`ProtocolConfig::excluded`] without any explicit binding.
    pub excluded_pairs: Set<(String, String)>,
    /// Structural matches that are neither explicitly bound nor excluded, awaiting one oracle check.
    pub pending_matches: Set<(String, String)>,
    /// Explicit witnesses from [`ProtocolConfig::declared`] and inline `codalu: implements` comments.
    pub explicit_witnesses: Map<(String, String), Vec<Witness>>,
    /// Coverage gaps for ambiguous entries in [`ProtocolConfig`].
    pub gaps: Vec<Value>,
}

impl View {
    /// Analyze all non-empty named protocols against concrete project classes in this view.
    ///
    /// Applies explicit bindings (inheritance, inline comments, [`ProtocolConfig::declared`],
    /// and direct typed hand-overs) before [`ProtocolConfig::excluded`] so concrete evidence
    /// always overrides an older exclusion, then structurally matches the remaining classes
    /// outside `@deps/`, except those of nominal languages (`Language::is_nominal`), whose types
    /// belong to a contract only if they name it. Mutates `providers` to register all explicitly
    /// bound and pending concrete providers under their protocols.
    ///
    /// Args:
    /// - `roles`: Required and optional members per named protocol (empty marker protocols omitted).
    ///   A protocol with only optional members takes bindings and exclusions but never matches
    ///   structurally.
    /// - `providers`: Inheritance-expanded class sets per type, updated in place with protocol providers.
    /// - `direct_transfers`: Direct typed hand-over triples `(provider, protocol, witness)`.
    ///
    /// Returns:
    /// [`ProtocolAnalysis`] containing structural matches, bindings, exclusions, and pending pairs.
    pub(super) fn analyze_protocols(
        &self,
        roles: &Roles,
        providers: &mut Map<String, Set<String>>,
        direct_transfers: &[(String, String, Witness)],
    ) -> ProtocolAnalysis {
        let mut bound_pairs = Set::new();
        let mut explicit_witnesses: Map<(String, String), Vec<Witness>> = Map::new();
        let mut gaps = vec![];

        // 1. Inheritance bindings (class explicitly lists protocol as a base).
        for protocol in roles.keys() {
            for c in providers.get(protocol).into_iter().flatten() {
                if !self.protocols.contains(c) {
                    bound_pairs.insert((c.clone(), protocol.clone()));
                }
            }
        }

        // 2. Inline `codalu: implements Proto` comments (Python `#` / TypeScript `//`),
        // propagated to concrete subclasses. Resolve through type aliases and generics.
        for (path, file) in &self.files {
            if path.starts_with("@deps/") {
                continue;
            }
            for (local_class, raw_proto, start, end) in &file.facts.declared_bindings {
                let class_id = join(&file.module, local_class);
                if !self.bases.contains_key(&class_id) {
                    continue;
                }
                let witness = Witness::Comment {
                    path: path.clone(),
                    start: *start,
                    end: *end,
                };
                for resolved in self.declared(file, parent(local_class), raw_proto) {
                    let proto_id = bare(&resolved).to_owned();
                    if !roles.contains_key(&proto_id) {
                        continue;
                    }
                    for c in providers
                        .get(&class_id)
                        .cloned()
                        .unwrap_or_else(|| Set::from([class_id.clone()]))
                    {
                        if !self.protocols.contains(&c) {
                            bound_pairs.insert((c.clone(), proto_id.clone()));
                            explicit_witnesses
                                .entry((c.clone(), proto_id.clone()))
                                .or_default()
                                .push(witness.clone());
                            providers.entry(proto_id.clone()).or_default().insert(c);
                        }
                    }
                }
            }
        }

        // 3. Caller-supplied `ProtocolConfig::declared` (cached oracle verdicts),
        // propagated to concrete subclasses.
        for (raw_provider, raw_proto) in &self.protocol_config.declared {
            let (Some(provider_id), Some(proto_id)) = (
                resolve_config_id(self, raw_provider, &mut gaps),
                resolve_config_id(self, raw_proto, &mut gaps),
            ) else {
                continue;
            };
            if !roles.contains_key(&proto_id) {
                continue;
            }
            for c in providers
                .get(&provider_id)
                .cloned()
                .unwrap_or_else(|| Set::from([provider_id.clone()]))
            {
                if !self.protocols.contains(&c) {
                    bound_pairs.insert((c.clone(), proto_id.clone()));
                    explicit_witnesses
                        .entry((c.clone(), proto_id.clone()))
                        .or_default()
                        .push(Witness::Declared);
                    providers.entry(proto_id.clone()).or_default().insert(c);
                }
            }
        }

        // 4. Direct typed hand-overs iterate to a fixed point so multi-hop protocol-to-protocol
        // transfers converge independently of file traversal order.
        loop {
            let mut changed = false;
            for (t, r, _) in direct_transfers {
                if !roles.contains_key(r) {
                    continue;
                }
                for c in providers.get(t).cloned().unwrap_or_default() {
                    if !self.protocols.contains(&c) {
                        changed |= bound_pairs.insert((c.clone(), r.clone()));
                        changed |= providers.entry(r.clone()).or_default().insert(c);
                    }
                }
            }
            if !changed {
                break;
            }
        }

        // 5. Caller-supplied `ProtocolConfig::excluded` (unrelated verdicts), overridden
        // by any explicit binding collected in steps 1–4.
        let mut excluded_pairs = Set::new();
        for (raw_provider, raw_proto) in &self.protocol_config.excluded {
            let (Some(provider_id), Some(proto_id)) = (
                resolve_config_id(self, raw_provider, &mut gaps),
                resolve_config_id(self, raw_proto, &mut gaps),
            ) else {
                continue;
            };
            if !roles.contains_key(&proto_id) {
                continue;
            }
            for c in providers
                .get(&provider_id)
                .cloned()
                .unwrap_or_else(|| Set::from([provider_id.clone()]))
            {
                if !self.protocols.contains(&c)
                    && !bound_pairs.contains(&(c.clone(), proto_id.clone()))
                {
                    excluded_pairs.insert((c, proto_id.clone()));
                }
            }
        }

        // 6. Structural protocol matching: concrete project classes against non-empty named
        // protocols (excluding `@deps/` and files of nominal languages as candidate classes, while still
        // indexing `@deps/` base members inherited by concrete project classes).
        let required_names: Set<&str> = roles
            .values()
            .flat_map(|members| {
                members
                    .iter()
                    .filter(|(_, role)| !role.optional)
                    .map(|((m, _), _)| m.as_str())
            })
            .collect();
        let mut by_member: Map<&str, Set<String>> = Map::new();
        for (id, (path, idx)) in self.defs.iter() {
            if self.files[path].language.is_nominal() {
                continue;
            }
            let u = &self.files[path].facts.units[*idx];
            if u.is_static {
                continue;
            }
            let m = last(id);
            if !required_names.contains(m) {
                continue;
            }
            let owner = self.declaring_type(id);
            if !self.bases.contains_key(owner) {
                continue;
            }
            for class in providers.get(owner).into_iter().flatten() {
                if !self.protocols.contains(class)
                    && self.defs.get(class).is_some_and(|(p, _)| {
                        !p.starts_with("@deps/") && !self.files[p].language.is_nominal()
                    })
                {
                    by_member.entry(m).or_default().insert(class.clone());
                }
            }
        }
        // Index class-level aliases and imports (e.g. `draw = _draw` or `from other import draw`).
        for alias_id in self.aliases.keys() {
            let m = last(alias_id);
            if !required_names.contains(m) {
                continue;
            }
            let owner = parent(alias_id);
            if !self.bases.contains_key(owner) {
                continue;
            }
            let target = self.expand(alias_id);
            if !self.defs.contains_key(&target) {
                continue;
            }
            for class in providers.get(owner).into_iter().flatten() {
                if !self.protocols.contains(class)
                    && self.defs.get(class).is_some_and(|(p, _)| {
                        !p.starts_with("@deps/") && !self.files[p].language.is_nominal()
                    })
                {
                    by_member.entry(m).or_default().insert(class.clone());
                }
            }
        }
        // Also index class/instance attributes so classes satisfying a protocol's
        // `@property` or attribute annotation via `self.<attr>` or a dataclass field match.
        for file in self.files.values() {
            if file.language.is_nominal() {
                continue;
            }
            for key in file.facts.types.keys() {
                let Some((local_owner, attr)) = key.rsplit_once('.') else {
                    continue;
                };
                if !required_names.contains(attr) {
                    continue;
                }
                let owner = join(&file.module, local_owner);
                if !self.bases.contains_key(&owner) {
                    continue;
                }
                for class in providers.get(&owner).into_iter().flatten() {
                    if !self.protocols.contains(class)
                        && self.defs.get(class).is_some_and(|(p, _)| {
                            !p.starts_with("@deps/") && !self.files[p].language.is_nominal()
                        })
                    {
                        by_member.entry(attr).or_default().insert(class.clone());
                    }
                }
            }
        }
        let mut structural_matches = Set::new();
        let mut pending_matches = Set::new();
        for (protocol, members) in roles {
            let required: Vec<&str> = members
                .iter()
                .filter(|(_, role)| !role.optional)
                .map(|((m, _), _)| m.as_str())
                .collect();
            // All-optional interfaces (`interface Hooks { onClose?(): void }`) only take
            // explicit bindings, exclusions, or transfers; never match arbitrary classes.
            if required.is_empty() {
                continue;
            }
            let Some(candidates) = required
                .into_iter()
                .map(|m| by_member.get(m))
                .min_by_key(|set| set.map_or(0, Set::len))
                .flatten()
            else {
                continue;
            };
            for class in candidates {
                if mismatches(self, class, members).is_empty() {
                    let pair = (class.clone(), protocol.clone());
                    structural_matches.insert(pair.clone());
                    if !bound_pairs.contains(&pair) && !excluded_pairs.contains(&pair) {
                        pending_matches.insert(pair);
                        providers
                            .entry(protocol.clone())
                            .or_default()
                            .insert(class.clone());
                    }
                }
            }
        }

        ProtocolAnalysis {
            structural_matches,
            bound_pairs,
            excluded_pairs,
            pending_matches,
            explicit_witnesses,
            gaps,
        }
    }

    /// Format one `(class, protocol)` structural match as JSON for `changes` and `protocol_matches`.
    ///
    /// `methods` lists the protocol members, required or optional, that a `Unit` on `class` or
    /// an ancestor implements. Attribute-only members, and a read-only protocol `@property`
    /// satisfied by a plain attribute, are omitted from `methods`.
    ///
    /// Args:
    /// - `class`: Concrete project class ID.
    /// - `protocol`: Named protocol ID.
    ///
    /// Returns:
    /// JSON object with `provider`, `protocol`, class file location (`path`, `content_hash`,
    /// `start`, `end`), and matched `methods`.
    pub(super) fn protocol_match_json(&self, class: &str, protocol: &str) -> Value {
        let methods: Vec<Value> = self
            .protocol_roles
            .get(protocol)
            .into_iter()
            .flatten()
            .filter_map(|((m, _), role)| {
                if role.attr_only {
                    return None;
                }
                let impl_id = self.corresponding(class, &role.decl_id)?;
                Some(json!({"member": m, "implementation": impl_id, "declaration": role.decl_id}))
            })
            .collect();
        let (path, start, end, hash) = self
            .defs
            .get(class)
            .map(|(p, i)| {
                let f = &self.files[p];
                let u = &f.facts.units[*i];
                (p.as_str(), u.start, u.end, f.hash.as_str())
            })
            .unwrap_or(("", 0, 0, ""));
        json!({
            "provider": class,
            "protocol": protocol,
            "path": path,
            "content_hash": hash,
            "start": start,
            "end": end,
            "methods": methods,
        })
    }

    /// List all pending (unjudged) structural protocol matches, optionally filtered by target unit.
    ///
    /// Args:
    /// - `target`: Optional exact unit ID (class, protocol, implementation method or protocol method).
    ///
    /// Returns:
    /// Pending structural match entries ready for a one-shot LLM oracle check.
    pub fn protocol_matches(&self, target: Option<&str>) -> Vec<Value> {
        self.pending_protocol_matches
            .iter()
            .filter(|(class, protocol)| {
                target.is_none_or(|t| {
                    t == class
                        || t == protocol
                        || self.declaring_type(t) == class
                        || self.declaring_type(t) == protocol
                        || self.member(class, last(t)).as_deref() == Some(t)
                        || self.member(protocol, last(t)).as_deref() == Some(t)
                        || self.protocol_roles.get(protocol).is_some_and(|roles| {
                            roles.values().any(|role| {
                                !role.attr_only
                                    && (role.decl_id == t
                                        || self.corresponding(class, &role.decl_id).as_deref()
                                            == Some(t))
                            })
                        })
                })
            })
            .map(|(c, p)| self.protocol_match_json(c, p))
            .collect()
    }

    /// Compare structural protocol matches between `old` and `self` for [`View::changes`].
    ///
    /// `added_matches` reports every pair present in `self.pending_protocol_matches` that was
    /// not pending in `old` (whether newly matching or no longer bound/excluded). `unmatches`
    /// reports pairs that structurally matched in `old` and no longer match in `self`, only
    /// when the class still exists and the protocol still has a required member in `self`
    /// (deleting either, or making every member optional, is not an unmatch).
    ///
    /// Args:
    /// - `old`: Earlier view of the same checkout.
    ///
    /// Returns:
    /// `(added_matches, unmatches)` JSON vectors for [`View::changes`].
    pub(super) fn protocol_diffs(&self, old: &Self) -> (Vec<Value>, Vec<Value>) {
        let added = self
            .pending_protocol_matches
            .iter()
            .filter(|pair| !old.pending_protocol_matches.contains(*pair))
            .map(|(c, p)| self.protocol_match_json(c, p))
            .collect();
        let unmatches = old
            .structural_matches
            .iter()
            .filter(|(c, p)| {
                !self.structural_matches.contains(&(c.clone(), p.clone()))
                    && self.bases.contains_key(c)
                    && self
                        .protocol_roles
                        .get(p)
                        .is_some_and(|roles| roles.values().any(|r| !r.optional))
            })
            .map(|(c, p)| {
                let members = &self.protocol_roles[p];
                let bad = mismatches(self, c, members);
                let pair = (c.clone(), p.clone());
                json!({
                    "provider": c,
                    "protocol": p,
                    "was_bound": old.bound_pairs.contains(&pair),
                    "was_excluded": old.excluded_pairs.contains(&pair),
                    "mismatched_members": bad,
                })
            })
            .collect();
        (added, unmatches)
    }
}
