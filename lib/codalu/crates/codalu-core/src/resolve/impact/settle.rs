//! Decide `unknown` sites with what a type checker says about the called name.
//!
//! Codalu infers few types itself. A type checker can say what the name at a site stands
//! for: where the function it calls is defined, or that it holds a plain value. The caller
//! asks it and translates the answer into [`Meaning`]. This module only applies Codalu's own
//! rules to it, as it does to a written annotation:
//!
//! ```text
//! a.get(key)   a type checker: "a method of the library class `dict`"
//!              Codalu:         no class below `Database` or above it is a library class,
//!                              so the call cannot run `Database.get`  ->  ruled_out
//! ```
//!
//! An answer never makes a site quieter than the rules allow. If the answer is a base class
//! or a protocol of the target's class, the site stays `covered` or `unknown`.

use super::{ImpactPlan, SiteKind, View, join, last, matches_target, parent, rank};
use crate::Language;

/// What one name at a site stands for, as a type checker found it. No language uses all of them.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Origin {
    /// A function, method or class of the checkout, by its unit ID.
    Unit(String),
    /// A field that a class of the checkout declares or assigns, or a variant of an enum, by the
    /// unit ID of the class or enum. In C, C++ and CUDA any variable or field, by the ID of the
    /// unit around it.
    Field(String),
    /// A function or class at the top level of a library file.
    LibraryName,
    /// A method or field of a library class. `open` is true if the class is a protocol or a
    /// trait, so that the call may run a method of the checkout. In C, C++ and CUDA anything
    /// defined outside the project, always with `open` true.
    LibraryMember {
        /// True for a member of a protocol or trait, and always in C, C++ and CUDA.
        open: bool,
    },
    /// A value of a class of the checkout, by the class's unit ID.
    Instance(String),
    /// A value that is no function: a built-in type, or an instance of a library class that is
    /// no protocol.
    Plain,
    /// Some callable, of which only the return type is known: the bare name of each
    /// alternative.
    Returns(Vec<String>),
    /// A value of an object type, or a member such a type declares, in a language where any
    /// object with the members satisfies the type (TypeScript). Holds the names of the members
    /// that are not optional. Never used for a type that can be called.
    Shape(Vec<String>),
}

/// A type checker's whole answer about the name at one site.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Meaning {
    /// What the name's value can be, one entry per alternative of a union. The caller gives
    /// a meaning only if the type checker named every alternative.
    pub values: Vec<Origin>,
    /// Where the name is declared. For `place.line` this is the field or property `line`,
    /// whatever type its value has. Empty if a declaration could not be placed.
    pub declared: Vec<Origin>,
}

impl View {
    /// Decide sites that [`View::impact`] answered `unknown`, with a type checker's answers.
    ///
    /// The table is for Python. `settle_typescript`, `settle_rust` and `settle_c_family` have
    /// the rules of the other languages.
    ///
    /// | Target | What decides |
    /// |---|---|
    /// | method | the class that defines the called method, by the rules for a receiver declared as that class |
    /// | property | the class that declares the name that is read |
    /// | constructor | whether the called value is one of the classes that run it |
    /// | function | whether the value is another function, or no function at all |
    ///
    /// Args:
    /// - `target`: Exact ID of the queried unit.
    /// - `sites`: Per site its kind and expression, as `impact` reported them, and the type
    ///   checker's answer for the last name of the expression.
    ///
    /// Returns:
    /// Per site the new answer and its reason. `None` if the site stays `unknown`: the target
    /// is of a language without rules or runs without its own name (`__call__`, a hook, a native
    /// export), the site names another member, or the rules cannot decide with this answer.
    pub fn settle(
        &self,
        target: &str,
        sites: &[(&str, &str, &Meaning)],
    ) -> Vec<Option<(&'static str, String)>> {
        let Some(plan) = self.plan_impact(target, false, self) else {
            return vec![None; sites.len()];
        };
        let language = self
            .defs
            .get(target)
            .map(|(path, _)| self.files[path].language);
        if !plan.present || !plan.python.class_names().is_empty() {
            return vec![None; sites.len()];
        }
        match language {
            Some(Language::Python) => {}
            Some(Language::TypeScript | Language::JavaScript) => {
                return sites
                    .iter()
                    .map(|(_, _, meaning)| self.settle_typescript(&plan, meaning))
                    .collect();
            }
            Some(Language::Rust) => {
                return sites
                    .iter()
                    .map(|(_, _, meaning)| self.settle_rust(&plan, meaning))
                    .collect();
            }
            Some(Language::CFamily) => {
                return sites
                    .iter()
                    .map(|(kind, _, meaning)| self.settle_c_family(&plan, kind, meaning))
                    .collect();
            }
            _ => return vec![None; sites.len()],
        }
        if plan.is_call_op || plan.callable || plan.implicit || plan.module_getattr {
            return vec![None; sites.len()];
        }
        sites
            .iter()
            .map(|(kind, expression, meaning)| self.settle_site(&plan, kind, expression, meaning))
            .collect()
    }

