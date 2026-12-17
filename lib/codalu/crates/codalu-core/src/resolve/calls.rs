//! Python call-target disambiguation helpers for [`View`].
//!
//! Python uses the same call syntax `f(x)` for free functions, class constructors,
//! generic specializations (`Queue[str]()`), bound methods, and callable instances.
//! These helpers separate those cases conservatively during impact and transfer analysis:
//! - [`spelling`] and [`View::callee`] unwrap generic class subscriptions without
//!   mistaking callback-table lookups (`handlers[k]()`) for constructors.
//! - [`accepts`], [`View::plain_constructor`], and [`View::instance_only`] decide when
//!   an indirect call through a variable can safely be ruled out as a constructor call.
//! - [`View::bound_method`] proves when `obj.name()` definitely selects an ordinary bound
//!   method, allowing a same-named free function target to be ruled out.

use super::{File, Site, Unit, View, bare, last, parent, python_builtin, types};

/// Extract the lookup spelling for a call expression, stripping any trailing generic
/// subscription (`Queue[str]` -> `"Queue"`).
///
/// A subscripted callee is only a candidate specialization — it may instead index a
/// callback table — so callers must still verify the resolved symbol.
///
/// Args:
/// - `expr`: Callee expression as recorded by an adapter (without the argument list).
///
/// Returns:
/// Final identifier of the unsubscripted base name, or `last(expr)` for an ordinary call.
pub(super) fn spelling(expr: &str) -> &str {
    last(types::generic(expr).map_or(expr, |(name, _)| name))
}

/// Check whether a call's written argument count fits `unit` or any of its overloads.
///
/// Conservatively returns `true` whenever `bound_arity` is absent (variadic, wrapped, or
/// unknown signature) or any written argument starts with `*` (`*args` / `**kwargs` spread).
///
/// Args:
/// - `unit`: Candidate constructor or method unit.
/// - `site`: Call site carrying the written argument expressions in `site.args`.
///
/// Returns:
/// False only if `unit` and all of its overloads have bounded arities that reject `site.args.len()`.
pub(super) fn accepts(unit: &Unit, site: &Site) -> bool {
    let count = site.args.len() as u32;
    unit.bound_arity
        .is_none_or(|(min, max)| (min..=max).contains(&count))
        || site.args.iter().any(|a| a.trim_start().starts_with('*'))
        || unit.overloads.iter().any(|u| accepts(u, site))
}

impl View {
    /// Check whether arity filtering via [`accepts`] is sound for indirect calls to `class`.
    ///
    /// A class decorator (such as `@dataclass` or a custom wrapper), a custom metaclass
    /// (`__call__`), or an unindexed base class can intercept or rewrite constructor arguments
    /// before `__init__` sees them, making `__init__`'s `bound_arity` unreliable for ruling
    /// out calls.
    ///
    /// Args:
    /// - `class`: Qualified Python class whose initializer could run.
    ///
    /// Returns:
    /// True only when `class` has a valid C3 linearization in which every ancestor is either
    /// `object`/`typing.Generic` or an indexed class with no decorators and no `metaclass`.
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

    /// Resolve a callee expression, unwrapping Python generic class specializations
    /// such as `Queue[str]()` to the underlying class ID.
    ///
    /// Subscripting an arbitrary class or value can run custom code (for example indexing a
    /// callback table or invoking a custom `__class_getitem__`), so unwrapping applies only
    /// when the base resolves to a Python class that declares type parameters or inherits
    /// from `typing.Generic`, has no `metaclass`, and defines no `__class_getitem__`.
    ///
    /// Args:
    /// - `f`: Calling file, which supplies local scopes and imports.
    /// - `scope`: File-local lexical scope of the call.
    /// - `expr`: Callee expression without the argument list.
    ///
    /// Returns:
    /// Qualified class ID for a plain generic specialization, otherwise the result of
    /// `self.resolve(f, scope, expr)` (which may be unresolved).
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

    /// Check whether `obj.name` on a Python receiver of type `ty` is guaranteed to select
    /// an ordinary bound method rather than a callable field, property, or dynamic attribute.
    ///
    /// Used when querying a free-function target (e.g. `run`) to rule out `obj.run()` calls
    /// that definitely invoke a bound method instead of a stored callback.
    ///
    /// Handles two cases conservatively:
    /// 1. Built-in types (`list`, `dict`, `set`, `str`, `bytes`): checks a curated allowlist
    ///    of standard methods, returning `false` for other built-ins or if any project
    ///    subclass of that built-in overrides `name`, binds an attribute `name`, or is dynamic.
    /// 2. Concrete project Python instances (`python_instance`): requires every provider of
    ///    `ty` to resolve `name` to a `"method"` unit carrying only safe method decorators
    ///    (excluding `@property`), with every ancestor either a known standard base or an
    ///    indexed class that is neither dynamic nor binds an attribute named `name`.
    ///
    /// Args:
    /// - `ty`: One candidate receiver type from the call site.
    /// - `name`: Bare attribute name being called.
    ///
    /// Returns:
    /// True only when `name` on `ty` cannot resolve to a callable field, property, or override.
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

    /// Check whether a Python binding is guaranteed to hold an ordinary instance rather
    /// than a class object, so indirect calls `expr(...)` can skip constructor matching.
    ///
    /// Conservatively returns `false` when:
    /// - `expr` is `cls` (a `@classmethod` receiver holds a class object even though its
    ///   binding records the class name directly).
    /// - `bindings` contains a deferred assignment (`=...`), because `Lookup::infer` resolves
    ///   `x = MyClass` to `MyClass` — indistinguishable from an instance annotation `x: MyClass`.
    /// - `types` is empty or contains only `None`/`NoneType` (may be assigned a class later).
    /// - Any candidate type is not a concrete Python instance or inherits from `type` (a
    ///   metaclass instance constructs classes when called).
    ///
    /// Args:
    /// - `expr`: Local or field expression being called.
    /// - `bindings`: Raw recorded annotations and deferred initializers for `expr`.
    /// - `types`: Resolved candidate types for `expr`.
    ///
    /// Returns:
    /// True only when all recorded evidence rules out `expr` holding a class or metaclass.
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
