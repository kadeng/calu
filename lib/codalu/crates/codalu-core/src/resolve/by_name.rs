//! Functions of C, C++ and CUDA, found by their names alone.
//!
//! The adapter records every word as a possible use, and this module decides only what the names
//! themselves tell:
//!
//! | Use of `save` | Answer |
//! |---|---|
//! | the name in another declaration of the same function, such as its prototype | `reaches` |
//! | a call, a name in a macro, or any use of a class name that is not a member access, if the file can see only one function, macro or class called `save` | `reaches` |
//! | anything, for a `static` function or a class of another source file that nobody includes | `ruled_out`, but not for a method that may be an override |
//! | everything else: a member, a qualified name, one of several functions | `unknown` |
//!
//! The rest is for `clangd` ([`super::Meaning`]) or a reader.

use super::impact::ImpactPlan;
use super::{File, Files, Map, Set, Site, SiteKind, Unit, View, bare, join, last, parent};
use crate::{Access, Language};

/// Lookup tables over all files of these languages.
#[derive(Default)]
pub(super) struct Tables {
    /// Bare name to every unit of that name.
    pub named: Map<String, Vec<String>>,
    /// Names, without directories, of the files that some file includes.
    pub included: Set<String>,
}

/// Build the tables.
///
/// Args:
/// - `files`: All files of the view.
///
/// Returns:
/// The tables, empty for a project without these languages.
pub(super) fn index(files: &Files) -> Tables {
    let mut tables = Tables::default();
    for file in files.values().filter(|f| f.language.is_c_family()) {
        for unit in file.facts.units.iter().skip(1) {
            let id = join(&file.module, &unit.name);
            let name = last(&unit.name).to_owned();
            tables.named.entry(name).or_default().push(id);
        }
        let names = file.facts.includes.iter();
        tables
            .included
            .extend(names.filter_map(|path| path.rsplit('/').next().map(str::to_owned)));
    }
    tables
}

/// Give a unit's dotted name in the file without the number that tells equal names apart.
///
/// Args:
/// - `unit`: The unit.
///
/// Returns:
/// For example `Shelf.get` for `Shelf.get#2`.
fn path_of(unit: &Unit) -> &str {
    let number =
        unit.name.len() - unit.name.rsplit('.').next().unwrap_or("").len() + last(&unit.name).len();
    &unit.name[..number]
}

/// Check whether two units declare the same function or class, judged by name and number of
/// parameters.
///
/// Overloads with as many parameters count as one, because their types are only text here. So
/// does a constructor and its class. A member may leave out the namespace, as a definition does
/// after `using namespace`.
///
/// Args:
/// - `a`: One unit.
/// - `b`: The other one.
///
/// Returns:
/// True if they may be one.
pub(super) fn same_entity(a: &Unit, b: &Unit) -> bool {
    let (x, y) = (path_of(a), path_of(b));
    let class = |u: &Unit| u.kind == "class";
    let builds = |of: &Unit, by: &Unit| {
        class(of) && !class(by) && last(path_of(of)) == last(path_of(by)) && {
            let owner = parent(path_of(by));
            !owner.is_empty() && matches_path(owner, path_of(of))
        }
    };
    if builds(a, b) || builds(b, a) {
        return true;
    }
    class(a) == class(b)
        && (class(a) || a.params.len() == b.params.len())
        && if x.contains('.') && y.contains('.') {
            matches_path(x, y)
        } else {
            x == y
        }
}

/// Check whether one dotted path is the other one or its end.
///
/// Args:
/// - `a`: One path.
/// - `b`: The other one.
///
/// Returns:
/// True for `Shelf.get` and `shop.Shelf.get`, in either order.
fn matches_path(a: &str, b: &str) -> bool {
    let (long, short) = if a.len() >= b.len() { (a, b) } else { (b, a) };
    long.strip_suffix(short)
        .is_some_and(|rest| rest.is_empty() || rest.ends_with('.'))
}

