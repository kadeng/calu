//! Scan files in review scope for implicit duck typing on untyped or top-typed receivers.
//!
//! Collects unresolved member calls (`obj.close()`) and attribute reads/writes (`obj.status`)
//! on receivers typed as unknown, `Any`, `unknown`, or `object`, skipping dunder attributes,
//! explicit paths, literals, module/global namespaces, and receivers whose missing type is not
//! traced to a project declaration ([`View::duck_types`]). Groups uses by `(path, owner,
//! receiver)` and aggregates upstream unannotated origins by fan-out, then cross-references
//! each receiver's observed member set against project protocols and concrete classes so an
//! engineer or agent can see where formalizing a `Protocol` or type annotation helps most.

use super::{Access, File, Map, Set, SiteKind, View, join, last, parent, python_builtin, types};
use crate::{CallShape, Language};
use rayon::prelude::*;
use serde_json::{Value, json};

/// Maximum concrete candidate class IDs serialized per duck-type profile.
const MAX_MATCHING_CLASSES: usize = 10;

/// Options controlling [`View::duck_types`].
#[derive(Clone, Debug)]
pub struct DuckTypeOptions<'a> {
    /// Optional checkout-relative file or directory prefix filter.
    pub path: Option<&'a str>,
    /// Include calls and attribute accesses whose member name no project class declares as a
    /// method, accessor or attribute (the name of a top-level function does not count as declared).
    pub include_external: bool,
    /// Minimum distinct members observed on a receiver to emit its profile (clamped to at least 1).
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

/// Observed call signature details at one member call site for arity filtering.
#[derive(Clone, Debug)]
struct ObservedCall {
    /// Total argument count (`s.args.len()`).
    total: usize,
    /// Number of positional arguments (not standalone `k=v` kwargs).
    pos: usize,
    /// Keyword argument names passed explicitly.
    kw_names: Vec<String>,
    /// True if `*args` or `**kwargs` spread appears, disabling strict upper-bound checks.
    has_spread: bool,
}

/// Declared signature shape or `(min, max)` arity bound recorded for one candidate method.
type MemberShape = (Option<CallShape>, Option<(u32, u32)>);

/// Accumulated member uses for one `(path, owner, receiver)` key inside a single file.
#[derive(Default)]
struct ProfileAcc {
    /// Checkout-relative path of the file containing the sites.
    path: String,
    /// Qualified ID of the enclosing review unit.
    owner: String,
    /// Receiver expression before the member dot.
    receiver: String,
    /// Called method name to the distinct argument counts observed.
    called_methods: Map<String, Set<usize>>,
    /// Detailed call argument shapes per method name for arity compatibility filtering.
    observed_calls: Map<String, Vec<ObservedCall>>,
    /// Attribute names read on this receiver (before filtering out called methods).
    read_attributes: Set<String>,
    /// Attribute names written on this receiver (before filtering out called methods).
    written_attributes: Set<String>,
    /// Deduplicated upstream origins keyed by `(path, name, cause, start)`.
    origins: Map<(String, String, String, Option<u64>), Value>,
    /// Formatted site locations belonging to this profile.
    sites: Vec<Value>,
}

/// Accumulated fan-out statistics for one upstream unannotated origin.
#[derive(Default)]
struct OriginAcc {
    /// Representative origin JSON object to augment with fan-out counts.
    sample: Value,
    /// Distinct `(owner, receiver)` profiles affected by this origin.
    profiles: Set<(String, String)>,
    /// Total member-access sites across all affected profiles.
    site_count: usize,
    /// Union of all member names observed across affected profiles.
    members: Set<String>,
}

