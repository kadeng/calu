//! Find the evidence that connects a concrete type to a structural contract.
//!
//! If `send(s: Sink)` is called as `send(FileSink())`, resolve `Sink` in
//! the declaration and `FileSink` in the caller. Keep the argument site so
//! a reviewer can see where the two types met. A matching method name on
//! an unrelated class supplies no evidence by itself.

use super::indirect;
use super::{File, Map, Set, Site, SiteKind, View, Witness, bare, last, parent, types};
use rayon::prelude::*;

/// Qualified protocol or callable type to the member names its providers owe.
pub(super) type Roles = Map<String, Set<String>>;
/// Function ID to (parameter position, parameter name, resolved slot type) entries.
type Slots = Map<String, Vec<(usize, String, String)>>;

/// Avoid resolving annotations that can't refer to any known role.
///
/// Args:
/// - `text`: Written annotation or normalized type.
/// - `names`: Role names and their alias spellings.
///
/// Returns:
/// Whether any whole identifier matches. A match alone doesn't establish a binding.
pub(super) fn mentions(text: &str, names: &Set<String>) -> bool {
    text.split(|c: char| !(c.is_alphanumeric() || c == '_' || c == '$'))
        .any(|part| !part.is_empty() && names.contains(part))
}

/// Relate supplied values to the contract expected of them, including
/// roles nested within collections. A missing provider may still witness
/// an unresolved hand-over to a known role.
///
/// Args:
/// - `expected`: Qualified type of the receiving slot.
/// - `given`: Candidate type of the supplied value.
/// - `roles`: Known contracts and required operations.
/// - `pairs`: Set receiving distinct provider and role pairs.
/// - `depth`: Number of container layers already entered. Stop projecting at twelve.
///
/// Returns:
/// True when the depth or type lookup budget stopped part of the search.
/// Pairs already found remain usable.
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
        for slot in types::element(expected, None, true) {
            if slot == "?" {
                continue;
            }
            for value in types::element(given, None, true) {
                limited |= match_types(&slot, &value, roles, pairs, depth + 1);
            }
        }
    }
    limited
}

/// Account for the receiver that a bound call supplies implicitly.
///
/// Args:
/// - `view`: View containing the signature.
/// - `method`: Qualified method ID.
///
/// Returns:
/// One for an initial `self` or `cls` parameter and zero otherwise.
fn bound_offset(view: &View, method: &str) -> usize {
    usize::from(
        view.unit(method)
            .and_then(|u| u.params.first())
            .is_some_and(|(n, _)| n == "self" || n == "cls"),
    )
}

