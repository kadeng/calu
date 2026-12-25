//! Names and members in languages with packages, overloads and extension functions.
//!
//! Files with [`crate::Facts::scoping`] differ from the others in four ways, and this module
//! holds the tables and lookups for them:
//!
//! | Rule of the language | What it needs here |
//! |---|---|
//! | Files of one package see each other's top-level names | `packages`: qualified name to every unit that declares it |
//! | One name can stand for several functions, also across files | lookups return all of them; [`fits`] sorts out the ones a call can't mean |
//! | A class belongs to an interface only if it names it | [`View::run_by`] and the obligations follow the written base classes |
//! | A top-level name can be private to its file | such a unit is only found from its own file |
//!
//! `types::scoping` finds what an expression in such a file means, and `impact::scoping`
//! decides the sites.

use super::{
    File, Files, Map, Obligations, Set, Unit, View, Witness, bare, calls, join, last, parent,
};
use crate::jvm::property_accessors;
use crate::{CallShape, Language};
use std::sync::Arc;

/// Lookup tables over all files of a view that have [`crate::Facts::scoping`].
#[derive(Default)]
pub(super) struct Tables {
    /// Qualified name of a top-level declaration, without the file that holds it, to its units
    /// in path order. Declarations private to a file are left out.
    pub packages: Map<String, Vec<String>>,
    /// Bare name to every function and method of that name that has parameters.
    pub callables: Map<String, Vec<String>>,
    /// Bare names of all fields and properties.
    pub values: Set<String>,
    /// Bare names of everything that is declared in a class.
    pub members: Set<String>,
}

/// Put a name into a package.
///
/// Args:
/// - `space`: Qualified package, possibly empty or only a `project::` prefix.
/// - `name`: Name inside it.
///
/// Returns:
/// The qualified name.
pub(super) fn qualify(space: &str, name: &str) -> String {
    if space.ends_with("::") {
        format!("{space}{name}")
    } else {
        join(space, name)
    }
}

impl File {
    /// Name the package the file belongs to in the view's namespace.
    ///
    /// Returns:
    /// The package with the file's `project::` prefix, if it has one. `None` for a language
    /// without packages of this kind.
    pub fn package(&self) -> Option<String> {
        let package = &self.facts.scoping.as_ref()?.package;
        Some(match self.module.split_once("::") {
            Some((project, _)) => format!("{project}::{package}"),
            None => package.clone(),
        })
    }
}

/// Build the tables and give every public top-level declaration an alias under its qualified
/// name, so that imports, configuration files and string literals can name it without knowing
/// its file.
///
/// A name with several declarations gets the class among them, since only a class can have
/// names below it, or the one that the others implement for their platforms. Without exactly
/// one such the alias is ambiguous.
///
/// Args:
/// - `files`: All files of the view.
/// - `aliases`: Alias table to extend. Entries that exist are kept.
/// - `alternatives`: Destinations of ambiguous aliases, to extend.
///
/// Returns:
/// The tables.
pub(super) fn index(
    files: &Files,
    aliases: &mut Map<String, String>,
    alternatives: &mut Map<String, Vec<String>>,
) -> Tables {
    let mut tables = Tables::default();
    let mut classes: Map<String, Vec<String>> = Map::new();
    let mut expected: Map<String, Vec<String>> = Map::new();
    for file in files.values() {
        let Some(package) = file.package() else {
            continue;
        };
        let local: Set<&str> = file
            .facts
            .units
            .iter()
            .filter(|u| u.kind == "class")
            .map(|u| u.name.as_str())
            .collect();
        let is_class = |name: &str| local.contains(name);
        for unit in &file.facts.units {
            let id = join(&file.module, &unit.name);
            let name = last(&unit.name);
            if matches!(unit.kind, "function" | "method") && !unit.params.is_empty() {
                tables
                    .callables
                    .entry(name.to_owned())
                    .or_default()
                    .push(id.clone());
            }
            if is_class(parent(&unit.name)) {
                tables.members.insert(name.to_owned());
            }
            if unit.kind == "get" {
                tables.values.insert(name.to_owned());
            }
            if unit.name.is_empty() || unit.name.contains('.') || unit.declared.file_private {
                continue;
            }
            let public = qualify(&package, name);
            if matches!(unit.kind, "class" | "alias") {
                classes.entry(public.clone()).or_default().push(id.clone());
            }
            if unit.declared.expected {
                expected.entry(public.clone()).or_default().push(id.clone());
            }
            tables.packages.entry(public).or_default().push(id);
        }
        for key in file.facts.types.keys() {
            if is_class(parent(key)) {
                tables.values.insert(last(key).to_owned());
                tables.members.insert(last(key).to_owned());
            }
        }
    }
    for (public, ids) in &tables.packages {
        // Without a package the name would be one any other language could use.
        if !public.contains('.') || aliases.contains_key(public) {
            continue;
        }
        let one = |table: &Map<String, Vec<String>>| match table.get(public).map(Vec::as_slice) {
            Some([only]) => Some(only.clone()),
            _ => None,
        };
        let target = match ids.as_slice() {
            [only] => only.clone(),
            // A name for several platforms stands for the declaration they share.
            _ if let Some(only) = one(&expected).or_else(|| one(&classes)) => only,
            _ => {
                alternatives.insert(public.clone(), ids.clone());
                String::new()
            }
        };
        aliases.insert(public.clone(), target);
    }
    tables
}

