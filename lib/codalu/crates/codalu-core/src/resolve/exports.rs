//! Relate public spellings and assignments to possible destinations.
//!
//! An import can be renamed at each hop. If two branches import different
//! things as `save`, search both destinations under every downstream alias.
//! Finding either name justifies a candidate. It can't prove dispatch.

use super::{File, Map, Set, SiteKind, View, join, last, parent, relative};
use serde_json::json;
use std::sync::Arc;

/// Collect the aliases a file contributes, deferring expansion until every
/// module is available. An empty destination means the name is ambiguous.
///
/// Args:
/// - `path`: Indexed filename used to resolve relative imports.
/// - `file`: Source with module links from this snapshot.
/// - `aliases`: Table to extend with qualified name bindings.
/// - `alternatives`: Possible destinations to search for ambiguous names.
pub(super) fn collect(
    path: &str,
    file: &File,
    aliases: &mut Map<String, String>,
    alternatives: &mut Map<String, Vec<String>>,
) {
    let f = &file.facts;
    for (name, dest) in &file.star_exports {
        aliases.insert(join(&file.module, name), dest.clone());
    }
    for (name, raw) in &f.imports {
        let key = join(&file.module, name);
        let mut dest = relative(file, path, raw);
        if let Some(options) = f.alternatives.get(name) {
            alternatives.insert(
                key.clone(),
                options
                    .iter()
                    .map(|raw| relative(file, path, raw))
                    .collect::<Vec<_>>(),
            );
        } else if f.types.contains_key(name) {
            // An assignment can replace an imported name. Retain its original
            // destination in the reverse index, but never use it as proof.
            alternatives.insert(key.clone(), vec![std::mem::take(&mut dest)]);
        }
        if (path.ends_with(".py") || path.ends_with(".pyi"))
            && f.units.iter().any(|u| u.name == *name)
        {
            // A fallback definition can share the name of an optional import.
            // Source order alone doesn't tell us which branch ran.
            let options = alternatives.entry(key.clone()).or_default();
            if !dest.is_empty() {
                options.push(std::mem::take(&mut dest));
            }
            options.push(key.clone());
        }
        aliases.insert(key, dest);
    }

    for (name, branches) in &f.value_aliases {
        let key = join(&file.module, name);
        let scope = parent(name);
        let ambiguous = branches.len() != 1
            || aliases.contains_key(&key)
            || f.types
                .get(name)
                .is_some_and(|values| values.iter().filter(|t| t.starts_with('=')).count() > 1);
        for raw in branches {
            let local = join(scope, raw.split('.').next().unwrap_or(raw));
            let reference = if !scope.is_empty()
                && (f.units.iter().any(|u| u.name == local)
                    || f.imports.contains_key(&local)
                    || f.value_aliases.contains_key(&local))
            {
                join(scope, raw)
            } else {
                raw.clone()
            };
            let dest = join(&file.module, &reference);
            if ambiguous {
                let previous = aliases.insert(key.clone(), String::new());
                let options = alternatives.entry(key.clone()).or_default();
                options.extend(previous.filter(|p| !p.is_empty()));
                options.push(dest);
            } else {
                aliases.insert(key.clone(), dest);
            }
        }
    }
}

