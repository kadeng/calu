//! Resolve per-file facts in one checkout. All qualified names include the module.
mod transfers;
mod types;
use crate::{Facts, Site, Unit, join};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap as Map, BTreeSet as Set},
    sync::Arc,
};

/// The parser output is shared by unchanged files across views.
#[derive(Clone)]
pub struct File {
    pub facts: Arc<Facts>,
    pub hash: String,
    pub module: String,
    pub links: Map<String, String>,
    pub star_exports: Map<String, String>,
    pub review: bool,
}
/// Ready-to-query immutable snapshot. Map iteration makes answers reproducible.
#[derive(Clone)]
pub struct View {
    pub idioms: Vec<(String, String, Option<usize>)>,
    pub packages: Map<String, Set<String>>,
    pub timings: Map<&'static str, u128>,
    pub files: Map<String, File>,
    pub gaps: Vec<Value>,
    pub defs: Arc<Map<String, (String, usize)>>,
    aliases: Arc<Map<String, String>>,
    pub bases: Arc<Map<String, Vec<String>>>,
    linearizations: Arc<Map<String, Vec<String>>>,
    pub obligations: Map<(String, String), Vec<Value>>,
    unresolved: Set<String>,
    providers: Arc<Map<String, Set<String>>>,
    protocols: Set<String>,
    pub preserving_decorators: Set<String>,
    spellings: Arc<Map<String, Set<String>>>,
    transfer_names: Set<String>,
    paths: Vec<String>,
}
pub fn last(name: &str) -> &str {
    name.rsplit('.')
        .next()
        .unwrap_or(name)
        .split('#')
        .next()
        .unwrap_or(name)
}
fn parent(n: &str) -> &str {
    n.rsplit_once('.').map_or("", |p| p.0)
}
pub fn relative(file: &File, path: &str, raw: &str) -> String {
    if let Some(dest) = file.links.get(raw) {
        return dest.clone();
    }
    let count = raw.len() - raw.trim_start_matches('.').len();
    if count == 0 {
        return raw.into();
    }
    let mut root = file.module.as_str();
    for _ in usize::from(path.ends_with("__init__.py") || path.ends_with("__init__.pyi"))..count {
        root = parent(root);
    }
    join(root, raw.trim_start_matches('.'))
}
fn bare(t: &str) -> &str {
    t.trim()
        .trim_matches(['\'', '"'])
        .split(['[', '<'])
        .next()
        .unwrap_or("")
}
impl View {
    /// Reuse declarations when an edit cannot change lookup or hand-over evidence.
    /// Compare hand-over site offsets and refresh witness hashes for edited files.
    pub fn refresh(&self, files: Map<String, File>, gaps: Vec<Value>) -> Self {
        let reusable = gaps.is_empty()
            && self.gaps.is_empty()
            && files.len() == self.files.len()
            && files.iter().all(|(path, file)| {
                let Some(previous) = self.files.get(path) else {
                    return false;
                };
                if file.module != previous.module
                    || file.review != previous.review
                    || file.links != previous.links
                    || file.star_exports != previous.star_exports
                {
                    return false;
                }
                if file.hash == previous.hash {
                    return true;
                }
                let (a, b) = (&previous.facts, &file.facts);
                if !b.gaps.is_empty()
                    || a.imports != b.imports
                    || a.alternatives != b.alternatives
                    || a.value_aliases != b.value_aliases
                    || a.types != b.types
                    || a.type_bounds != b.type_bounds
                    || a.dynamic != b.dynamic
                    || a.units.len() != b.units.len()
                    || a.units.iter().zip(&b.units).any(|(x, y)| {
                        x.name != y.name
                            || x.kind != y.kind
                            || x.params != y.params
                            || x.decorators != y.decorators
                            || x.convention != y.convention
                            || !x.overloads.is_empty()
                            || !y.overloads.is_empty()
                            || x.returns != y.returns
                            || x.bases != y.bases
                    })
                {
                    return false;
                }
                let relevant = |s: &&Site| {
                    matches!(s.kind, "assign" | "return" | "store")
                        || s.kind == "call"
                            && !s.args.is_empty()
                            && self.transfer_names.contains(last(&s.expr))
                };
                a.sites
                    .iter()
                    .filter(relevant)
                    .eq(b.sites.iter().filter(relevant))
            });
        if !reusable {
            return Self::build(files, gaps);
        }
        let mut next = Self {
            files,
            timings: Map::new(),
            ..self.clone()
        };
        for ((implementation, _), witnesses) in &mut next.obligations {
            for witness in witnesses {
                if let Some(path) = witness["location"]["path"].as_str() {
                    witness["location"]["content_hash"] = json!(next.files[path].hash);
                } else if witness.get("start").is_some() {
                    let (p, i) = &next.defs[implementation];
                    witness["start"] = json!(next.files[p].facts.units[*i].start);
                }
            }
        }
        next
    }