    /// Find the type a name stands for in a file.
    ///
    /// Args:
    /// - `path`: Checkout-relative path of a file of the view.
    /// - `scope`: File-local name of the scope the name is written in; empty for the top level.
    /// - `name`: The name as written.
    ///
    /// Returns:
    /// The ID of a type of the checkout. `None` for any other name, and for a file that is not in
    /// the view.
    pub fn type_named(&self, path: &str, scope: &str, name: &str) -> Option<String> {
        let id = self.resolve_name(self.files.get(path)?, scope, name, true);
        self.bases.contains_key(&id).then_some(id)
    }

    /// Decide one site of [`View::settle`].
    ///
    /// Args:
    /// - `plan`: The prepared query for a Python target that runs under its own name.
    /// - `kind`: The site's kind.
    /// - `expression`: The site's expression.
    /// - `meaning`: The type checker's answer for its last name.
    ///
    /// Returns:
    /// The new answer and its reason, or `None` if the site stays `unknown`.
    fn settle_site(
        &self,
        plan: &ImpactPlan<'_>,
        kind: &str,
        expression: &str,
        meaning: &Meaning,
    ) -> Option<(&'static str, String)> {
        let target = plan.target;
        let is = |k: SiteKind| serde_json::to_value(k).is_ok_and(|v| v == kind);
        if plan.ctor {
            return is(SiteKind::Construct)
                .then(|| {
                    worst(&meaning.values, |origin| match origin {
                        Origin::Unit(id) if plan.classes.contains(id.as_str()) => {
                            Some(("reaches", id.clone()))
                        }
                        Origin::Unit(id) if self.protocols.contains(parent(id)) => None,
                        Origin::LibraryMember { open: true }
                        | Origin::Field(_)
                        | Origin::Shape(_) => None,
                        Origin::Returns(names) if !self.cannot_return(names, &plan.classes) => None,
                        other => Some(("ruled_out", self.names(other))),
                    })
                })
                .flatten();
        }
        if last(expression) != plan.member
            || !(is(SiteKind::Call) || is(SiteKind::Read) || is(SiteKind::Reference))
        {
            return None;
        }
        if plan.member_target {
            if !self.bases.contains_key(plan.class) || !expression.contains('.') {
                return None;
            }
            // Reading a property runs it, whatever type its value has. A method that is read
            // may be handed on, so there the value decides.
            let property = matches!(self.unit_kind(target), Some("get" | "set" | "delete"));
            let origins = if property {
                &meaning.declared
            } else {
                &meaning.values
            };
            return worst(origins, |origin| {
                self.member_origin(origin, target, plan.class, property)
            });
        }
        if plan.unit.kind != "function" {
            return None;
        }
        worst(&meaning.values, |origin| match origin {
            Origin::Unit(id) if id == target => Some(("reaches", id.clone())),
            Origin::Unit(id) if self.protocols.contains(parent(id)) => None,
            Origin::LibraryMember { open: true }
            | Origin::Field(_)
            | Origin::Returns(_)
            | Origin::Shape(_) => None,
            Origin::Instance(class) if !self.python_instance(class) => None,
            other => Some(("ruled_out", self.names(other))),
        })
    }