impl View {
    /// Attach out-of-line Rust implementations to the type named in the block,
    /// record per-method trait contracts for multi-trait UFCS disambiguation, and
    /// propagate bounded blanket `impl<T: Bound> Trait for T` blocks to matching types.
    pub(super) fn link_impls(&mut self) {
        // Pass 1: concrete out-of-line impl blocks.
        let mut blanket_blocks = vec![];
        for (path, file) in &self.files {
            for (block_idx, block) in file.facts.impl_blocks.iter().enumerate() {
                if !block.blanket_bounds.is_empty() {
                    blanket_blocks.push((path.clone(), block_idx));
                    continue;
                }
                let class = self.resolve_name(file, &block.scope, &block.receiver, true);
                if !self.bases.contains_key(&class) {
                    continue;
                }
                let contract = block
                    .contract
                    .as_ref()
                    .map(|raw| self.resolve_name(file, &block.scope, raw, true));
                if let Some(ref contract_id) = contract {
                    let bases = Arc::make_mut(&mut self.bases).get_mut(&class).unwrap();
                    if !bases.contains(contract_id) {
                        bases.push(contract_id.clone());
                    }
                }
                for &index in &block.methods {
                    let method = &file.facts.units[index];
                    let id = join(&file.module, &method.name);
                    let m = last(&method.name);
                    let member = join(&class, m);
                    if let Some(ref contract_id) = contract {
                        Arc::make_mut(&mut self.trait_impl_methods)
                            .entry((class.clone(), contract_id.clone(), m.to_owned()))
                            .or_insert_with(|| id.clone());
                    }
                    if id == member {
                        continue;
                    }
                    Arc::make_mut(&mut self.impl_owners).insert(id.clone(), class.clone());
                    if self.defs.contains_key(&member) || self.aliases.contains_key(&member) {
                        if contract.is_none() {
                            self.gaps.push(json!({"path":path, "name":member,
                                "cause":"multiple Rust implementations with the same member name"}));
                        }
                        Arc::make_mut(&mut self.aliases).insert(member, String::new());
                    } else {
                        Arc::make_mut(&mut self.aliases).insert(member, id);
                    }
                }
            }
        }
        // Pass 2: record resolved trait contracts for all same-file and cross-file trait methods.
        let mut contracts = Vec::new();
        for file in self.files.values() {
            for (local_method, raw_trait) in &file.facts.impl_traits {
                let id = join(&file.module, local_method);
                let scope = parent(parent(local_method));
                let trait_id = self.resolve_name(file, scope, raw_trait, true);
                let class = self.declaring_type(&id).to_owned();
                contracts.push((id, class, trait_id));
            }
        }
        for (id, class, trait_id) in contracts {
            Arc::make_mut(&mut self.impl_contracts).insert(id.clone(), trait_id.clone());
            if self.bases.contains_key(&class) {
                let m = last(&id).to_owned();
                Arc::make_mut(&mut self.trait_impl_methods)
                    .entry((class, trait_id, m))
                    .or_insert(id);
            }
        }
        // Pass 3: bounded blanket impls (`impl<T: Bound> Trait for T`).
        if blanket_blocks.is_empty() {
            return;
        }
        for _ in 0..8 {
            let mut changed = false;
            let all_types: Vec<String> = self.bases.keys().cloned().collect();
            for (path, block_idx) in &blanket_blocks {
                let file = &self.files[path];
                let block = &file.facts.impl_blocks[*block_idx];
                let bounds: Vec<String> = block
                    .blanket_bounds
                    .iter()
                    .map(|raw| self.resolve_name(file, &block.scope, raw, true))
                    .collect();
                if bounds.is_empty() {
                    continue;
                }
                let contract = block
                    .contract
                    .as_ref()
                    .map(|raw| self.resolve_name(file, &block.scope, raw, true));
                let methods: Vec<String> = block
                    .methods
                    .iter()
                    .map(|&idx| join(&file.module, &file.facts.units[idx].name))
                    .collect();
                for ty in &all_types {
                    if contract.as_ref() == Some(ty) {
                        continue;
                    }
                    let ancestors = self.ancestors(ty);
                    if !bounds.iter().all(|b| ancestors.iter().any(|a| a == b)) {
                        continue;
                    }
                    drop(ancestors);
                    if let Some(ref contract_id) = contract {
                        if !self.ancestors(contract_id).iter().any(|a| a == ty) {
                            let bases = Arc::make_mut(&mut self.bases).get_mut(ty).unwrap();
                            if !bases.contains(contract_id) {
                                bases.push(contract_id.clone());
                                changed = true;
                            }
                        }
                        for id in &methods {
                            let m = last(id);
                            Arc::make_mut(&mut self.trait_impl_methods)
                                .entry((ty.clone(), contract_id.clone(), m.to_owned()))
                                .or_insert_with(|| id.clone());
                            let member = join(ty, m);
                            if !self.defs.contains_key(&member)
                                && !self.aliases.contains_key(&member)
                            {
                                Arc::make_mut(&mut self.aliases).insert(member, id.clone());
                            }
                        }
                    }
                }
            }
            if !changed {
                break;
            }
        }
    }

