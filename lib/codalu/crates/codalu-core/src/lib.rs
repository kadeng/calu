//! Per-file facts and resolution for one immutable checkout view.
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};
pub mod resolve;

/// Hash bytes for content and view identities.
pub fn digest(bytes: &[u8]) -> String {
    blake3::hash(bytes).to_hex().to_string()
}

/// A definition relative to the importable module. Offsets count decoded UTF-8 bytes.
#[derive(Default, Debug, Serialize, Clone)]
pub struct Unit {
    pub name: String,
    pub kind: &'static str,
    pub start: u32,
    pub end: u32,
    pub signature: String,
    pub doc: String,
    pub bases: Vec<String>,
    pub returns: String,
    /// A language-wide promise such as Python iteration has no per-use sites.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub convention: Option<String>,
    pub params: Vec<(String, String)>,
    /// The actual return annotation stays in the contract, even if a wrapper hides it.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub decorators: Vec<String>,
    /// Overload signatures share their callers with the implementation.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub overloads: Vec<Unit>,
    #[serde(skip)]
    pub overload: bool,
    pub hash: String,
}

/// A callback can have its own parameters without being a separate review unit.
#[derive(Debug, PartialEq, Eq, Copy, Clone)]
pub enum Scope {
    Unit(u32),
    Local(u32),
}

/// A possible use. The owner indexes Facts.units.
#[derive(Debug, PartialEq)]
pub struct Site {
    pub owner: usize,
    /// Lexical lookup scope. A class body uses class locals while executing in its parent.
    pub scope: Scope,
    pub start: u32,
    pub end: u32,
    pub kind: &'static str,
    pub expr: compact_str::CompactString,
    pub args: Vec<String>,
}

/// One file's syntax facts, independent of its path.
#[derive(Debug, Default)]
pub struct Facts {
    pub newlines: Vec<u32>,
    pub uses: std::collections::HashMap<String, Vec<u32>>,
    pub units: Vec<Unit>,
    pub sites: Vec<Site>,
    pub local_scopes: Vec<String>,
    pub imports: BTreeMap<String, String>,
    /// JS import spellings retain both the module specifier and the export name.
    /// Their destination depends on which files are present in a particular view.
    pub specifiers: BTreeMap<String, (String, String)>,
    pub exports: BTreeSet<String>,
    pub export_all: Vec<String>,
    /// Other destinations of a conditional import. They retain search spellings.
    pub alternatives: BTreeMap<String, Vec<String>>,
    pub value_aliases: BTreeMap<String, String>,
    pub types: BTreeMap<String, Vec<String>>,
    /// Upper bounds of type parameters, indexed by lexical name.
    pub type_bounds: BTreeMap<String, String>,
    /// Concrete types selected in a unit, including class patterns and instanceof.
    pub guards: BTreeMap<(usize, String), Vec<String>>,
    /// Classes whose index signatures or fallback hooks permit arbitrary members.
    pub dynamic: BTreeSet<String>,
    pub claims: BTreeMap<String, u32>,
    pub gaps: Vec<String>,
    pub lint: Vec<(u32, String)>,
}

/// Join a qualified name, allowing an empty module or scope.
pub fn join(scope: &str, name: &str) -> String {
    if scope.is_empty() {
        name.into()
    } else if name.is_empty() {
        scope.into()
    } else {
        format!("{scope}.{name}")
    }
}

impl Facts {
    /// Hash only a unit's own source. Keep nested declaration names in the parent
    /// so adding, removing or renaming a definition still changes its namespace.
    pub fn finish(mut self, text: &str) -> Self {
        let mut children = vec![Vec::new(); self.units.len()];
        let mut stack = vec![0];
        for (i, u) in self.units.iter().enumerate().skip(1) {
            while stack.len() > 1 && self.units[*stack.last().unwrap()].end <= u.start {
                stack.pop();
            }
            children[*stack.last().unwrap()].push(i);
            stack.push(i);
        }
        for (i, nested) in children.iter().enumerate() {
            let unit = &self.units[i];
            let mut hash = blake3::Hasher::new();
            hash.update(unit.doc.as_bytes());
            let mut start = unit.start as usize;
            for &j in nested {
                let child = &self.units[j];
                if (child.start as usize) < start || child.end > unit.end {
                    continue;
                }
                hash.update(&text.as_bytes()[start..child.start as usize]);
                hash.update(b"\0")
                    .update(child.name.as_bytes())
                    .update(b"\0");
                start = child.end as usize;
            }
            hash.update(&text.as_bytes()[start..unit.end as usize]);
            self.units[i].hash = hash.finalize().to_hex().to_string();
        }
        self
    }

