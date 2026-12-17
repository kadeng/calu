//! Scan files in review scope for implicit duck typing on untyped or `Any` receivers.
//!
//! Group unresolved member calls (`obj.close()`, `obj.flush()`) and attribute
//! accesses (`obj.status`) by `(owner, receiver)` and by root unannotated `origin`.
//! Cross-reference each observed member set against existing project protocols and
//! concrete classes so an LLM or developer can decide where formalizing a contract
//! (reusing an existing `Protocol`, introducing a new one, or adding a concrete
//! annotation) makes sense.

use super::{Access, File, Map, Set, SiteKind, View, join, last, python_builtin};
use rayon::prelude::*;
use serde_json::{Value, json};

/// Maximum concrete candidate class IDs serialized per duck-type profile.
const MAX_MATCHING_CLASSES: usize = 10;

/// Options controlling [`View::duck_types`].
#[derive(Clone, Debug)]
pub struct DuckTypeOptions<'a> {
    /// Optional checkout-relative file or directory prefix filter.
    pub path: Option<&'a str>,
    /// Include calls and attribute accesses whose member name does not exist in project units.
    pub include_external: bool,
    /// Minimum distinct members observed on a receiver to emit its profile.
    pub min_members: usize,
}

impl Default for DuckTypeOptions<'_> {
    /// Return default scan options covering external members and single-member duck types.
    ///
    /// Returns:
    /// Default options with no path filter, `include_external = true`, and `min_members = 1`.
    fn default() -> Self {
        Self {
            path: None,
            include_external: true,
            min_members: 1,
        }
    }
}

/// Accumulated member uses for one `(owner, receiver)` pair inside a single file.
#[derive(Default)]
struct ProfileAcc {
    path: String,
    owner: String,
    receiver: String,
    called_methods: Map<String, Set<usize>>,
    read_attributes: Set<String>,
    written_attributes: Set<String>,
    origins: Map<(String, String, String, Option<u64>), Value>,
    sites: Vec<Value>,
}

/// Accumulated fan-out statistics for one upstream unannotated origin.
#[derive(Default)]
struct OriginAcc {
    sample: Value,
    profiles: Set<(String, String)>,
    site_count: usize,
    members: Set<String>,
}

/// Check whether a file belongs to a language that supports both implicit duck typing
/// and formal type/protocol annotations (Python and TypeScript). Excludes plain
/// JavaScript (where annotations aren't available) and statically typed languages
/// such as Rust, Kotlin, or Java.
///
/// Args:
/// - `path`: Checkout-relative source path.
///
/// Returns:
/// True for Python (`.py`, `.pyi`) and TypeScript (`.ts`, `.tsx`, `.mts`, `.cts`) files.
fn supports_duck_typing(path: &str) -> bool {
    path.ends_with(".py")
        || path.ends_with(".pyi")
        || path.ends_with(".ts")
        || path.ends_with(".tsx")
        || path.ends_with(".mts")
        || path.ends_with(".cts")
}

/// Check whether a path matches an optional file or directory prefix filter.
///
/// Args:
/// - `path`: Checkout-relative file path.
/// - `filter`: Optional normalized file path or directory prefix.
///
/// Returns:
/// True when no filter is supplied or `path` equals or lies inside `filter`.
fn matches_path_filter(path: &str, filter: Option<&str>) -> bool {
    let Some(prefix) = filter.map(|p| p.trim_end_matches('/')) else {
        return true;
    };
    if prefix.is_empty() || prefix == "." {
        return true;
    }
    path == prefix
        || path
            .strip_prefix(prefix)
            .is_some_and(|rest| rest.starts_with('/'))
}

/// Identify top/untyped spellings that indicate an unformalized receiver contract.
///
/// Args:
/// - `ty`: Resolved type spelling from `View::evidence`.
///
/// Returns:
/// True for unknown, `Any`, `any`, `unknown`, or Python `object` top types.
fn is_untyped_or_top(ty: &str) -> bool {
    matches!(
        ty,
        "?" | "Any"
            | "typing.Any"
            | "typing_extensions.Any"
            | "any"
            | "unknown"
            | "object"
            | "builtins.object"
    )
}

