//! Decide uses in files with [`crate::Facts::scoping`].
//!
//! `types::scoping` lists what a use can run by the names in sight and the declared types
//! ([`Found`]). This module compares that with the queried unit:
//!
//! | Queried unit | What decides |
//! |---|---|
//! | function, class, object, property at the top level | whether the name leads to it from this place |
//! | member | the type it is used on: the class itself, a base class whose contract the member owes, or neither |
//! | extension function | whether the place can see it, and whether the value can be of the extended type |
//! | constructor | whether the call builds the class, and with fitting arguments |
//!
//! A class is an instance of another type only if the source says so. So a member is ruled out
//! on an indexed type that is no base of its class. On a type without an indexed declaration it
//! is ruled out only if neither that type nor the member's class can be related to the other:
//! a file in another language of the same runtime, which Codalu does not read, can derive from
//! an open class.

use super::{ImpactPlan, SiteKind, View, bare, join, last, matches_target, parent, rank};
use crate::resolve::types::scoping::{
    Found, has_separate_names, is_final, is_unknown, is_unnamed_library, platform_type,
};
use crate::resolve::{File, Site, scoping, types};
use crate::{Access, Language, Unit, Visibility};

/// An answer with its reason.
type Answer = (&'static str, String);

/// Keep the answer that asks for more attention.
///
/// Args:
/// - `best`: Best answer so far.
/// - `next`: Another one.
///
/// Returns:
/// The one with the higher [`rank`], the first of two equal ones.
fn stronger(best: Option<Answer>, next: Answer) -> Option<Answer> {
    match best {
        Some(best) if rank(best.0) >= rank(next.0) => Some(best),
        _ => Some(next),
    }
}

impl View {
    /// Decide one use of a name in a file with [`crate::Facts::scoping`].
    ///
    /// Args:
    /// - `plan`: The prepared query.
    /// - `f`: File of the site.
    /// - `s`: The site: a call, a read or write, a reference, an annotation or an import under
    ///   another name.
    /// - `cache`: Type lookups of this file.
    ///
    /// Returns:
    /// The kind of use, the answer and its reason. `None` if the site is no use of the target.
    /// Its form or name can show that, and for a called value or an untyped `new` also the types.
    pub(super) fn classify_scoped(
        &self,
        plan: &ImpactPlan<'_>,
        f: &File,
        s: &Site,
        cache: &mut types::QueryCache,
    ) -> Option<(SiteKind, Answer)> {
        let target = plan.target;
        if s.kind == SiteKind::Alias {
            let raw = f.links.get(s.expr.as_str()).map_or(s.expr.as_str(), |l| l);
            let named = self.qualified(raw);
            return Some(if named.iter().any(|id| id == target) {
                (SiteKind::Import, ("reaches", target.to_owned()))
            } else if plan.present {
                (SiteKind::Import, ("ruled_out", format!("names {raw}")))
            } else {
                (SiteKind::Import, ("unknown", format!("names {raw}")))
            });
        }
        let kind = if s.kind == SiteKind::Receiver {
            SiteKind::Reference
        } else {
            s.kind
        };
        let name = last(&s.expr);
        let unit = plan.unit;
        let calls = matches!(
            s.kind,
            SiteKind::Call | SiteKind::Decorate | SiteKind::Implicit
        );
        // Kotlin code uses the accessors of a Java class like properties. Java code does not.
        let is_property = unit.declared.property.as_deref() == Some(name)
            && !has_separate_names(f)
            && !calls
            && s.kind != SiteKind::Reference;
        // `new(1)` in C#, whose class is known only from its place.
        let is_untyped_new = f.language == Language::CSharp && s.expr.ends_with(".new");
        let named = name == plan.member
            || is_property
            || plan.ctor && (s.access == Access::New || plan.names.contains(name))
            || unit.kind == "class" && (s.access == Access::New || is_untyped_new)
            || self.spellings.get(target).is_some_and(|a| a.contains(name));
        if named && !self.is_scoped(target) && plan.present {
            return Some((kind, self.same_name_elsewhere(f, s, cache)));
        }
        let has_setter = || {
            let same = self.variants(&join(parent(target), plan.member));
            same.iter().any(|id| self.unit_kind(id) == Some("set"))
        };
        // The bare name of a C# method is a reference to it.
        let is_function = matches!(unit.kind, "function" | "method") && !plan.ctor;
        let is_method_group =
            f.language == Language::CSharp && s.kind == SiteKind::Read && is_function;
        if named
            && s.access != Access::New
            && !is_method_group
            && !Self::can_use(unit, s, is_property, has_setter())
        {
            return None;
        }
        let kind = if is_method_group {
            SiteKind::Reference
        } else {
            kind
        };
        if named
            && f.language == Language::CSharp
            && unit.declared.visibility == Visibility::Class
            && plan.present
            && !self.can_name(f, f.facts.scope_name(s.scope), target)
        {
            let class = parent(target);
            return Some((kind, ("ruled_out", format!("private in {class}"))));
        }
        let found = self.found_cached(cache, f, s);
        if is_untyped_new
            && named
            && !found
                .units
                .iter()
                .any(|(id, _)| self.is_same_class(id, plan.class) || id == target)
        {
            let is_open = found.receivers.iter().any(|(ty, _)| is_unknown(ty));
            let takes = scoping::fits(
                f.language,
                unit.call_shape.as_ref(),
                s.args.iter().map(|a| a.as_str()),
            );
            return (is_open && takes).then(|| {
                let reason = "the class that new() builds here is not known";
                (SiteKind::Construct, ("unknown", reason.into()))
            });
        }
        if !named || unit.declared.runs_on_call && name != plan.member {
            return self.selected_or_invoked(plan, f, s, &found, cache);
        }
        if s.access == Access::New && !plan.ctor && found.units.iter().all(|(id, _)| id != target) {
            // `super(1)` in another class.
            return None;
        }
        if !plan.present {
            return Some((kind, self.use_of_absent(plan, &found)));
        }
        // Java passes the object that a Kotlin function extends as the first argument.
        // So does C# in `Texts.Format(store)` for the extension method `store.Format()`.
        let is_static_form = f.language == Language::CSharp
            && found
                .receivers
                .iter()
                .any(|(ty, _)| self.is_same_class(ty, parent(target)));
        let is_bridged =
            unit.declared.receiver.is_some() && (has_separate_names(f) || is_static_form);
        let args = || {
            let args = s.args.iter().map(|a| a.as_str());
            args.skip(usize::from(is_bridged))
        };
        if plan.ctor {
            if s.access == Access::New
                && !found
                    .units
                    .iter()
                    .any(|(id, _)| self.is_same_class(id, plan.class))
            {
                // `super(1)` in another class.
                return None;
            }
            let answer = self.construction(plan, s, name, &found)?;
            let mut takes = unit.call_shape.clone();
            if self.is_generated(target, name) {
                // Every argument of `copy` can be left out, and `component1` takes none.
                takes.iter_mut().for_each(|shape| shape.min_pos = 0);
            }
            let answer = if answer.0 != "ruled_out"
                && calls
                && !scoping::fits(f.language, takes.as_ref(), args())
            {
                ("ruled_out", "the arguments fit another constructor".into())
            } else if answer.0 != "ruled_out"
                && calls
                && !self.is_generated(target, name)
                && self.has_other_arguments(f, s, target, &[])
            {
                (
                    "ruled_out",
                    "the arguments' types fit another constructor".into(),
                )
            } else {
                answer
            };
            return Some((SiteKind::Construct, answer));
        }
        if calls
            && matches!(unit.kind, "function" | "method")
            && !scoping::accepts(f, s, unit, args())
        {
            return Some((
                kind,
                (
                    "ruled_out",
                    format!("{target} does not take these arguments"),
                ),
            ));
        }
        let kind = if unit.kind == "class" && s.kind == SiteKind::Call {
            SiteKind::Construct
        } else {
            kind
        };
        let mut answer = if unit.declared.receiver.is_some() && !is_bridged {
            self.extension_use(plan, f, s, name, &found)
        } else {
            self.plain_use(plan, name, is_property, &found)
        };
        let target_language = self.files[&self.defs[target].0].language;
        if calls
            && !is_bridged
            && unit.declared.receiver.is_some()
            && f.language == Language::CSharp
            && answer.0 != "ruled_out"
            && self.is_other_overload(f, s, target, parent(target))
        {
            answer = (
                "ruled_out",
                "the arguments' types fit another overload".into(),
            );
        }
        if calls
            && unit.declared.receiver.is_none()
            && matches!(answer.0, "reaches" | "covered" | "unknown")
        {
            let mut on: Vec<String> = found.receivers.iter().map(|(ty, _)| ty.clone()).collect();
            on.extend(
                found
                    .units
                    .iter()
                    .filter(|(id, _)| last(id) == plan.member)
                    .map(|(id, _)| parent(id).to_owned()),
            );
            on.retain(|ty| {
                !self
                    .declarations_on(target, std::slice::from_ref(ty))
                    .is_empty()
                    || is_unknown(ty)
                    || !self.bases.contains_key(bare(ty))
            });
            if !on.is_empty() && self.has_other_arguments(f, s, target, &on) {
                answer = (
                    "ruled_out",
                    "the arguments' types fit another overload".into(),
                );
            }
        }
        let leads_nowhere = !found.local
            && found.units.is_empty()
            && found.receivers.iter().all(|r| is_unknown(&r.0));
        if answer.0 == "ruled_out" && f.language != target_language && leads_nowhere {
            // `@JvmName` and compiler plugins give Java other ways to a Kotlin function.
            answer = (
                "unknown",
                format!("cannot establish destination of {}", s.expr),
            );
        }
        Some((kind, answer))
    }

    /// Check whether the form of a use can run a unit at all.
    ///
    /// Args:
    /// - `unit`: The queried unit.
    /// - `s`: The site.
    /// - `is_property`: True if the site uses the property that a pair of Java-style methods
    ///   stands for.
    /// - `has_setter`: True if a unit of its own writes the property.
    ///
    /// Returns:
    /// False for a plain read of a function's name, which does not run it, for a read of a
    /// Java-style setter or a write of such a getter, and for a write of a property that has a
    /// setter of its own. Always true for a unit of kind `set`: the caller must have dropped
    /// the reads of it.
    fn can_use(unit: &Unit, s: &Site, is_property: bool, has_setter: bool) -> bool {
        let write = s.kind == SiteKind::Write;
        match unit.kind {
            "function" | "method" if is_property => write == (unit.params.len() == 1),
            "function" | "method" if last(&unit.name) != "constructor" => !matches!(
                s.kind,
                SiteKind::Read | SiteKind::Receiver | SiteKind::Write
            ),
            // A property without a setter of its own is one unit for reading and writing.
            _ => unit.kind == "set" || !write || !has_setter,
        }
    }

    /// Answer for a target of another programming language.
    ///
    /// Args:
    /// - `f`: File of the site.
    /// - `s`: The site.
    /// - `cache`: Type lookups of this file.
    ///
    /// Returns:
    /// Ruled out if the use leads to a unit of its own language, else unknown.
    fn same_name_elsewhere(&self, f: &File, s: &Site, cache: &mut types::QueryCache) -> Answer {
        let found = self.found_cached(cache, f, s);
        let own = found
            .units
            .iter()
            .map(|(id, _)| id)
            .chain(found.extensions.iter().map(|(id, _)| id))
            .chain(found.receivers.iter().map(|(ty, _)| ty))
            .find(|id| self.defs.contains_key(*id));
        match own {
            Some(id) => ("ruled_out", format!("resolves to {id}")),
            None => (
                "unknown",
                format!("cannot establish destination of {}", s.expr),
            ),
        }
    }

    /// Answer for a target that only the comparison view has.
    ///
    /// Args:
    /// - `plan`: The prepared query.
    /// - `found`: What the use can run in this view.
    ///
    /// Returns:
    /// Ruled out if the use leads to something else for certain, else unknown.
    fn use_of_absent(&self, plan: &ImpactPlan<'_>, found: &Found) -> Answer {
        if let Some((id, true)) = found.units.first()
            && !(plan.ctor && self.is_same_class(id, plan.class))
        {
            return ("ruled_out", format!("resolves to {id}"));
        }
        let class = plan.class;
        let related = |ty: &str| {
            !self.bases.contains_key(ty)
                || !self.bases.contains_key(class)
                || self.ancestors(ty).iter().any(|c| c == class)
                || self.ancestors(class).iter().any(|c| c == ty)
        };
        if plan.member_target
            && !found.receivers.is_empty()
            && !found.receivers.iter().any(|(ty, _)| related(ty))
        {
            return ("ruled_out", format!("{class} is another class"));
        }
        (
            "unknown",
            "target exists only in the comparison view".into(),
        )
    }

    /// Answer for a site that does not have the target's name: it may choose a class that
    /// supplies the target, or call a value that has an operator for it.
    ///
    /// Args:
    /// - `plan`: The prepared query.
    /// - `f`: File of the site.
    /// - `s`: The site.
    /// - `found`: What the site can run by its name.
    /// - `cache`: Type lookups of this file.
    ///
    /// Returns:
    /// The kind and answer, or `None` if it does neither.
    fn selected_or_invoked(
        &self,
        plan: &ImpactPlan<'_>,
        f: &File,
        s: &Site,
        found: &Found,
        cache: &mut types::QueryCache,
    ) -> Option<(SiteKind, Answer)> {
        let scope = f.facts.scope_name(s.scope);
        if plan.unit.declared.runs_on_call && s.kind == SiteKind::Call && s.access != Access::New {
            // A function of this name is called itself. Everything else is a value.
            if found
                .units
                .iter()
                .any(|(id, _)| matches!(self.unit_kind(id), Some("function" | "method")))
            {
                return None;
            }
            let name = last(&s.expr);
            let mut best = None;
            let class = found
                .units
                .iter()
                .find(|(id, _)| self.bases.contains_key(id));
            let types = match class {
                Some((class, _)) => self.object_behind(class).into_iter().collect(),
                None => self.types_cached(cache, f, scope, &s.expr),
            };
            for ty in types {
                if is_unknown(&ty) {
                    // Most calls of unknown functions are calls of library functions.
                    let is_value = self.values.contains(name)
                        || f.facts.types.keys().any(|key| last(key) == name);
                    if is_value {
                        best = stronger(best, ("unknown", "called value of unknown type".into()));
                    }
                    continue;
                }
                let answer = if plan.unit.declared.receiver.is_some() {
                    self.extends(plan.target, &ty)
                } else {
                    self.member_answer(f, &ty, plan.target, &mut super::Set::new())
                };
                best = stronger(best, answer);
            }
            // `Price(3)` builds a price, or calls `invoke` of the companion object.
            if let Some((class, _)) = class
                && let Some(("reaches", _)) = best
                && self.variants(&join(class, "constructor")).iter().any(|id| {
                    let shape = self.unit(id).and_then(|u| u.call_shape.as_ref());
                    let args = s.args.iter().map(|a| a.as_str());
                    shape.is_some() && scoping::fits(f.language, shape, args)
                })
            {
                best = Some((
                    "unknown",
                    format!("a constructor of {class} may take the call"),
                ));
            }
            if let Some(answer) = best.filter(|answer| answer.0 != "ruled_out") {
                return Some((SiteKind::Call, answer));
            }
        }
        if !plan.select {
            return None;
        }
        let chosen = found
            .units
            .iter()
            .find(|(id, _)| plan.classes.contains(id.as_str()))
            .map(|(id, _)| id.clone());
        let chosen = chosen.or_else(|| {
            matches!(s.kind, SiteKind::Reference | SiteKind::Read)
                .then(|| self.types_cached(cache, f, scope, &s.expr))?
                .into_iter()
                .find(|ty| plan.classes.contains(ty.as_str()))
        })?;
        Some((SiteKind::Select, ("reaches", chosen)))
    }

    /// Find the object that the name of a class stands for as a value.
    ///
    /// Args:
    /// - `class`: Qualified class ID.
    ///
    /// Returns:
    /// The class itself for an object, its companion object, or `None`.
    fn object_behind(&self, class: &str) -> Option<String> {
        if self.unit(class).is_some_and(|u| u.declared.is_object) {
            return Some(class.to_owned());
        }
        self.companion(class)
    }

    /// Decide a use of a class's name for one of its constructors or `init` blocks.
    ///
    /// Args:
    /// - `plan`: The prepared query for a constructor.
    /// - `s`: The site.
    /// - `name`: Name the site uses: the class's, another name for it, or a member that the
    ///   compiler makes from the constructor.
    /// - `found`: What the use can run.
    ///
    /// Returns:
    /// The answer, or `None` for a plain read of the class's name and for a use that builds a
    /// subclass, whose call of this constructor is a site of its own.
    fn construction(
        &self,
        plan: &ImpactPlan<'_>,
        s: &Site,
        name: &str,
        found: &Found,
    ) -> Option<Answer> {
        if !matches!(
            s.kind,
            SiteKind::Call | SiteKind::Decorate | SiteKind::Reference | SiteKind::Implicit
        ) {
            return None;
        }
        if let Some((id, _)) = found
            .units
            .iter()
            .find(|(id, _)| self.is_same_class(id, plan.class))
        {
            return Some(("reaches", id.clone()));
        }
        let mut best = None;
        for (ty, _) in &found.receivers {
            if self
                .members(ty, name)
                .iter()
                .any(|id| self.is_same_class(id, plan.class))
            {
                best = stronger(best, ("reaches", plan.class.to_owned()));
            }
            if !self.is_generated(plan.target, name) {
                continue;
            }
            let declared = self.members(ty, name);
            let has_body = |id: &String| self.unit(id).is_some_and(|u| !u.declared.is_abstract);
            let below = self.providers.get(ty).into_iter().flatten();
            if let Some(declaration) = declared.first()
                && !self.is_same_class(ty, plan.class)
                && below.into_iter().any(|c| self.is_same_class(c, plan.class))
            {
                best = stronger(best, ("covered", declaration.clone()));
            } else if self.is_same_class(ty, plan.class) && !declared.iter().any(has_body) {
                best = stronger(
                    best,
                    ("reaches", format!("{name} is made from the constructor")),
                );
            } else if is_unknown(ty) {
                best = stronger(
                    best,
                    ("unknown", "type of the receiver is not known".into()),
                );
            }
        }
        // A subclass is built by its own constructor. Its call of this one is a site of its own.
        let subclass = |id: &str| plan.classes.contains(id);
        if best.is_none() && found.units.iter().any(|(id, _)| subclass(id)) {
            return None;
        }
        Some(best.unwrap_or_else(|| ("ruled_out", self.leads_elsewhere(name, found))))
    }

    /// Check whether the compiler writes a member from a constructor.
    ///
    /// Args:
    /// - `constructor`: Qualified ID of the constructor.
    /// - `name`: Bare member name, such as `copy`.
    ///
    /// Returns:
    /// True if the constructor's class has the member that way.
    fn is_generated(&self, constructor: &str, name: &str) -> bool {
        let Some((path, i)) = self.defs.get(constructor) else {
            return false;
        };
        let facts = &self.files[path].facts;
        let own = &facts.units[*i].name;
        facts
            .scoping
            .as_ref()
            .is_some_and(|scoping| scoping.generated.get(&join(parent(own), name)) == Some(own))
    }

    /// Decide a use for an extension function or property.
    ///
    /// Args:
    /// - `plan`: The prepared query.
    /// - `f`: File of the site.
    /// - `s`: The site.
    /// - `name`: Name the site uses.
    /// - `found`: What the use can run.
    ///
    /// Returns:
    /// The answer.
    fn extension_use(
        &self,
        plan: &ImpactPlan<'_>,
        f: &File,
        s: &Site,
        name: &str,
        found: &Found,
    ) -> Answer {
        let target = plan.target;
        let owed = |id: &str| {
            self.obligations
                .contains_key(&(target.to_owned(), id.to_owned()))
        };
        let sight = found
            .extensions
            .iter()
            .find(|(id, _)| id == target)
            .or_else(|| found.extensions.iter().find(|(id, _)| owed(id)));
        let Some((seen, certain)) = sight else {
            return if found.open && plan.member_target {
                (
                    "unknown",
                    "an object of unknown type around the place may declare it".into(),
                )
            } else {
                ("ruled_out", format!("{target} is not visible here"))
            };
        };
        let mut best = None;
        // On a value of unknown type a member could come first. If no class of the project has
        // one and no other extension is in sight, this one is what the name stands for.
        let only =
            !self.members.contains(name) && found.extensions.iter().all(|(id, _)| id == seen);
        for (ty, _) in &found.receivers {
            let mut answer = self.extends(target, ty);
            if only && answer.0 == "unknown" {
                answer = ("reaches", format!("the only {name} that is visible here"));
            }
            if answer.0 != "ruled_out"
                && let Some(member) = self.member_before(f, s, ty, name)
            {
                // A member comes first if it fits. The argument types are not compared here.
                answer = if s.args.is_empty() {
                    ("ruled_out", format!("the member {member} comes first"))
                } else {
                    ("unknown", format!("the member {member} may take the call"))
                };
            }
            best = stronger(best, answer);
        }
        let best = best.unwrap_or_else(|| ("ruled_out", "nothing here to call it on".into()));
        match best.0 {
            "reaches" if !certain => ("unknown", "a nearer declaration may take the call".into()),
            "reaches" if seen != target => ("covered", seen.clone()),
            _ => best,
        }
    }

    /// Find a member that a use on a value takes before any extension of the same name.
    ///
    /// Args:
    /// - `f`: File of the site.
    /// - `s`: The site.
    /// - `ty`: Resolved type of the value.
    /// - `name`: Name the site uses.
    ///
    /// Returns:
    /// The member's ID, or `None`.
    fn member_before(&self, f: &File, s: &Site, ty: &str, name: &str) -> Option<String> {
        let calls = matches!(s.kind, SiteKind::Call | SiteKind::Implicit);
        self.members(ty, name).into_iter().find(|id| {
            self.unit(id).is_some_and(|u| {
                u.declared.receiver.is_none()
                    && if matches!(u.kind, "function" | "method") {
                        let args = s.args.iter().map(|a| a.as_str());
                        calls && scoping::accepts(f, s, u, args) || s.kind == SiteKind::Reference
                    } else {
                        !calls
                    }
            })
        })
    }

    /// Decide a use for a unit that is no extension, or for an extension that is called like a
    /// static method, with the extended object as the first argument.
    ///
    /// Args:
    /// - `plan`: The prepared query.
    /// - `name`: Name the site uses.
    /// - `is_property`: True if the site uses the property that a Java-style method stands for.
    /// - `found`: What the use can run.
    ///
    /// Returns:
    /// The answer.
    fn plain_use(
        &self,
        plan: &ImpactPlan<'_>,
        name: &str,
        is_property: bool,
        found: &Found,
    ) -> Answer {
        let target = plan.target;
        let mut best = None;
        for (id, certain) in &found.units {
            // Two classes of one name are different ones in C#.
            let is_target = plan.unit.kind != "class" && matches_target(id, target);
            if id == target || is_target {
                let answer = if *certain {
                    ("reaches", target.to_owned())
                } else {
                    ("unknown", "a nearer declaration may take the call".into())
                };
                best = stronger(best, answer);
            }
        }
        if self.bases.contains_key(plan.class) {
            let (path, _) = &self.defs[target];
            let file = &self.files[path];
            // A value with a checked type has the declared one too, which may lack the member.
            // Then the checked type says what the call means.
            let mut supplied = None;
            for (ty, certain) in &found.receivers {
                let own = is_property && !self.members(ty, name).is_empty();
                let mut answer = if own {
                    ("ruled_out", format!("{ty} has a property {name}"))
                } else if plan.unit.kind == "class" {
                    // `outer.Inner()` for an inner class.
                    if self.members(ty, name).iter().any(|id| id == target) {
                        ("reaches", target.to_owned())
                    } else if is_unknown(ty) {
                        ("unknown", "type of the receiver is not known".into())
                    } else {
                        continue;
                    }
                } else {
                    self.member_answer(file, ty, target, &mut super::Set::new())
                };
                if !certain && answer.0 != "ruled_out" {
                    answer = ("unknown", "a nearer declaration may take the call".into());
                }
                if answer.0 == "reaches" && answer.1 != target {
                    supplied = Some(answer);
                } else {
                    best = stronger(best, answer);
                }
            }
            if best.as_ref().is_none_or(|answer| answer.0 == "ruled_out") {
                best = supplied.or(best);
            }
            // `if (x) Disk() else Memory()` has the type of their common base class.
            let below: super::Set<&str> = found
                .receivers
                .iter()
                .map(|(ty, _)| bare(ty))
                .filter(|ty| {
                    self.ancestors(ty)
                        .iter()
                        .any(|c| self.is_same_class(c, plan.class))
                })
                .collect();
            if below.len() > 1 && best.as_ref().is_some_and(|answer| answer.0 == "ruled_out") {
                best = Some(("reaches", format!("several classes below {}", plan.class)));
            }
        }
        best.unwrap_or_else(|| ("ruled_out", self.leads_elsewhere(name, found)))
    }

    /// Describe why a use does not lead to the queried unit.
    ///
    /// Args:
    /// - `name`: Name the site uses.
    /// - `found`: What the use can run.
    ///
    /// Returns:
    /// The reason.
    fn leads_elsewhere(&self, name: &str, found: &Found) -> String {
        if let Some((id, _)) = found.units.first() {
            return format!("resolves to {id}");
        }
        match found.receivers.first() {
            _ if found.local => format!("a local variable is called {name}"),
            Some((ty, _)) => format!("{name} is used on {ty}"),
            None => format!("no declaration of {name} is visible here"),
        }
    }

    /// Decide whether a member can run when it is used on a value of a type.
    ///
    /// Args:
    /// - `f`: File whose language the type is written in.
    /// - `ty`: Resolved type of the value.
    /// - `target`: Qualified member ID.
    /// - `seen`: Types looked at already, on the way through classes that forward to another
    ///   object.
    ///
    /// Returns:
    /// - `"reaches"` if the type runs the member itself, or a subclass does and the type has no
    ///   declaration of its own;
    /// - `"covered"`, with the declaration as the reason, if the member owes it its contract;
    /// - `"ruled_out"` if no value of the type has the member;
    /// - `"unknown"` otherwise.
    fn member_answer(
        &self,
        f: &File,
        ty: &str,
        target: &str,
        seen: &mut super::Set<String>,
    ) -> Answer {
        let class = parent(target);
        let member = last(target);
        if ty == types::BUDGET {
            return ("unknown", "receiver lookup budget exhausted".into());
        }
        let below = || self.providers.get(class).into_iter().flatten();
        let is_fixed = self.unit(target).is_some_and(|u| u.declared.is_fixed);
        if is_fixed
            && self.bases.contains_key(bare(ty))
            && !self.ancestors(bare(ty)).iter().any(|c| c == class)
        {
            return (
                "ruled_out",
                format!("only {class} itself has this {member}"),
            );
        }
        if is_unnamed_library(ty) {
            // Only a class with a base in the library can be an object the library made known.
            return if below().any(|c| self.has_unread_base(c)) {
                ("unknown", "used on an object of a library type".into())
            } else {
                ("ruled_out", "used on an object of a library type".into())
            };
        }
        if is_unknown(ty) {
            return ("unknown", "no receiver information".into());
        }
        let base = bare(ty);
        if matches!(base, "fun" | "fun.this" | "Nothing") {
            return ("ruled_out", format!("no {member} on {ty}"));
        }
        if !self.bases.contains_key(base) {
            return self.member_of_library_type(f, base, target);
        }
        let shows = self.unit(target).map(|u| u.declared.visibility);
        if shows == Some(Visibility::Interface)
            && self.unit(base).is_some_and(|u| !u.declared.is_interface)
        {
            return ("ruled_out", "only the interface has this member".into());
        }
        if let Some(id) = self.fixed_before(base, target) {
            return ("ruled_out", format!("different member {id}"));
        }
        let own = self.run_by(base, target);
        if own.iter().any(|id| id == target) {
            return ("reaches", target.to_owned());
        }
        let is_code = |id: &String| {
            matches!(
                self.unit_kind(id),
                Some("function" | "method" | "get" | "set")
            )
        };
        if own.is_empty()
            && f.language == Language::CSharp
            && self.members(base, member).iter().any(is_code)
            && self.ancestors(class).iter().any(|c| c == base)
        {
            // `Save(string)` in a subclass is no overload for an object of the base class.
            return ("ruled_out", format!("{base} has other methods of the name"));
        }
        let below = self.providers.get(base).into_iter().flatten();
        if below
            .clone()
            .any(|c| self.run_by(c, target).iter().any(|id| id == target))
        {
            let declared = own.iter().find(|declaration| {
                self.obligations
                    .contains_key(&(target.to_owned(), (*declaration).clone()))
            });
            return match declared {
                Some(declaration) => ("covered", declaration.clone()),
                None if own.is_empty() => ("reaches", format!("{class} supplies {member}")),
                None => ("unknown", format!("possible provider of {}", own[0])),
            };
        }
        let mut best = None;
        for forwarder in below {
            let has_body = |id: &String| self.unit(id).is_some_and(|u| !u.declared.is_abstract);
            let forwarded = self.forwarded_types(forwarder);
            if forwarded.is_empty() || self.run_by(forwarder, target).iter().any(has_body) {
                continue;
            }
            for behind in forwarded {
                if !seen.insert(behind.clone()) {
                    continue;
                }
                let answer = self.member_answer(f, &behind, target, seen);
                if answer.0 != "ruled_out" {
                    best = stronger(best, answer);
                }
            }
        }
        best.unwrap_or_else(|| {
            let reason = match own.first() {
                Some(id) => format!("different member {id}"),
                None => format!("no {member} on {base} or its subclasses"),
            };
            ("ruled_out", reason)
        })
    }

    /// Decide a member on a type without an indexed declaration.
    ///
    /// Args:
    /// - `f`: File whose language the type is written in.
    /// - `ty`: Resolved name of the type, without type arguments.
    /// - `target`: Qualified member ID.
    ///
    /// Returns:
    /// Ruled out only if the type can be neither a base class nor a subclass of the member's
    /// class, nor the class itself under a name Codalu could not resolve. For a member that no
    /// subclass overrides (`is_fixed`), only a top type such as `Object` counts as a base class.
    fn member_of_library_type(&self, f: &File, ty: &str, target: &str) -> Answer {
        let class = parent(target);
        if is_final(f, ty) {
            return ("ruled_out", format!("nothing derives from {ty}"));
        }
        let below = || self.providers.get(class).into_iter().flatten();
        let same_name = below().any(|c| last(c) == last(ty))
            || self
                .spellings
                .get(class)
                .is_some_and(|names| names.contains(last(ty)));
        if same_name {
            return ("unknown", format!("{ty} may be {class}"));
        }
        let is_fixed = self.unit(target).is_some_and(|u| u.declared.is_fixed);
        if !is_fixed && below().any(|c| self.may_be(f, c, ty)) || scoping::is_top_type(ty) {
            return ("unknown", format!("{class} may be a {ty}"));
        }
        if self.may_have_unread_subclass(class) && !platform_type(f, ty) {
            return ("unknown", format!("{ty} may derive from {class}"));
        }
        ("ruled_out", format!("{class} is no {ty}"))
    }

    /// Check whether an object of an indexed class can be one of a library type.
    ///
    /// Args:
    /// - `f`: File whose language the class is written in.
    /// - `class`: Qualified class ID.
    /// - `ty`: Resolved name of the library type.
    ///
    /// Returns:
    /// True if a base class without an indexed declaration is the type or can derive from it.
    fn may_be(&self, f: &File, class: &str, ty: &str) -> bool {
        let known = f.facts.scoping.as_ref().map(|scoping| scoping.supertypes);
        self.ancestors(class)
            .iter()
            .filter(|base| !self.bases.contains_key(*base) && !scoping::is_top_type(base))
            .any(
                |base| match known.and_then(|known| known(last(bare(base)))) {
                    Some(above) => last(bare(base)) == last(ty) || above.contains(&last(ty)),
                    None => true,
                },
            )
    }

    /// Check whether a class has a base class of which nothing is known.
    ///
    /// Args:
    /// - `f`: File whose language the class is written in.
    /// - `class`: Qualified class ID, or an empty text outside every class.
    ///
    /// Returns:
    /// True if one of its ancestors is neither indexed nor in the table of library types.
    pub(in crate::resolve) fn has_unlisted_base(&self, f: &File, class: &str) -> bool {
        let known = f.facts.scoping.as_ref().map(|scoping| scoping.supertypes);
        !class.is_empty()
            && self
                .ancestors(class)
                .iter()
                .filter(|base| !self.bases.contains_key(*base) && !scoping::is_top_type(base))
                .any(|base| known.and_then(|known| known(last(bare(base)))).is_none())
    }

    /// Check whether a class has a base class without an indexed declaration.
    ///
    /// Args:
    /// - `class`: Qualified class ID.
    ///
    /// Returns:
    /// True if one of its ancestors is such a type, `Any` aside.
    fn has_unread_base(&self, class: &str) -> bool {
        self.ancestors(class)
            .iter()
            .any(|base| !self.bases.contains_key(base) && !scoping::is_top_type(base))
    }

    /// Check whether code outside the indexed files may derive from a class.
    ///
    /// Args:
    /// - `class`: Qualified class ID.
    ///
    /// Returns:
    /// True if the class or one of its indexed subclasses is open.
    pub(in crate::resolve) fn may_have_unread_subclass(&self, class: &str) -> bool {
        let below = self.providers.get(class).into_iter().flatten();
        below
            .into_iter()
            .any(|c| self.unit(c).is_some_and(|u| u.declared.open))
    }

    /// List the types whose members a class forwards to another object.
    ///
    /// Args:
    /// - `class`: Qualified class ID.
    ///
    /// Returns:
    /// Resolved types, those of the base classes included.
    fn forwarded_types(&self, class: &str) -> Vec<String> {
        let mut out = vec![];
        for owner in self.ancestors(class).iter() {
            let Some((path, i)) = self.defs.get(owner) else {
                continue;
            };
            let file = &self.files[path];
            let local = &file.facts.units[*i].name;
            let Some(scoping) = &file.facts.scoping else {
                continue;
            };
            for ty in scoping.delegates.get(local).into_iter().flatten() {
                out.push(self.scoped_name(file, parent(local), bare(ty)));
            }
        }
        out
    }

    /// List the definitions that a site can run, for [`View::callees`].
    ///
    /// Args:
    /// - `f`: File of the site.
    /// - `s`: The site.
    ///
    /// Returns:
    /// Unit IDs without repetition: those found by name, the operators that a called value runs,
    /// then for each type of the receiver its members and the extensions that fit it.
    pub(in crate::resolve) fn scoped_callees(&self, f: &File, s: &Site) -> Vec<String> {
        let mut cache = types::QueryCache::default();
        let found = self.found_cached(&mut cache, f, s);
        let name = last(&s.expr);
        let mut out: Vec<String> = found.units.into_iter().map(|(id, _)| id).collect();
        if s.kind == SiteKind::Call {
            // A called value runs its class's operator for that.
            let class = out.iter().find(|id| self.bases.contains_key(*id));
            let values = match class {
                Some(class) => self.object_behind(class).into_iter().collect(),
                None => self.types_cached(&mut cache, f, f.facts.scope_name(s.scope), &s.expr),
            };
            let operators = values.iter().flat_map(|ty| self.members(ty, "invoke"));
            out.extend(
                operators.filter(|id| self.unit(id).is_some_and(|u| u.declared.runs_on_call)),
            );
        }
        let args = || s.args.iter().map(|a| a.as_str());
        for (ty, _) in &found.receivers {
            let members = self.members(ty, name).into_iter().filter(|id| {
                self.unit(id).is_some_and(|u| {
                    u.declared.receiver.is_none()
                        && if matches!(u.kind, "function" | "method") {
                            if s.kind == SiteKind::Read {
                                // `Run(Save)` names the method and calls it later.
                                f.language == Language::CSharp
                            } else {
                                scoping::accepts(f, s, u, args())
                            }
                        } else {
                            u.kind != "set"
                        }
                })
            });
            out.extend(members);
            if self.member_before(f, s, ty, name).is_none() {
                let extensions = found.extensions.iter().map(|(id, _)| id);
                out.extend(
                    extensions
                        .filter(|id| self.extends(id, ty).0 == "reaches")
                        .cloned(),
                );
            }
        }
        let mut seen = super::Set::new();
        out.retain(|id| self.defs.contains_key(id) && seen.insert(id.clone()));
        out
    }
}