    /// Decide one site of [`View::settle`] for a target written in TypeScript or JavaScript.
    ///
    /// The type checker's definition of a name is the declaration the compiler chose. What a
    /// site can run follows from the class or interface with that declaration, as for a
    /// receiver that is declared with that type:
    ///
    /// | The name is declared as | The site |
    /// |---|---|
    /// | the target, or a member of the target class | `reaches` |
    /// | a member of another class or interface of the checkout | what [`View::dispatch`] says of a receiver of that type |
    /// | a member of an object type without a name, or of a library type | `ruled_out` if no object with the target can have that type ([`View::misses`]) |
    /// | another function or class | `ruled_out` |
    /// | a variable, for a target that is no member | `ruled_out` if its value cannot be called |
    ///
    /// Args:
    /// - `plan`: The prepared query.
    /// - `meaning`: The type checker's answer for the last name of the site.
    ///
    /// Returns:
    /// The new answer and its reason, or `None` if the site stays `unknown`.
    fn settle_typescript(
        &self,
        plan: &ImpactPlan<'_>,
        meaning: &Meaning,
    ) -> Option<(&'static str, String)> {
        let target = plan.target;
        if plan.ctor {
            return worst(&meaning.values, |origin| match origin {
                Origin::Unit(id) => {
                    let class = if self.bases.contains_key(id) {
                        id.as_str()
                    } else {
                        parent(id)
                    };
                    if plan.classes.contains(class) {
                        Some(("reaches", id.clone()))
                    } else if self.protocols.contains(class) {
                        None
                    } else {
                        Some(("ruled_out", self.names(origin)))
                    }
                }
                Origin::LibraryName => Some(("ruled_out", self.names(origin))),
                _ => None,
            });
        }
        if plan.member_target {
            return worst(&meaning.declared, |origin| match origin {
                Origin::Unit(id) if matches_target(id, target) => Some(("reaches", id.clone())),
                Origin::Unit(id) if self.bases.contains_key(parent(id)) => {
                    self.member_of(parent(id), plan, origin)
                }
                // The field has no contract of its own, so it has that of every type above.
                Origin::Field(owner) if self.ancestors(owner).iter().any(|c| c == plan.class) => {
                    Some(("reaches", self.names(origin)))
                }
                Origin::Field(owner) => self.member_of(owner, plan, origin),
                Origin::Shape(names) => self
                    .misses(plan.class, names)
                    .then(|| ("ruled_out", self.names(origin))),
                Origin::Unit(_) | Origin::LibraryName => Some(("ruled_out", self.names(origin))),
                _ => None,
            });
        }
        worst(&meaning.values, |origin| match origin {
            Origin::Unit(id) if matches_target(id, target) || parent(id) == target => {
                Some(("reaches", id.clone()))
            }
            Origin::Unit(id) if self.protocols.contains(parent(id)) => None,
            Origin::Shape(names) => names
                .iter()
                .any(|name| !function_has(name))
                .then(|| ("ruled_out", self.names(origin))),
            Origin::Unit(_) | Origin::LibraryName | Origin::Plain => {
                Some(("ruled_out", self.names(origin)))
            }
            _ => None,
        })
    }

    /// Decide a TypeScript site whose name is a member of a class or interface of the checkout.
    ///
    /// Args:
    /// - `owner`: ID of the class or interface that declares the name.
    /// - `plan`: The prepared query for a member.
    /// - `origin`: The declaration, for the reason.
    ///
    /// Returns:
    /// What [`View::dispatch`] says of a receiver of that type. If it says `unknown`, the site is
    /// `ruled_out` if neither of the two types is below the other and, for an interface, no
    /// object with the target can have that type. `None` if that is not certain either.
    fn member_of(
        &self,
        owner: &str,
        plan: &ImpactPlan<'_>,
        origin: &Origin,
    ) -> Option<(&'static str, String)> {
        let found = self.dispatch(owner, plan.target);
        if found.0 != "unknown" {
            return Some(found);
        }
        let below = |a: &str, b: &str| self.ancestors(a).iter().any(|x| x == b);
        // A class of a library is below none of the project's. Any other base that isn't known,
        // such as what a function returns, may be one of them.
        let bases_known = |class: &str| {
            self.ancestors(class)
                .iter()
                .all(|c| self.bases.contains_key(c) || !self.defs.contains_key(parent(c)))
        };
        let apart = !below(owner, plan.class)
            && !below(plan.class, owner)
            && bases_known(owner)
            && bases_known(plan.class);
        let fits = self.protocols.contains(owner) && {
            let required: Vec<String> = self
                .protocol_roles
                .get(owner)
                .into_iter()
                .flatten()
                .filter(|(_, role)| !role.optional)
                .map(|((name, _), _)| name.clone())
                .collect();
            !self.misses(plan.class, &required)
        };
        (apart && !fits).then(|| ("ruled_out", self.names(origin)))
    }