/// Identify built-in JavaScript/TypeScript global namespaces that are not duck-typed values.
///
/// Args:
/// - `name`: Root identifier of a receiver expression.
///
/// Returns:
/// True for standard global objects such as `console`, `Math`, `Object`, or `process`.
fn is_js_global(name: &str) -> bool {
    matches!(
        name,
        "console"
            | "Math"
            | "Object"
            | "Array"
            | "JSON"
            | "Promise"
            | "Number"
            | "String"
            | "Boolean"
            | "Date"
            | "RegExp"
            | "Reflect"
            | "Proxy"
            | "window"
            | "document"
            | "globalThis"
            | "process"
            | "Buffer"
            | "Error"
            | "TypeError"
            | "RangeError"
            | "Map"
            | "Set"
            | "WeakMap"
            | "WeakSet"
            | "Symbol"
            | "URL"
            | "URLSearchParams"
            | "Intl"
            | "AbortController"
            | "Uint8Array"
            | "BigInt"
    )
}

/// Identify Python built-in globals or special receivers that should not be flagged as duck-typed.
///
/// Args:
/// - `name`: Root identifier of a receiver expression.
///
/// Returns:
/// True for `super`, `super()`, `cls`, or Python built-in type constructors.
fn is_python_global(name: &str) -> bool {
    matches!(name, "super" | "super()" | "cls" | "type") || python_builtin(name)
}

/// Check whether a receiver expression starts with a literal or collection syntax
/// rather than a variable, parameter, or attribute chain.
///
/// Args:
/// - `expr`: Receiver expression before the member dot.
///
/// Returns:
/// True for string, numeric, list, dict, or parenthesized literal receivers.
fn is_literal_receiver(expr: &str) -> bool {
    let trimmed = expr.trim();
    trimmed.is_empty()
        || trimmed.starts_with(['"', '\'', '`', '[', '{', '('])
        || trimmed.starts_with(|c: char| c.is_ascii_digit())
}

/// Check whether `x` denotes an imported module or global namespace rather than a bound value.
///
/// Args:
/// - `view`: Snapshot for module and binding lookup.
/// - `file`: File containing the site.
/// - `scope`: Lexical scope of the site.
/// - `path`: Checkout-relative path of `file`.
/// - `x`: Receiver expression before the member dot.
///
/// Returns:
/// True when `x` is a known module, imported namespace, or language global rather than a local value.
fn is_namespace_or_global(view: &View, file: &File, scope: &str, path: &str, x: &str) -> bool {
    if is_literal_receiver(x) {
        return true;
    }
    let root = x.split(['.', '(']).next().unwrap_or(x).trim();
    if root.is_empty() {
        return true;
    }
    if view.binding(file, scope, root).is_some() {
        return false;
    }
    let py = path.ends_with(".py") || path.ends_with(".pyi");
    if py && is_python_global(root) || !py && is_js_global(root) {
        return true;
    }
    // An unshadowed import such as `import json` or `import os` is a module/external namespace.
    if file.facts.imports.contains_key(root) || file.facts.imports.contains_key(&join(scope, root))
    {
        return true;
    }
    let resolved = view.resolve(file, scope, x);
    if view.defs.contains_key(&resolved) || view.files.values().any(|f| f.module == resolved) {
        return true;
    }
    false
}

/// Precomputed inverted member indexes for fast protocol and class candidate matching.
struct CandidateIndex {
    protocol_methods: Map<String, Set<String>>,
    protocol_attrs: Map<String, Set<String>>,
    class_methods: Map<String, Set<String>>,
    class_attrs: Map<String, Set<String>>,
}