impl View {
    /// List the units of a name that a file can see.
    ///
    /// Args:
    /// - `f`: The file.
    /// - `name`: The bare name.
    ///
    /// Returns:
    /// IDs and units. A `static` function or a class of a source file that nobody includes is
    /// only seen there.
    fn seen_from<'a>(
        &'a self,
        f: &'a File,
        name: &str,
    ) -> impl Iterator<Item = (&'a String, &'a Unit)> {
        self.named
            .get(name)
            .into_iter()
            .flatten()
            .filter_map(|id| self.unit(id).map(|unit| (id, unit)))
            .filter(|(id, unit)| !unit.declared.file_private || self.sees(f, id))
    }

    /// Check whether a file can use what a source file declares for itself.
    ///
    /// Args:
    /// - `f`: The file.
    /// - `id`: ID of the unit.
    ///
    /// Returns:
    /// True for the unit's own file, and if some file includes that one.
    fn sees(&self, f: &File, id: &str) -> bool {
        self.defs.get(id).is_some_and(|(path, _)| {
            let name = path.rsplit('/').next().unwrap_or(path);
            self.files[path].module == f.module || self.included.contains(name)
        })
    }

    /// Decide a word in a C, C++ or CUDA file by its name.
    ///
    /// Args:
    /// - `plan`: The prepared query.
    /// - `f`: File of the site.
    /// - `s`: The site.
    ///
    /// Returns:
    /// The kind of use, the answer and its reason. `None` if the target is of another language,
    /// or the word declares something else.
    pub(super) fn classify_by_name(
        &self,
        plan: &ImpactPlan<'_>,
        f: &File,
        s: &Site,
    ) -> Option<(SiteKind, (&'static str, String))> {
        if plan.language != Language::CFamily {
            return None;
        }
        let owner = &f.facts.units[s.owner];
        if s.kind == SiteKind::Declaration {
            let itself = join(&f.module, &owner.name) == plan.target;
            return (!itself && same_entity(owner, plan.unit)).then(|| {
                (
                    s.kind,
                    ("reaches", format!("declares {}", path_of(plan.unit))),
                )
            });
        }
        // Code elsewhere can still run an override, through the base class.
        if plan.present
            && plan.unit.declared.file_private
            && !self.sees(f, plan.target)
            && !(plan.unit.kind == "method" && self.has_base(plan.target))
        {
            return Some((
                s.kind,
                (
                    "ruled_out",
                    format!("{} is known in its own file only", plan.member),
                ),
            ));
        }
        let only = self
            .seen_from(f, plan.member)
            .all(|(_, unit)| same_entity(unit, plan.unit));
        let member = plan.unit.kind == "method";
        let direct = s.access != Access::Method
            && (matches!(s.kind, SiteKind::Call | SiteKind::Macro) || plan.unit.kind == "class");
        let answer = if only && !member && direct {
            ("reaches", plan.target.to_owned())
        } else if only {
            ("unknown", format!("names {}", plan.member))
        } else {
            ("unknown", format!("one of several named {}", plan.member))
        };
        Some((s.kind, answer))
    }

    /// List what a word in a C, C++ or CUDA file can stand for, for [`View::callees`].
    ///
    /// Args:
    /// - `f`: File of the site.
    /// - `s`: The site.
    ///
    /// Returns:
    /// All declarations of the one function, macro or class of that name; for the name of a
    /// declaration its other declarations. The unit that contains the site counts only for a call
    /// of the bare name, which may be recursive; otherwise, also for `Base::draw()`, it is left
    /// out. Empty if nothing remains, or units that [`same_entity`] tells apart.
    pub(super) fn callees_by_name(&self, f: &File, s: &Site) -> Vec<String> {
        let owner = &f.facts.units[s.owner];
        let itself = join(&f.module, &owner.name);
        let declares = s.kind == SiteKind::Declaration;
        let may_recur = s.kind == SiteKind::Call && s.access == Access::Unspecified;
        let found: Vec<_> = self
            .seen_from(f, last(&s.expr))
            .filter(|(id, _)| may_recur || **id != itself)
            .filter(|(_, unit)| !declares || same_entity(unit, owner))
            .collect();
        let one = found
            .first()
            .is_some_and(|(_, first)| found.iter().all(|(_, unit)| same_entity(first, unit)));
        if one {
            found.into_iter().map(|(id, _)| id.clone()).collect()
        } else {
            vec![]
        }
    }

    /// Check whether the class of a method has a base class.
    ///
    /// Args:
    /// - `method`: ID of the method.
    ///
    /// Returns:
    /// True unless its class is in the project and names none.
    fn has_base(&self, method: &str) -> bool {
        let class = self.unit(parent(method));
        class.is_none_or(|class| !class.bases.is_empty())
    }

    /// Check whether a method can be an override of another class's method.
    ///
    /// Args:
    /// - `method`: ID of the method.
    /// - `declared_in`: Dotted name of the other class.
    ///
    /// Returns:
    /// True if a class of that name is among the base classes of the method's class, directly or
    /// through other classes of the project, or if one of those bases is not in the project and
    /// `declared_in` is empty.
    pub(super) fn may_override(&self, method: &str, declared_in: &str) -> bool {
        let Some(unit) = self.unit(method) else {
            return true;
        };
        let mut open = vec![parent(path_of(unit)).to_owned()];
        let mut seen = Set::new();
        while let Some(class) = open.pop() {
            if !seen.insert(class.clone()) {
                continue;
            }
            let same = |u: &&Unit| u.kind == "class" && matches_path(path_of(u), &class);
            let units: Vec<&Unit> = self
                .named
                .get(last(&class))
                .into_iter()
                .flatten()
                .filter_map(|id| self.unit(id))
                .filter(same)
                .collect();
            if units.is_empty() && declared_in.is_empty() {
                return true;
            }
            for base in units.iter().flat_map(|u| &u.bases) {
                let base = bare(base);
                if !declared_in.is_empty() && last(base) == last(declared_in) {
                    return true;
                }
                open.push(base.to_owned());
            }
        }
        false
    }
}