    /// Decide one site of [`View::settle`] for a target written in Rust.
    ///
    /// Rust chooses the called function by names alone, except for a call on a trait: that runs
    /// the implementation of whatever type the value has.
    ///
    /// | The name stands for | The site |
    /// |---|---|
    /// | the target, or a variant or method of the target type | `reaches` |
    /// | an implementation of the target, a trait's method | `reaches`, as for a known receiver |
    /// | an implementation of a trait Codalu has not found, for a target in a trait | `reaches` if the two traits have one name, else not decided |
    /// | the declaration of the target in a trait | `covered` |
    /// | a method of a library trait | `ruled_out` unless the target implements a library trait |
    /// | a method of another trait of the checkout | `ruled_out` unless that trait is above the target's |
    /// | another function, method or type, a variant, or a value that cannot be called | `ruled_out` |
    ///
    /// Args:
    /// - `plan`: The prepared query.
    /// - `meaning`: The type checker's answer for the last name of the site.
    ///
    /// Returns:
    /// The new answer and its reason, or `None` if the site stays `unknown`.
    fn settle_rust(
        &self,
        plan: &ImpactPlan<'_>,
        meaning: &Meaning,
    ) -> Option<(&'static str, String)> {
        let target = plan.target;
        let duty = |a: &str, b: &str| self.obligations.contains_key(&(a.into(), b.into()));
        // The trait a method implements: `None` for no trait, and a name outside `bases` for one
        // that Codalu has not found in the checkout. It may be there all the same, in another
        // package.
        let implements = |method: &str| {
            let (path, i) = self.defs.get(method)?;
            let facts = &self.files[path].facts;
            let (_, written) = facts.impl_traits.get(&facts.units[*i].name)?;
            Some(self.impl_contracts.get(method).unwrap_or(written).clone())
        };
        let contract = implements(target);
        let in_trait = self.unit(plan.class).is_some_and(|u| u.is_trait);
        worst(&meaning.values, |origin| match origin {
            Origin::Unit(id) if matches_target(id, target) => Some(("reaches", id.clone())),
            // `Scope::Unit` and `Scope::new` use the type `Scope`.
            Origin::Field(owner) if owner == target => Some(("reaches", self.names(origin))),
            Origin::Unit(id) if self.declaring_type(id) == target => Some(("reaches", id.clone())),
            Origin::Unit(id) if duty(id, target) => {
                Some(("reaches", format!("{id} implements {target}")))
            }
            Origin::Unit(id) if duty(target, id) => Some(("covered", id.clone())),
            Origin::Unit(id)
                if in_trait && implements(id).is_some_and(|own| !self.bases.contains_key(&own)) =>
            {
                (implements(id).as_deref().map(last) == Some(last(plan.class)))
                    .then(|| ("reaches", format!("{id} implements a {}", last(plan.class))))
            }
            Origin::Unit(id) if self.unit(parent(id)).is_some_and(|u| u.is_trait) => contract
                .as_ref()
                .is_none_or(|own| {
                    self.bases.contains_key(own)
                        && !self.ancestors(own).iter().any(|t| t == parent(id))
                })
                .then(|| ("ruled_out", self.names(origin))),
            Origin::LibraryMember { open: true } => contract
                .as_ref()
                .is_none_or(|own| self.bases.contains_key(own))
                .then(|| ("ruled_out", self.names(origin))),
            Origin::Unit(_)
            | Origin::Field(_)
            | Origin::LibraryName
            | Origin::LibraryMember { open: false }
            | Origin::Plain => Some(("ruled_out", self.names(origin))),
            _ => None,
        })
    }

    /// Decide one site of [`View::settle`] for a target written in C, C++ or CUDA.
    ///
    /// | The name is defined as | The site |
    /// |---|---|
    /// | the target, or another declaration of it | `reaches` |
    /// | a method that the target may override | not decided |
    /// | another function, class or macro | `ruled_out` |
    /// | something outside the project | `ruled_out`, unless the target may override it |
    /// | a variable or field | `ruled_out`, unless it is called: it may point to the target |
    ///
    /// Args:
    /// - `plan`: The prepared query.
    /// - `kind`: The site's kind.
    /// - `meaning`: The type checker's answer for the name.
    ///
    /// Returns:
    /// The new answer and its reason, or `None` if the site stays `unknown`.
    fn settle_c_family(
        &self,
        plan: &ImpactPlan<'_>,
        kind: &str,
        meaning: &Meaning,
    ) -> Option<(&'static str, String)> {
        let method = plan.unit.kind == "method";
        worst(&meaning.values, |origin| {
            let open = match origin {
                Origin::Unit(id) => {
                    let unit = self.unit(id)?;
                    if super::super::by_name::same_entity(unit, plan.unit) {
                        return Some(("reaches", id.clone()));
                    }
                    let class = parent(&unit.name);
                    method && !class.is_empty() && self.may_override(plan.target, class)
                }
                Origin::LibraryMember { .. } => method && self.may_override(plan.target, ""),
                Origin::Field(_) => matches!(kind, "call" | "macro"),
                _ => true,
            };
            (!open).then(|| ("ruled_out", self.names(origin)))
        })
    }