impl CandidateIndex {
    /// Build inverted member-to-protocol and member-to-class maps from the view's type tables.
    ///
    /// Args:
    /// - `view`: Linked snapshot supplying `bases`, `protocols`, `defs`, and attribute bindings.
    ///
    /// Returns:
    /// Candidate lookup index covering all project protocols and concrete classes.
    fn build(view: &View) -> Self {
        let mut protocol_methods: Map<String, Set<String>> = Map::new();
        let mut protocol_attrs: Map<String, Set<String>> = Map::new();
        let mut class_methods: Map<String, Set<String>> = Map::new();
        let mut class_attrs: Map<String, Set<String>> = Map::new();

        // Collect all defined members (methods/functions and getters) and attribute bindings per class.
        let mut direct_methods: Map<String, Set<String>> = Map::new();
        let mut direct_attrs: Map<String, Set<String>> = Map::new();
        for (id, (path, idx)) in view.defs.iter() {
            let class = view.declaring_type(id);
            if !view.bases.contains_key(class) {
                continue;
            }
            let u = &view.files[path].facts.units[*idx];
            let m = last(id);
            if matches!(m, "__init__" | "__new__" | "constructor") {
                continue;
            }
            if matches!(u.kind, "method" | "function") {
                direct_methods
                    .entry(class.to_owned())
                    .or_default()
                    .insert(m.to_owned());
                direct_attrs
                    .entry(class.to_owned())
                    .or_default()
                    .insert(m.to_owned());
            } else if matches!(u.kind, "get" | "set") {
                direct_attrs
                    .entry(class.to_owned())
                    .or_default()
                    .insert(m.to_owned());
            }
        }
        for (class, (path, idx)) in view.defs.iter() {
            if !view.bases.contains_key(class) {
                continue;
            }
            let facts = &view.files[path].facts;
            let local = &facts.units[*idx].name;
            let prefix = format!("{local}.");
            for key in facts
                .types
                .range(prefix.clone()..)
                .map(|(k, _)| k)
                .take_while(|k| k.starts_with(&prefix))
            {
                let rest = &key[prefix.len()..];
                if !rest.contains('.') && !rest.is_empty() {
                    direct_attrs
                        .entry(class.clone())
                        .or_default()
                        .insert(rest.to_owned());
                }
            }
        }

        for class in view.bases.keys() {
            if view
                .defs
                .get(class)
                .is_some_and(|(p, _)| p.starts_with("@deps/"))
            {
                continue;
            }
            let is_proto = view.protocols.contains(class);
            let mut methods = Set::new();
            let mut attrs = Set::new();
            for anc in view.ancestors(class).iter() {
                if let Some(ms) = direct_methods.get(anc) {
                    methods.extend(ms.iter().cloned());
                }
                if let Some(as_) = direct_attrs.get(anc) {
                    attrs.extend(as_.iter().cloned());
                }
            }
            let (m_map, a_map) = if is_proto {
                (&mut protocol_methods, &mut protocol_attrs)
            } else {
                (&mut class_methods, &mut class_attrs)
            };
            for m in methods {
                m_map.entry(m).or_default().insert(class.clone());
            }
            for a in attrs {
                a_map.entry(a).or_default().insert(class.clone());
            }
        }

        Self {
            protocol_methods,
            protocol_attrs,
            class_methods,
            class_attrs,
        }
    }

    /// Find every protocol or concrete class that supplies all observed methods and attributes.
    ///
    /// Args:
    /// - `methods`: Method names called on the duck-typed receiver.
    /// - `attrs`: Attribute names read or written on the duck-typed receiver.
    /// - `protocols`: True to query named protocols, false to query concrete classes.
    ///
    /// Returns:
    /// Sorted list of matching qualified type IDs.
    fn matching(
        &self,
        methods: &Map<String, Set<usize>>,
        attrs: &Set<String>,
        protocols: bool,
    ) -> Vec<String> {
        let (m_map, a_map) = if protocols {
            (&self.protocol_methods, &self.protocol_attrs)
        } else {
            (&self.class_methods, &self.class_attrs)
        };
        let mut sets: Vec<&Set<String>> = Vec::with_capacity(methods.len() + attrs.len());
        for m in methods.keys() {
            let Some(s) = m_map.get(m) else {
                return vec![];
            };
            sets.push(s);
        }
        for a in attrs {
            let Some(s) = a_map.get(a) else {
                return vec![];
            };
            sets.push(s);
        }
        if sets.is_empty() {
            return vec![];
        }
        sets.sort_by_key(|s| s.len());
        let first = sets[0];
        first
            .iter()
            .filter(|cand| sets[1..].iter().all(|other| other.contains(*cand)))
            .cloned()
            .collect()
    }
}

