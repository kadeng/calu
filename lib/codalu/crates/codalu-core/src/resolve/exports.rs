//! Cross-file alias linking, Rust `impl` attachment, export checks, and spelling expansion.
//!
//! Imports and value aliases can rename a symbol at every hop, or bind conflicting
//! destinations across conditional branches (`if`/`else`, `try`/`except`). This module:
//! - Collects per-file imports, wildcard exports, and simple value aliases ([`collect`]).
//! - Links out-of-line and blanket Rust `impl` blocks onto their receiver types and traits
//!   ([`View::link_impls`]).
//! - Expands alias chains with bounded cycle detection ([`View::expand`], [`View::alias_choices`])
//!   and populates the reverse `spellings` index so renamed symbols remain searchable.
//! - Reports Python wildcard imports and broken public re-exports ([`View::index_exports`]).
//!
//! Ambiguous branches are retained in `alternatives` so reverse lookup searches every
//! possible destination, while forward expansion returns `"?"` so ambiguity never proves dispatch.

use super::{File, Map, Set, SiteKind, View, join, last, parent, relative_in, rust_traits};
use serde_json::{Value, json};
use std::sync::Arc;

/// What the default export of a module (`module.exports = X`) makes of a name.
enum ModuleDefault {
    /// The name below the exported value.
    Rewritten(String),
    /// The export would rewrite its own result again, each time to a longer name.
    Endless,
}

/// What a name means that begins with the ID of both a module and an alias
/// ([`View::below_module`]).
#[derive(Clone, Copy, PartialEq, Eq)]
enum BelowModule {
    /// It names something in the module.
    Member,
    /// It can also name a member of what the alias stands for.
    Unclear,
}

