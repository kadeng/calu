//! Find direct typed hand-overs where project code passes a concrete value into a
//! named protocol slot (call arguments, typed assignments, and typed returns).
//!
//! For example, when `send(s: Sink)` is called as `send(FileSink())`, this module
//! resolves `Sink` in `send`'s declaring file and `FileSink` in the caller, recording
//! the call site as a `Witness::Transfer` so reviewers can see where the two types met.
//! (Separate structural method-shape matching lives in `protocols`.)

use super::indirect;
use super::protocols::Roles;
use super::{File, Map, Set, Site, SiteKind, View, bare, join, last, parent, types};
use rayon::prelude::*;
use serde_json::Value;
use std::sync::Arc;

/// Function ID to (parameter position, parameter name, resolved slot type) entries. The
/// `__init__` that `@dataclass` generates has no unit and is stored as `<class>.__init__`.
///
/// Positions count an explicit receiver, and also the `self` of a generated `__init__`.
/// `usize::MAX` marks the keyword-only fields of a generated `__init__`.
pub(super) type Slots = Map<String, Vec<(usize, String, String)>>;
/// Per-file direct hand-overs `(provider, role, site_index)` and optional budget gap.
pub(super) type FileTransfers = (Vec<(String, String, usize)>, Option<Value>);

/// Fast prefilter checking whether `text` contains any identifier in `names`,
/// avoiding expensive type resolution on annotations that cannot mention a known role.
///
/// Splits on characters other than alphanumerics, `_`, and `$` (supporting JS/TS names).
///
/// Args:
/// - `text`: Written type annotation or normalized type spelling.
/// - `names`: Protocol names, import aliases, type aliases, and type-parameter spellings.
///
/// Returns:
/// True if any whole identifier token appears in `names`. A hit does not prove a binding.
pub(super) fn mentions(text: &str, names: &Set<String>) -> bool {
    text.split(|c: char| !(c.is_alphanumeric() || c == '_' || c == '$'))
        .any(|part| !part.is_empty() && names.contains(part))
}

/// Split a standalone keyword argument (`name = value`) while rejecting comparisons,
/// walrus assignments, and arrow functions (`==`, `!=`, `<=`, `>=`, `:=`, `=>`).
///
/// Args:
/// - `arg`: Raw argument expression text.
///
/// Returns:
/// `(trimmed_param_name, trimmed_value)` when `arg` is a standalone keyword argument.
pub(super) fn split_kwarg(arg: &str) -> Option<(&str, &str)> {
    let (left, right) = arg.split_once('=')?;
    if right.starts_with(['=', '>']) {
        return None;
    }
    let name = left.trim();
    if name.is_empty() || !name.chars().all(|c| c.is_alphanumeric() || c == '_') {
        return None;
    }
    Some((name, right.trim()))
}

/// Check whether `expected` is a named protocol in `roles` or a generic container
/// wrapping one (up to nesting depth 12).
///
/// Mirrors [`match_types`]'s container projection so [`View::scan_file_transfers`]
/// skips inferring argument expressions for generic annotations (such as
/// `tuple[Command, ...]` or `dict[str, Callable[...]]`) that contain no protocol role.
///
/// Args:
/// - `expected`: Resolved type of a receiving parameter, variable, or return slot.
/// - `roles`: Non-empty named protocols and their required members.
/// - `depth`: Current generic container nesting depth (stops at 12).
///
/// Returns:
/// True when a protocol in `roles` was found, or when a generic at depth 12 cut off the
/// search. In the second case `match_types` reports the limit.
fn contains_role(expected: &str, roles: &Roles, depth: usize) -> bool {
    if roles.contains_key(expected) {
        return true;
    }
    if types::generic(expected).is_none() {
        return false;
    }
    if depth >= 12 {
        return true;
    }
    types::element(expected, None, true)
        .into_iter()
        .any(|slot| slot != "?" && contains_role(&slot, roles, depth + 1))
}

/// Split a resolved type into the arms of its union.
///
/// Args:
/// - `ty`: Resolved type, possibly without a union.
///
/// Returns:
/// The arms in order, or `ty` alone.
fn arms(ty: &str) -> Vec<String> {
    types::parts(ty, '|')
        .into_iter()
        .map(str::to_owned)
        .collect()
}