impl View {
    /// Scan files in review scope for implicit duck typing on untyped, `Any`, or
    /// factory-derived receivers. Group observed member uses by `(owner, receiver)`
    /// and rank upstream unannotated origins by fan-out so an LLM can introduce
    /// formal `Protocol`s or type annotations where they matter most.
    ///
    /// Args:
    /// - `options`: Optional path prefix, external-member inclusion flag, and minimum member count.
    ///
    /// Returns:
    /// JSON object with `profiles` (grouped duck-typed receivers with protocol/class candidates)
    /// and `origins` (high-leverage unannotated parameters and factories ranked by fan-out).
    pub fn duck_types(&self, options: &DuckTypeOptions<'_>) -> Value {
        let project_members: Option<Set<&str>> = (!options.include_external).then(|| {
            self.defs
                .iter()
                .filter(|(_, (path, _))| !path.starts_with("@deps/"))
                .map(|(name, _)| last(name))
                .collect()
        });
        let index = CandidateIndex::build(self);
        let eligible_files: Vec<(&String, &std::sync::Arc<File>)> = self
            .files
            .iter()
            .filter(|(path, f)| {
                f.review
                    && !path.starts_with("@deps/")
                    && supports_duck_typing(path)
                    && matches_path_filter(path, options.path)
            })
            .collect();

        let per_file: Vec<Map<(String, String, String), ProfileAcc>> = eligible_files
            .par_iter()
            .map(|(path, f)| {
                let mut local: Map<(String, String, String), ProfileAcc> = Map::new();
                let mut receiver_cache: Map<(String, String), Option<super::types::Evidence>> =
                    Map::new();
                for s in &f.facts.sites {
                    if !matches!(s.kind, SiteKind::Call | SiteKind::Read | SiteKind::Write)
                        || s.access == Access::Path
                    {
                        continue;
                    }
                    let Some((x, m)) = s.expr.rsplit_once('.') else {
                        continue;
                    };
                    if m.is_empty() || m.starts_with("__") && m.ends_with("__") {
                        continue;
                    }
                    if let Some(ref known) = project_members
                        && !known.contains(m)
                    {
                        continue;
                    }
                    if self.defs.contains_key(&self.direct(path, f, s)) {
                        continue;
                    }
                    let scope = f.facts.scope_name(s.scope);
                    let cache_key = (scope.to_owned(), x.to_owned());
                    let cached = receiver_cache.entry(cache_key).or_insert_with(|| {
                        if is_namespace_or_global(self, f, scope, path, x) {
                            return None;
                        }
                        let evidence = self.evidence(f, scope, x);
                        let untyped = evidence.types.is_empty()
                            || evidence.types.iter().any(|k| is_untyped_or_top(k));
                        if !untyped {
                            return None;
                        }
                        // Skip values whose only uncertainty is an unindexed external callable
                        // (e.g. `conn = sqlite3.connect(...)`) rather than missing project annotations.
                        if !evidence.origins.is_empty()
                            && evidence.origins.iter().all(|o| {
                                o["cause"].as_str() == Some("missing callable declaration")
                            })
                        {
                            return None;
                        }
                        // When no project origin explained the unknown type (for example
                        // `conn = sqlite3.connect(...)` from an unindexed third-party library),
                        // keep the receiver only if its own binding is an explicit top/untyped
                        // annotation such as `x: object`.
                        if evidence.origins.is_empty() {
                            let explicit_top = self
                                .binding(f, scope, x)
                                .is_some_and(|(_, vals)| vals.iter().any(|v| is_untyped_or_top(v)));
                            if !explicit_top {
                                return None;
                            }
                        }
                        Some(evidence)
                    });
                    let Some(evidence) = cached else {
                        continue;
                    };
                    let owner = join(&f.module, &f.facts.units[s.owner].name);
                    let key = ((*path).clone(), owner.clone(), x.to_owned());
                    let acc = local.entry(key).or_insert_with(|| ProfileAcc {
                        path: (*path).clone(),
                        owner: owner.clone(),
                        receiver: x.to_owned(),
                        ..ProfileAcc::default()
                    });
                    match s.kind {
                        SiteKind::Call => {
                            acc.called_methods
                                .entry(m.to_owned())
                                .or_default()
                                .insert(s.args.len());
                        }
                        SiteKind::Read => {
                            acc.read_attributes.insert(m.to_owned());
                        }
                        SiteKind::Write => {
                            acc.written_attributes.insert(m.to_owned());
                        }
                        _ => {}
                    }
                    for origin in &evidence.origins {
                        let okey = (
                            origin["path"].as_str().unwrap_or("").to_owned(),
                            origin["name"].as_str().unwrap_or("").to_owned(),
                            origin["cause"].as_str().unwrap_or("").to_owned(),
                            origin["start"].as_u64(),
                        );
                        acc.origins.entry(okey).or_insert_with(|| origin.clone());
                    }
                    let mut loc = self.location(path, s);
                    loc["kind"] = json!(s.kind);
                    loc["expression"] = json!(s.expr);
                    acc.sites.push(loc);
                }
                local
            })
            .collect();
        let mut profiles: Map<(String, String, String), ProfileAcc> = Map::new();
        for local in per_file {
            profiles.extend(local);
        }

        let mut origin_totals: Map<(String, String, String, Option<u64>), OriginAcc> = Map::new();
        let mut rows: Vec<(usize, usize, String, String, String, Value)> = Vec::new();
        let min_members = options.min_members.max(1);

        for acc in profiles.into_values() {
            let mut all_attrs = acc.read_attributes.clone();
            all_attrs.extend(acc.written_attributes.iter().cloned());
            // Remove names that were called as methods from attribute sets so `obj.close`
            // (referenced and called) isn't double-counted.
            for m in acc.called_methods.keys() {
                all_attrs.remove(m);
            }
            let mut all_members: Set<String> = acc.called_methods.keys().cloned().collect();
            all_members.extend(all_attrs.iter().cloned());
            if all_members.len() < min_members {
                continue;
            }
            for (okey, origin) in &acc.origins {
                let entry = origin_totals
                    .entry(okey.clone())
                    .or_insert_with(|| OriginAcc {
                        sample: origin.clone(),
                        ..OriginAcc::default()
                    });
                entry
                    .profiles
                    .insert((acc.owner.clone(), acc.receiver.clone()));
                entry.site_count += acc.sites.len();
                entry.members.extend(all_members.iter().cloned());
            }
            let matching_protocols = index.matching(&acc.called_methods, &all_attrs, true);
            let all_classes = index.matching(&acc.called_methods, &all_attrs, false);
            let matching_class_count = all_classes.len();
            let matching_classes: Vec<String> =
                all_classes.into_iter().take(MAX_MATCHING_CLASSES).collect();
            let called_methods: Vec<Value> = acc
                .called_methods
                .iter()
                .map(|(name, arities)| {
                    json!({
                        "name": name,
                        "arities": arities.iter().copied().collect::<Vec<_>>(),
                    })
                })
                .collect();
            let read_attributes: Vec<String> = acc
                .read_attributes
                .into_iter()
                .filter(|a| !acc.called_methods.contains_key(a))
                .collect();
            let written_attributes: Vec<String> = acc
                .written_attributes
                .into_iter()
                .filter(|a| !acc.called_methods.contains_key(a))
                .collect();
            let origins: Vec<Value> = acc.origins.into_values().collect();
            let member_count = all_members.len();
            let site_count = acc.sites.len();
            let row = json!({
                "path": acc.path,
                "owner": acc.owner,
                "receiver": acc.receiver,
                "called_methods": called_methods,
                "read_attributes": read_attributes,
                "written_attributes": written_attributes,
                "origins": origins,
                "matching_protocols": matching_protocols,
                "matching_classes": matching_classes,
                "matching_class_count": matching_class_count,
                "sites": acc.sites,
            });
            rows.push((
                member_count,
                site_count,
                acc.path,
                acc.owner,
                acc.receiver,
                row,
            ));
        }

        rows.sort_by(|a, b| {
            b.0.cmp(&a.0)
                .then_with(|| b.1.cmp(&a.1))
                .then_with(|| a.2.cmp(&b.2))
                .then_with(|| a.3.cmp(&b.3))
                .then_with(|| a.4.cmp(&b.4))
        });

        let mut origin_rows: Vec<(usize, usize, String, String, Value)> = origin_totals
            .into_iter()
            .map(|((path, name, _, _), acc)| {
                let mut row = acc.sample;
                row["profile_count"] = json!(acc.profiles.len());
                row["site_count"] = json!(acc.site_count);
                row["members"] = json!(acc.members.into_iter().collect::<Vec<_>>());
                (acc.site_count, acc.profiles.len(), path, name, row)
            })
            .collect();
        origin_rows.sort_by(|a, b| {
            b.0.cmp(&a.0)
                .then_with(|| b.1.cmp(&a.1))
                .then_with(|| a.2.cmp(&b.2))
                .then_with(|| a.3.cmp(&b.3))
        });

        json!({
            "profiles": rows.into_iter().map(|r| r.5).collect::<Vec<_>>(),
            "origins": origin_rows.into_iter().map(|r| r.4).collect::<Vec<_>>(),
        })
    }
}