/// Check whether a call can mean a function, by the number and names of its arguments.
///
/// Args:
/// - `language`: Language of the call, which decides how an argument is read.
/// - `shape`: What the function takes ([`Unit::call_shape`]). Every call fits an absent one.
/// - `args`: Written arguments. A function literal after the parentheses counts as one.
///
/// Returns:
/// False only if the call passes too many arguments, too few, or a name the function lacks.
pub(super) fn fits<'a>(
    language: Language,
    shape: Option<&CallShape>,
    args: impl IntoIterator<Item = &'a str>,
) -> bool {
    let Some(shape) = shape else {
        return true;
    };
    let mut count = 0;
    let mut spread = false;
    for arg in args {
        count += 1;
        match calls::parse_call_arg(language, arg) {
            calls::ParsedArg::Positional(_) => {}
            calls::ParsedArg::Spread(_) => spread = true,
            calls::ParsedArg::Keyword(name, _) => {
                if !shape.has_kwargs && !shape.kw_names.iter().any(|known| known == name) {
                    return false;
                }
            }
        }
    }
    spread || count >= shape.min_pos && shape.max_pos.is_none_or(|most| count <= most)
}

/// Check whether two members of the same name can be the same operation, so that one can
/// override the other.
///
/// Args:
/// - `a`: One member.
/// - `b`: The other one.
///
/// Returns:
/// True if both are the same kind of accessor or both are no accessor, they take the same
/// number of parameters, and both or neither extend another type.
fn same_operation(a: &Unit, b: &Unit) -> bool {
    let accessor = |u: &Unit| matches!(u.kind, "get" | "set").then_some(u.kind);
    accessor(a) == accessor(b)
        && (a.kind == "class") == (b.kind == "class")
        && a.params.len() == b.params.len()
        && a.declared.receiver.is_some() == b.declared.receiver.is_some()
}

/// Check whether the parameters of two functions are written with the same type names.
///
/// Args:
/// - `a`: One function.
/// - `b`: The other one, with as many parameters.
///
/// Returns:
/// True if each pair of parameters names the same type or an array of it, packages and type
/// arguments aside.
fn same_parameters(a: &Unit, b: &Unit) -> bool {
    a.params.iter().zip(&b.params).all(|((_, x), (_, y))| {
        let arrays = |ty: &str| ty.matches("[]").count();
        last(bare(x)) == last(bare(y)) && arrays(x) == arrays(y)
    })
}

impl View {
    /// List a definition and the others of the same name in the same place.
    ///
    /// Args:
    /// - `id`: Qualified ID without a `#N` suffix.
    ///
    /// Returns:
    /// The indexed ones of `id`, `id#2`, `id#3` and so on.
    pub(super) fn variants(&self, id: &str) -> Vec<String> {
        let prefix = format!("{id}#");
        let numbered = self
            .defs
            .range(prefix.clone()..)
            .map(|(name, _)| name)
            .take_while(|name| name.starts_with(&prefix))
            .filter(|name| name[prefix.len()..].bytes().all(|b| b.is_ascii_digit()));
        self.defs
            .get_key_value(id)
            .map(|(name, _)| name)
            .into_iter()
            .chain(numbered)
            .cloned()
            .collect()
    }

