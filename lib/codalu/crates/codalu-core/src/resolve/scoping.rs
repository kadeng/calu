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

use super::types::{generic, parts};
use super::{
    File, Files, Map, Obligations, Set, Unit, View, Witness, bare, calls, join, last, parent,
};
use crate::jvm::property_accessors;
use crate::{Access, CallShape, Language, Site, SiteKind, Visibility};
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
    /// Name of an extension method in the package of the static class that holds it, to the
    /// methods: `shop.Format` for `Format` of the class `shop.Texts` in C#.
    pub extension_methods: Map<String, Vec<String>>,
    /// Class with several parts to all its parts, itself included, in path order.
    pub parts: Map<String, Vec<String>>,
}

/// Check whether every object is of a type.
///
/// Args:
/// - `ty`: Resolved name of a type.
///
/// Returns:
/// True for Kotlin's `Any`, Java's `Object` and C#'s `object`.
pub(super) fn is_top_type(ty: &str) -> bool {
    matches!(
        ty,
        "Any" | "kotlin.Any" | "java.lang.Object" | "object" | "System.Object"
    )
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

    /// List the packages that a place in the file sees without naming them.
    ///
    /// Args:
    /// - `scope`: Scope of the place.
    ///
    /// Returns:
    /// The entries of [`File::namespaces`], the nearest first. A C# file can have several
    /// namespaces side by side. Those that are not around the place are left out.
    pub(super) fn tiers(&self, scope: &str) -> impl Iterator<Item = &Vec<String>> {
        let scoping = self.facts.scoping.as_ref();
        let inner = scoping.map(|s| (&s.package, &s.inner_packages));
        let count = inner.map_or(0, |(_, inner)| inner.len());
        self.namespaces
            .iter()
            .enumerate()
            .filter_map(move |(i, tier)| {
                let is_elsewhere = i < count
                    && inner.is_some_and(|(package, inner)| {
                        let space = tier[0].rsplit("::").next().unwrap_or(&tier[0]);
                        let own = space.strip_prefix(package.as_str());
                        let own = own.map(|rest| rest.trim_start_matches('.'));
                        own.is_some_and(|own| {
                            let is_around = scope
                                .strip_prefix(own)
                                .is_some_and(|rest| rest.is_empty() || rest.starts_with('.'));
                            inner.contains(own) && !is_around
                        })
                    });
                (!is_elsewhere).then_some(tier)
            })
    }

    /// Check whether the file belongs to a package, without building its name.
    ///
    /// Args:
    /// - `space`: Package in the view's namespace.
    ///
    /// Returns:
    /// True if [`File::package`] is this one.
    fn is_in_package(&self, space: &str) -> bool {
        let Some(scoping) = &self.facts.scoping else {
            return false;
        };
        let own = match self.module.split_once("::") {
            Some((project, _)) => space
                .strip_prefix(project)
                .and_then(|rest| rest.strip_prefix("::")),
            None => Some(space),
        };
        own == Some(&scoping.package)
    }
}