/// Pair a concrete supplied type `given` with a protocol `expected`, recursively
/// projecting through generic containers (such as `list[Sink]` or `dict[str, Sink]`).
///
/// Container projection uses `types::element(..., None, true)`, which extracts collection
/// items and mapping values (not mapping keys), stopping at nesting depth 12. Two tuples of
/// the same fixed length are paired by position. Between all other containers every item of
/// `given` is paired with every item type of `expected`. Even an unindexed provider type is
/// recorded so unresolved hand-overs remain visible.
///
/// Args:
/// - `expected`: Resolved type of the receiving parameter, variable, or return slot.
/// - `given`: Resolved candidate type of the supplied value.
/// - `roles`: Non-empty named protocols and their required members.
/// - `pairs`: Output set receiving distinct `(provider, protocol)` pairs.
/// - `depth`: Current generic container nesting depth (stops at 12).
///
/// Returns:
/// True when the depth cap or type-lookup budget cut off part of the search; any pairs
/// already inserted into `pairs` remain valid.
fn match_types(
    expected: &str,
    given: &str,
    roles: &Roles,
    pairs: &mut Set<(String, String)>,
    depth: usize,
) -> bool {
    let mut limited = expected.contains(types::BUDGET) || given.contains(types::BUDGET);
    if roles.contains_key(expected) {
        pairs.insert((given.to_owned(), expected.to_owned()));
    } else if types::generic(expected).is_some() {
        if depth >= 12 {
            return true;
        }
        let groups = match (types::fixed_tuple(expected), types::fixed_tuple(given)) {
            (Some(slots), Some(values)) if slots.len() == values.len() => slots
                .into_iter()
                .zip(values)
                .map(|(slot, value)| (arms(slot), arms(value)))
                .collect(),
            _ => vec![(
                types::element(expected, None, true),
                types::element(given, None, true),
            )],
        };
        for (slots, values) in groups {
            for slot in slots.iter().filter(|slot| *slot != "?") {
                for value in &values {
                    limited |= match_types(slot, value, roles, pairs, depth + 1);
                }
            }
        }
    }
    limited
}

/// Account for the receiver that a call on an instance or a construction supplies implicitly.
///
/// Args:
/// - `view`: View containing the signature.
/// - `method`: Method ID from [`View::selected`].
///
/// Returns:
/// One for an initial `self` or `cls` parameter and for a generated `__init__`, which has no
/// unit. Zero otherwise.
fn bound_offset(view: &View, method: &str) -> usize {
    usize::from(view.unit(method).is_none_or(|u| {
        u.params
            .first()
            .is_some_and(|(n, _)| n == "self" || n == "cls")
    }))
}

/// Account for the receiver of a Python method called on the class, as in `Foo.put(foo, x)`.
///
/// Python supplies the class to a classmethod. Every other method takes all its arguments
/// from the call, and `__new__` does so on each receiver.
///
/// Args:
/// - `view`: View containing the signature.
/// - `method`: Qualified method ID.
///
/// Returns:
/// The number of leading parameters that the call doesn't write. There are two candidates
/// when a decorator is unknown, because it can decide about the receiver.
fn class_offsets(view: &View, method: &str) -> &'static [usize] {
    let Some((path, i)) = view.defs.get(method) else {
        return &[0];
    };
    let file = &view.files[path];
    let unit = &file.facts.units[*i];
    let class_method = |raw: &String| {
        let name = view.resolve(file, parent(&unit.name), raw);
        matches!(
            view.library_name(&name),
            Some("classmethod" | "builtins.classmethod")
        )
    };
    if matches!(last(method), "__init_subclass__" | "__class_getitem__")
        || unit.decorators.iter().any(class_method)
    {
        &[1]
    } else if unit
        .decorators
        .iter()
        .all(|raw| view.preserves_decorator(file, unit, raw))
    {
        &[0]
    } else {
        &[0, 1]
    }
}