    /// List the members of a name that an instance of a class has.
    ///
    /// Args:
    /// - `class`: Qualified class ID.
    /// - `name`: Bare member name.
    ///
    /// Returns:
    /// Own and inherited members, nearest class first, without those another one in the list
    /// overrides.
    pub(super) fn members(&self, class: &str, name: &str) -> Vec<String> {
        let mut out: Vec<String> = vec![];
        for owner in self.ancestors(class).iter() {
            let own = self.variants(&join(owner, name));
            let new: Vec<_> = own
                .into_iter()
                .filter(|id| {
                    !out.iter().any(|nearer| {
                        matches!((self.unit(nearer), self.unit(id)), (Some(a), Some(b))
                            if same_operation(a, b))
                    })
                })
                .collect();
            out.extend(new);
        }
        out
    }

    /// Find what an instance of a class runs for an operation that `target` declares.
    ///
    /// Args:
    /// - `class`: Qualified class ID.
    /// - `target`: ID of a member, which gives the name, the kind and the parameters.
    ///
    /// Returns:
    /// The nearest member with a body, or without one the nearest declaration. More than one
    /// only if the parameters leave open which of several overloads corresponds. Empty if the
    /// class has no such member, or a plain field takes the place of the property.
    pub(super) fn run_by(&self, class: &str, target: &str) -> Vec<String> {
        let Some(wanted) = self.unit(target) else {
            return vec![];
        };
        let mut declared = vec![];
        for owner in self.ancestors(class).iter() {
            let mut own = self.variants(&join(owner, last(target)));
            own.retain(|id| {
                self.unit(id).is_some_and(|u| same_operation(u, wanted))
                    && self.corresponds(id, target)
            });
            let is_exact = |id: &String| self.unit(id).is_some_and(|u| same_parameters(u, wanted));
            if declared.iter().any(is_exact) {
                own.retain(is_exact);
            }
            if own.iter().any(|id| id == target) {
                own = vec![target.to_owned()];
            } else if own.len() > 1 {
                let same: Vec<_> = own
                    .iter()
                    .filter(|id| self.unit(id).is_some_and(|u| same_parameters(u, wanted)))
                    .cloned()
                    .collect();
                if !same.is_empty() {
                    own = same;
                }
            }
            let field = matches!(wanted.kind, "get" | "set")
                && self.defs.get(owner).is_some_and(|(path, i)| {
                    let facts = &self.files[path].facts;
                    let key = join(&facts.units[*i].name, last(target));
                    facts.types.contains_key(&key)
                });
            if own.is_empty() {
                if field {
                    return declared;
                }
            } else if own
                .iter()
                .all(|id| self.unit(id).is_some_and(|u| u.declared.is_abstract))
            {
                if declared.is_empty() {
                    declared = own;
                }
            } else {
                return own;
            }
        }
        declared
    }

    /// Check whether two members are declared alike, so that one takes the place of the other.
    ///
    /// Args:
    /// - `a`: Qualified ID of one member.
    /// - `b`: ID of the other one, with the same name.
    ///
    /// Returns:
    /// True if they are the same kind of member and their parameters have the same types.
    pub(super) fn is_same_member(&self, a: &str, b: &str) -> bool {
        matches!((self.unit(a), self.unit(b)), (Some(a), Some(b))
            if same_operation(a, b) && same_parameters(a, b))
    }

    /// Check whether two members with the same number of parameters are no two overloads.
    ///
    /// Args:
    /// - `id`: One member.
    /// - `target`: Another one of the same name.
    ///
    /// Returns:
    /// False if no class can override one of them, if one is in a base class of the other's
    /// class and the other does not say that it overrides something, or if it overrides another
    /// overload, by its parameter types.
    fn corresponds(&self, id: &str, target: &str) -> bool {
        let (home, other) = (parent(id), parent(target));
        let (Some(a), Some(b)) = (self.unit(id), self.unit(target)) else {
            return false;
        };
        if home == other {
            return true;
        }
        if a.declared.is_fixed || b.declared.is_fixed {
            return false;
        }
        if same_parameters(a, b) {
            return true;
        }
        let below = |lower: &str, upper: &str| self.ancestors(lower).iter().any(|c| c == upper);
        let (lower, upper) = if below(home, other) {
            (a, target)
        } else if below(other, home) {
            (b, id)
        } else {
            return true;
        };
        lower.declared.overrides
            && !self
                .variants(&join(parent(upper), last(upper)))
                .iter()
                .any(|sibling| {
                    self.unit(sibling)
                        .is_some_and(|u| same_operation(u, lower) && same_parameters(u, lower))
                })
    }

