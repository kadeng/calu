//! Find witnesses for structural contracts. First identify annotated slots,
//! then visit only calls and stores that can supply those slots.
use super::{File, Map, Set, Site, Value, View, bare, json, last, parent, types};

pub(super) type Roles = Map<String, Set<String>>;
type Slots = Map<String, Vec<(usize, String, String)>>;

/// Cheap filter before resolving annotations in the declaration's scope.
fn mentions(text: &str, names: &Set<String>) -> bool {
    text.split(|c: char| !(c.is_alphanumeric() || c == '_' || c == '$'))
        .any(|part| !part.is_empty() && names.contains(part))
}

/// Match a declared protocol, or a protocol inside a standard container,
/// to its provider. Missing element types retain an unresolved hand-over.
fn match_types(
    expected: &str,
    given: &str,
    roles: &Roles,
    pairs: &mut Set<(String, String)>,
    depth: usize,
) {
    if roles.contains_key(expected) {
        pairs.insert((given.to_owned(), expected.to_owned()));
    } else if depth < 12 && types::generic(expected).is_some() {
        for slot in types::element(expected, None, true) {
            if slot == "?" {
                continue;
            }
            for value in types::element(given, None, true) {
                match_types(&slot, &value, roles, pairs, depth + 1);
            }
        }
    }
}

/// A bound Python method consumes its first parameter. A TypeScript method
/// has no explicit receiver parameter.
fn bound_offset(view: &View, method: &str) -> usize {
    usize::from(
        view.unit(method)
            .and_then(|u| u.params.first())
            .is_some_and(|(n, _)| n == "self" || n == "cls"),
    )
}

impl View {
    /// Index the few parameters that can accept a known structural contract.
    fn parameter_slots(&self, role_names: &Set<String>) -> Slots {
        let mut slots = Slots::new();
        for (id, (p, i)) in self.defs.iter() {
            let file = &self.files[p];
            let unit = &file.facts.units[*i];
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

    /// Match each positional or keyword argument to the declaration it supplies.
    fn arguments<'a>(
        &self,
        f: &File,
        scope: &str,
        site: &'a Site,
        slots: &Slots,
    ) -> Vec<(String, &'a str)> {
        let id = self.resolve(f, scope, &site.expr);
        let mut calls = vec![];
        if self.bases.contains_key(&id) {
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
                        .and_then(|i| site.args.get(i).map(String::as_str))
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

    /// Resolve hand-overs at the use site. Slots were qualified at their
    /// declaration, so an import alias in the caller cannot change their type.
    pub(super) fn transfers(&mut self, roles: &Roles) -> Vec<(String, String, Value)> {
        let mut names = Set::new();
        for role in roles.keys() {
            names.insert(last(role).to_owned());
            names.extend(self.spellings.get(role).into_iter().flatten().cloned());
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
        let mut transfers = vec![];
        for (path, f) in &self.files {
            if path.starts_with("@deps/") {
                continue;
            }
            for s in &f.facts.sites {
                let scope = f.facts.scope_name(s.scope);
                let slots = match s.kind {
                    "assign" | "return" if mentions(&s.args[0], &names) => self
                        .declared(f, scope, &s.args[0])
                        .into_iter()
                        .map(|ty| (ty, s.expr.as_str()))
                        .collect(),
                    "store" => self
                        .types(f, scope, &s.args[0])
                        .into_iter()
                        .filter(|ty| roles.contains_key(bare(ty)) || mentions(ty, &names))
                        .map(|ty| (ty, s.expr.as_str()))
                        .collect(),
                    "call" if !s.args.is_empty() && calls.contains(last(&s.expr)) => {
                        self.arguments(f, scope, s, &slots)
                    }
                    _ => continue,
                };
                let mut pairs = Set::new();
                for (expected, arg) in slots {
                    if roles.contains_key(&expected) || types::generic(&expected).is_some() {
                        for given in self.types(f, scope, arg) {
                            match_types(&expected, &given, roles, &mut pairs, 0);
                        }
                    }
                }
                for (provider, role) in pairs {
                    let mut location = self.location(path, s);
                    location["expression"] = json!(s.expr);
                    transfers.push((provider, role, location));
                }
            }
        }
        transfers
    }
}
