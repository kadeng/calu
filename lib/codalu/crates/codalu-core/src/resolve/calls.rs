//! Decide which calls can use a Python value as a function or a class.
//!
//! For `model(x)`, the name alone rarely helps. Check the written
//! arguments and the callee's binding before looking up `__call__`.
//! An imported spelling can be shadowed, and a `Callable` can be a class.

use super::{File, Site, Unit, View, bare, last, parent, python_builtin, types};

/// Find the spelling to use when looking for calls to a generic class.
/// A subscription is only a candidate. It might read a callback from a table.
///
/// Args:
/// - `expr`: Callee expression as recorded by an adapter.
///
/// Returns:
/// Final component of the unsubscripted name, or the ordinary call spelling.
pub(super) fn spelling(expr: &str) -> &str {
    last(types::generic(expr).map_or(expr, |(name, _)| name))
}

/// Check whether an implicit call fits at least one possible signature.
/// An unbounded signature or a spread argument keeps the call in scope.
///
/// Args:
/// - `unit`: Method reached through the bound object.
/// - `site`: Possible call, including the arguments as written.
///
/// Returns:
/// False only if every signature rejects this number of arguments.
pub(super) fn accepts(unit: &Unit, site: &Site) -> bool {
    let count = site.args.len() as u32;
    unit.bound_arity
        .is_none_or(|(min, max)| (min..=max).contains(&count))
        || site.args.iter().any(|a| a.trim_start().starts_with('*'))
        || unit.overloads.iter().any(|u| accepts(u, site))
}

impl View {
    /// Check whether an indirect constructor call can use its written arity.
    /// A decorator, custom metaclass or unresolved base might change the
    /// arguments before the initializer sees them.
    ///
    /// Args:
    /// - `class`: Qualified Python class whose initializer could run.
    ///
    /// Returns:
    /// True only for a known, unwrapped hierarchy with ordinary class calls.
    pub(super) fn plain_constructor(&self, class: &str) -> bool {
        self.linearizations.get(class).is_some_and(|order| {
            order.iter().all(|c| {
                matches!(c.as_str(), "object" | "builtins.object" | "typing.Generic")
                    || self.unit(c).is_some_and(|u| {
                        u.decorators.is_empty() && !u.signature.contains("metaclass")
                    })
            })
        })
    }

    /// Resolve a call to a Python generic such as `Queue[str]()`.
    /// A class subscription can run custom code, so require a declared
    /// generic and decline classes with a known subscription hook or metaclass.
    ///
    /// Args:
    /// - `f`: Calling file, which determines how to resolve aliases.
    /// - `scope`: File-local lexical scope of the call.
    /// - `expr`: Callee expression, without the argument list.
    ///
    /// Returns:
    /// Qualified class ID for an ordinary specialization, otherwise the
    /// result of looking up the whole expression, possibly unresolved.
    pub(super) fn callee(&self, f: &File, scope: &str, expr: &str) -> String {
        if expr.ends_with(']')
            && let Some((base, _)) = types::generic(expr)
        {
            let id = self.resolve(f, scope, base);
            if let Some((path, index)) = self.defs.get(&id)
                && (path.ends_with(".py") || path.ends_with(".pyi"))
                && self.bases.contains_key(&id)
            {
                let facts = &self.files[path].facts;
                let unit = &facts.units[*index];
                let generic = facts.type_bounds.keys().any(|k| parent(k) == unit.name)
                    || self.ancestors(&id).iter().any(|c| c == "typing.Generic");
                if generic
                    && !unit.signature.contains("metaclass")
                    && self.member(&id, "__class_getitem__").is_none()
                {
                    return id;
                }
            }
        }
        self.resolve(f, scope, expr)
    }