    /// Find a member that takes a call before `target` and that no other class overrides.
    ///
    /// Args:
    /// - `class`: Qualified ID of the class that the call names or whose object it is on.
    /// - `target`: ID of a member of another class with the same name.
    ///
    /// Returns:
    /// The member with the same parameters in `class` or in a base class that comes before the
    /// one of `target`, or `None`.
    pub(super) fn fixed_before(&self, class: &str, target: &str) -> Option<String> {
        let wanted = self.unit(target)?;
        self.ancestors(class)
            .iter()
            .take_while(|owner| *owner != parent(target))
            .flat_map(|owner| self.variants(&join(owner, last(target))))
            .find(|id| {
                self.unit(id).is_some_and(|u| {
                    u.declared.is_fixed && same_operation(u, wanted) && same_parameters(u, wanted)
                })
            })
    }

    /// Find the object whose members the name of a class gives access to.
    ///
    /// Args:
    /// - `class`: Qualified class ID.
    ///
    /// Returns:
    /// ID of the class's own companion object, or `None`.
    pub(super) fn companion(&self, class: &str) -> Option<String> {
        let (path, i) = self.defs.get(class)?;
        let file = &self.files[path];
        let scoping = file.facts.scoping.as_ref()?;
        let local = scoping.companions.get(&file.facts.units[*i].name)?;
        Some(join(&file.module, local))
    }

    /// Find the units that a fully qualified name stands for.
    ///
    /// Args:
    /// - `name`: Package, then a declaration, then possibly names nested in it.
    ///
    /// Returns:
    /// Every overload, also from several files; empty if the view has no such declaration.
    pub(super) fn qualified(&self, name: &str) -> Vec<String> {
        if let Some(ids) = self.packages.get(name) {
            return ids.clone();
        }
        let id = self.expand(name);
        let found = self.variants(&id);
        if !found.is_empty() || !self.bases.contains_key(parent(&id)) {
            return found;
        }
        self.members(parent(&id), last(&id))
    }

    /// Find the units a name means in one package or class that a file has opened.
    ///
    /// Args:
    /// - `f`: File that uses the name. It also sees its own private declarations.
    /// - `space`: One entry of `File::namespaces`.
    /// - `name`: Bare name.
    ///
    /// Returns:
    /// Every declaration of the name.
    pub(super) fn in_namespace(&self, f: &File, space: &str, name: &str) -> Vec<String> {
        let mut found = self.qualified(&qualify(space, name));
        if f.package().as_deref() == Some(space) {
            for id in self.variants(&join(&f.module, name)) {
                if !found.contains(&id) {
                    found.push(id);
                }
            }
        }
        found
    }

    /// Resolve the name of a type, an object or a package member in a file with
    /// [`crate::Facts::scoping`].
    ///
    /// The nearest declaration counts: the scopes around the place, with the nested classes
    /// that a class inherits, then the imports, then the opened packages. Where a class and a
    /// function share a name, the class is meant, because only it can be a type or have names
    /// below it. The name of a type alias stands for the type.
    ///
    /// Args:
    /// - `f`: File in which the name occurs.
    /// - `scope`: Starting scope, relative to the file.
    /// - `n`: Name, possibly dotted.
    ///
    /// Returns:
    /// A unit ID, or the qualified spelling of an unindexed name. For a local value, the value's
    /// scoped name, which is no unit.
    pub(super) fn scoped_name(&self, f: &File, scope: &str, n: &str) -> String {
        let (first, rest) = n.split_once('.').unwrap_or((n, ""));
        let prefer_class = |ids: Vec<String>| {
            let is = |id: &String, shared: bool| {
                self.unit(id).is_some_and(|u| {
                    matches!(u.kind, "class" | "alias") && (u.declared.expected || !shared)
                })
            };
            let class = ids.iter().find(|id| is(id, true));
            let class = class.or_else(|| ids.iter().find(|id| is(id, false)));
            class.or(ids.first()).cloned()
        };
        let mut at = scope;
        while !at.is_empty() {
            let id = join(&f.module, at);
            let owners = if self.bases.contains_key(&id) {
                self.ancestors(&id).into_owned()
            } else {
                vec![id]
            };
            let own = owners
                .iter()
                .flat_map(|owner| self.variants(&join(owner, first)))
                .collect();
            if let Some(found) = prefer_class(own) {
                return self.behind_alias(&join(&found, rest));
            }
            if f.facts.types.contains_key(&join(at, first)) {
                return join(&f.module, &join(at, n));
            }
            at = parent(at);
        }
        let key = join(&f.module, first);
        if self.aliases.contains_key(&key) {
            return self.behind_alias(&self.expand_from(Some(&f.module), &join(&f.module, n)));
        }
        for tier in &f.namespaces {
            let found = tier
                .iter()
                .flat_map(|space| self.in_namespace(f, space, first))
                .collect();
            if let Some(found) = prefer_class(found) {
                return self.behind_alias(&join(&found, rest));
            }
        }
        let package = f
            .facts
            .scoping
            .as_ref()
            .and_then(|s| (s.implicit_package)(first));
        match package.filter(|_| !self.aliases.contains_key(n) && !self.defs.contains_key(n)) {
            Some(package) => join(package, n),
            None => self.behind_alias(&self.expand(n)),
        }
    }