    /// Build lookup tables and collect mandatory contracts without judging their meaning.
    pub fn build(files: Map<String, File>, mut gaps: Vec<Value>) -> Self {
        let now = std::time::Instant::now();
        let mut defs = Map::new();
        let mut aliases = Map::new();
        let mut alternatives = Map::new();
        let paths = files.keys().cloned().collect();
        for (path, file) in &files {
            let f = &file.facts;
            for cause in &f.gaps {
                gaps.push(json!({"path":path,"cause":cause}));
            }
            for (idx, u) in f.units.iter().enumerate() {
                let id = join(&file.module, &u.name);
                if defs.insert(id.clone(), (path.clone(), idx)).is_some() {
                    gaps.push(json!({"path":path,"cause":"duplicate definition","id":id}));
                }
            }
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
                aliases.insert(key, dest);
            }
            for (name, raw) in &f.value_aliases {
                let key = join(&file.module, name);
                let scope = parent(name);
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
                if f.types
                    .get(name)
                    .is_some_and(|values| values.iter().filter(|t| t.starts_with('=')).count() > 1)
                    || aliases.contains_key(&key)
                {
                    let options = alternatives.entry(key.clone()).or_default();
                    options.push(dest);
                    aliases.insert(key, String::new());
                } else {
                    aliases.insert(key, dest);
                }
            }
        }
        let mut v = Self {
            files,
            gaps,
            defs: Arc::new(defs),
            aliases: Arc::new(aliases),
            bases: Arc::default(),
            linearizations: Arc::default(),
            obligations: Map::new(),
            unresolved: Set::new(),
            providers: Arc::default(),
            protocols: Set::new(),
            preserving_decorators: Set::new(),
            spellings: Arc::default(),
            transfer_names: Set::new(),
            paths,
            timings: Map::new(),
            idioms: vec![],
            packages: Map::new(),
        };
        for key in v.aliases.keys() {
            let dest = v.expand(key);
            let choices = if dest == "?" {
                v.alias_choices(key, &alternatives)
            } else {
                Set::from([dest])
            };
            for dest in choices {
                if last(key) != last(&dest) {
                    Arc::make_mut(&mut v.spellings)
                        .entry(dest)
                        .or_default()
                        .insert(last(key).to_owned());
                }
            }
        }
        v.timings.insert("tables", now.elapsed().as_micros());
        for (n, (p, i)) in v.defs.iter() {
            let f = &v.files[p];
            let u = &f.facts.units[*i];
            if u.kind == "class" {
                let b = u
                    .bases
                    .iter()
                    .map(|s| v.resolve(f, parent(&u.name), bare(s)))
                    .collect();
                Arc::make_mut(&mut v.bases).insert(n.clone(), b);
            }
        }
        v.protocols = v
            .bases
            .iter()
            .filter(|(_, bases)| bases.iter().any(|b| last(b) == "Protocol"))
            .map(|(id, _)| id.clone())
            .collect();
        let mut orders = Map::new();
        for class in v.bases.keys() {
            if linearize(class, &v.bases, &mut orders, 0).is_none() {
                v.gaps.push(json!({"path":v.defs[class].0,"cause":"cyclic, inconsistent or excessively deep hierarchy","class":class}));
            }
        }
        v.linearizations = Arc::new(orders);
        let timer = std::time::Instant::now();
        v.collect_obligations();
        v.timings.insert("obligations", timer.elapsed().as_micros());
        v
    }
    pub fn unit(&self, id: &str) -> Option<&Unit> {
        let (p, i) = self.defs.get(id)?;
        self.files[p].facts.units.get(*i)
    }
    pub fn describe(&self, id: &str) -> Value {
        let Some((p, _)) = self.defs.get(id) else {
            return Value::Null;
        };
        let enclosing = self.unit(parent(id)).filter(|u| u.kind == "class");
        json!({"id":id,"path":p,"content_hash":self.files[p].hash,"unit":self.unit(id),"enclosing_class":enclosing})
    }
    /// Find spellings through ambiguous re-exports without selecting a branch.
    fn alias_choices(&self, id: &str, alternatives: &Map<String, Vec<String>>) -> Set<String> {
        let mut queue = vec![id.to_owned()];
        let mut seen = Set::new();
        let mut result = Set::new();
        while let Some(n) = queue.pop() {
            if !seen.insert(n.clone()) {
                continue;
            }
            if seen.len() > 1024 {
                break;
            }
            let mut prefix = n.as_str();
            loop {
                if let Some(dest) = self.aliases.get(prefix) {
                    if let Some(options) = alternatives.get(prefix) {
                        queue.extend(
                            options
                                .iter()
                                .map(|o| format!("{}{}", o, &n[prefix.len()..])),
                        );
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
        result
    }

    /// Follow renamed modules and re-exports, including prefixes of dotted names.
    fn expand(&self, n: &str) -> String {
        let mut cur = n.to_string();
        for _ in 0..32 {
            let mut key = cur.as_str();
            loop {
                if let Some(a) = self.aliases.get(key) {
                    if a == key && self.defs.contains_key(key) {
                        return cur;
                    }
                    if a.is_empty() || a == key {
                        return "?".into();
                    }
                    cur = format!("{}{}", a, &cur[key.len()..]);
                    break;
                }
                if !key.contains('.') {
                    return cur;
                }
                key = parent(key);
            }
        }
        "?".into()
    }
    /// Python methods do not close over their class namespace. Class body
    /// expressions themselves do see names assigned earlier in the class.
    fn outer<'a>(&self, f: &File, scope: &'a str) -> &'a str {
        let mut next = parent(scope);
        if self
            .defs
            .get(&f.module)
            .is_some_and(|(p, _)| p.ends_with(".py") || p.ends_with(".pyi"))
        {
            while !next.is_empty() && self.bases.contains_key(&join(&f.module, next)) {
                next = parent(next);
            }
        }
        next
    }

    fn resolve(&self, f: &File, mut scope: &str, n: &str) -> String {
        let first = n.split('.').next().unwrap_or("");
        loop {
            let local = join(scope, first);
            let id = join(&f.module, &local);
            if self.defs.contains_key(&id)
                || self.aliases.contains_key(&id)
                || f.facts.types.contains_key(&local)
            {
                return self.expand(&join(&f.module, &join(scope, n)));
            }
            if scope.is_empty() {
                break;
            }
            scope = self.outer(f, scope);
        }
        if self.defs.contains_key(n) {
            n.into()
        } else {
            self.expand(n)
        }
    }
    fn binding<'a>(
        &self,
        f: &'a File,
        mut scope: &str,
        n: &str,
    ) -> Option<(&'a String, &'a Vec<String>)> {
        loop {
            let key = join(scope, n);
            if let Some(pair) = f.facts.types.get_key_value(&key) {
                return Some(pair);
            }
            if scope.is_empty() {
                return None;
            }
            scope = self.outer(f, scope);
        }
    }
    fn ancestors(&self, c: &str) -> Vec<String> {
        if let Some(order) = self.linearizations.get(c) {
            return order.clone();
        }
        let mut todo = vec![c.to_string()];
        let mut result = vec![];
        while let Some(n) = todo.pop() {
            if result.contains(&n) {
                continue;
            }
            if let Some(b) = self.bases.get(&n) {
                todo.extend(b.iter().rev().cloned());
            }
            result.push(n);
        }
        result
    }
    fn member(&self, c: &str, m: &str) -> Option<String> {
        self.ancestors(c)
            .into_iter()
            .map(|n| join(&n, m))
            .map(|id| {
                if self.aliases.contains_key(&id) {
                    self.expand(&id)
                } else {
                    id
                }
            })
            .find(|id| self.defs.contains_key(id))
    }
    /// Getter, setter and deleter may have the same spelling. Their encounter
    /// order (the #2 suffix in an id) can differ between base and subclass.
    fn corresponding(&self, class: &str, target: &str) -> Option<String> {
        let name = last(target);
        let Some(kind @ ("get" | "set" | "delete")) = self.unit(target).map(|u| u.kind) else {
            return self.member(class, name);
        };
        for owner in self.ancestors(class) {
            let id = join(&owner, name);
            if self.unit(&id).is_some_and(|u| u.kind == kind) {
                return Some(id);
            }
            let prefix = format!("{id}#");
            if let Some((name, _)) = self
                .defs
                .range(prefix.clone()..)
                .take_while(|(name, _)| name.starts_with(&prefix))
                .find(|(name, _)| self.unit(name).is_some_and(|u| u.kind == kind))
            {
                return Some(name.clone());
            }
        }
        None
    }

    fn location(&self, path: &str, s: &Site) -> Value {
        let f = &self.files[path];
        let line = |offset| f.facts.newlines.partition_point(|n| *n < offset) + 1;
        let mut location = json!({"path":path,"content_hash":f.hash,"start":s.start,"end":s.end,
            "line":line(s.start),"end_line":line(s.end.saturating_sub(1)),
            "owner":join(&f.module,&f.facts.units[s.owner].name)});
        if s.owner == 0
            && let Some(unit) = f
                .facts
                .units
                .iter()
                .skip(1)
                .rev()
                .find(|u| u.start <= s.start && u.end >= s.end)
        {
            location["on_definition"] = json!(join(&f.module, &unit.name));
        }
        location
    }
    /// Record inheritance and protocol witnesses. A role can itself supply another role.
    fn collect_obligations(&mut self) {
        let timer = std::time::Instant::now();
        let mut obs: Map<(String, String), Vec<Value>> = Map::new();
        let mut roles: Map<String, Set<String>> = Map::new();
        roles.insert("typing.Callable".into(), Set::from(["__call__".into()]));
        roles.insert(
            "collections.abc.Callable".into(),
            Set::from(["__call__".into()]),
        );
        for (n, (path, i)) in self.defs.iter() {
            let u = &self.files[path].facts.units[*i];
            if !self.bases.contains_key(parent(n)) {
                continue;
            }
            let m = last(n);
            if let Some(contract) = &u.convention {
                obs.entry((n.clone(), contract.clone()))
                    .or_default()
                    .push(json!({"kind":"convention","path":path}));
                continue;
            }
            if matches!(m, "__init__" | "__new__" | "constructor") {
                continue;
            }
            let c = parent(n);
            if self.protocols.contains(c) {
                roles.entry(c.into()).or_default().insert(m.into());
            }
            for base in self.ancestors(c).into_iter().skip(1) {
                if let Some(d) = self.corresponding(&base, n)
                    && parent(&d) == base
                {
                    obs.entry((n.clone(), d))
                        .or_default()
                        .push(json!({"kind":"inheritance","path":path,"start":u.start}));
                }
            }
        }
        for role in &self.protocols {
            for parent in self.ancestors(role).into_iter().skip(1) {
                if let Some(names) = roles.get(&parent).cloned() {
                    roles.entry(role.clone()).or_default().extend(names);
                }
            }
        }
        self.timings.insert("roles", timer.elapsed().as_micros());
        let transfers = self.transfers(&roles);
        let mut providers: Map<String, Set<String>> = Map::new();
        self.timings
            .insert("transfers", timer.elapsed().as_micros());
        for c in self.bases.keys() {
            for b in self.ancestors(c) {
                providers.entry(b).or_default().insert(c.clone());
            }
        }
        for (c, bases) in self.bases.iter() {
            if bases.len() < 2 {
                continue;
            }
            let mut picked = Map::new();
            for a in self.ancestors(c) {
                let prefix = format!("{a}.");
                for d in self
                    .defs
                    .range(prefix.clone()..)
                    .map(|p| p.0)
                    .take_while(|n| n.starts_with(&prefix))
                {
                    let m = last(d);
                    if parent(d) != a || matches!(m, "__init__" | "__new__" | "constructor") {
                        continue;
                    }
                    let kind = self.unit(d).map(|u| u.kind);
                    let first = picked.entry((m, kind)).or_insert(d);
                    if **first != *d {
                        obs.entry(((*first).clone(), d.clone()))
                            .or_default()
                            .push(json!({"kind":"inheritance","class":c,"path":self.defs[c].0}));
                    }
                }
            }
        }
        loop {
            let mut expand = false;
            for (t, r, _) in &transfers {
                let from = providers.get(t).cloned().unwrap_or_default();
                if from.is_empty() || self.unresolved.contains(t) {
                    expand |= self.unresolved.insert(r.clone());
                }
                for c in from {
                    expand |= providers.entry(r.clone()).or_default().insert(c);
                }
            }
            if !expand {
                break;
            }
        }
        for (t, r, witness) in transfers {
            for k in providers.get(&t).into_iter().flatten() {
                for m in &roles[&r] {
                    if let Some(id) = self.member(k, m) {
                        let decl = self.member(&r, m).unwrap_or_else(|| join(&r, m));
                        if id != decl {
                            obs.entry((id, decl))
                                .or_default()
                                .push(json!({"kind":"hand_over","location":witness}));
                        }
                    }
                }
            }
        }
        for witnesses in obs.values_mut() {
            let mut seen = Set::new();
            witnesses.retain(|w| seen.insert(w.to_string()));
        }
        self.providers = Arc::new(providers);
        self.obligations = obs;
    }
}

