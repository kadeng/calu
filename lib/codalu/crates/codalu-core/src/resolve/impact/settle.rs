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

use super::{ImpactPlan, SiteKind, View, last, parent, rank};
use crate::Language;

/// What one name at a site stands for, as a type checker found it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Origin {
    /// A function, method or class of the checkout, by its unit ID.
    Unit(String),
    /// A field that a class of the checkout declares or assigns, by the class's unit ID.
    Field(String),
    /// A function or class at the top level of a library file.
    LibraryName,
    /// A method or field of a library class. `open` is true if the class is a protocol,
    /// which a class of the checkout can satisfy without naming it.
    LibraryMember {
        /// True for a member of a protocol.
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
    /// is no Python unit or runs without its own name (`__call__`, a hook, a native export),
    /// the site names another member, or the rules cannot decide with this answer.
    pub fn settle(
        &self,
        target: &str,
        sites: &[(&str, &str, &Meaning)],
    ) -> Vec<Option<(&'static str, String)>> {
        let Some(plan) = self.plan_impact(target, false, self) else {
            return vec![None; sites.len()];
        };
        let python = self
            .defs
            .get(target)
            .is_some_and(|(path, _)| self.files[path].language == Language::Python);
        if !python
            || !plan.present
            || plan.is_call_op
            || plan.callable
            || plan.implicit
            || plan.module_getattr
            || !plan.python.class_names().is_empty()
        {
            return vec![None; sites.len()];
        }
        sites
            .iter()
            .map(|(kind, expression, meaning)| self.settle_site(&plan, kind, expression, meaning))
            .collect()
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
                        Origin::LibraryMember { open: true } | Origin::Field(_) => None,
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
            Origin::LibraryMember { open: true } | Origin::Field(_) | Origin::Returns(_) => None,
            Origin::Instance(class) if !self.python_instance(class) => None,
            other => Some(("ruled_out", self.names(other))),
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
            Origin::LibraryMember { open: true } | Origin::Field(_) | Origin::Returns(_) => None,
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
            Origin::Field(class) => format!("reads a field of {class}"),
            Origin::LibraryName => "resolves to a library's function or class".into(),
            Origin::LibraryMember { .. } => "resolves to a member of a library class".into(),
            Origin::Instance(class) => format!("holds an instance of {class}"),
            Origin::Plain => "holds a value that is no function".into(),
            Origin::Returns(names) => format!("callable returns {}", names.join(" or ")),
        }
    }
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