/// Collect all import, external module-export, default-export, and simple value-alias
/// bindings from one file, deferring multi-hop expansion until every file's table is populated.
///
/// External module exports (`file.module_exports`) are collected separately from local
/// lexical `aliases` so a module's re-exports (`export { run } from "./other"`, `export *`)
/// never shadow its own private local definitions while still resolving for external callers.
///
/// Ambiguous bindings (conflicting imports, an import overwritten by a local assignment,
/// a Python fallback `def` sharing an import's name, or a multi-branch value alias) store
/// `""` in `aliases` and record every candidate destination in `alternatives`.
///
/// Args:
/// - `path`: Checkout-relative path used to resolve relative imports.
/// - `file`: Linked file contributing its module name, `module_exports`, `default_export`, and `Facts`.
/// - `aliases`: Qualified-name local alias table to extend.
/// - `module_exports`: Qualified-name external module export table to extend.
/// - `module_defaults`: Module ID to resolved CJS / `export =` single-value export map.
/// - `alternatives`: Qualified-name map to extend with candidate destinations for ambiguous aliases.
pub(super) fn collect(
    path: &str,
    file: &File,
    aliases: &mut Map<String, String>,
    module_exports: &mut Map<String, String>,
    module_defaults: &mut Map<String, String>,
    alternatives: &mut Map<String, Vec<String>>,
) {
    let f = &file.facts;
    for (name, dest) in &file.module_exports {
        module_exports.insert(join(&file.module, name), dest.clone());
    }
    if let Some(default_dest) = &file.default_export {
        module_defaults.insert(file.module.clone(), default_dest.clone());
    }
    for (name, raw) in &f.imports {
        let key = join(&file.module, name);
        let scope = parent(name);
        let mut dest = relative_in(file, path, scope, raw);
        if let Some(options) = f.alternatives.get(name) {
            alternatives.insert(
                key.clone(),
                options
                    .iter()
                    .map(|raw| relative_in(file, path, scope, raw))
                    .collect::<Vec<_>>(),
            );
        } else if f.types.contains_key(name) {
            // An assignment can replace an imported name. Retain its original
            // destination in the reverse index, but never use it as proof.
            alternatives.insert(key.clone(), vec![std::mem::take(&mut dest)]);
        }
        if file.language.is_python() && f.units.iter().any(|u| u.name == *name) {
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
        // A single `alias = target` adds one `=` entry to `f.types`; a second `=` entry
        // means another assignment (such as `alias = make()`) can overwrite the alias,
        // so treat the binding as ambiguous rather than unconditionally forwarding it.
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
            let head = raw.split('.').next().unwrap_or(raw);
            let dest = if file.language.is_rust()
                && (raw.starts_with('.')
                    || matches!(head, "crate" | "std" | "core" | "alloc")
                    || file.links.contains_key(head))
            {
                relative_in(file, path, scope, raw)
            } else {
                join(&file.module, &reference)
            };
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
    /// Attach out-of-line Rust `impl` blocks to their receiver types, record per-method
    /// trait contracts for UFCS disambiguation, and propagate blanket impls
    /// (`impl<T: Bound> Trait for T`) to matching types.
    ///
    /// Runs in three passes:
    /// 1. Concrete out-of-line `impl` blocks: links receiver bases, `impl_owners`,
    ///    `trait_impl_methods`, and member aliases (flagging duplicate inherent methods).
    /// 2. `impl_traits`: records `impl_contracts` and `trait_impl_methods` for all trait
    ///    methods, including same-file impls, and `impl_contracts` also for impls on external
    ///    types absent from `bases`. Methods of recognized standard-library and serde traits
    ///    also go into `resolved_conventions` or `resolved_externals`.
    /// 3. Blanket impls: fixed-point propagation (up to 8 rounds) so chained blanket impls
    ///    attach trait bases and fallback method aliases without creating hierarchy cycles.
    ///    Bounds that are not indexed are ignored beside indexed ones. A bound with a path in
    ///    the crate counts as indexed even if it is not found. A blanket impl without an
    ///    indexed bound may cover any type and is attached to none. The names of its methods
    ///    and of its trait's methods, if the trait is indexed, go into
    ///    `external_blanket_methods` instead.
    pub(super) fn link_impls(&mut self) {
        // Pass 1: concrete out-of-line impl blocks. Process inherent impls before trait
        // impls so cross-file inherent methods take precedence over trait impls on dot calls
        // without clobbering `defs` with empty collision markers.
        let mut blanket_blocks = vec![];
        let mut concrete_trait_blocks = vec![];
        let mut inherent_aliases: Set<String> = Set::new();
        for (path, file) in &self.files {
            for (block_idx, block) in file.facts.impl_blocks.iter().enumerate() {
                if block.blanket_bounds.is_some() {
                    blanket_blocks.push((path.clone(), block_idx));
                    continue;
                }
                if block.contract.is_some() {
                    concrete_trait_blocks.push((path.clone(), block_idx));
                    continue;
                }
                let class = self.resolve_name(file, &block.scope, &block.receiver, true);
                if !self.bases.contains_key(&class) {
                    continue;
                }
                for &index in &block.methods {
                    let method = &file.facts.units[index];
                    let id = join(&file.module, &method.name);
                    let m = last(&method.name);
                    let member = join(&class, m);
                    if id == member {
                        continue;
                    }
                    Arc::make_mut(&mut self.impl_owners).insert(id.clone(), class.clone());
                    if self.defs.contains_key(&member) || !inherent_aliases.insert(member.clone()) {
                        self.gaps.push(json!({"path":path, "name":member,
                            "cause":"multiple Rust implementations with the same member name"}));
                        Arc::make_mut(&mut self.aliases).insert(member, String::new());
                    } else {
                        Arc::make_mut(&mut self.aliases).insert(member, id);
                    }
                }
            }
        }
        for (path, block_idx) in concrete_trait_blocks {
            let file = &self.files[&path];
            let block = &file.facts.impl_blocks[block_idx];
            let class = self.resolve_name(file, &block.scope, &block.receiver, true);
            if !self.bases.contains_key(&class) {
                continue;
            }
            let Some(contract_id) = block
                .contract
                .as_ref()
                .map(|raw| self.resolve_name(file, &block.scope, raw, true))
            else {
                continue;
            };
            let bases = Arc::make_mut(&mut self.bases).get_mut(&class).unwrap();
            if !bases.contains(&contract_id) {
                bases.push(contract_id.clone());
            }
            for &index in &block.methods {
                let method = &file.facts.units[index];
                let id = join(&file.module, &method.name);
                let m = last(&method.name);
                let member = join(&class, m);
                Arc::make_mut(&mut self.trait_impl_methods)
                    .entry((class.clone(), contract_id.clone(), m.to_owned()))
                    .or_insert_with(|| id.clone());
                if id == member {
                    continue;
                }
                Arc::make_mut(&mut self.impl_owners).insert(id.clone(), class.clone());
                if self.defs.contains_key(&member) || inherent_aliases.contains(&member) {
                    continue;
                }
                if self.aliases.contains_key(&member) {
                    Arc::make_mut(&mut self.aliases).insert(member, String::new());
                } else {
                    Arc::make_mut(&mut self.aliases).insert(member, id);
                }
            }
        }
        // Pass 2: record resolved trait contracts for all same-file and cross-file trait methods
        // and classify external standard/serde trait contracts post-link.
        let mut contracts = Vec::new();
        let mut conventions = Vec::new();
        let mut externals = Vec::new();
        for file in self.files.values() {
            for (local_method, (scope, raw_trait)) in &file.facts.impl_traits {
                let id = join(&file.module, local_method);
                let trait_id = self.resolve_name(file, scope, raw_trait, true);
                let class = self.declaring_type(&id).to_owned();
                if let Some(classified) =
                    rust_traits::classify(self, file, scope, raw_trait, &trait_id)
                {
                    let method = last(&id);
                    match classified {
                        rust_traits::RustTraitContract::Convention(conv) => {
                            conventions.push((id.clone(), join(&conv, method)));
                        }
                        rust_traits::RustTraitContract::External(ext) => {
                            externals.push((id.clone(), join(ext, method)));
                        }
                    }
                }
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
        if !conventions.is_empty() {
            Arc::make_mut(&mut self.resolved_conventions).extend(conventions);
        }
        if !externals.is_empty() {
            Arc::make_mut(&mut self.resolved_externals).extend(externals);
        }
        // Pass 3: blanket impls (`impl<T: Bound> Trait for T`).
        // Iterate up to 8 rounds so chained blankets (`A -> B -> C`) converge while
        // bounding work on pathological trait graphs.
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
                    .flatten()
                    .map(|raw| self.resolve_name(file, &block.scope, raw, true))
                    .collect();
                let methods: Vec<String> = block
                    .methods
                    .iter()
                    .map(|&idx| join(&file.module, &file.facts.units[idx].name))
                    .collect();
                // Require every indexed (or local crate-scoped) trait bound to match via
                // `ancestors`. External auto-traits / derivable bounds (`Send`, `Sync`,
                // `Clone`, etc. absent from `bases`) must not rule out matching types.
                let mut indexed_bounds = Vec::new();
                for b in &bounds {
                    if self.bases.contains_key(b)
                        || b.starts_with("crate.")
                        || b.contains("::crate.")
                    {
                        indexed_bounds.push(b.as_str());
                    }
                }
                let contract = block
                    .contract
                    .as_ref()
                    .map(|raw| self.resolve_name(file, &block.scope, raw, true));
                if indexed_bounds.is_empty() {
                    // Any type may get these methods, and also those of the trait that the
                    // impl leaves to their default body.
                    let mut supplied: Vec<String> =
                        methods.iter().map(|id| last(id).to_owned()).collect();
                    if let Some((path, i)) = contract.as_ref().and_then(|c| self.defs.get(c)) {
                        let units = &self.files[path].facts.units;
                        supplied.extend(
                            units
                                .iter()
                                .filter(|u| parent(&u.name) == units[*i].name)
                                .map(|u| last(&u.name).to_owned()),
                        );
                    }
                    self.external_blanket_methods.extend(supplied);
                    continue;
                }
                for ty in &all_types {
                    // Never attach a trait to itself or create a base cycle when a trait
                    // itself satisfies the blanket's bounds.
                    if contract.as_ref() == Some(ty) {
                        continue;
                    }
                    let ancestors = self.ancestors(ty);
                    if !indexed_bounds
                        .iter()
                        .all(|b| ancestors.iter().any(|a| a == b))
                    {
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
                            // Inherent and concrete impl methods take precedence over blanket methods.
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
            let result = self.bounded_expansion(None, key);
            let exhausted = result.is_none();
            let dest = result.unwrap_or_else(|| "?".into());
            let choices = if dest == "?" {
                let (names, limited) = self.alias_choices(None, key, alternatives);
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
        // Index renamed external module exports (`export { secret as pub_fn } from ...`)
        // into `spellings` so impact queries find callers using the exported name.
        for key in self.module_exports.keys() {
            let dest = self
                .bounded_expansion(None, key)
                .unwrap_or_else(|| "?".into());
            if dest != "?" && last(key) != last(&dest) {
                Arc::make_mut(&mut self.spellings)
                    .entry(dest)
                    .or_default()
                    .insert(last(key).to_owned());
            }
        }
        for (path, file) in &self.files {
            if !path.starts_with("@deps/")
                && file.language.is_python()
                && file.facts.imports.contains_key("*")
            {
                self.gaps
                    .push(json!({"path":path,"cause":"unresolved wildcard import"}));
            }
        }
        let start = self.gaps.len();
        let export_gaps = self.package_export_gaps();
        self.gaps.extend(export_gaps);
        self.export_gaps_span = (start, self.gaps.len());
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

    /// Compute coverage gaps for broken public Python re-exports.
    ///
    /// Verifies top-level imported names that act as public exports: every import in a
    /// package initializer (`__init__.py` / `__init__.pyi`), plus any import in an ordinary
    /// module that another file re-imports or calls through the module namespace. Re-exported
    /// names from external Python standard-library modules (`is_python_stdlib`) and missing
    /// provider modules in package initializers are exempt. Kept side-effect-free so
    /// [`View::refresh`] can recompute it whenever edited files add or remove `calls_export`
    /// consumers.
    ///
    /// Returns:
    /// List of JSON gap objects in deterministic file and import order.
    pub(super) fn package_export_gaps(&self) -> Vec<Value> {
        let mut gaps = vec![];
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
            if path.starts_with("@deps/") || !file.language.is_python() {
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
                        let top = parent(&destination).split('.').next().unwrap_or("");
                        if !initializer && !crate::is_python_stdlib(top) {
                            gaps.push(json!({"path":path,"name":public,"destination":destination,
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
                gaps.push(json!({"path":path,"name":public,"destination":destination,
                    "cause":"unresolved package export"}));
            }
        }
        gaps
    }

    /// Decide what a name below an alias means when a module has the same ID as the alias.
    ///
    /// `pkg/__init__.py` with `from .persist import persist`, or `src/middleware.ts` with
    /// `export { persist } from "./middleware/persist"`: `pkg.persist` is the function and also
    /// the module it comes from. `pkg.persist.save` is then `save` of that module, or a member
    /// of what the alias stands for. Always rewriting the alias would expand
    /// `pkg.persist.persist` forever. Rust writes a path below a module and a member of a value
    /// in two ways, so there the name is always the module's.
    ///
    /// Args:
    /// - `prefix`: The alias.
    /// - `dest`: What it stands for; `""` if that is ambiguous itself.
    /// - `name`: Complete spelling, longer than `prefix`. No longer prefix of it is an alias.
    ///
    /// Returns:
    /// `None` if the name belongs to what the alias stands for, or no module has this ID.
    fn below_module(&self, prefix: &str, dest: &str, name: &str) -> Option<BelowModule> {
        let rest = name.strip_prefix(prefix)?.strip_prefix('.')?;
        let (path, index) = self.defs.get(prefix)?;
        let file = &self.files[path];
        if file.facts.units[*index].kind != "module" {
            return None;
        }
        if file.language.is_rust() {
            return Some(BelowModule::Member);
        }
        if dest.is_empty() {
            return None;
        }
        if name
            .strip_prefix(dest)
            .is_some_and(|more| more.is_empty() || more.starts_with('.'))
        {
            return Some(BelowModule::Member);
        }
        let member = join(prefix, rest.split('.').next().unwrap_or(rest));
        if !self.defs.contains_key(&member) {
            return None;
        }
        // A function has no members that a definition of the module could be mistaken for. A
        // class can have one, or inherit it, and so can an object or something unknown.
        let is_function = self
            .defs
            .get(dest)
            .is_some_and(|(path, i)| self.files[path].facts.units[*i].kind == "function");
        Some(if is_function {
            BelowModule::Member
        } else {
            BelowModule::Unclear
        })
    }

    /// Expand an alias into all terminal spellings reachable across ambiguous branches,
    /// so reverse lookup can search every candidate without proving dispatch.
    ///
    /// Stops at out-of-line Rust `impl` methods (`impl_owners`) and at names below a module
    /// (`below_module`) to avoid misrouting through a local import rename, and stops once `seen` exceeds
    /// 1,024 distinct spellings (returning partial results with `limited = true`). A default
    /// export that would lengthen a name without end counts as such a limit at its first repeat.
    ///
    /// Args:
    /// - `origin`: Calling module when expanding a lexical reference inside that module,
    ///   or `None` for external / cross-module lookups.
    /// - `id`: Qualified name to expand.
    /// - `alternatives`: Candidate destinations for ambiguous aliases.
    ///
    /// Returns:
    /// `(spellings, limited)` where `limited` is true if the 1,024-name budget was exceeded or a
    /// default export would have exceeded it.
    fn alias_choices(
        &self,
        origin: Option<&str>,
        id: &str,
        alternatives: &Map<String, Vec<String>>,
    ) -> (Set<String>, bool) {
        let mut queue = vec![(id.to_owned(), origin.map(str::to_owned))];
        let mut seen = Set::new();
        let mut result = Set::new();
        let mut limited = false;
        while let Some((n, cur_origin)) = queue.pop() {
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
            let mut matched = false;
            loop {
                if cur_origin.as_deref().is_none_or(|m| parent(prefix) != m)
                    && let Some(dest) = self.module_exports.get(prefix)
                {
                    matched = true;
                    let below = self.below_module(prefix, dest, &n);
                    if below.is_some() {
                        result.insert(n.clone());
                    }
                    if !dest.is_empty() && below != Some(BelowModule::Member) {
                        queue.push((format!("{}{}", dest, &n[prefix.len()..]), None));
                    }
                    break;
                }
                if let Some(dest) = self.aliases.get(prefix) {
                    matched = true;
                    let below = self.below_module(prefix, dest, &n);
                    if below.is_some() {
                        result.insert(n.clone());
                    }
                    if below == Some(BelowModule::Member) {
                        break;
                    }
                    if let Some(options) = alternatives.get(prefix) {
                        for choice in options {
                            if choice == prefix {
                                // The local definition is itself a terminal choice.
                                result.insert(n.clone());
                            } else {
                                queue.push((format!("{}{}", choice, &n[prefix.len()..]), None));
                            }
                        }
                    } else if !dest.is_empty() {
                        queue.push((format!("{}{}", dest, &n[prefix.len()..]), None));
                    }
                    break;
                }
                if !prefix.contains('.') {
                    break;
                }
                prefix = parent(prefix);
            }
            if !matched {
                match self.resolve_module_default(cur_origin.as_deref(), &n) {
                    Some(ModuleDefault::Rewritten(dest)) => queue.push((dest, None)),
                    Some(ModuleDefault::Endless) => limited = true,
                    None => {
                        result.insert(n);
                    }
                }
            }
        }
        (result, limited)
    }

    /// Resolve a CJS / `export =` single-value module export for `cur` when no explicit
    /// named export or local alias matched.
    ///
    /// Matches either:
    /// - Exact module ID (`cur == mod_id`) when `mod_id` has a `default_export`, or
    /// - A member access `mod_id.rest` when `cur` is absent from `defs`, `aliases`, and
    ///   `module_exports` (allowing `module.exports = MyClass; C.staticMethod()` while
    ///   preserving `module.exports = main; module.exports.helper = helper` via `module_exports`).
    ///
    /// Args:
    /// - `origin`: Calling module (skipped so a module doesn't rewrite itself during local lookup).
    /// - `cur`: Current qualified name being expanded.
    ///
    /// Returns:
    /// The rewritten spelling when a single-value module export applies, `Endless` when the same
    /// export would apply to its own result again and again, else `None`. Example of `Endless`:
    /// with `module.exports = X` in `m`, the unknown member `m.X.a` would become `m.X.X.a`.
    fn resolve_module_default(&self, origin: Option<&str>, cur: &str) -> Option<ModuleDefault> {
        if origin != Some(cur)
            && let Some(dest) = self.module_defaults.get(cur)
        {
            return Some(ModuleDefault::Rewritten(dest.clone()));
        }
        if self.defs.contains_key(cur)
            || self.aliases.contains_key(cur)
            || self.module_exports.contains_key(cur)
        {
            return None;
        }
        let mut prefix = parent(cur);
        while !prefix.is_empty() {
            if origin != Some(prefix)
                && let Some(dest) = self.module_defaults.get(prefix)
            {
                // `dest` lies below the module, and `cur` is there already.
                let repeats = dest.len() > prefix.len()
                    && cur
                        .strip_prefix(dest.as_str())
                        .is_some_and(|rest| rest.is_empty() || rest.starts_with('.'));
                return Some(if repeats {
                    ModuleDefault::Endless
                } else {
                    ModuleDefault::Rewritten(format!("{}{}", dest, &cur[prefix.len()..]))
                });
            }
            prefix = parent(prefix);
        }
        None
    }

    /// Resolve re-exports and renamed modules from an external (module-boundary) viewpoint,
    /// preserving any unbound suffix. The longest alias prefix takes precedence at each step.
    ///
    /// Args:
    /// - `n`: Name in the view's qualified namespace.
    ///
    /// Returns:
    /// Terminal spelling, possibly external, or `?` after ambiguity or 32 rewrites.
    pub(super) fn expand(&self, n: &str) -> String {
        self.bounded_expansion(None, n)
            .unwrap_or_else(|| "?".into())
    }

    /// Resolve re-exports and aliases starting from lexical lookup inside `origin` module.
    ///
    /// While `cur` stays inside `origin`, `module_exports` for `origin` are skipped so a
    /// module's re-exports never shadow its own private local helpers. Once an alias crosses
    /// into another module, `origin` clears and external `module_exports` / `module_defaults`
    /// take effect.
    ///
    /// Args:
    /// - `origin`: Module where the lookup started, or `None` for cross-module lookup.
    /// - `n`: Name in the view's qualified namespace.
    ///
    /// Returns:
    /// Terminal spelling, possibly external, or `?` after ambiguity or 32 rewrites.
    pub(super) fn expand_from(&self, origin: Option<&str>, n: &str) -> String {
        self.bounded_expansion(origin, n)
            .unwrap_or_else(|| "?".into())
    }

    /// Rewrite `n` through `module_exports`, `aliases`, and `module_defaults` (longest matching
    /// prefix at each step), distinguishing ambiguous bindings from cycle/budget exhaustion.
    ///
    /// Stops immediately on out-of-line Rust `impl` methods (`impl_owners`), at a name of a module
    /// that has the ID of an alias (`below_module`), or at a self-alias that points to a real
    /// definition in `defs`. An empty alias, a self-alias absent from `defs`, or a name that can
    /// be the module's or the alias's returns `Some("?")`; exceeding 32 hops, or a default export
    /// that would exceed them (`ModuleDefault::Endless`), returns `None`.
    ///
    /// Args:
    /// - `origin`: Calling module when expanding a lexical reference inside that module,
    ///   or `None` once a module boundary has been crossed.
    /// - `n`: Qualified name whose longest prefix is rewritten at each hop.
    ///
    /// Returns:
    /// `Some(resolved)` on clean termination, `Some("?")` on ambiguity, or `None` after 32 hops or
    /// at an endless rewrite.
    fn bounded_expansion(&self, mut origin: Option<&str>, n: &str) -> Option<String> {
        let mut cur = n.to_string();
        for _ in 0..32 {
            // Its lexical parent may import the receiver under a different
            // name. Rewriting that prefix here would return to the type path.
            if self.impl_owners.contains_key(&cur) {
                return Some(cur);
            }
            let mut key = cur.as_str();
            let mut rewritten = false;
            loop {
                if origin.is_none_or(|m| parent(key) != m)
                    && let Some(dest) = self.module_exports.get(key)
                {
                    if dest.is_empty() {
                        return Some("?".into());
                    }
                    if dest == key && self.defs.contains_key(key) {
                        return Some(cur);
                    }
                    if dest == key {
                        return Some("?".into());
                    }
                    match self.below_module(key, dest, &cur) {
                        Some(BelowModule::Member) => return Some(cur),
                        Some(BelowModule::Unclear) => return Some("?".into()),
                        None => {}
                    }
                    cur = format!("{}{}", dest, &cur[key.len()..]);
                    origin = None;
                    rewritten = true;
                    break;
                }
                if let Some(a) = self.aliases.get(key) {
                    match self.below_module(key, a, &cur) {
                        Some(BelowModule::Member) => return Some(cur),
                        Some(BelowModule::Unclear) => return Some("?".into()),
                        None => {}
                    }
                    if a == key && self.defs.contains_key(key) {
                        return Some(cur);
                    }
                    if a.is_empty() || a == key {
                        return Some("?".into());
                    }
                    let next = format!("{}{}", a, &cur[key.len()..]);
                    if origin.is_some_and(|m| {
                        a != m && !a.strip_prefix(m).is_some_and(|rest| rest.starts_with('.'))
                    }) {
                        origin = None;
                    }
                    cur = next;
                    rewritten = true;
                    break;
                }
                if !key.contains('.') {
                    break;
                }
                key = parent(key);
            }
            if !rewritten {
                match self.resolve_module_default(origin, &cur) {
                    Some(ModuleDefault::Rewritten(dest)) if dest != cur => {
                        cur = dest;
                        origin = None;
                        continue;
                    }
                    Some(ModuleDefault::Endless) => return None,
                    _ => return Some(cur),
                }
            }
        }
        None
    }
}