/// Build the tables and give every public top-level declaration in a package an alias under its
/// qualified name, so that imports, configuration files and string literals can name it without
/// knowing its file.
///
/// A name with several declarations gets the class among them, since only a class can have
/// names below it, or the one that the others implement for their platforms. Several C# classes
/// of one name get the one with the fewest type parameters, and the first part of a `partial`
/// class. In every other case the alias is ambiguous.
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
    let mut partial: Map<String, Vec<String>> = Map::new();
    let mut arities: Map<String, usize> = Map::new();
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
        let inner = file.facts.scoping.as_ref().map(|s| &s.inner_packages);
        let is_top = |name: &str| {
            let around = parent(name);
            around.is_empty() || inner.is_some_and(|inner| inner.contains(around))
        };
        for unit in &file.facts.units {
            let id = join(&file.module, &unit.name);
            let name = last(&unit.name);
            if file.language == Language::CSharp && unit.kind == "class" {
                arities.insert(id.clone(), unit.declared.arity);
            }
            if unit.declared.is_partial {
                let full = qualify(&package, &join(parent(&unit.name), name));
                let full = format!("{full}`{}", unit.declared.arity);
                partial.entry(full).or_default().push(id.clone());
            }
            if file.language == Language::CSharp
                && unit.declared.receiver.is_some()
                && is_top(parent(&unit.name))
            {
                let space = parent(parent(&unit.name));
                let public = qualify(&qualify(&package, space), name);
                let methods = tables.extension_methods.entry(public).or_default();
                methods.push(id.clone());
            }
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
            if unit.name.is_empty() || !is_top(&unit.name) || unit.declared.file_private {
                continue;
            }
            let public = qualify(&package, &join(parent(&unit.name), name));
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
    let is_csharp = |id: &String| arities.contains_key(id);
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
            // Parts of one class, or classes with several numbers of type parameters. The first
            // part stands for all, and the class with the fewest parameters for a bare name.
            [first, ..] if classes.get(public) == Some(ids) && is_csharp(first) => {
                let arity = |id: &&String| arities.get(*id).copied().unwrap_or(0);
                ids.iter().min_by_key(arity).unwrap_or(first).clone()
            }
            // A name for several platforms stands for the declaration they share.
            _ if let Some(only) = one(&expected).or_else(|| one(&classes)) => only,
            _ => {
                alternatives.insert(public.clone(), ids.clone());
                String::new()
            }
        };
        aliases.insert(public.clone(), target);
    }
    for ids in partial.into_values().filter(|ids| ids.len() > 1) {
        for id in &ids {
            tables.parts.insert(id.clone(), ids.clone());
        }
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

/// Check whether a call can mean a function, by its arguments and its written type arguments.
///
/// Args:
/// - `f`: File of the call.
/// - `s`: The call.
/// - `unit`: The function.
/// - `args`: The arguments that are given for its parameters.
///
/// Returns:
/// False if [`fits`] is false, if a C# call writes another number of type arguments than the
/// function has type parameters, or if it writes none and the function's parameters don't show
/// them: `Query<Item>(sql)` never means `Query(string sql)`, and `Query(sql)` never means
/// `Query<T>(string sql)`.
pub(super) fn accepts<'a>(
    f: &File,
    s: &Site,
    unit: &Unit,
    args: impl IntoIterator<Item = &'a str>,
) -> bool {
    let written = s.qualifier.as_ref().filter(|_| s.access != Access::Path);
    let written = written.and_then(|count| count.parse::<usize>().ok());
    let is_inferred = f.language == Language::CSharp && s.kind == SiteKind::Call;
    written.map_or(!is_inferred || !unit.declared.needs_types, |count| {
        count == unit.declared.arity
    }) && fits(f.language, unit.call_shape.as_ref(), args)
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
/// number of parameters and C# type parameters, and both or neither extend another type.
fn same_operation(a: &Unit, b: &Unit) -> bool {
    let accessor = |u: &Unit| matches!(u.kind, "get" | "set").then_some(u.kind);
    accessor(a) == accessor(b)
        && (a.kind == "class") == (b.kind == "class")
        && a.params.len() == b.params.len()
        && a.declared.arity == b.declared.arity
        && a.declared.receiver.is_some() == b.declared.receiver.is_some()
}

/// Check whether the parameters of two functions are written with the same type names.
///
/// Args:
/// - `a`: One function.
/// - `b`: The other one, with as many parameters.
///
/// Returns:
/// True if each pair of parameters names the same type, packages and type arguments aside. An
/// array is another type than its element.
fn same_parameters(a: &Unit, b: &Unit) -> bool {
    let same = |((_, x), (_, y)): (&(String, String), &(String, String))| is_same_type(x, y);
    a.params.iter().zip(&b.params).all(same)
}

/// Check whether a written type is another one with something put in for type parameters.
///
/// Args:
/// - `x`: The type, `List[Order]`.
/// - `y`: The one with type parameters, `List[T]`.
/// - `is_type_parameter`: Says whether a name is one of them.
///
/// Returns:
/// True if they differ only where `y` has a type parameter.
fn fills(x: &str, y: &str, is_type_parameter: &dyn Fn(&str) -> bool) -> bool {
    if is_type_parameter(y) {
        return true;
    }
    if let (Some(x), Some(y)) = (x.strip_suffix("[]"), y.strip_suffix("[]")) {
        return fills(x, y, is_type_parameter);
    }
    let (Some((_, xs)), Some((_, ys))) = (generic(x), generic(y)) else {
        return is_same_type(x, y);
    };
    let (xs, ys) = (parts(xs, ','), parts(ys, ','));
    last(bare(x)) == last(bare(y))
        && xs.len() == ys.len()
        && xs
            .iter()
            .zip(ys)
            .all(|(x, y)| fills(x, y, is_type_parameter))
}

/// Check whether two written types have the same name.
///
/// Args:
/// - `x`: One type.
/// - `y`: The other one.
///
/// Returns:
/// True for the same type, packages and type arguments aside. An array is another type than its
/// element, and `int?` in C# is another type than `int` and than `long?`.
fn is_same_type(x: &str, y: &str) -> bool {
    let arrays = |ty: &str| ty.matches("[]").count();
    if let (Some(("Nullable", x)), Some(("Nullable", y))) = (generic(x), generic(y)) {
        return is_same_type(x, y);
    }
    last(bare(x)) == last(bare(y)) && arrays(x) == arrays(y)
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
    /// replaces ([`View::replaces`]), and without C# members that only an interface shows. An
    /// inherited overload with other parameter types stays.
    pub(super) fn members(&self, class: &str, name: &str) -> Vec<String> {
        let mut out: Vec<String> = vec![];
        if !self.members.contains(name) {
            return out;
        }
        for owner in self.ancestors(class).iter() {
            let own = self.variants(&join(owner, name));
            let new: Vec<_> = own
                .into_iter()
                .filter(|id| {
                    let is_hidden = |u: &Unit| u.declared.visibility == Visibility::Interface;
                    !self.unit(id).is_some_and(is_hidden)
                })
                .filter(|id| !out.iter().any(|nearer| self.replaces(nearer, id)))
                .collect();
            out.extend(new);
        }
        out
    }

    /// Check whether a member overrides or hides one that a class farther up declares.
    ///
    /// Args:
    /// - `nearer`: ID of the member that comes first in the lookup order.
    /// - `farther`: ID of the other one, with the same name.
    ///
    /// Returns:
    /// True if both are the same operation and their parameters have the same types, or if
    /// `nearer` is in a class below and can override `farther` with types put in for type
    /// parameters.
    fn replaces(&self, nearer: &str, farther: &str) -> bool {
        let (Some(a), Some(b)) = (self.unit(nearer), self.unit(farther)) else {
            return false;
        };
        same_operation(a, b)
            && (same_parameters(a, b)
                || self
                    .ancestors(parent(nearer))
                    .iter()
                    .any(|class| class == parent(farther))
                    && self.corresponds(nearer, farther))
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

    /// Check whether two members with the same number of parameters can be the same operation in
    /// two classes.
    ///
    /// Args:
    /// - `id`: One member.
    /// - `target`: Another one of the same name.
    ///
    /// Returns:
    /// True for two members of the same class ID, also for two overloads. For two parts of a
    /// class, true only if the parameters have the same types. Otherwise false if no class can
    /// override one of them, or if one only hides the other. If the parameter types differ and
    /// one class is below the other, also false in two cases: the lower member neither says that
    /// it overrides something nor fills in type parameters ([`View::fills_types`]), or its
    /// parameter types are those of another overload in the upper class.
    fn corresponds(&self, id: &str, target: &str) -> bool {
        let (home, other) = (parent(id), parent(target));
        let (Some(a), Some(b)) = (self.unit(id), self.unit(target)) else {
            return false;
        };
        if home == other {
            return true;
        }
        if self.is_same_class(home, other) {
            return same_parameters(a, b);
        }
        if a.declared.is_fixed || b.declared.is_fixed {
            return false;
        }
        if self.hides(id, target) || self.hides(target, id) {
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
        (lower.declared.overrides || self.fills_types(lower, upper))
            && !self
                .variants(&join(parent(upper), last(upper)))
                .iter()
                .any(|sibling| {
                    self.unit(sibling)
                        .is_some_and(|u| same_operation(u, lower) && same_parameters(u, lower))
                })
    }

    /// Check whether a C# method can implement one of a generic interface.
    ///
    /// Args:
    /// - `lower`: Method of a class below the interface.
    /// - `upper`: Qualified ID of a method with as many parameters.
    ///
    /// Returns:
    /// True if `upper` is in an interface and its parameters have the same types, once something
    /// is put in for its type parameters: `Handle(Order order)` for `Handle(T message)`.
    fn fills_types(&self, lower: &Unit, upper: &str) -> bool {
        let Some((path, i)) = self.defs.get(upper) else {
            return false;
        };
        let file = &self.files[path];
        let unit = &file.facts.units[*i];
        let is_type_parameter = |word: &str| {
            [parent(&unit.name), unit.name.as_str()]
                .iter()
                .any(|scope| file.facts.type_bounds.contains_key(&join(scope, word)))
        };
        file.language == Language::CSharp
            && self
                .unit(parent(upper))
                .is_some_and(|u| u.declared.is_interface)
            && lower
                .params
                .iter()
                .zip(&unit.params)
                .all(|((_, x), (_, y))| fills(x, y, &is_type_parameter))
    }

    /// Check whether code can name a member of a class.
    ///
    /// Args:
    /// - `f`: File of the code.
    /// - `scope`: Scope of the code.
    /// - `id`: The member.
    ///
    /// Returns:
    /// False if the member's [`Visibility`] excludes it. The view doesn't know the assemblies, so
    /// only the same namespace counts as the C# assembly.
    pub(super) fn can_name(&self, f: &File, scope: &str, id: &str) -> bool {
        let Some((path, i)) = self.defs.get(id) else {
            return false;
        };
        let file = &self.files[path];
        let is_near = || file.package() == f.package();
        let class = parent(id);
        let mut around = vec![];
        let mut at = scope;
        while !at.is_empty() {
            let id = join(&f.module, at);
            if self.bases.contains_key(&id) {
                around.push(id);
            }
            at = parent(at);
        }
        let is_below = || {
            let mut classes = around.iter();
            classes.any(|c| self.ancestors(c).iter().any(|c| c == class))
        };
        match file.facts.units[*i].declared.visibility {
            Visibility::Anywhere => true,
            Visibility::Package => is_near(),
            Visibility::Subclasses => file.language.is_jvm() && is_near() || is_below(),
            Visibility::PackageOrSubclasses => is_near() || is_below(),
            Visibility::Class => {
                file.language.is_jvm() && file.module == f.module
                    || around.iter().any(|c| self.is_same_class(c, class))
            }
            Visibility::Interface => false,
        }
    }

    /// Check whether two class IDs are the same class or two parts of it.
    ///
    /// Args:
    /// - `a`: Qualified class ID.
    /// - `b`: Another one.
    ///
    /// Returns:
    /// True for the same ID and for two parts of a `partial` class.
    pub(super) fn is_same_class(&self, a: &str, b: &str) -> bool {
        a == b
            || self
                .parts
                .get(a)
                .is_some_and(|parts| parts.iter().any(|id| id == b))
    }

    /// Check whether a member only has the name of one in a base class and does not override it.
    ///
    /// In C# a method overrides another one only if it says so. A method that an interface asks
    /// for needs no such word.
    ///
    /// Args:
    /// - `lower`: Qualified member ID.
    /// - `upper`: Member of the same name in another class.
    ///
    /// Returns:
    /// True for a C# member without `override`, if the other one is in a class above its own.
    fn hides(&self, lower: &str, upper: &str) -> bool {
        let class = parent(upper);
        let is_csharp = |id: &str| {
            self.defs
                .get(id)
                .is_some_and(|(path, _)| self.files[path].language == Language::CSharp)
        };
        is_csharp(lower)
            && self.unit(lower).is_some_and(|u| !u.declared.overrides)
            && self.unit(class).is_some_and(|u| !u.declared.is_interface)
            && self.ancestors(parent(lower)).iter().any(|c| c == class)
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
            .take_while(|owner| !self.is_same_class(owner, parent(target)))
            .flat_map(|owner| self.variants(&join(owner, last(target))))
            .find(|id| {
                self.unit(id).is_some_and(|u| {
                    u.declared.visibility != Visibility::Interface
                        && (u.declared.is_fixed || self.hides(target, id) || self.hides(id, target))
                        && same_operation(u, wanted)
                        && same_parameters(u, wanted)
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

    /// List the C# extension methods of a name that a file can use.
    ///
    /// They are in static classes. A file opens such a class with its namespace, or alone with
    /// `using static`.
    ///
    /// Args:
    /// - `f`: The file.
    /// - `name`: Bare name.
    ///
    /// Returns:
    /// Their IDs, those of the nearest namespace first.
    pub(super) fn extension_methods_in(&self, f: &File, name: &str) -> Vec<String> {
        let mut out: Vec<String> = vec![];
        if !self.members.contains(name) {
            return out;
        }
        for space in f.namespaces.iter().flatten() {
            let class = self
                .opened_classes
                .contains(space)
                .then(|| self.expand(space));
            let package = if class.is_some() {
                parent(space)
            } else {
                space
            };
            let methods = self.extension_methods.get(&qualify(package, name));
            for id in methods.into_iter().flatten() {
                let is_open = class
                    .as_ref()
                    .is_none_or(|class| self.is_same_class(class, parent(id)));
                if is_open && !out.contains(id) {
                    out.push(id.clone());
                }
            }
        }
        out
    }

    /// Note which of the opened names are classes and not packages.
    ///
    /// Everything in a package is in [`View::packages`], so most lookups there are one step. The
    /// bare names of all that end most of them before that.
    pub(super) fn index_opened_classes(&mut self) {
        let opened: Set<&String> = self
            .files
            .values()
            .flat_map(|f| f.namespaces.iter().flatten())
            .collect();
        let classes = opened
            .into_iter()
            .filter(|space| self.unit_kind(&self.expand(space)) == Some("class"))
            .cloned()
            .collect();
        self.opened_classes = Arc::new(classes);
        let public = self.packages.keys().map(|name| last(name).to_owned());
        self.public_names = Arc::new(public.collect());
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
        let mut found = if self.opened_classes.contains(space) {
            // Members of an opened class can come from its base classes.
            self.qualified(&qualify(space, name))
        } else if self.public_names.contains(name) {
            let ids = self.packages.get(&qualify(space, name));
            ids.cloned().unwrap_or_default()
        } else {
            vec![]
        };
        if f.is_in_package(space) {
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
        self.name_in(f, scope, n, None)
    }

    /// Resolve the name of a type, where a language keeps types apart by the number of their type
    /// arguments.
    ///
    /// In C# `Rule`, `Rule<T>` and `Rule<T, P>` are three types, and a member named like its
    /// type (`Color Color`) does not hide it where a type is meant.
    ///
    /// Args:
    /// - `f`: File in which the name occurs.
    /// - `scope`: Starting scope, relative to the file.
    /// - `n`: Name without type arguments, possibly dotted.
    /// - `count`: Number of the type arguments that are written.
    ///
    /// Returns:
    /// As [`View::scoped_name`]. A type with another number of parameters only if there is none
    /// with this one.
    pub(super) fn type_name(&self, f: &File, scope: &str, n: &str, count: usize) -> String {
        if f.language != Language::CSharp {
            return self.resolve(f, scope, n);
        }
        let found = self.name_in(f, scope, n, Some(count));
        if self.defs.contains_key(&found) {
            return found;
        }
        let other = self.name_in(f, scope, n, None);
        if self
            .unit(&other)
            .is_some_and(|u| matches!(u.kind, "class" | "alias"))
        {
            return other;
        }
        found
    }

    /// Do the work of [`View::scoped_name`] and [`View::type_name`].
    ///
    /// Args:
    /// - `f`: File in which the name occurs.
    /// - `scope`: Starting scope, relative to the file.
    /// - `n`: Name, possibly dotted.
    /// - `count`: Number of type arguments, if a type is meant.
    ///
    /// Returns:
    /// As [`View::scoped_name`].
    fn name_in(&self, f: &File, scope: &str, n: &str, count: Option<usize>) -> String {
        let (first, rest) = n.split_once('.').unwrap_or((n, ""));
        // The type arguments belong to the last name.
        let has_count = |id: &String| {
            let wanted = count.filter(|_| rest.is_empty());
            wanted.is_none_or(|count| self.unit(id).is_some_and(|u| u.declared.arity == count))
        };
        let prefer_class = |mut ids: Vec<String>| {
            if count.is_some() {
                ids.retain(|id| {
                    self.unit(id)
                        .is_some_and(|u| matches!(u.kind, "class" | "alias"))
                        && has_count(id)
                });
            }
            let is = |id: &String, shared: bool| {
                self.unit(id).is_some_and(|u| {
                    matches!(u.kind, "class" | "alias") && (u.declared.expected || !shared)
                })
            };
            let class = ids.iter().find(|id| is(id, true));
            let class = class.or_else(|| ids.iter().find(|id| is(id, false)));
            class.or(ids.first()).cloned()
        };
        // A nested name can be declared in a base class or in another part of the class.
        let nested = |found: &str| -> String {
            let mut at = found.to_owned();
            for part in rest.split('.').filter(|part| !part.is_empty()) {
                let own = join(&at, part);
                let owners = self.ancestors(&at);
                let named = owners.iter().flat_map(|c| self.variants(&join(c, part)));
                let mut named: Vec<String> = named.collect();
                if let Some(count) = count {
                    let fits =
                        |id: &String| self.unit(id).is_some_and(|u| u.declared.arity == count);
                    named.sort_by_key(|id| !fits(id));
                }
                at = named.into_iter().next().unwrap_or(own);
            }
            at
        };
        let mut at = scope;
        while !at.is_empty() {
            let id = join(&f.module, at);
            let owners = if !self.bases.contains_key(&id) {
                vec![id]
            } else if self.members.contains(first) {
                self.ancestors(&id).into_owned()
            } else {
                vec![]
            };
            let own = owners
                .iter()
                .flat_map(|owner| self.variants(&join(owner, first)))
                .collect();
            if let Some(found) = prefer_class(own) {
                return self.behind_alias(&nested(&found));
            }
            if count.is_none() && f.facts.types.contains_key(&join(at, first)) {
                return join(&f.module, &join(at, n));
            }
            at = parent(at);
        }
        let key = join(&f.module, first);
        if self.aliases.contains_key(&key) {
            return self.behind_alias(&self.expand_from(Some(&f.module), &join(&f.module, n)));
        }
        for tier in f.tiers(scope) {
            let found = tier
                .iter()
                .flat_map(|space| self.in_namespace(f, space, first))
                .collect();
            if let Some(found) = prefer_class(found) {
                return self.behind_alias(&nested(&found));
            }
        }
        if f.language == Language::CSharp && !rest.is_empty() {
            // `Data.Store` in the namespace `Shop` can mean `Shop.Data.Store`.
            for space in f.tiers(scope).flatten() {
                let id = self.expand(&qualify(space, n));
                if self.defs.contains_key(&id) {
                    return self.behind_alias(&id);
                }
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
    /// The name reached after at most 16 steps. An alias of a type with arguments is not
    /// followed. `id` itself if there is nothing to follow.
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