    /// Check that no object with a class's members can have a type that requires other ones.
    ///
    /// Args:
    /// - `class`: Qualified ID of the class or interface with the target.
    /// - `required`: Names of the members the type requires.
    ///
    /// Returns:
    /// True if the class and everything below it is known completely, and each of them lacks one
    /// of the members.
    fn misses(&self, class: &str, required: &[String]) -> bool {
        let lacks_one = |c: &str| {
            self.hierarchy_known(c)
                && required.iter().any(|name| {
                    self.member(c, name).is_none()
                        && !self.ancestors(c).iter().any(|a| {
                            self.defs.get(a).is_some_and(|(path, i)| {
                                let facts = &self.files[path].facts;
                                facts.types.contains_key(&join(&facts.units[*i].name, name))
                            })
                        })
                })
        };
        lacks_one(class)
            && self
                .providers
                .get(class)
                .is_none_or(|all| all.iter().all(|c| lacks_one(c)))
    }

    /// Check that Codalu knows every member of a class, inherited ones included.
    ///
    /// A type the class only promises to satisfy (`Facts::promises`) gives it no member, so it
    /// may be one of a library.
    ///
    /// Args:
    /// - `class`: Qualified class ID.
    ///
    /// Returns:
    /// True if every ancestor that hands members on is a class of the checkout without an index
    /// signature and without a second declaration that TypeScript merges with it. The marker
    /// `Protocol`, which the adapter gives an interface, counts as known.
    fn hierarchy_known(&self, class: &str) -> bool {
        let ancestors = self.ancestors(class);
        let mut promised = super::Set::new();
        for (path, i) in ancestors.iter().filter_map(|c| self.defs.get(c)) {
            let file = &self.files[path];
            let name = &file.facts.units[*i].name;
            for written in file.facts.promises.get(name).into_iter().flatten() {
                promised.insert(self.resolve_name(file, parent(name), written, true));
            }
        }
        self.bases.contains_key(class)
            && ancestors.iter().all(|c| {
                if self.bases.contains_key(c) {
                    return self.defs.get(c).is_some_and(|(path, i)| {
                        let facts = &self.files[path].facts;
                        !facts.dynamic.contains(&facts.units[*i].name)
                            && !self.defs.contains_key(&format!("{c}#2"))
                    });
                }
                last(c) == "Protocol" && !self.defs.contains_key(c) || promised.contains(c)
            })
    }

    /// Decide whether a name with a known origin can run a member of a class.
    ///
    /// Args:
    /// - `origin`: What the name stands for.
    /// - `target`: ID of the queried member.
    /// - `class`: The class that declares it.
    /// - `property`: True if `target` is a property, so that `origin` is a declaration.
    ///
    /// Returns:
    /// The answer and its reason, or `None` if the rules cannot decide.
    fn member_origin(
        &self,
        origin: &Origin,
        target: &str,
        class: &str,
        property: bool,
    ) -> Option<(&'static str, String)> {
        match origin {
            Origin::Unit(id) if id == target => Some(("reaches", id.clone())),
            Origin::Unit(id) if self.bases.contains_key(self.declaring_type(id)) => {
                let found = self.dispatch(self.declaring_type(id), target);
                (found.0 != "unknown").then_some(found)
            }
            Origin::Field(owner) if property => {
                let found = self.dispatch(owner, target);
                let related = |a: &str, b: &str| {
                    self.providers.get(a).is_none_or(|all| {
                        all.iter().any(|c| self.ancestors(c).iter().any(|x| x == b))
                    })
                };
                if found.0 != "unknown" {
                    Some(found)
                } else if self.python_instance(owner)
                    && self.closed(class)
                    && !related(owner, class)
                    && !related(class, owner)
                {
                    Some(("ruled_out", self.names(origin)))
                } else {
                    None
                }
            }
            Origin::LibraryMember { open: false } => self
                .closed(class)
                .then(|| ("ruled_out", self.names(origin))),
            Origin::LibraryMember { open: true }
            | Origin::Field(_)
            | Origin::Returns(_)
            | Origin::Shape(_) => None,
            Origin::Instance(owner) if !self.python_instance(owner) => None,
            other => Some(("ruled_out", self.names(other))),
        }
    }