impl View {
    /// Resolve an exact name or an unambiguous suffix from a command-line query.
    pub fn target(&self, name: &str) -> Result<String, String> {
        if self.defs.contains_key(name) {
            return Ok(name.into());
        }
        let suffix = format!(".{name}");
        let mut found = self.defs.keys().filter(|n| n.ends_with(&suffix));
        let id = found.next().ok_or_else(|| format!("unknown unit {name}"))?;
        if found.next().is_some() {
            return Err(format!("ambiguous unit {name}, include the module"));
        }
        Ok(id.clone())
    }
    fn obligation(&self, i: &str, d: &str, w: &[Value]) -> Value {
        json!({"implementation":i,"declaration":d,
               "documented":self.unit(d).is_some_and(|u|!u.doc.is_empty()),"witnesses":w})
    }
    /// Report both directions of a contract, once per implementation and declaration.
    pub fn bindings(&self, target: Option<&str>) -> Vec<Value> {
        self.obligations
            .iter()
            .filter(|((i, d), _)| target.is_none_or(|t| t == i || t == d))
            .map(|((i, d), w)| self.obligation(i, d, w))
            .collect()
    }
    /// Find the members visible through a module or a class. Redirecting a
    /// package's Writer can change writer.save() in a file that uses Writer
    /// only in an annotation. The class itself is not a sufficient target.
    fn visible_members(&self, id: &str) -> Map<String, String> {
        let mut members = Map::new();
        if !matches!(self.unit(id).map(|u| u.kind), Some("module" | "class")) {
            return members;
        }
        for owner in self.ancestors(id) {
            let prefix = format!("{owner}.");
            for name in self
                .defs
                .range(prefix.clone()..)
                .map(|p| p.0)
                .take_while(|n| n.starts_with(&prefix))
                .chain(
                    self.aliases
                        .range(prefix.clone()..)
                        .map(|p| p.0)
                        .take_while(|n| n.starts_with(&prefix)),
                )
            {
                let suffix = &name[prefix.len()..];
                if !suffix.contains('.') {
                    members
                        .entry(suffix.to_owned())
                        .or_insert_with(|| self.expand(name));
                }
            }
        }
        members
    }