    /// Build the reverse spelling index and report unresolvable public names.
    /// Keep the endpoints of conditional bindings so a later edit to just
    /// one branch can trigger a review.
    ///
    /// Args:
    /// - `alternatives`: Unexpanded destinations for each ambiguous alias.
    ///
    /// Returns:
    /// Terminal destinations of ambiguous aliases, possibly partial if
    /// the view also reports an alias budget gap.
    pub(super) fn index_exports(
        &mut self,
        alternatives: &Map<String, Vec<String>>,
    ) -> Map<String, Set<String>> {
        let mut conditional = Map::new();
        for key in self.aliases.keys() {
            let result = self.bounded_expansion(key);
            let exhausted = result.is_none();
            let dest = result.unwrap_or_else(|| "?".into());
            let choices = if dest == "?" {
                let (names, limited) = self.alias_choices(key, alternatives);
                if limited || exhausted {
                    let mut owner = parent(key);
                    while !owner.is_empty() && !self.defs.contains_key(owner) {
                        owner = parent(owner);
                    }
                    let path = self.defs.get(owner).map(|(path, _)| path);
                    self.gaps.push(json!({"path":path,"name":key,"cause":"alias cycle or lookup budget exhausted"}));
                }
                if !names.is_empty() {
                    conditional.insert(key.clone(), names.clone());
                }
                names
            } else {
                Set::from([dest])
            };
            for dest in choices {
                if last(key) != last(&dest) {
                    Arc::make_mut(&mut self.spellings)
                        .entry(dest)
                        .or_default()
                        .insert(last(key).to_owned());
                }
            }
        }
        self.check_package_exports();
        conditional
    }

    /// Check for a qualified call such as `api.save()` in a module that
    /// imported a namespace. Reading `api.os` to patch a dependency doesn't
    /// by itself establish that the module exports a callable named `os`.
    ///
    /// Args:
    /// - `client`: Importing file with its own local bindings.
    /// - `module`: Qualified ID of the forwarding module.
    /// - `name`: Member it may have forwarded.
    ///
    /// Returns:
    /// True if a call or decorator resolves the receiver to this module.
    fn calls_export(&self, client: &File, module: &str, name: &str) -> bool {
        let Some(indices) = client.facts.uses.get(name) else {
            return false;
        };
        indices.iter().any(|index| {
            let site = &client.facts.sites[*index as usize];
            if !matches!(site.kind, SiteKind::Call | SiteKind::Decorate) {
                return false;
            }
            let scope = client.facts.scope_name(site.scope);
            site.expr
                .rsplit_once('.')
                .is_some_and(|(base, _)| self.resolve(client, scope, base) == module)
        })
    }

    /// Flag Python wildcard imports and broken public bindings. A package
    /// initializer defines public names directly. An ordinary module can
    /// also forward an imported name to another importer. Check the link
    /// that failed, keeping fields and type aliases valid without a callable.
    /// Discovery already reports missing modules for package initializers.
    fn check_package_exports(&mut self) {
        // Assigning an imported constant to a local variable or class field
        // doesn't make its source module depend on a second export. Require
        // an actual import or a use via an imported namespace.
        let mut consumers: Map<&str, Vec<&File>> = Map::new();
        for file in self.files.values() {
            for local in file.facts.imports.keys() {
                let id = join(&file.module, local);
                if let Some(dest) = self.aliases.get(&id)
                    && dest != &id
                    && parent(dest) != file.module
                {
                    consumers.entry(dest).or_default().push(file);
                }
            }
        }
        for (path, file) in &self.files {
            // Resolving public names requires knowing what a wildcard
            // provides. Scanning a package for attribute spellings doesn't.
            if (path.ends_with(".py") || path.ends_with(".pyi"))
                && file.facts.imports.contains_key("*")
            {
                self.gaps
                    .push(json!({"path":path,"cause":"unresolved wildcard import"}));
            }
            if path.starts_with("@deps/") || !(path.ends_with(".py") || path.ends_with(".pyi")) {
                continue;
            }
            let initializer = matches!(
                path.rsplit('/').next(),
                Some("__init__.py" | "__init__.pyi")
            );
            for name in file.facts.imports.keys() {
                if name == "*" || name.contains('.') {
                    continue;
                }
                let public = join(&file.module, name);
                if !initializer
                    && !consumers.contains_key(public.as_str())
                    && !consumers.get(file.module.as_str()).is_some_and(|clients| {
                        clients
                            .iter()
                            .any(|client| self.calls_export(client, &file.module, name))
                    })
                {
                    continue;
                }
                if self
                    .aliases
                    .get(&public)
                    .is_some_and(|next| next != &public && self.aliases.contains_key(next))
                {
                    // Report the failed link in the module that declares it.
                    continue;
                }
                let destination = self.expand(&public);
                if self.defs.contains_key(&destination) {
                    continue;
                }
                if destination != "?" {
                    let Some((provider, _)) = self.defs.get(parent(&destination)) else {
                        if !initializer
                            && !matches!(
                                parent(&destination),
                                "typing" | "typing_extensions" | "collections.abc" | "__future__"
                            )
                        {
                            self.gaps
                                .push(json!({"path":path,"name":public,"destination":destination,
                                "cause":"missing re-export provider"}));
                        }
                        continue;
                    };
                    let facts = &self.files[provider].facts;
                    if facts.types.contains_key(last(&destination))
                        || facts.type_aliases.contains_key(last(&destination))
                        || facts.type_bounds.contains_key(last(&destination))
                    {
                        continue;
                    }
                }
                self.gaps
                    .push(json!({"path":path,"name":public,"destination":destination,
                    "cause":"unresolved package export"}));
            }
        }
    }