    /// Check that no instance of some classes is what a callable returns.
    ///
    /// A class is a callable that returns its instance, so a callable that returns something
    /// else is not the class. This is the table of `callable_cannot_construct`, for return
    /// types of which only the name is known:
    ///
    /// | Name | An instance of class `C` is one |
    /// |---|---|
    /// | `None` or a built-in type | never |
    /// | `Awaitable`, `Coroutine` | not if `C` has no `__await__` |
    /// | a name that only classes of the checkout have, all with known ancestors | only if `C` or an ancestor has that name |
    /// | anything else | not known |
    ///
    /// Args:
    /// - `names`: The bare name of each alternative of the return type.
    /// - `classes`: The classes whose construction runs the target.
    ///
    /// Returns:
    /// True if the table excludes every class for every name.
    fn cannot_return(&self, names: &[String], classes: &super::Set<&str>) -> bool {
        !names.is_empty()
            && classes.iter().all(|class| self.nominal_python_class(class))
            && names.iter().all(|name| {
                if super::types::is_none_or_builtin(name) {
                    return true;
                }
                if matches!(name.as_str(), "Awaitable" | "Coroutine") {
                    return classes
                        .iter()
                        .all(|c| self.member(c, "__await__").is_none());
                }
                let mut named = self.bases.keys().filter(|id| last(id) == name).peekable();
                named.peek().is_some()
                    && named.all(|id| self.nominal_python_class(id))
                    && !classes
                        .iter()
                        .any(|class| self.linearizations[*class].iter().any(|c| last(c) == name))
            })
    }

    /// Check that every class which can supply a class's members has only ancestors that
    /// Codalu has read, so that no library class is among them.
    ///
    /// Args:
    /// - `class`: Qualified class ID.
    ///
    /// Returns:
    /// True if the class has known providers and each is a plain Python class of the checkout
    /// with no library class, built-in type or protocol above it.
    fn closed(&self, class: &str) -> bool {
        self.providers
            .get(class)
            .is_some_and(|all| !all.is_empty() && all.iter().all(|c| self.python_instance(c)))
    }

    /// Word an origin for the reason of an answer.
    ///
    /// Args:
    /// - `origin`: What a name stands for.
    ///
    /// Returns:
    /// A short phrase.
    fn names(&self, origin: &Origin) -> String {
        match origin {
            Origin::Unit(id) => format!("resolves to {id}"),
            Origin::Field(class) => format!("names a field or variant of {class}"),
            Origin::LibraryName => "resolves to a library's function or class".into(),
            Origin::LibraryMember { .. } => "resolves to a member of a library class".into(),
            Origin::Instance(class) => format!("holds an instance of {class}"),
            Origin::Plain => "holds a value that is no function".into(),
            Origin::Returns(names) => format!("callable returns {}", names.join(" or ")),
            Origin::Shape(names) => {
                let some: Vec<_> = names.iter().take(4).map(String::as_str).collect();
                format!("belongs to an object with {}", some.join(", "))
            }
        }
    }
}

/// Check whether TypeScript gives every function type a member.
///
/// Args:
/// - `name`: The member's name.
///
/// Returns:
/// True for the members that TypeScript's library declares on `Function` and `Object`.
fn function_has(name: &str) -> bool {
    matches!(
        name,
        "apply"
            | "arguments"
            | "bind"
            | "call"
            | "caller"
            | "constructor"
            | "hasOwnProperty"
            | "isPrototypeOf"
            | "length"
            | "name"
            | "propertyIsEnumerable"
            | "prototype"
            | "toLocaleString"
            | "toString"
            | "valueOf"
    )
}

/// Decide for every alternative and keep the answer that asks for the most attention.
///
/// Args:
/// - `origins`: The alternatives.
/// - `decide`: The answer for one of them, or `None` if it cannot be decided.
///
/// Returns:
/// The highest ranked answer (`rank`); `None` without alternatives, or if one of them could
/// not be decided.
fn worst(
    origins: &[Origin],
    decide: impl Fn(&Origin) -> Option<(&'static str, String)>,
) -> Option<(&'static str, String)> {
    let mut best: Option<(&'static str, String)> = None;
    for origin in origins {
        let found = decide(origin)?;
        if best.as_ref().is_none_or(|b| rank(found.0) > rank(b.0)) {
            best = Some(found);
        }
    }
    best
}