/// Check whether a file belongs to a language that supports both implicit duck typing
/// and formal type/protocol annotations (Python and TypeScript). Excludes plain
/// JavaScript (where annotations aren't available) and statically typed languages
/// such as Rust, Kotlin, or Java.
///
/// Args:
/// - `file`: Indexed file to test.
///
/// Returns:
/// True for Python (`.py`, `.pyi`) and TypeScript (`.ts`, `.tsx`, `.mts`, `.cts`) files.
fn supports_duck_typing(file: &File) -> bool {
    matches!(file.language, Language::Python | Language::TypeScript)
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
    types::is_top_scalar(ty)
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
/// True for `super`, `super()`, `cls`, `type`, or Python built-in type constructors.
fn is_python_global(name: &str) -> bool {
    matches!(name, "super" | "super()" | "cls" | "type") || python_builtin(name)
}

/// Check whether a receiver expression is empty or begins with literal/collection syntax
/// rather than a variable, parameter, or attribute chain.
///
/// Args:
/// - `expr`: Receiver expression before the member dot.
///
/// Returns:
/// True when `expr` is empty or whitespace, or starts with a quote, a digit, `[`, `{` or `(`.
/// This includes a longer expression that only begins that way, such as `[a, b][0]`.
fn is_literal_receiver(expr: &str) -> bool {
    let trimmed = expr.trim();
    trimmed.is_empty()
        || trimmed.starts_with(['"', '\'', '`', '[', '{', '('])
        || trimmed.starts_with(|c: char| c.is_ascii_digit())
}

/// Check whether `x` denotes a literal, imported module, or global namespace rather than a bound value.
///
/// If `root` has a local binding in `file`, returns `false` immediately so a local variable
/// shadowing a built-in or import (e.g. `json = ...` or `str = ...`) is still treated as a value.
///
/// Args:
/// - `view`: Snapshot for module and binding lookup.
/// - `file`: File containing the site.
/// - `scope`: Lexical scope of the site.
/// - `x`: Receiver expression before the member dot.
///
/// Returns:
/// True when `x` is a literal, known module/definition, unshadowed import, or language global.
fn is_namespace_or_global(view: &View, file: &File, scope: &str, x: &str) -> bool {
    if is_literal_receiver(x) {
        return true;
    }
    if x.contains('(') || x.contains('[') {
        return false;
    }
    let root = x.split('.').next().unwrap_or(x).trim();
    if root.is_empty() {
        return true;
    }
    if view.binding(file, scope, root).is_some() {
        return false;
    }
    let py = file.language.is_python();
    if py && is_python_global(root) || !py && is_js_global(root) {
        return true;
    }
    let resolved = view.resolve(file, scope, x);
    if view.defs.contains_key(&resolved) || view.files.values().any(|f| f.module == resolved) {
        return true;
    }
    let root_resolved = view.resolve(file, scope, root);
    if let Some((decl_path, idx)) = view.defs.get(parent(&root_resolved)) {
        let decl_file = &view.files[decl_path];
        let decl_scope = &decl_file.facts.units[*idx].name;
        if decl_file
            .facts
            .types
            .contains_key(&join(decl_scope, last(&root_resolved)))
        {
            return false;
        }
    }
    // Any remaining unshadowed import (`import json`, `import os`, `sensor.os`) is a module
    // or external namespace rather than a duck-typed project value.
    if file.facts.imports.contains_key(root) || file.facts.imports.contains_key(&join(scope, root))
    {
        return true;
    }
    false
}

/// Precomputed inverted member indexes for intersecting observed member sets against
/// project protocols and concrete classes.
struct CandidateIndex {
    /// Method name to project protocols that declare or inherit it.
    protocol_methods: Map<String, Set<String>>,
    /// Attribute or method name to project protocols that declare or inherit it.
    protocol_attrs: Map<String, Set<String>>,
    /// Method name to concrete project classes that define or inherit it.
    class_methods: Map<String, Set<String>>,
    /// Attribute or method name to concrete project classes that define or inherit it.
    class_attrs: Map<String, Set<String>>,
    /// `(type_id, method_name)` to declared signatures/arities: those of the overloads if there
    /// are any, without the implementation's own, else the unit's.
    method_shapes: Map<(String, String), Vec<MemberShape>>,
}

/// Check whether an observed call site fits at least one signature of a candidate method.
///
/// Args:
/// - `shapes`: Candidate method signatures/arities (empty if unknown).
/// - `call`: Observed argument count, keyword names, and spread flag at the call site.
///
/// Returns:
/// True unless every recorded signature rejects the call's arity or keyword arguments.
fn call_fits_method(shapes: &[MemberShape], call: &ObservedCall) -> bool {
    if call.has_spread || shapes.is_empty() {
        return true;
    }
    shapes.iter().any(|(shape_opt, bound_opt)| {
        if let Some(shape) = shape_opt {
            if let Some(max_pos) = shape.max_pos
                && call.pos as u32 > max_pos
            {
                return false;
            }
            if !shape.has_kwargs && call.kw_names.iter().any(|kw| !shape.kw_names.contains(kw)) {
                return false;
            }
            let extra_pos = call
                .kw_names
                .iter()
                .filter(|kw| shape.kw_names.contains(kw) && !shape.kw_only_names.contains(kw))
                .count();
            if ((call.pos + extra_pos) as u32) < shape.min_pos {
                return false;
            }
            shape
                .required_kw
                .iter()
                .all(|req| call.kw_names.contains(req))
        } else if let Some((min, max)) = bound_opt {
            (*min..=*max).contains(&(call.total as u32))
        } else {
            true
        }
    })
}

impl CandidateIndex {
    /// Build inverted member-to-protocol and member-to-class maps from the view's type tables.
    ///
    /// Excludes `@deps/` types, constructors (`__init__`, `__new__`, `constructor`), and static
    /// methods and accessors that instances cannot use (`Unit::is_static`).
    /// Methods and functions are indexed under both methods and attributes (since a method
    /// can also be read as an attribute), while `get`/`set` accessors and class-level entries
    /// in `Facts::types` are indexed as attributes. Inherited members are expanded via `ancestors`.
    ///
    /// Args:
    /// - `view`: Linked snapshot supplying `bases`, `protocols`, `defs`, and attribute bindings.
    ///
    /// Returns:
    /// Candidate lookup index covering all non-dependency project protocols and concrete classes.
    fn build(view: &View) -> Self {
        let mut protocol_methods: Map<String, Set<String>> = Map::new();
        let mut protocol_attrs: Map<String, Set<String>> = Map::new();
        let mut class_methods: Map<String, Set<String>> = Map::new();
        let mut class_attrs: Map<String, Set<String>> = Map::new();
        let mut direct_shapes: Map<(String, String), Vec<MemberShape>> = Map::new();
        let mut method_shapes: Map<(String, String), Vec<MemberShape>> = Map::new();

        // Collect all defined members (methods/functions and getters) and attribute bindings per class.
        let mut direct_methods: Map<String, Set<String>> = Map::new();
        let mut direct_attrs: Map<String, Set<String>> = Map::new();
        for (id, (path, idx)) in view.defs.iter() {
            let class = view.declaring_type(id);
            if !view.bases.contains_key(class) {
                continue;
            }
            let u = &view.files[path].facts.units[*idx];
            if u.is_static {
                continue;
            }
            let m = last(id);
            if matches!(m, "__init__" | "__new__" | "constructor") {
                continue;
            }
            let kind = view.unit_kind(id).unwrap_or(u.kind);
            if matches!(kind, "method" | "function") {
                direct_methods
                    .entry(class.to_owned())
                    .or_default()
                    .insert(m.to_owned());
                direct_attrs
                    .entry(class.to_owned())
                    .or_default()
                    .insert(m.to_owned());
                let entry = direct_shapes
                    .entry((class.to_owned(), m.to_owned()))
                    .or_default();
                if u.overloads.is_empty() {
                    entry.push((u.call_shape.clone(), u.bound_arity));
                } else {
                    for o in &u.overloads {
                        entry.push((o.call_shape.clone(), o.bound_arity));
                    }
                    if u.overload {
                        entry.push((u.call_shape.clone(), u.bound_arity));
                    }
                }
            } else if matches!(kind, "get" | "set") {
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
                    for m in ms {
                        if methods.insert(m.clone())
                            && let Some(shapes) = direct_shapes.get(&(anc.clone(), m.clone()))
                        {
                            method_shapes.insert((class.clone(), m.clone()), shapes.clone());
                        }
                    }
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
            method_shapes,
        }
    }

    /// Find every protocol or concrete class that supplies all observed methods (with compatible
    /// call arities) and attributes.
    ///
    /// Args:
    /// - `methods`: Detailed calls per method name observed on the duck-typed receiver.
    /// - `attrs`: Attribute names read or written on the duck-typed receiver.
    /// - `protocols`: True to query named protocols, false to query concrete classes.
    ///
    /// Returns:
    /// Sorted list of matching qualified type IDs.
    fn matching(
        &self,
        methods: &Map<String, Vec<ObservedCall>>,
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
            .filter(|cand| {
                sets[1..].iter().all(|other| other.contains(*cand))
                    && methods.iter().all(|(m, calls)| {
                        self.method_shapes
                            .get(&((*cand).clone(), m.clone()))
                            .is_none_or(|shapes| {
                                calls.iter().all(|call| call_fits_method(shapes, call))
                            })
                    })
            })
            .cloned()
            .collect()
    }
}

impl View {
    /// Scan review-scope Python and TypeScript files (in parallel via Rayon) for implicit
    /// duck typing on untyped, `Any`, `unknown`, `object`, or factory-derived receivers.
    ///
    /// Groups unresolved `Call`, `Read`, and `Write` member accesses (excluding dunder names,
    /// `Access::Path`, direct definitions, literals, and namespaces/globals) by
    /// `(path, owner, receiver)` and aggregates upstream unannotated origins by fan-out.
    /// Also leaves out a receiver whose type is unknown only because it comes from a callable
    /// without an indexed declaration (`conn = sqlite3.connect(...)`), and a receiver without any
    /// recorded origin (such as `a or b`), unless its own binding is annotated with a top type
    /// such as `object`.
    /// Names both called and read/written on the same receiver appear only under
    /// `called_methods`. Each profile truncates `matching_classes` to `MAX_MATCHING_CLASSES`
    /// while reporting the full `matching_class_count`.
    ///
    /// Profiles are sorted by descending `(member_count, site_count)` then `(path, owner,
    /// receiver)`; origins are sorted by descending `(site_count, profile_count)` then `(path, name)`.
    ///
    /// Args:
    /// - `options`: Path prefix filter, external-member inclusion flag, and minimum member count.
    ///
    /// Returns:
    /// JSON object with `profiles` (grouped duck-typed receivers with protocol/class candidates)
    /// and `origins` (high-leverage unannotated parameters and factories ranked by fan-out).
    pub fn duck_types(&self, options: &DuckTypeOptions<'_>) -> Value {
        let project_members: Option<Set<&str>> = (!options.include_external).then(|| {
            let mut known: Set<&str> = self
                .defs
                .iter()
                .filter(|(id, (path, _))| {
                    !path.starts_with("@deps/") && self.bases.contains_key(self.declaring_type(id))
                })
                .map(|(name, _)| last(name))
                .collect();
            for alias_id in self.aliases.keys() {
                if self.bases.contains_key(parent(alias_id)) {
                    known.insert(last(alias_id));
                }
            }
            for (path, file) in &self.files {
                if path.starts_with("@deps/") {
                    continue;
                }
                for key in file.facts.types.keys() {
                    if let Some((owner_local, attr)) = key.rsplit_once('.')
                        && !attr.is_empty()
                        && self.bases.contains_key(&join(&file.module, owner_local))
                    {
                        known.insert(attr);
                    }
                }
            }
            known
        });
        let index = CandidateIndex::build(self);
        let eligible_files: Vec<(&String, &std::sync::Arc<File>)> = self
            .files
            .iter()
            .filter(|(path, f)| {
                f.review
                    && !path.starts_with("@deps/")
                    && supports_duck_typing(f)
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
                    // Skip dunder attributes (`__class__`, `__dict__`, etc.) — they reflect
                    // Python runtime plumbing rather than domain duck-typed contracts.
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
                        if is_namespace_or_global(self, f, scope, x) {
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
                        // When `evidence` recorded no project origin at all (for example an
                        // unsupported expression or unindexed third-party value), keep the
                        // receiver only if its own binding carries an explicit top/untyped
                        // annotation such as `x: object` (which `types.rs` treats as a valid
                        // annotation rather than emitting a missing-annotation origin).
                        if evidence.origins.is_empty() {
                            let explicit_top =
                                self.binding(f, scope, x).is_some_and(|(key, vals)| {
                                    vals.iter().any(|v| {
                                        is_untyped_or_top(v)
                                            || (!v.starts_with('=')
                                                && self
                                                    .declared(f, parent(key), v)
                                                    .iter()
                                                    .any(|t| is_untyped_or_top(t)))
                                    })
                                });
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
                            let mut pos = 0_usize;
                            let mut kw_names = Vec::new();
                            let mut has_spread = false;
                            for arg in &s.args {
                                match super::calls::parse_call_arg(f.language, arg) {
                                    super::calls::ParsedArg::Spread(_) => has_spread = true,
                                    super::calls::ParsedArg::Keyword(kw, _) => {
                                        kw_names.push(kw.to_owned());
                                    }
                                    super::calls::ParsedArg::Positional(_) => pos += 1,
                                }
                            }
                            acc.observed_calls.entry(m.to_owned()).or_default().push(
                                ObservedCall {
                                    total: s.args.len(),
                                    pos,
                                    kw_names,
                                    has_spread,
                                },
                            );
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
            let matching_protocols = index.matching(&acc.observed_calls, &all_attrs, true);
            let all_classes = index.matching(&acc.observed_calls, &all_attrs, false);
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