    /// Start a file with a top-level owner at index zero.
    pub fn new(text: &str) -> Self {
        Self {
            newlines: text.match_indices('\n').map(|(i, _)| i as u32).collect(),
            units: vec![Unit {
                kind: "module",
                end: text.len() as u32,
                hash: digest(text.as_bytes()),
                ..Unit::default()
            }],
            ..Self::default()
        }
    }
    /// Record a definition. Preserve distinct overloads and accessors.
    pub fn define(&mut self, mut unit: Unit, source: &str) -> usize {
        // Implementations and overload signatures are adjacent in both languages.
        // Stubs with no implementation keep their final signature as the main unit.
        if let Some(previous) = self.units.last_mut()
            && previous.overload
            && previous.name == unit.name
        {
            let mut earlier = std::mem::take(previous);
            unit.overloads = std::mem::take(&mut earlier.overloads);
            unit.start = earlier.start;
            unit.overloads.push(earlier);
            *previous = unit;
            return self.units.len() - 1;
        }
        unit.hash = digest(&source.as_bytes()[unit.start as usize..unit.end as usize]);
        if self.units.iter().any(|u| u.name == unit.name) {
            let base = unit.name.clone();
            let mut i = 2;
            while self.units.iter().any(|u| u.name == unit.name) {
                unit.name = format!("{base}#{i}");
                i += 1;
            }
        }
        self.units.push(unit);
        self.units.len() - 1
    }
    /// Record a scoped import or alias. Rebinding makes its destination ambiguous.
    pub fn alias(&mut self, key: String, dest: String) {
        let prior = self
            .imports
            .entry(key.clone())
            .or_insert_with(|| dest.clone());
        if *prior != dest {
            let all = self.alternatives.entry(key).or_default();
            if !prior.is_empty() {
                all.push(std::mem::take(prior));
            }
            if !all.contains(&dest) {
                all.push(dest);
            }
        }
    }
    /// Remember the narrowing for the entire unit. We never exclude a site just
    /// because it occurs outside a branch whose condition we recognize.
    pub fn guard(&mut self, owner: usize, operand: &str, ty: &str) {
        self.guards
            .entry((owner, operand.into()))
            .or_default()
            .push(ty.into());
    }

    /// Record one possible declared type or assignment, with ? denoting uncertainty.
    pub fn bind(&mut self, key: String, value: String) {
        let types = self.types.entry(key).or_default();
        if !types.contains(&value) {
            types.push(value);
        }
    }
    /// Record the use and any argument expressions without retaining the source buffer.
    pub fn site(
        &mut self,
        owner: usize,
        start: u32,
        end: u32,
        kind: &'static str,
        expr: &str,
        args: Vec<String>,
    ) {
        self.uses
            .entry(resolve::last(expr).to_string())
            .or_default()
            .push(self.sites.len() as u32);
        self.sites.push(Site {
            owner,
            scope: Scope::Unit(owner as u32),
            start,
            end,
            kind,
            expr: expr.into(),
            args,
        });
    }
    /// Add a lexical scope for an expression, retaining its enclosing owner.
    pub fn local_scope(&mut self, parent: &str, offset: u32) -> Scope {
        let index = self.local_scopes.len();
        self.local_scopes
            .push(join(parent, &format!("<local@{offset}>")));
        Scope::Local(index as u32)
    }

    pub fn scope_name(&self, scope: Scope) -> &str {
        match scope {
            Scope::Unit(i) => &self.units[i as usize].name,
            Scope::Local(i) => &self.local_scopes[i as usize],
        }
    }

    /// Preserve current word hits when parsing fails.
    pub fn broken(text: &str, reason: String) -> Self {
        let mut f = Self::new(text);
        f.gaps.push(reason);
        for word in text
            .split(|c: char| !c.is_alphanumeric() && c != '_')
            .filter(|s| !s.is_empty())
        {
            let pos = (word.as_ptr() as usize - text.as_ptr() as usize) as u32;
            f.site(0, pos, pos + word.len() as u32, "text", word, vec![]);
        }
        f
    }
}