    /// Compare definitions and resolution endpoints even if both implementations stayed unchanged.
    pub fn changes(&self, old: &Self) -> Value {
        let mut units = vec![];
        let mut bindings = vec![];
        let mut targets = Set::new();
        let shared = Arc::ptr_eq(&self.defs, &old.defs);
        let ids: Set<_> = if shared {
            self.files
                .iter()
                .filter(|(p, f)| f.hash != old.files[*p].hash)
                .flat_map(|(_, f)| f.facts.units.iter().map(|u| join(&f.module, &u.name)))
                .collect()
        } else {
            self.defs.keys().chain(old.defs.keys()).cloned().collect()
        };
        for id in &ids {
            if self.unit(id).map(|u| &u.hash) != old.unit(id).map(|u| &u.hash) {
                units.push(json!({"id":id,"old":old.describe(id),"new":self.describe(id)}));
                targets.insert(id.clone());
            }
        }
        if !shared {
            let mut swapped = vec![];
            for n in self
                .aliases
                .keys()
                .chain(old.aliases.keys())
                .collect::<Set<_>>()
            {
                let a = old.expand(n);
                let b = self.expand(n);
                if a != b {
                    targets.extend([a.clone(), b.clone()]);
                    bindings.push(json!({"name":n,"old":a,"new":b}));
                    if old.aliases.contains_key(n) && self.aliases.contains_key(n) {
                        swapped.push((n.clone(), a, b));
                    }
                }
            }
            // Follow nested exports once per pair. Two packages may re-export
            // each other or offer several public spellings for the same class.
            let mut visited = Set::new();
            while let Some((name, a, b)) = swapped.pop() {
                if !visited.insert((a.clone(), b.clone())) {
                    continue;
                }
                let before = old.visible_members(&a);
                let after = self.visible_members(&b);
                for key in before.keys().chain(after.keys()).collect::<Set<_>>() {
                    let (left, right) = (before.get(key), after.get(key));
                    if left == right {
                        continue;
                    }
                    let child = join(&name, key);
                    targets.extend(left.into_iter().chain(right).cloned());
                    bindings.push(json!({"name":child,"old":left,"new":right}));
                    if let (Some(left), Some(right)) = (left, right) {
                        swapped.push((child, left.clone(), right.clone()));
                    }
                }
            }
            for c in self
                .bases
                .keys()
                .chain(old.bases.keys())
                .collect::<Set<_>>()
            {
                if old.ancestors(c) == self.ancestors(c) {
                    continue;
                }
                let mut members = Set::new();
                for view in [old, self] {
                    for base in view.ancestors(c) {
                        let prefix = format!("{base}.");
                        for n in view
                            .defs
                            .range(prefix.clone()..)
                            .map(|p| p.0)
                            .take_while(|n| n.starts_with(&prefix))
                        {
                            members.insert(last(n));
                        }
                    }
                }
                for m in members {
                    let a = old.member(c, m);
                    let b = self.member(c, m);
                    if a != b {
                        targets.extend(a.iter().chain(&b).cloned());
                        bindings.push(json!({"name":join(c,m),"old":a,"new":b}));
                    }
                }
            }
        }
        targets.retain(|id| old.defs.contains_key(id) || self.defs.contains_key(id));
        // A moved or removed witness doesn't invalidate a surviving obligation.
        let difference = |view: &View, other: &View| {
            view.obligations
                .iter()
                .filter(|(pair, _)| !other.obligations.contains_key(*pair))
                .map(|((i, d), w)| view.obligation(i, d, w))
                .collect::<Vec<_>>()
        };
        json!({"units":units,"bindings":bindings,"candidates":targets,
               "added_obligations":difference(self,old),"removed_obligations":difference(old,self)})
    }
    fn direct(&self, path: &str, f: &File, s: &Site) -> String {
        let scope = f.facts.scope_name(s.scope);
        if matches!(s.kind, "alias" | "import") {
            self.expand(&relative(f, path, &s.expr))
        } else {
            self.resolve(f, scope, &s.expr)
        }
    }
    /// No declaration of this name is possible in the known hierarchy, including
    /// subclasses and structural providers. A dynamic or external base defeats the proof.
    fn lacks(&self, k: &str, m: &str) -> bool {
        if self.unresolved.contains(k) || self.protocols.contains(k) {
            return false;
        }
        self.providers.get(k).is_some_and(|providers| {
            providers.iter().all(|c| {
                self.member(c, m).is_none()
                    && self.ancestors(c).iter().all(|base| {
                        if matches!(
                            base.as_str(),
                            "object" | "builtins.object" | "typing.Generic" | "typing.Protocol"
                        ) {
                            return true;
                        }
                        self.defs.get(base).is_some_and(|(path, i)| {
                            let facts = &self.files[path].facts;
                            let u = &facts.units[*i];
                            u.kind == "class"
                                && !facts.dynamic.contains(&u.name)
                                && !facts.types.contains_key(&join(&u.name, m))
                        })
                    })
            })
        })
    }

