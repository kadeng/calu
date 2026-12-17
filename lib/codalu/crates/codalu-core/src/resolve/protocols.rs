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

use super::{Map, Set, View, Witness, join, last, parent};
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

/// Qualified protocol ID to the method names it requires.
pub(super) type Roles = Map<String, Set<String>>;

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
    if decl.kind != implementation.kind
        && !(decl.kind == "method" && implementation.kind == "function")
    {
        return false;
    }
    match (&decl.call_shape, &implementation.call_shape) {
        (Some(d), Some(i)) => CallShape::matches_protocol(d, i),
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
/// Under PEP 544, a read-only `@property` (`kind == "get"`) on `protocol` is satisfied
/// when `class` or an ancestor records a plain attribute via [`has_attribute`].
///
/// Args:
/// - `view`: Linked snapshot with class hierarchies and declarations.
/// - `class`: Concrete project class ID.
/// - `protocol`: Named protocol ID.
/// - `members`: Required member names for `protocol` (in sorted `BTreeSet` order).
///
/// Returns:
/// Sorted names of required members that are missing or have incompatible kinds/signatures.
pub(super) fn mismatches(
    view: &View,
    class: &str,
    protocol: &str,
    members: &Set<String>,
) -> Vec<String> {
    let mut bad = vec![];
    for m in members {
        let decl_id = view
            .member(protocol, m)
            .unwrap_or_else(|| join(protocol, m));
        let Some(impl_id) = view.member(class, m) else {
            if view.unit(&decl_id).is_some_and(|u| u.kind == "get") && has_attribute(view, class, m)
            {
                continue;
            }
            bad.push(m.clone());
            continue;
        };
        if !method_compatible(view, &decl_id, &impl_id) {
            bad.push(m.clone());
        }
    }
    bad
}

/// Resolve a class or protocol spelling from [`ProtocolConfig`] without failing on stale
/// or ambiguous cached entries (for example, a class renamed or deleted in a newer snapshot).
///
/// Args:
/// - `view`: Snapshot whose definitions to search.
/// - `name`: Qualified ID or unique suffix from [`ProtocolConfig::declared`] or [`ProtocolConfig::excluded`].
///
/// Returns:
/// Qualified ID if present and unambiguous in this view, otherwise `None`.
fn resolve_config_id(view: &View, name: &str) -> Option<String> {
    view.target(name).ok()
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
}

impl View {
    /// Analyze all non-empty named protocols against concrete project classes in this view.
    ///
    /// Applies explicit bindings (inheritance, inline comments, [`ProtocolConfig::declared`],
    /// and direct typed hand-overs) before [`ProtocolConfig::excluded`] so concrete evidence
    /// always overrides an older exclusion, then structurally matches remaining non-`@deps/`,
    /// non-Rust classes (Rust traits are nominal rather than duck-typed). Mutates `providers`
    /// to register all explicitly bound and pending concrete providers under their protocols.
    ///
    /// Args:
    /// - `roles`: Non-empty required member sets per named protocol (empty marker protocols omitted).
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

        // 1. Inheritance bindings (class explicitly lists protocol as a base).
        for protocol in roles.keys() {
            for c in providers.get(protocol).into_iter().flatten() {
                if !self.protocols.contains(c) {
                    bound_pairs.insert((c.clone(), protocol.clone()));
                }
            }
        }

        // 2. Inline `codalu: implements Proto` comments (Python `#` / TypeScript `//`),
        // propagated to concrete subclasses.
        for (path, file) in &self.files {
            if path.starts_with("@deps/") {
                continue;
            }
            for (local_class, raw_proto, start, end) in &file.facts.declared_bindings {
                let class_id = join(&file.module, local_class);
                if !self.bases.contains_key(&class_id) {
                    continue;
                }
                let proto_id = self.resolve(file, parent(local_class), raw_proto);
                if !roles.contains_key(&proto_id) {
                    continue;
                }
                let witness = Witness::Comment {
                    path: path.clone(),
                    start: *start,
                    end: *end,
                };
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

        // 3. Caller-supplied `ProtocolConfig::declared` (cached oracle verdicts),
        // propagated to concrete subclasses.
        for (raw_provider, raw_proto) in &self.protocol_config.declared {
            let (Some(provider_id), Some(proto_id)) = (
                resolve_config_id(self, raw_provider),
                resolve_config_id(self, raw_proto),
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

        // 4. Direct typed hand-overs run before exclusions so static evidence of a value
        // actually reaching a protocol slot overrides a stale exclusion.
        for (t, r, _) in direct_transfers {
            if !roles.contains_key(r) {
                continue;
            }
            for c in providers.get(t).cloned().unwrap_or_default() {
                if !self.protocols.contains(&c) {
                    bound_pairs.insert((c.clone(), r.clone()));
                    providers.entry(r.clone()).or_default().insert(c);
                }
            }
        }

        // 5. Caller-supplied `ProtocolConfig::excluded` (unrelated verdicts), overridden
        // by any explicit binding collected in steps 1–4.
        let mut excluded_pairs = Set::new();
        for (raw_provider, raw_proto) in &self.protocol_config.excluded {
            let (Some(provider_id), Some(proto_id)) = (
                resolve_config_id(self, raw_provider),
                resolve_config_id(self, raw_proto),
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
        // protocols (excluding `@deps/` and `.rs` files, since Rust traits are nominal).
        // Invert by required member name so each protocol only checks classes that have its
        // rarest required member.
        let required_names: Set<&str> = roles
            .values()
            .flat_map(|members| members.iter().map(String::as_str))
            .collect();
        let mut by_member: Map<&str, Set<String>> = Map::new();
        for (id, (path, _)) in self.defs.iter() {
            if path.starts_with("@deps/") || path.ends_with(".rs") {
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
                    && self
                        .defs
                        .get(class)
                        .is_some_and(|(p, _)| !p.starts_with("@deps/") && !p.ends_with(".rs"))
                {
                    by_member.entry(m).or_default().insert(class.clone());
                }
            }
        }
        // Also index class/instance attributes so classes satisfying a protocol's
        // `@property` via `self.<attr>` or a dataclass field enter candidate matching.
        for (path, file) in &self.files {
            if path.starts_with("@deps/") || path.ends_with(".rs") {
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
                        && self
                            .defs
                            .get(class)
                            .is_some_and(|(p, _)| !p.starts_with("@deps/") && !p.ends_with(".rs"))
                    {
                        by_member.entry(attr).or_default().insert(class.clone());
                    }
                }
            }
        }
        let mut structural_matches = Set::new();
        let mut pending_matches = Set::new();
        for (protocol, members) in roles {
            let Some(candidates) = members
                .iter()
                .map(|m| by_member.get(m.as_str()))
                .min_by_key(|set| set.map_or(0, Set::len))
                .flatten()
            else {
                continue;
            };
            for class in candidates {
                if mismatches(self, class, protocol, members).is_empty() {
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
        }
    }

    /// Format one `(class, protocol)` structural match as JSON for `changes` and `protocol_matches`.
    ///
    /// Only required members backed by a `Unit` on `class` appear in `methods`; a read-only
    /// protocol `@property` satisfied by a plain attribute is omitted from `methods`.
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
            .filter_map(|m| {
                let impl_id = self.member(class, m)?;
                let decl_id = self
                    .member(protocol, m)
                    .unwrap_or_else(|| join(protocol, m));
                Some(json!({"member": m, "implementation": impl_id, "declaration": decl_id}))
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
    /// when both the class and the protocol still exist in `self` (deleting either is not an unmatch).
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
                    && self.protocol_roles.contains_key(p)
            })
            .map(|(c, p)| {
                let members = &self.protocol_roles[p];
                let bad = mismatches(self, c, p, members);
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
