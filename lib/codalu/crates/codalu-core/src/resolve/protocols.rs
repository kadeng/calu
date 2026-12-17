//! Match concrete classes structurally against named protocols and apply oracle verdicts.
//!
//! Instead of chasing indirect dataflow patterns across Python or TypeScript,
//! compare each concrete class's methods against every named protocol's required
//! methods and relaxed call signatures (ignoring return-type variance). Explicit
//! bindings (inheritance, inline `# codalu: implements` comments, caller-supplied
//! `declared_bindings`, and direct hand-overs) win over exclusions. Remaining
//! structural matches stay pending so Calu can ask its LLM oracle once per
//! `(class, protocol)` pair.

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

/// Check whether a candidate method satisfies a protocol method's relaxed signature.
/// Missing shapes (overloads or unrecognized wrappers) match permissively so a
/// decorator never hides a real candidate.
///
/// Args:
/// - `view`: Linked snapshot containing both unit declarations.
/// - `decl_id`: Qualified protocol method ID.
/// - `impl_id`: Qualified candidate class method ID.
///
/// Returns:
/// True when both signatures are compatible under relaxed positional and keyword rules.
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

/// Collect the required methods of a protocol that a class lacks or implements incompatibly.
///
/// Args:
/// - `view`: Linked snapshot with class hierarchies and declarations.
/// - `class`: Concrete project class ID.
/// - `protocol`: Named protocol ID.
/// - `members`: Required method names for `protocol`.
///
/// Returns:
/// Sorted names of methods that are missing or have incompatible call signatures.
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

/// Resolve a caller-supplied class or protocol name without failing on stale cache entries.
///
/// Args:
/// - `view`: Snapshot whose definitions to search.
/// - `name`: Qualified ID or unique suffix from `declared_bindings` or `excluded_bindings`.
///
/// Returns:
/// Qualified ID if present and unambiguous in this view, otherwise `None`.
fn resolve_config_id(view: &View, name: &str) -> Option<String> {
    view.target(name).ok()
}

/// Collect structural matches, explicit inline/caller bindings, exclusions and pending pairs.
pub(super) struct ProtocolAnalysis {
    /// All `(class, protocol)` pairs whose method names and relaxed signatures match.
    pub structural_matches: Set<(String, String)>,
    /// Pairs `(class, protocol)` bound by inheritance, inline comments, caller verdicts or direct transfers.
    pub bound_pairs: Set<(String, String)>,
    /// Pairs `(class, protocol)` excluded by caller-supplied `excluded_bindings` (with no explicit binding).
    pub excluded_pairs: Set<(String, String)>,
    /// Structural matches that are neither explicitly bound nor excluded, awaiting one LLM oracle check.
    pub pending_matches: Set<(String, String)>,
    /// Explicit witnesses from caller-supplied `declared_bindings` and inline comments.
    pub explicit_witnesses: Map<(String, String), Vec<Witness>>,
}

impl View {
    /// Analyze all named protocols against concrete project classes in this view.
    ///
    /// Args:
    /// - `roles`: Non-empty required method sets per named protocol.
    /// - `providers`: Inheritance-expanded class sets per type (mutated with bound and pending providers).
    /// - `direct_transfers`: Direct typed hand-over triples `(provider, protocol, witness)`.
    ///
    /// Returns:
    /// Complete structural match sets, explicit bindings, exclusions and pending oracle pairs.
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

        // 2. Inline `# codalu: implements Proto` bindings.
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

        // 3. Caller-supplied `declared_bindings` (from Calu's cached oracle verdicts).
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

        // 4. Direct typed hand-over witnesses (backstop even over excluded_bindings).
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

        // 5. Caller-supplied `excluded_bindings` (unrelated verdicts, overridden by explicit bindings).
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

        // 6. Structural protocol matching: concrete project classes against named protocols with >=1 method.
        // Index concrete project classes by each required protocol method name once so we only
        // inspect classes that actually have at least the protocol's rarest required method.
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

    /// Format one `(class, protocol)` structural match for `changes`, `bindings` or `impact`.
    ///
    /// Args:
    /// - `class`: Concrete project class ID.
    /// - `protocol`: Named protocol ID.
    ///
    /// Returns:
    /// JSON object with provider, protocol, file location and matched method pairs.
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

    /// Compare structural protocol matches between an older view and this view.
    ///
    /// Args:
    /// - `old`: Previous view of the same checkout.
    ///
    /// Returns:
    /// `(added_matches, unmatches)` where `added_matches` are newly pending structural matches
    /// and `unmatches` are classes that matched a protocol in `old` and stopped matching in `self`.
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