    /// super starts just after the lexical class in the *instance's* MRO.
    /// A subclass can insert another implementation between this class and its base.
    fn super_dispatch(&self, class: &str, target: &str) -> (&'static str, String) {
        let select = |receiver: &str| {
            let order = self.linearizations.get(receiver)?;
            let start = order.iter().position(|c| c == class)?;
            order[start + 1..]
                .iter()
                .map(|base| join(base, last(target)))
                .find(|id| self.defs.contains_key(id))
        };
        if select(class).as_deref() == Some(target) {
            return ("reaches", "next declaration in lookup order".into());
        }
        if self.providers.get(class).is_none_or(|providers| {
            providers
                .iter()
                .any(|c| select(c).is_none_or(|id| id == target))
        }) {
            return ("unknown", "cooperative super".into());
        }
        (
            "ruled_out",
            "another declaration follows the class in every known lookup order".into(),
        )
    }

    fn dispatch(&self, k: &str, target: &str) -> (&'static str, String) {
        if matches!(k, "None" | "null" | "undefined" | "NoneType") {
            return ("ruled_out", "null receiver".into());
        }
        let class = parent(target);
        let m = last(target);
        if k == types::BUDGET {
            return ("unknown", "receiver lookup budget exhausted".into());
        }
        let id = self.corresponding(k, target).or_else(|| {
            matches!(k, "typing.Callable" | "collections.abc.Callable").then(|| join(k, m))
        });
        if id.as_deref() == Some(target) {
            return ("reaches", target.into());
        }
        let possible = self.providers.get(k).is_some_and(|providers| {
            providers
                .iter()
                .any(|n| self.corresponding(n, target).as_deref() == Some(target))
        });
        let Some(id) = id else {
            if possible && self.bases.contains_key(k) {
                return ("reaches", format!("{class} supplies {m}"));
            }
            if self.lacks(k, m) {
                return ("ruled_out", format!("no {m} on {k} or its providers"));
            }
            return ("unknown", format!("unresolved member on {k}"));
        };
        if possible && self.obligations.contains_key(&(target.into(), id.clone())) {
            return ("covered", id);
        }
        if self.unresolved.contains(k) || possible {
            return ("unknown", format!("possible provider of {id}"));
        }
        ("ruled_out", format!("different member {id}"))
    }
    /// Find candidate locations in this view. Callers retain evidence from both versions.
    pub fn impact(
        &self,
        target: &str,
        selectors: bool,
        other: &Self,
        hints: &[Value],
    ) -> Vec<Value> {
        let mut out = vec![];
        let present = self.unit(target);
        let Some(unit) = present.or_else(|| other.unit(target)) else {
            return out;
        };
        let m = last(target);
        let class = parent(target);
        let member_target =
            self.bases.contains_key(class) || present.is_none() && other.bases.contains_key(class);
        if unit.convention.is_some() && member_target {
            return out;
        }
        let ctor = matches!(m, "__init__" | "__new__" | "constructor");
        let select = self.obligations.keys().any(|(i, d)| {
            i == target && (selectors || self.unit(d).is_none_or(|u| u.doc.is_empty()))
        });
        let mut names = Set::from([m]);
        let mut classes = Set::new();
        if ctor || select {
            let hierarchy = if present.is_some() { self } else { other };
            for c in hierarchy.bases.keys() {
                if hierarchy.corresponding(c, target).as_deref() == Some(target) {
                    names.insert(last(c));
                    classes.insert(c.as_str());
                }
            }
        }
        for dest in classes.iter().copied().chain([target]) {
            if let Some(aliases) = other.spellings.get(dest) {
                names.extend(aliases.iter().map(String::as_str));
            }
            if let Some(aliases) = self.spellings.get(dest) {
                names.extend(aliases.iter().map(String::as_str));
            }
        }
        let module_call = m == "forward"
            && self.ancestors(class).iter().any(|b| {
                matches!(
                    b.as_str(),
                    "torch.nn.Module"
                        | "torch.nn.modules.Module"
                        | "torch.nn.modules.module.Module"
                )
            });
        let thread_start = m == "run"
            && self
                .ancestors(class)
                .iter()
                .any(|b| b == "threading.Thread");
        match m {
            "forward" if module_call => {
                names.insert("__call__");
            }
            "run" if thread_start => {
                names.insert("start");
            }
            "close" => {
                names.insert("closing");
            }
            _ => {}
        }
        let implicit = module_call
            || matches!(
                m,
                "__call__" | "__getattr__" | "__getattribute__" | "__setattr__" | "__delattr__"
            );
        for (function, member, _) in &self.idioms {
            if member == m {
                names.insert(last(function));
                if let Some(aliases) = self.spellings.get(function) {
                    names.extend(aliases.iter().map(String::as_str));
                }
            }
        }
        if m == "close"
            && let Some(aliases) = self.spellings.get("contextlib.closing")
        {
            names.extend(aliases.iter().map(String::as_str));
        }
        let mut work = Set::new();
        for (i, f) in self.files.values().enumerate() {
            for n in &names {
                if let Some(entries) = f.facts.uses.get(*n) {
                    work.extend(entries.iter().map(|j| (i, *j as usize)));
                }
            }
        }
        let package_hit =
            self.bases.contains_key(class) && self.packages.values().any(|names| names.contains(m));
        if implicit || select || unit.kind == "module" || ctor || package_hit {
            for (i, f) in self.files.values().enumerate() {
                for (j, s) in f.facts.sites.iter().enumerate() {
                    if (implicit || ctor || package_hit) && s.kind == "call"
                        || implicit && matches!(s.kind, "read" | "write" | "delete")
                        || select && matches!(s.kind, "reference" | "read")
                        || unit.kind == "module" && matches!(s.kind, "import" | "alias")
                    {
                        work.insert((i, j));
                    }
                }
            }
        }
        for (i, j) in work {
            let path = &self.paths[i];
            let f = &self.files[path];
            if !f.review {
                continue;
            }
            let s = &f.facts.sites[j];
            let scope = f.facts.scope_name(s.scope);
            if matches!(s.kind, "assign" | "store" | "return") {
                continue;
            }
            let direct = self.direct(path, f, s);
            let mut kind = if s.kind == "receiver" {
                "reference"
            } else {
                s.kind
            };
            let recv = s.expr.rsplit_once('.').map(|p| p.0);
            let mut claims = vec![];
            let mut origins = vec![];
            let mut inferred = None;
            if (unit.kind == "set" && kind != "write")
                || (unit.kind == "delete" && kind != "delete")
                || (unit.kind == "get" && matches!(kind, "write" | "delete"))
            {
                continue;
            }
            let possible_transfer = package_hit
                && s.kind == "call"
                && self
                    .packages
                    .contains_key(direct.split('.').next().unwrap_or(""))
                && s.args.iter().any(|a| {
                    self.types(f, scope, a)
                        .iter()
                        .any(|t| self.dispatch(t, target).0 != "ruled_out")
                });
            let (answer, reason) = if s.kind == "text" || s.kind == "lookup" {
                ("unknown", "text candidate".into())
            } else if unit.kind == "module" {
                if !matches!(s.kind, "import" | "alias") {
                    continue;
                }
                let raw = relative(f, path, &s.expr);
                if raw != target
                    && !raw
                        .strip_prefix(target)
                        .is_some_and(|tail| tail.starts_with('.'))
                    && direct != target
                    && parent(&direct) != target
                {
                    continue;
                }
                ("reaches", "import executes module".into())
            } else if s.kind == "import" {
                continue;
            } else if direct == target
                || target
                    .strip_prefix(&direct)
                    .is_some_and(|tail| tail.starts_with('#'))
            {
                if kind == "alias" {
                    kind = "import";
                }
                if unit.kind == "class" && kind == "call" {
                    kind = "construct";
                }
                ("reaches", direct)
            } else if classes.contains(direct.as_str())
                && (!ctor || matches!(s.kind, "call" | "name_in_text"))
            {
                kind = if ctor { "construct" } else { "select" };
                ("reaches", direct)
            } else if s.kind == "name_in_text" {
                continue;
            } else if select
                && matches!(s.kind, "reference" | "read")
                && self
                    .types(f, scope, &s.expr)
                    .iter()
                    .any(|k| classes.contains(k.as_str()))
            {
                kind = "select";
                ("reaches", "concrete value".into())
            } else if possible_transfer
                && !self
                    .idioms
                    .iter()
                    .any(|(fun, member, _)| member == m && fun == &direct)
                && direct != "contextlib.closing"
            {
                kind = "hand_over";
                (
                    "unknown",
                    format!("dependency {direct} may invoke {m} on an argument"),
                )
            } else if ctor && s.kind == "call" && s.expr == "super" {
                kind = "construct";
                self.super_dispatch(&join(&f.module, parent(scope)), target)
            } else if ctor && s.kind == "call" && self.binding(f, scope, &s.expr).is_some() {
                kind = "construct";
                if self.types(f, scope, &s.expr).iter().any(|t| {
                    t == &format!("type[{class}]")
                        || t == &format!("Type[{class}]")
                        || s.expr == "cls" && t == class
                }) {
                    ("reaches", "declared class value".into())
                } else {
                    ("unknown", "construction through value".into())
                }
            } else if member_target {
                let custom = self
                    .idioms
                    .iter()
                    .find(|(fun, member, _)| member == m && fun == &direct);
                let operand = match (m, last(&s.expr), s.kind) {
                    (_, _, "call") if custom.is_some() => match custom.unwrap().2 {
                        Some(index) => s.args.get(index).map(String::as_str),
                        None => recv,
                    },
                    ("close", _, "call") if direct == "contextlib.closing" => {
                        s.args.first().map(String::as_str)
                    }
                    ("__getattribute__" | "__getattr__", _, "call")
                        if matches!(
                            direct.as_str(),
                            "getattr" | "hasattr" | "builtins.getattr" | "builtins.hasattr"
                        ) =>
                    {
                        s.args.first().map(String::as_str)
                    }
                    ("__setattr__", _, "call")
                        if matches!(direct.as_str(), "setattr" | "builtins.setattr") =>
                    {
                        s.args.first().map(String::as_str)
                    }
                    ("__delattr__", _, "call")
                        if matches!(direct.as_str(), "delattr" | "builtins.delattr") =>
                    {
                        s.args.first().map(String::as_str)
                    }
                    ("__getattr__" | "__getattribute__", _, "read" | "call")
                    | ("__setattr__", _, "write")
                    | ("__delattr__", _, "delete") => recv,
                    ("forward", "__call__", "call") if module_call => recv,
                    ("run", "start", "call") if thread_start => recv,
                    (_, n, _)
                        if n == m || self.spellings.get(target).is_some_and(|a| a.contains(n)) =>
                    {
                        recv
                    }
                    ("__call__" | "forward", _, "call")
                        if (m == "__call__" || module_call) && !self.defs.contains_key(&direct) =>
                    {
                        Some(s.expr.as_str())
                    }
                    _ => continue,
                };
                let Some(x) = operand else {
                    continue;
                };
                let evidence = self.evidence(f, scope, x);
                let types = evidence.types;
                claims = evidence.claims;
                origins = evidence.origins;
                let mut best = ("unknown", "no receiver information".into());
                let mut first = true;
                for t in types {
                    let result = if module_call
                        && last(&s.expr) != "forward"
                        && self.member(&t, "__call__").is_some_and(|d| {
                            !matches!(
                                parent(&d),
                                "torch.nn.Module"
                                    | "torch.nn.modules.Module"
                                    | "torch.nn.modules.module.Module"
                            )
                        }) {
                        (
                            "unknown",
                            "override of Module.__call__ may bypass forward".into(),
                        )
                    } else if last(&s.expr) != m
                        && self
                            .spellings
                            .get(target)
                            .is_some_and(|a| a.contains(last(&s.expr)))
                    {
                        match self.member(&t, last(&s.expr)) {
                            Some(id) if id == target => {
                                ("reaches", format!("member alias of {id}"))
                            }
                            _ => ("unknown", "ambiguous member alias".into()),
                        }
                    } else {
                        self.dispatch(&t, target)
                    };
                    if first || rank(result.0) > rank(best.0) {
                        best = result;
                    }
                    first = false;
                }
                if best.0 == "unknown"
                    && let Some(hint) = hints
                        .iter()
                        .find(|h| h["path"] == *path && h["start"] == s.start)
                    && let Some(ty) = hint["receiver_type"].as_str()
                {
                    let k = self.resolve(f, scope, ty);
                    if self.bases.contains_key(&k) {
                        best = self.dispatch(&k, target);
                        inferred = Some(k);
                    }
                }
                if best.0 == "covered"
                    && let Some(guards) = f.facts.guards.get(&(s.owner, x.to_string()))
                {
                    for guard in guards {
                        let narrowed = self.resolve(f, scope, guard);
                        if narrowed == class || self.member(&narrowed, m).as_deref() == Some(target)
                        {
                            best = ("reaches", "concrete type guard".into());
                            break;
                        } else if !self.bases.contains_key(&narrowed) {
                            best = ("unknown", "unresolved type guard".into());
                        }
                    }
                }
                if matches!(x, "super()" | "super") {
                    best = self.super_dispatch(&join(&f.module, parent(scope)), target);
                }
                best
            } else if self.defs.contains_key(&direct) && self.binding(f, scope, &s.expr).is_none() {
                ("ruled_out", format!("resolves to {direct}"))
            } else {
                (
                    "unknown",
                    format!("cannot establish destination of {}", s.expr),
                )
            };
            let (answer, reason) = if present.is_none() && matches!(answer, "covered" | "reaches") {
                (
                    "unknown",
                    "target exists only in the comparison view".into(),
                )
            } else {
                (answer, reason)
            };
            let mut row = self.location(path, s);
            row["target"] = json!(target);
            row["kind"] = json!(kind);
            row["answer"] = json!(answer);
            row["reason"] = json!(reason);
            row["expression"] = json!(s.expr);
            if let Some(ty) = inferred {
                row["type_hint"] = json!(ty);
            }
            if !claims.is_empty() {
                row["claim"] = claims[0].clone();
                row["claims"] = json!(claims);
            }
            if answer == "unknown" && !origins.is_empty() {
                row["origins"] = json!(origins);
            }
            if answer == "covered" {
                row["declaration"] = json!(reason);
            }
            if !s.args.is_empty() && matches!(s.kind, "name_in_text") {
                row["key_path"] = json!(s.args[0]);
                row["arguments"] = json!(s.args[1..]);
                row["owner"] = json!({"path":path,"key_path":s.args[0]});
            }
            out.push(row);
        }
        if select {
            for ((implementation, decl), witnesses) in &self.obligations {
                if implementation != target
                    || !selectors && self.unit(decl).is_some_and(|u| !u.doc.is_empty())
                {
                    continue;
                }
                for w in witnesses {
                    let mut row = w["location"].clone();
                    let Some(path) = row["path"].as_str() else {
                        continue;
                    };
                    if !self.files[path].review
                        || out.iter().any(|s| {
                            s["kind"] == "select" && s["path"] == path && s["start"] == row["start"]
                        })
                    {
                        continue;
                    }
                    row["target"] = json!(target);
                    row["kind"] = json!("select");
                    row["answer"] = json!("reaches");
                    row["reason"] = json!(format!("hand-over to {decl}"));
                    out.push(row);
                }
            }
        }
        out
    }
    pub fn callees(&self, target: &str) -> Vec<Value> {
        let Some((p, i)) = self.defs.get(target) else {
            return vec![];
        };
        let f = &self.files[p];
        let mut results = vec![];
        for s in &f.facts.sites {
            if s.owner != *i || !matches!(s.kind, "call" | "read" | "decorate" | "implicit") {
                continue;
            }
            let mut ids = Set::new();
            let d = self.direct(p, f, s);
            if self.defs.contains_key(&d) {
                ids.insert(d);
            }
            if let Some((x, m)) = s.expr.rsplit_once('.') {
                for t in self.types(f, f.facts.scope_name(s.scope), x) {
                    if let Some(id) = self.member(&t, m) {
                        ids.insert(id);
                    }
                }
            }
            results.push(json!({"site":self.location(p,s),"expression":s.expr,"definitions":ids.iter().map(|id|self.describe(id)).collect::<Vec<_>>()}));
        }
        results
    }
    pub fn lint(&self) -> Vec<Value> {
        let mut result = vec![];
        let names: Set<_> = self.defs.keys().map(|n| last(n)).collect();
        for (path, f) in &self.files {
            if !f.review {
                continue;
            }
            for (offset, msg) in &f.facts.lint {
                result.push(json!({"path":path,"start":offset,"message":msg}));
            }
            for (key, offset) in &f.facts.claims {
                result.push(json!({"path":path,"start":offset,"message":format!("check declared type of {key}")}));
            }
            for s in &f.facts.sites {
                if s.kind == "call"
                    && let Some((x, m)) = s.expr.rsplit_once('.')
                    && names.contains(m)
                    && self
                        .types(f, f.facts.scope_name(s.scope), x)
                        .iter()
                        .any(|k| !self.bases.contains_key(k))
                {
                    result.push(json!({"site":self.location(path,s),"message":format!("unknown receiver {x} for {m}")}));
                }
            }
        }
        result
    }
}
/// C3 merge for Python classes. A single prototype chain has the same order.
fn linearize(
    class: &str,
    bases: &Map<String, Vec<String>>,
    memo: &mut Map<String, Vec<String>>,
    depth: usize,
) -> Option<Vec<String>> {
    if let Some(order) = memo.get(class) {
        return Some(order.clone());
    }
    if depth > 128 {
        return None;
    }
    let Some(parents) = bases.get(class) else {
        return Some(vec![class.into()]);
    };
    let mut sequences = vec![];
    for p in parents {
        sequences.push(linearize(p, bases, memo, depth + 1)?);
    }
    sequences.push(parents.clone());
    let mut order = vec![class.to_owned()];
    loop {
        sequences.retain(|s| !s.is_empty());
        if sequences.is_empty() {
            break;
        }
        let next = sequences
            .iter()
            .map(|s| &s[0])
            .find(|n| !sequences.iter().any(|s| s[1..].contains(n)))?
            .clone();
        for s in &mut sequences {
            if s[0] == next {
                s.remove(0);
            }
        }
        order.push(next);
    }
    memo.insert(class.into(), order.clone());
    Some(order)
}
fn rank(s: &str) -> u8 {
    match s {
        "reaches" => 3,
        "unknown" => 2,
        "covered" => 1,
        _ => 0,
    }
}