/// Select the written arguments that can fill one positional slot of a call.
///
/// An unpacked iterable can supply any number of values. So an argument after one can fill
/// every slot from its own earliest position on. The unpacked values themselves are left out.
///
/// Args:
/// - `lang`: Language of the calling file.
/// - `site`: Call with its written arguments.
/// - `slot`: Position of the slot among the arguments that the call writes.
///
/// Returns:
/// Candidate argument expressions in source order, without keyword arguments.
fn positional(lang: crate::Language, site: &Site, slot: usize) -> Vec<&str> {
    let mut earliest = 0;
    let mut spread = false;
    let mut out = vec![];
    for arg in &site.args {
        match super::calls::parse_call_arg(lang, arg) {
            super::calls::ParsedArg::Positional(value) => {
                if earliest == slot || spread && earliest < slot {
                    out.push(value);
                }
                earliest += 1;
            }
            super::calls::ParsedArg::Spread(_) => spread = true,
            super::calls::ParsedArg::Keyword(_, _) => {}
        }
    }
    out
}

impl View {
    /// Synthesize protocol-typed parameter slots for the `__init__` that `@dataclass`
    /// generates for a Python class. Does nothing for a class that only inherits one or that
    /// declares its own.
    ///
    /// Mirrors Python's `dataclasses` field ordering: walks the MRO from oldest base forward,
    /// replacing overridden fields in place, resetting `KW_ONLY` per class, skipping
    /// `init=False` and `ClassVar` fields, and unwrapping `InitVar[T]` to `T`. Each field's
    /// annotation is resolved in its own declaring file.
    ///
    /// Args:
    /// - `id`: Qualified class. The slots are stored under its `__init__`, which has no unit.
    /// - `role_names`: Prefilter spellings of protocols, aliases, and type parameters.
    /// - `slots`: Parameter table to extend. Position 0 is `self`. Keyword-only fields store
    ///   `usize::MAX` as their position so positional arguments never match them.
    fn generated_slots(&self, id: &str, role_names: &Set<String>, slots: &mut Slots) {
        let init = join(id, "__init__");
        if self.defs.contains_key(&init) || !indirect::dataclass(self, id).is_some_and(|d| d.init) {
            return;
        }
        let mut fields = Vec::new();
        let mut indices = Map::new();
        for class in self.ancestors(id).iter().rev() {
            let Some(record) = indirect::dataclass(self, class) else {
                continue;
            };
            let (path, i) = &self.defs[class];
            let file = &self.files[path];
            let scope = &file.facts.units[*i].name;
            let mut named = record.keyword_only;
            for field in file
                .facts
                .constructor_fields
                .get(scope)
                .into_iter()
                .flatten()
            {
                let ty = field.annotation.trim_matches(['\'', '"']);
                if last(ty) == "KW_ONLY" {
                    named = true;
                    continue;
                }
                let slot = (field, file, scope, field.keyword_only.unwrap_or(named));
                if let Some(&index) = indices.get(&field.name) {
                    fields[index] = slot;
                } else {
                    indices.insert(&field.name, fields.len());
                    fields.push(slot);
                }
            }
        }
        let mut position = 1;
        for (field, file, scope, named) in fields {
            let mut ty = field.annotation.trim_matches(['\'', '"']);
            if !field.init || last(bare(ty)) == "ClassVar" {
                continue;
            }
            if let Some((name, inner)) = types::generic(ty)
                && last(name) == "InitVar"
            {
                ty = inner;
            }
            let index = if named { usize::MAX } else { position };
            position += usize::from(!named);
            if mentions(ty, role_names) {
                for slot in self.declared(file, scope, ty) {
                    slots
                        .entry(init.clone())
                        .or_default()
                        .push((index, field.name.clone(), slot));
                }
            }
        }
    }

    /// Identify parameters that may accept a structural contract, including overloads.
    ///
    /// Args:
    /// - `role_names`: Spellings that can refer to roles, including import aliases.
    ///
    /// Returns:
    /// Annotated slots by function ID, including `<class>.__init__` for a generated dataclass
    /// constructor. [`Slots`] says how positions are counted.
    fn parameter_slots(&self, role_names: &Set<String>) -> Slots {
        let mut slots = Slots::new();
        for (id, (p, i)) in self.defs.iter() {
            let file = &self.files[p];
            let unit = &file.facts.units[*i];
            if unit.kind == "class" && file.language.is_python() {
                self.generated_slots(id, role_names, &mut slots);
            }
            for signature in std::iter::once(unit).chain(&unit.overloads) {
                for (position, (name, ty)) in signature.params.iter().enumerate() {
                    if mentions(ty, role_names) {
                        for slot in self.declared(file, &unit.name, ty) {
                            slots.entry(id.clone()).or_default().push((
                                position,
                                name.clone(),
                                slot,
                            ));
                        }
                    }
                }
            }
        }
        slots
    }