    /// Look up a type alias that is a unit of its own.
    ///
    /// Args:
    /// - `id`: Qualified ID.
    ///
    /// Returns:
    /// The file, the file-local name and the written type, or `None` for another unit.
    pub(super) fn alias_unit(&self, id: &str) -> Option<(&File, &str, &str)> {
        let (path, i) = self.defs.get(id)?;
        let file = &self.files[path];
        let unit = &file.facts.units[*i];
        let text = file.facts.type_aliases.get(&unit.name)?;
        (unit.kind == "alias").then_some((file, &unit.name, text))
    }

    /// Replace a type alias by the type it stands for, as long as that is a plain name.
    ///
    /// Args:
    /// - `id`: Unit ID or unindexed name.
    ///
    /// Returns:
    /// The type's name, or `id` itself for everything that is no alias, for an alias of a
    /// type with arguments, and after 16 steps.
    fn behind_alias(&self, id: &str) -> String {
        let mut id = id.to_owned();
        for _ in 0..16 {
            let Some((file, name, text)) = self.alias_unit(&id) else {
                break;
            };
            if bare(text) != text || text == "?" {
                break;
            }
            let next = self.scoped_name(file, parent(name), text);
            if next == id {
                break;
            }
            id = next;
        }
        id
    }

    /// Register under which other names code uses a unit: an import can rename one of several
    /// overloads, a type alias stands for a class, a class's name for its companion object, the
    /// compiler writes members from a constructor, and Java calls the accessors of a Kotlin
    /// property.
    pub(super) fn index_scoped_spellings(&mut self) {
        let mut found: Vec<(String, String)> = vec![];
        let has_java = self.files.values().any(|f| f.language == Language::Java);
        for file in self.files.values() {
            let Some(scoping) = &file.facts.scoping else {
                continue;
            };
            for (name, raw) in &file.facts.imports {
                let options = file.facts.alternatives.get(name);
                let raws = options.into_iter().flatten().chain([raw]);
                for raw in raws.filter(|raw| !raw.is_empty()) {
                    let raw = file.links.get(raw).unwrap_or(raw);
                    for id in self.qualified(raw) {
                        found.push((id, last(name).to_owned()));
                    }
                }
            }
            for unit in file.facts.units.iter().filter(|u| u.kind == "alias") {
                let id = join(&file.module, &unit.name);
                found.push((self.behind_alias(&id), last(&unit.name).to_owned()));
            }
            let properties = file.facts.units.iter();
            for unit in properties.filter(|u| has_java && matches!(u.kind, "get" | "set")) {
                let id = join(&file.module, &unit.name);
                let names = property_accessors(last(&unit.name));
                found.extend(names.map(|name| (id.clone(), name)));
            }
            for (class, companion) in &scoping.companions {
                found.push((join(&file.module, companion), last(class).to_owned()));
            }
            for (member, source) in &scoping.generated {
                found.push((join(&file.module, source), last(member).to_owned()));
            }
        }
        let spellings = Arc::make_mut(&mut self.spellings);
        for (id, name) in found {
            if last(&id) != name {
                spellings.entry(id).or_default().insert(name);
            }
        }
    }