impl View {
    /// Map the parameters of a generated Python initializer to structural contracts.
    /// Merge dataclass fields from the oldest base forward. A subclass changes
    /// a field's annotation in place. Resolve each type in its declaring file.
    ///
    /// Args:
    /// - `id`: Qualified class being constructed, possibly an undecorated subclass.
    /// - `role_names`: Spellings of roles, type aliases and type parameters.
    /// - `slots`: Parameter index to extend. Keyword-only fields use usize::MAX
    ///   so a positional argument can never match them.
    fn generated_slots(&self, id: &str, role_names: &Set<String>, slots: &mut Slots) {
        let Some((base, _)) = indirect::generated_initializer(self, id) else {
            return;
        };
        let mut fields = Vec::new();
        let mut indices = Map::new();
        for class in self.ancestors(&base).iter().rev() {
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
        let mut position = 0;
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
                        .entry(id.to_owned())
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
    /// Annotated slots by function. Positions still count any explicit receiver.
    fn parameter_slots(&self, role_names: &Set<String>) -> Slots {
        let mut slots = Slots::new();
        for (id, (p, i)) in self.defs.iter() {
            let file = &self.files[p];
            let unit = &file.facts.units[*i];
            if unit.kind == "class" && (p.ends_with(".py") || p.ends_with(".pyi")) {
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

    /// Find which argument expressions may supply which declared contracts.
    /// Consider constructors, bound calls and common container mutators.
    /// Named arguments take precedence. Spreads aren't unpacked.
    ///
    /// Args:
    /// - `f`: File containing the call.
    /// - `scope`: Lexical scope of the call.
    /// - `site`: Call expression and argument list.
    /// - `slots`: Parameters qualified in their declaring scopes.
    /// - `limited`: Set to true if resolving a receiver exhausts the type budget.
    ///
    /// Returns:
    /// Expected types paired with supplied expressions. Omit unmatched parameters.
    fn arguments<'a>(
        &self,
        f: &File,
        scope: &str,
        site: &'a Site,
        slots: &Slots,
        limited: &mut bool,
    ) -> Vec<(String, &'a str)> {
        let id = self.callee(f, scope, &site.expr);
        let mut calls = vec![];
        if self.bases.contains_key(&id) {
            if slots.contains_key(&id) {
                calls.push((id.clone(), 0));
            }
            for name in ["__init__", "constructor", "__new__"] {
                if let Some(method) = self.member(&id, name) {
                    calls.push((method.clone(), bound_offset(self, &method)));
                }
            }
        } else {
            calls.push((id, 0));
        }
        let mut pairs = vec![];
        if let Some((receiver, m)) = site.expr.rsplit_once('.') {
            for class in self.types(f, scope, receiver) {
                *limited |= class.contains(types::BUDGET);
                if let Some(method) = self.member(&class, m) {
                    calls.push((method.clone(), bound_offset(self, &method)));
                }
                if matches!(m, "append" | "add" | "push" | "insert" | "extend" | "set")
                    && types::generic(&class).is_some()
                {
                    let start = usize::from(matches!(m, "insert" | "set"));
                    for arg in site.args.iter().skip(start) {
                        if m == "extend" {
                            pairs.push((class.clone(), arg.as_str()));
                        } else {
                            for slot in types::element(&class, None, true) {
                                pairs.push((slot, arg.as_str()));
                            }
                        }
                    }
                }
            }
        }
        for (id, skip) in calls {
            for (pos, param, slot) in slots.get(&id).into_iter().flatten() {
                let named = site.args.iter().find_map(|arg| {
                    arg.split_once('=')
                        .filter(|(name, _)| name.trim() == param)
                        .map(|(_, v)| v.trim())
                });
                if let Some(arg) = named.or_else(|| {
                    pos.checked_sub(skip)
                        .and_then(|i| site.args.get(i).map(|a| a.as_str()))
                        .filter(|a| {
                            !a.split_once('=').is_some_and(|(key, value)| {
                                !value.starts_with(['=', '>'])
                                    && key.trim().chars().all(|c| c.is_alphanumeric() || c == '_')
                            })
                        })
                }) {
                    pairs.push((slot.clone(), arg));
                }
            }
        }
        pairs
    }

    /// Find places where a project chooses a value for a structural contract.
    /// Forwarding a value already typed as that role doesn't select a provider.
    /// Scan project code in parallel, omitting external declarations and Rust
    /// impls. Retain the spelling filters needed to validate later refreshes.
    /// Report the first location where a budget limited the search in each file.
    ///
    /// Args:
    /// - `roles`: Indexed structural contracts and the members each requires.
    ///
    /// Returns:
    /// Provider, role and witness triples in file and site order.
    pub(super) fn transfers(&mut self, roles: &Roles) -> Vec<(String, String, Witness)> {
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
        let slots = self.parameter_slots(&names);
        let mut calls: Set<String> = ["append", "push", "add", "extend", "insert", "set"]
            .into_iter()
            .map(str::to_owned)
            .collect();
        for id in slots.keys() {
            let function = match last(id) {
                "__init__" | "__new__" | "constructor" => parent(id),
                _ => id.as_str(),
            };
            calls.insert(last(function).to_owned());
            calls.extend(self.spellings.get(function).into_iter().flatten().cloned());
            if function != id {
                for class in self
                    .bases
                    .keys()
                    .filter(|c| self.ancestors(c).iter().any(|a| a == function))
                {
                    calls.insert(last(class).to_owned());
                    calls.extend(self.spellings.get(class).into_iter().flatten().cloned());
                }
            }
        }
        self.transfer_names = calls.clone();
        self.role_names = names.clone();
        // The map's iteration order keeps witnesses deterministic across
        // indexing modes, including runs with different worker counts.
        let per_file: Vec<_> = self
            .paths
            .par_iter()
            .enumerate()
            .map(|(file, path)| {
                let f = &self.files[path];
                let mut transfers = vec![];
                let mut gap = None;
                if path.starts_with("@deps/") || path.ends_with(".rs") {
                    return (transfers, gap);
                }
                for (site, s) in f.facts.sites.iter().enumerate() {
                    let scope = f.facts.scope_name(s.scope);
                    let mut limited = false;
                    let slots = match s.kind {
                        SiteKind::Assign | SiteKind::Return if mentions(&s.args[0], &names) => self
                            .declared(f, scope, &s.args[0])
                            .into_iter()
                            .map(|ty| (ty, s.expr.as_str()))
                            .collect(),
                        SiteKind::Store => self
                            .types(f, scope, &s.args[0])
                            .into_iter()
                            .filter(|ty| {
                                ty.contains(types::BUDGET)
                                    || roles.contains_key(bare(ty))
                                    || mentions(ty, &names)
                            })
                            .map(|ty| (ty, s.expr.as_str()))
                            .collect(),
                        SiteKind::Call
                            if !s.args.is_empty()
                                && calls.contains(super::calls::spelling(&s.expr)) =>
                        {
                            self.arguments(f, scope, s, &slots, &mut limited)
                        }
                        _ => continue,
                    };
                    let mut pairs = Set::new();
                    for (expected, arg) in slots {
                        limited |= expected.contains(types::BUDGET);
                        if roles.contains_key(&expected) || types::generic(&expected).is_some() {
                            for given in self.types(f, scope, arg) {
                                limited |= match_types(&expected, &given, roles, &mut pairs, 0);
                            }
                        }
                    }
                    if limited && gap.is_none() {
                        gap = Some(serde_json::json!({"path":path, "start":s.start,
                            "cause":"structural hand-over lookup budget exhausted"}));
                    }
                    for (provider, role) in pairs {
                        // Forwarding a value already declared as P doesn't select
                        // every concrete implementation supplied elsewhere as P.
                        if provider != role {
                            transfers.push((provider, role, Witness::Transfer { file, site }));
                        }
                    }
                }
                (transfers, gap)
            })
            .collect();
        let mut result = vec![];
        for (pairs, gap) in per_file {
            result.extend(pairs);
            self.gaps.extend(gap);
        }
        result
    }
}