    /// Find the member that a class lookup order selects, including a generated `__init__`.
    ///
    /// A dataclass whose decorators leave open whether it generates `__init__` adds its own
    /// and the next one behind it.
    ///
    /// Args:
    /// - `order`: Classes in lookup order.
    /// - `name`: Member name.
    ///
    /// Returns:
    /// The first declaration of `name`, if any, after the generated `__init__` methods found
    /// before it. A generated one has the ID `<class>.__init__` and no unit.
    fn selected<'a>(&self, order: impl IntoIterator<Item = &'a String>, name: &str) -> Vec<String> {
        let mut out = vec![];
        for class in order {
            let mut id = join(class, name);
            if self.aliases.contains_key(&id) {
                id = self.expand(&id);
            }
            if self.defs.contains_key(&id) {
                out.push(id);
                break;
            }
            if name == "__init__"
                && let Some(options) = indirect::dataclass(self, class)
                && options.init
            {
                out.push(join(class, name));
                if options.definite {
                    break;
                }
            }
        }
        out
    }

    /// Find the methods that `super().name` or a bare `super(...)` can select.
    ///
    /// These are the next declaration of `name` in the lookup order of the enclosing class
    /// and in the order of each subclass, which can put another class in between.
    ///
    /// Args:
    /// - `f`: File containing the call.
    /// - `scope`: File-local lexical scope of the call.
    /// - `name`: Member name, such as `__init__` or `constructor`.
    ///
    /// Returns:
    /// Distinct IDs from [`Self::selected`], empty when no known base class has `name`.
    fn super_methods(&self, f: &File, scope: &str, name: &str) -> Set<String> {
        let class = self.enclosing_class(f, scope);
        let subclasses = self.providers.get(&class).into_iter().flatten();
        std::iter::once(&class)
            .chain(subclasses)
            .filter_map(|receiver| self.linearizations.get(receiver))
            .flat_map(|order| {
                let bases = order.iter().skip_while(|c| **c != class).skip(1);
                self.selected(bases, name)
            })
            .collect()
    }

    /// Match written arguments at a call site against protocol-typed parameter slots across
    /// direct calls, class constructors (generated or `__init__`/`constructor`/`__new__`),
    /// TypeScript and JavaScript `super(...)` calls, and method calls on inferred receivers.
    ///
    /// Keyword arguments (`name=expr`) take precedence over positional matching. The values
    /// of `*args` and `**kwargs` spreads are not unpacked, but a positional argument after a
    /// spread is a candidate for each slot it can fill.
    ///
    /// Args:
    /// - `f`: File containing the call site.
    /// - `scope`: File-local lexical scope of the call.
    /// - `site`: Call site with callee expression and argument strings.
    /// - `slots`: Precomputed protocol-typed parameter slots per callable.
    /// - `cache`: Per-file type lookup cache.
    /// - `limited`: Set to `true` if inferring a dotted call's receiver hits the type budget.
    ///
    /// Returns:
    /// `(expected_slot_type, argument_expr)` pairs for every matched protocol-typed parameter.
    /// A parameter has several pairs when a spread leaves open which argument fills it.
    fn arguments<'a>(
        &self,
        f: &File,
        scope: &str,
        site: &'a Site,
        slots: &Slots,
        cache: &mut types::QueryCache,
        limited: &mut bool,
    ) -> Vec<(String, &'a str)> {
        let id = self.callee(f, scope, &site.expr);
        let mut calls = vec![];
        if self.bases.contains_key(&id) {
            for name in ["__init__", "constructor", "__new__"] {
                for method in self.selected(self.ancestors(&id).iter(), name) {
                    let skip = bound_offset(self, &method);
                    calls.push((method, skip));
                }
            }
        } else if f.language.is_js_ts() && site.expr == "super" {
            let constructors = self.super_methods(f, scope, "constructor");
            calls.extend(constructors.into_iter().map(|method| (method, 0)));
        } else if self.unit_kind(&id) == Some("method") {
            // The callee names the method through its class.
            let offsets = class_offsets(self, &id);
            calls.extend(offsets.iter().map(|&skip| (id.clone(), skip)));
        } else {
            calls.push((id, 0));
        }
        let mut pairs = vec![];
        if let Some((receiver, m)) = site.expr.rsplit_once('.') {
            // Pairs of a method and whether the call names it through its class.
            let mut methods: Vec<(String, bool)> = vec![];
            if matches!(receiver, "super()" | "super") {
                let selected = self.super_methods(f, scope, m);
                methods.extend(selected.into_iter().map(|method| (method, false)));
            }
            if methods.is_empty() {
                for raw_class in self.types_cached(cache, f, scope, receiver) {
                    *limited |= raw_class.contains(types::BUDGET);
                    let class_object = types::unwrap_type_of(self, &raw_class);
                    let on_class = class_object.is_some();
                    for class in class_object.unwrap_or_else(|| vec![raw_class.as_str()]) {
                        let selected = self.selected(self.ancestors(class).iter(), m);
                        methods.extend(selected.into_iter().map(|method| (method, on_class)));
                    }
                }
            }
            for (method, on_class) in methods {
                if on_class || m == "__new__" {
                    let offsets = class_offsets(self, &method);
                    calls.extend(offsets.iter().map(|&skip| (method.clone(), skip)));
                } else {
                    let skip = bound_offset(self, &method);
                    calls.push((method, skip));
                }
            }
        }
        for (id, skip) in calls {
            let shape = self.unit(&id).and_then(|u| u.call_shape.as_ref());
            let keyword_only =
                |param: &String| shape.is_some_and(|s| s.kw_only_names.contains(param));
            for (pos, param, slot) in slots.get(&id).into_iter().flatten() {
                let named = site.args.iter().find_map(|arg| {
                    match super::calls::parse_call_arg(f.language, arg) {
                        super::calls::ParsedArg::Keyword(name, v) if name == param => Some(v),
                        _ => None,
                    }
                });
                let candidates = match named {
                    Some(arg) => vec![arg],
                    None if *pos == usize::MAX || keyword_only(param) => vec![],
                    None => pos
                        .checked_sub(skip)
                        .map(|slot| positional(f.language, site, slot))
                        .unwrap_or_default(),
                };
                pairs.extend(candidates.into_iter().map(|arg| (slot.clone(), arg)));
            }
        }
        pairs
    }

    /// Scan one file for direct typed hand-overs (`Assign`, `Return`, and `Call` sites) to
    /// named protocols, sharing a per-file `QueryCache` across expressions.
    ///
    /// Skips `@deps/` and `.rs` files (Rust traits are nominal). `Assign` and `Return` sites
    /// must store their expected slot type in `s.args[0]`. Re-forwarding a value already
    /// typed as `role` is ignored, and at most one budget gap is returned per file.
    ///
    /// Args:
    /// - `path`: Checkout-relative file path.
    /// - `f`: Parsed and linked file at `path`.
    /// - `roles`: Non-empty named protocols and the members each requires.
    /// - `slots`: Precomputed protocol-accepting parameter slots.
    /// - `calls`: Callee spellings that can reach an entry in `slots`.
    /// - `names`: Protocol, alias, and type-parameter spellings for quick annotation prefiltering.
    ///
    /// Returns:
    /// `(transfers, first_budget_gap)` where each transfer is `(provider, role, site_index)`.
    pub(super) fn scan_file_transfers(
        &self,
        path: &str,
        f: &File,
        roles: &Roles,
        slots: &Slots,
        calls: &Set<String>,
        names: &Set<String>,
    ) -> FileTransfers {
        let mut transfers = vec![];
        let mut gap = None;
        if path.starts_with("@deps/") || f.language.is_rust() {
            return (transfers, gap);
        }
        let mut cache = types::QueryCache::default();
        for (site, s) in f.facts.sites.iter().enumerate() {
            let scope = f.facts.scope_name(s.scope);
            let mut limited = false;
            let expected_slots = match s.kind {
                SiteKind::Assign | SiteKind::Return if mentions(&s.args[0], names) => self
                    .declared(f, scope, &s.args[0])
                    .into_iter()
                    .map(|ty| (ty, s.expr.as_str()))
                    .collect(),
                SiteKind::Call
                    if !s.args.is_empty() && calls.contains(super::calls::spelling(&s.expr)) =>
                {
                    self.arguments(f, scope, s, slots, &mut cache, &mut limited)
                }
                _ => continue,
            };
            let mut pairs = Set::new();
            for (expected, arg) in expected_slots {
                limited |= expected.contains(types::BUDGET);
                if contains_role(&expected, roles, 0) {
                    for given in self.types_cached(&mut cache, f, scope, arg) {
                        limited |= match_types(&expected, &given, roles, &mut pairs, 0);
                    }
                }
            }
            if limited && gap.is_none() {
                gap = Some(
                    serde_json::json!({"path":path, "start":s.start, "scope":"hand_over",
                    "cause":"structural hand-over lookup budget exhausted"}),
                );
            }
            for (provider, role) in pairs {
                // Forwarding a value already declared as P doesn't select
                // every concrete implementation supplied elsewhere as P.
                if provider != role {
                    transfers.push((provider, role, site));
                }
            }
        }
        (transfers, gap)
    }

    /// Compute direct typed hand-overs across all project files (in parallel via Rayon) and
    /// populate `transfer_names`, `role_names`, `transfer_slots`, and `file_transfers`.
    /// Also fills `providers` with the classes below each class.
    ///
    /// Includes type aliases and type bounds in `role_names` so aliased protocol annotations
    /// are not skipped by `mentions`, and includes subclasses of constructor-owning classes
    /// in `transfer_names` so `Sub(sink)` calls inheriting `Base.__init__` are scanned.
    /// Retaining these tables lets [`View::refresh`] rescan only edited files.
    ///
    /// Args:
    /// - `roles`: Non-empty named protocols and the members each requires.
    pub(super) fn compute_transfers(&mut self, roles: &Roles) {
        if roles.is_empty() {
            self.transfer_names.clear();
            self.role_names.clear();
            self.transfer_slots = Arc::default();
            self.file_transfers = Arc::new(vec![(vec![], None); self.paths.len()]);
            return;
        }
        let mut names = Set::new();
        for role in roles.keys() {
            names.insert(last(role).to_owned());
            names.extend(self.spellings.get(role).into_iter().flatten().cloned());
        }
        // The spelling in a signature can name a type alias instead of
        // the protocol. Only the resolved type can establish a transfer.
        for file in self.files.values() {
            for alias in file
                .facts
                .type_aliases
                .keys()
                .chain(file.facts.type_bounds.keys())
            {
                names.insert(last(alias).to_owned());
                let id = crate::join(&file.module, alias);
                names.extend(self.spellings.get(&id).into_iter().flatten().cloned());
            }
        }
        // `super` needs the subclasses. `assemble_obligations` runs after this scan, builds
        // the same table and adds the structural matches.
        let mut subclasses: Map<String, Set<String>> = Map::new();
        for class in self.bases.keys() {
            for base in self.ancestors(class).iter() {
                subclasses
                    .entry(base.clone())
                    .or_default()
                    .insert(class.clone());
            }
        }
        self.providers = Arc::new(subclasses);
        let slots = self.parameter_slots(&names);
        let mut calls: Set<String> = Set::new();
        for id in slots.keys() {
            let function = match last(id) {
                "__init__" | "__new__" | "constructor" => parent(id),
                _ => id.as_str(),
            };
            calls.insert(last(function).to_owned());
            if function != id {
                // A subclass names no class in `super().__init__(...)` and `super(...)`.
                calls.insert(last(id).to_owned());
                if last(id) == "constructor" {
                    calls.insert("super".to_owned());
                }
            }
            calls.extend(self.spellings.get(function).into_iter().flatten().cloned());
            if function != id {
                for class in self.providers.get(function).into_iter().flatten() {
                    calls.insert(last(class).to_owned());
                    calls.extend(self.spellings.get(class).into_iter().flatten().cloned());
                }
            }
        }
        self.transfer_names = calls.clone();
        self.role_names = names.clone();
        // The map's iteration order keeps witnesses deterministic across
        // indexing modes, including runs with different worker counts.
        let per_file: Vec<FileTransfers> = self
            .paths
            .par_iter()
            .map(|path| {
                self.scan_file_transfers(path, &self.files[path], roles, &slots, &calls, &names)
            })
            .collect();
        self.transfer_slots = Arc::new(slots);
        self.file_transfers = Arc::new(per_file);
    }
}