    /// Record which member owes which declaration its contract, by the written base classes.
    ///
    /// Args:
    /// - `obs`: Obligation table to extend, with [`Witness::Inheritance`] entries.
    pub(super) fn collect_overrides(&self, obs: &mut Obligations) {
        for class in self.bases.keys() {
            if !self.is_scoped(class) {
                continue;
            }
            let order = self.ancestors(class);
            for owner in order.iter().skip(1) {
                let prefix = format!("{owner}.");
                let declarations = self
                    .defs
                    .range(prefix.clone()..)
                    .map(|(id, _)| id)
                    .take_while(|id| id.starts_with(&prefix))
                    .filter(|id| parent(id) == owner && last(id) != "constructor")
                    .filter(|id| self.unit(id).is_some_and(|u| u.kind != "class"));
                for declaration in declarations {
                    for member in self.run_by(class, declaration) {
                        let home = parent(&member);
                        // A member that a base class already owes the declaration needs no
                        // second witness from each subclass.
                        if member != *declaration
                            && self.unit_convention(&member).is_none()
                            && (home == class || !self.ancestors(home).contains(owner))
                        {
                            obs.entry((member, declaration.clone()))
                                .or_default()
                                .push(Witness::Inheritance(class.clone()));
                        }
                    }
                }
            }
        }
    }

    /// Record which generated member owes which declaration its contract: the accessor that a
    /// record header makes can implement a method of an interface. The constructor stands for it.
    ///
    /// Args:
    /// - `obs`: Obligation table to extend, with [`Witness::Inheritance`] entries.
    pub(super) fn collect_generated_overrides(&self, obs: &mut Obligations) {
        for file in self.files.values() {
            let generated = file.facts.scoping.iter().flat_map(|s| &s.generated);
            for (member, source) in generated {
                let class = join(&file.module, parent(member));
                for owner in self.ancestors(&class).iter().skip(1) {
                    for id in self.variants(&join(owner, last(member))) {
                        if self.unit(&id).is_some_and(|u| u.params.is_empty()) {
                            obs.entry((join(&file.module, source), id))
                                .or_default()
                                .push(Witness::Inheritance(class.clone()));
                        }
                    }
                }
            }
        }
    }

    /// Find the declaration that a class for one platform implements.
    ///
    /// Args:
    /// - `f`: File of the class.
    /// - `unit`: The class.
    ///
    /// Returns:
    /// The class of the same qualified name that is marked as such, or `None`.
    pub(super) fn shared_declaration(&self, f: &File, unit: &Unit) -> Option<String> {
        if !unit.declared.actual {
            return None;
        }
        let shared = self.expand(&qualify(&f.package()?, &unit.name));
        self.unit(&shared)
            .is_some_and(|u| u.declared.expected)
            .then_some(shared)
    }

    /// Check whether a unit belongs to a file with [`crate::Facts::scoping`].
    ///
    /// Args:
    /// - `id`: Qualified unit ID.
    ///
    /// Returns:
    /// True if the view has the unit and its file has these rules.
    pub(super) fn is_scoped(&self, id: &str) -> bool {
        self.defs
            .get(id)
            .is_some_and(|(path, _)| self.files[path].facts.scoping.is_some())
    }

    /// Find names that mean something else than in an earlier view, although neither the
    /// place nor a declaration changed, because the file opens another package.
    ///
    /// Args:
    /// - `old`: Earlier view of the same checkout.
    ///
    /// Returns:
    /// Per name its qualified name in the file, and the units it meant before and means now.
    pub(super) fn reopened_names(&self, old: &Self) -> Vec<(String, Vec<String>, Vec<String>)> {
        let mut out = vec![];
        for (path, file) in &self.files {
            let Some(before) = old.files.get(path) else {
                continue;
            };
            if before.namespaces == file.namespaces {
                continue;
            }
            let names: Set<&str> = before
                .facts
                .uses
                .keys()
                .chain(file.facts.uses.keys())
                .map(|name| name.as_str())
                .collect();
            for name in names {
                let find = |view: &View, f: &File| -> Vec<String> {
                    f.namespaces
                        .iter()
                        .map(|tier| {
                            tier.iter()
                                .flat_map(|space| view.in_namespace(f, space, name))
                                .collect::<Vec<_>>()
                        })
                        .find(|found| !found.is_empty())
                        .unwrap_or_default()
                };
                let (a, b) = (find(old, before), find(self, file));
                if a != b {
                    out.push((join(&file.module, name), a, b));
                }
            }
        }
        out
    }
}