    /// Keep Rust module paths separate from values. A crate can define a
    /// module `load` and re-export `load::load` as a function called `load`.
    /// Rewriting the module prefix as a function would expand it forever.
    ///
    /// Args:
    /// - `prefix`: Alias that is also a prefix of the spelling being resolved.
    /// - `name`: Complete spelling, possibly the alias itself.
    ///
    /// Returns:
    /// True when another path component follows an indexed Rust module.
    fn rust_module_prefix(&self, prefix: &str, name: &str) -> bool {
        prefix.len() < name.len()
            && self.defs.get(prefix).is_some_and(|(path, i)| {
                path.ends_with(".rs") && self.files[path].facts.units[*i].kind == "module"
            })
    }

    /// Find search spellings even when re-export resolution can't select a
    /// unique branch. These names can expand a search but can't prove dispatch.
    ///
    /// Args:
    /// - `id`: Qualified name to expand.
    /// - `alternatives`: Possible destinations for ambiguous bindings.
    ///
    /// Returns:
    /// Distinct terminal spellings and whether the 1,024-name budget was exceeded.
    fn alias_choices(
        &self,
        id: &str,
        alternatives: &Map<String, Vec<String>>,
    ) -> (Set<String>, bool) {
        let mut queue = vec![id.to_owned()];
        let mut seen = Set::new();
        let mut result = Set::new();
        while let Some(n) = queue.pop() {
            if !seen.insert(n.clone()) {
                continue;
            }
            if seen.len() > 1024 {
                return (result, true);
            }
            if self.impl_owners.contains_key(&n) {
                result.insert(n);
                continue;
            }
            let mut prefix = n.as_str();
            loop {
                if let Some(dest) = self.aliases.get(prefix) {
                    if self.rust_module_prefix(prefix, &n) {
                        result.insert(n);
                    } else if let Some(options) = alternatives.get(prefix) {
                        for choice in options {
                            if choice == prefix {
                                // The local definition is itself a terminal choice.
                                result.insert(n.clone());
                            } else {
                                queue.push(format!("{}{}", choice, &n[prefix.len()..]));
                            }
                        }
                    } else if !dest.is_empty() {
                        queue.push(format!("{}{}", dest, &n[prefix.len()..]));
                    }
                    break;
                }
                if !prefix.contains('.') {
                    result.insert(n);
                    break;
                }
                prefix = parent(prefix);
            }
        }
        (result, false)
    }

    /// Resolve re-exports and renamed modules, preserving any unbound suffix.
    /// The longest alias prefix takes precedence at each step.
    ///
    /// Args:
    /// - `n`: Name in the view's qualified namespace.
    ///
    /// Returns:
    /// Terminal spelling, possibly external, or `?` after ambiguity or 32 rewrites.
    pub(super) fn expand(&self, n: &str) -> String {
        self.bounded_expansion(n).unwrap_or_else(|| "?".into())
    }

    /// Separate ambiguous bindings from a search that ran out of work budget.
    ///
    /// Args:
    /// - `n`: Qualified name whose longest alias prefix is rewritten at each hop.
    ///
    /// Returns:
    /// The resolved spelling, `?` for ambiguity, or None after 32 rewrites.
    fn bounded_expansion(&self, n: &str) -> Option<String> {
        let mut cur = n.to_string();
        for _ in 0..32 {
            // Its lexical parent may import the receiver under a different
            // name. Rewriting that prefix here would return to the type path.
            if self.impl_owners.contains_key(&cur) {
                return Some(cur);
            }
            let mut key = cur.as_str();
            loop {
                if let Some(a) = self.aliases.get(key) {
                    if self.rust_module_prefix(key, &cur) || a == key && self.defs.contains_key(key)
                    {
                        return Some(cur);
                    }
                    if a.is_empty() || a == key {
                        return Some("?".into());
                    }
                    cur = format!("{}{}", a, &cur[key.len()..]);
                    break;
                }
                if !key.contains('.') {
                    return Some(cur);
                }
                key = parent(key);
            }
        }
        None
    }
}