    /// Test whether a named access selects an ordinary bound method.
    /// A callable field, property or user-defined subclass of a built-in must still
    /// be considered, even when it has the same spelling as a method.
    ///
    /// Args:
    /// - `ty`: One candidate receiver type from the call site.
    /// - `name`: Bare attribute name.
    ///
    /// Returns:
    /// True for a known built-in method (without overriding project subclasses) or
    /// a plain method on a concrete hierarchy without a conflicting field, wrapper
    /// or attribute hook.
    pub(super) fn bound_method(&self, ty: &str, name: &str) -> bool {
        if python_builtin(ty) {
            let b = last(bare(ty));
            let known = match b {
                "list" | "List" => matches!(
                    name,
                    "append" | "extend" | "insert" | "pop" | "sort" | "copy" | "clear"
                ),
                "dict" | "Dict" => matches!(
                    name,
                    "get"
                        | "items"
                        | "keys"
                        | "values"
                        | "update"
                        | "pop"
                        | "setdefault"
                        | "copy"
                        | "clear"
                ),
                "set" | "Set" => matches!(
                    name,
                    "add" | "remove" | "discard" | "update" | "copy" | "clear"
                ),
                "str" | "bytes" => matches!(
                    name,
                    "join"
                        | "split"
                        | "splitlines"
                        | "strip"
                        | "lstrip"
                        | "rstrip"
                        | "startswith"
                        | "endswith"
                        | "replace"
                        | "lower"
                        | "upper"
                        | "encode"
                        | "decode"
                        | "removeprefix"
                        | "removesuffix"
                ),
                _ => false,
            };
            if !known {
                return false;
            }
            // Do not exclude if any project class subclasses this built-in and could
            // replace the attribute with a field, property or custom override.
            let target_base = bare(ty);
            let shadowed = self.bases.keys().any(|c| {
                self.ancestors(c)
                    .iter()
                    .skip(1)
                    .any(|base| bare(base) == target_base || last(bare(base)) == b)
                    && (self.member(c, name).is_some()
                        || self.defs.get(c).is_some_and(|(path, i)| {
                            let f = &self.files[path].facts;
                            let cls = &f.units[*i].name;
                            f.dynamic.contains(cls) || f.types.contains_key(&super::join(cls, name))
                        }))
            });
            return !shadowed;
        }
        if !self.python_instance(ty) {
            return false;
        }
        self.providers.get(ty).is_some_and(|types| {
            types.iter().all(|c| {
                self.member(c, name).is_some_and(|id| {
                    self.unit(&id).is_some_and(|u| {
                        u.kind == "method"
                            && u.decorators.iter().all(|d| {
                                matches!(
                                    last(d),
                                    "staticmethod"
                                        | "classmethod"
                                        | "override"
                                        | "abstractmethod"
                                        | "lru_cache"
                                        | "cache"
                                )
                            })
                    })
                }) && self.ancestors(c).iter().all(|base| {
                    if matches!(
                        base.as_str(),
                        "object"
                            | "builtins.object"
                            | "typing.Generic"
                            | "abc.ABC"
                            | "enum.Enum"
                            | "typing.NamedTuple"
                    ) {
                        return true;
                    }
                    let Some((path, i)) = self.defs.get(base) else {
                        return false;
                    };
                    let f = &self.files[path].facts;
                    let class = &f.units[*i].name;
                    !f.dynamic.contains(class) && !f.types.contains_key(&super::join(class, name))
                })
            })
        })
    }

    /// Check whether a variable is known to hold an ordinary instance.
    /// Inferred aliases of class objects and the implicit `cls` parameter
    /// remain possible constructors.
    ///
    /// Args:
    /// - `expr`: Local or field name being called.
    /// - `bindings`: Declared types and deferred expressions for the name.
    /// - `types`: Resolved types of those alternatives.
    ///
    /// Returns:
    /// True when all declarations exclude a class object.
    pub(super) fn instance_only(&self, expr: &str, bindings: &[String], types: &[String]) -> bool {
        last(expr) != "cls"
            && !bindings.iter().any(|v| v.starts_with('='))
            && !types.is_empty()
            && !types
                .iter()
                .all(|ty| matches!(ty.as_str(), "None" | "NoneType"))
            && types.iter().all(|ty| {
                self.python_instance(ty)
                    && !self
                        .ancestors(ty)
                        .iter()
                        .any(|base| matches!(base.as_str(), "type" | "builtins.type"))
            })
    }
}
