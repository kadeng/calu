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

use super::{File, Site, Unit, View, bare, last, parent, python_builtin, transfers, types};
use crate::Language;

/// Structured view of one written argument expression from [`Site::args`], interpreted
/// according to the calling file's [`Language`].
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum ParsedArg<'a> {
    /// Ordinary positional argument expression.
    Positional(&'a str),
    /// Named keyword argument `(param_name, value_expr)` (Python, Kotlin and C#).
    Keyword(&'a str, &'a str),
    /// Variadic spread argument (`*args` / `**kwargs` in Python, `*args` in Kotlin, `...args`
    /// in JS/TS).
    Spread(&'a str),
}

/// Classify one raw argument expression from a call site using the calling file's language.
///
/// Python supports keyword arguments (`name=value`) and `*`/`**` spreads; TypeScript
/// and JavaScript use `...` spreads and treat `x = 1` as a positional assignment expression;
/// Kotlin supports `name=value` and `*` spreads, and the C# adapter writes `name: value` as
/// `name=value`; Rust and Java have only positional arguments.
///
/// Args:
/// - `lang`: Source language of the file containing the call site.
/// - `raw`: Raw argument expression string from `Site::args`.
///
/// Returns:
/// Parsed [`ParsedArg`] distinguishing positional, keyword, and spread arguments.
pub(super) fn parse_call_arg(lang: Language, raw: &str) -> ParsedArg<'_> {
    let trimmed = raw.trim();
    match lang {
        Language::Python => {
            if let Some(rest) = trimmed
                .strip_prefix("**")
                .or_else(|| trimmed.strip_prefix('*'))
            {
                ParsedArg::Spread(rest.trim())
            } else if let Some((name, value)) = transfers::split_kwarg(trimmed) {
                ParsedArg::Keyword(name, value)
            } else {
                ParsedArg::Positional(trimmed)
            }
        }
        Language::TypeScript | Language::JavaScript => {
            if let Some(rest) = trimmed.strip_prefix("...") {
                ParsedArg::Spread(rest.trim())
            } else {
                ParsedArg::Positional(trimmed)
            }
        }
        Language::Kotlin | Language::CSharp => {
            if let Some(rest) = trimmed.strip_prefix('*') {
                ParsedArg::Spread(rest.trim())
            } else if let Some((name, value)) = transfers::split_kwarg(trimmed) {
                ParsedArg::Keyword(name, value)
            } else {
                ParsedArg::Positional(trimmed)
            }
        }
        Language::Rust
        | Language::Java
        | Language::CFamily
        | Language::Config
        | Language::Other => ParsedArg::Positional(trimmed),
    }
}

/// Return the explicit metaclass expression extracted from a Python class definition's AST.
///
/// Args:
/// - `u`: Unit declaration, expected to have `kind == "class"` for classes.
///
/// Returns:
/// The written metaclass expression when `u` is a class with `metaclass=...`, else `None`.
pub(super) fn class_metaclass(u: &Unit) -> Option<&str> {
    (u.kind == "class")
        .then_some(u.metaclass.as_deref())
        .flatten()
}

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
/// unknown signature) or any written argument is a spread (`*args`/`**kwargs` or `...args`).
///
/// Args:
/// - `unit`: Candidate constructor or method unit.
/// - `site`: Call site carrying the written argument expressions in `site.args`.
/// - `lang`: Source language of the file containing `site`.
///
/// Returns:
/// False only if `unit` and all of its overloads have bounded arities that reject `site.args.len()`.
pub(super) fn accepts(unit: &Unit, site: &Site, lang: Language) -> bool {
    let count = site.args.len() as u32;
    unit.bound_arity
        .is_none_or(|(min, max)| (min..=max).contains(&count))
        || site
            .args
            .iter()
            .any(|a| matches!(parse_call_arg(lang, a), ParsedArg::Spread(_)))
        || unit.overloads.iter().any(|u| accepts(u, site, lang))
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
                    || self
                        .unit(c)
                        .is_some_and(|u| u.decorators.is_empty() && class_metaclass(u).is_none())
            })
        })
    }

    /// Resolve a callee expression, unwrapping Python generic class specializations
    /// (`Queue[str]()`) and TypeScript/Rust generic calls (`Box<Circle>()`, `makeBox<Circle>()`,
    /// `make::<u32>()`) to the underlying declaration ID.
    ///
    /// Subscripting an arbitrary Python class or value can run custom code (for example
    /// indexing a callback table or invoking a custom `__class_getitem__`), so Python `[]`
    /// unwrapping applies only when the base resolves to a Python class that declares type
    /// parameters or inherits from `typing.Generic`, has no `metaclass`, and defines no
    /// `__class_getitem__`.
    ///
    /// Args:
    /// - `f`: Calling file, which supplies local scopes and imports.
    /// - `scope`: File-local lexical scope of the call.
    /// - `expr`: Callee expression without the argument list.
    ///
    /// Returns:
    /// Qualified declaration ID for a generic specialization, otherwise the result of
    /// `self.resolve(f, scope, expr)` (which may be unresolved).
    pub(super) fn callee(&self, f: &File, scope: &str, expr: &str) -> String {
        if expr.ends_with(']')
            && let Some((base, _)) = types::generic(expr)
        {
            let id = self.resolve(f, scope, base);
            if let Some((path, index)) = self.defs.get(&id)
                && self.files[path].language.is_python()
                && self.bases.contains_key(&id)
            {
                let facts = &self.files[path].facts;
                let unit = &facts.units[*index];
                let generic = facts.type_bounds.keys().any(|k| parent(k) == unit.name)
                    || self.ancestors(&id).iter().any(|c| c == "typing.Generic");
                if generic
                    && class_metaclass(unit).is_none()
                    && self.member(&id, "__class_getitem__").is_none()
                {
                    return id;
                }
            }
        }
        if expr.ends_with('>')
            && let Some((base, _)) = types::generic(expr)
        {
            let id = self.resolve(f, scope, base.trim_end_matches('.'));
            if let Some((path, _)) = self.defs.get(&id)
                && !self.files[path].language.is_python()
            {
                return id;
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
    /// True only when `name` on `ty` cannot resolve to a callable field or property. A project
    /// override of a built-in's method also gives false; an ordinary method that overrides
    /// another in a project class does not.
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
                    let Some((def_path, idx)) = self.defs.get(&id) else {
                        return false;
                    };
                    let def_file = &self.files[def_path];
                    let u = &def_file.facts.units[*idx];
                    self.unit_kind(&id) == Some("method")
                        && u.decorators.iter().all(|d| {
                            let resolved = self.resolve(def_file, parent(&u.name), d);
                            matches!(
                                self.library_name(&resolved).unwrap_or(&resolved),
                                "staticmethod"
                                    | "classmethod"
                                    | "builtins.staticmethod"
                                    | "builtins.classmethod"
                                    | "typing.override"
                                    | "typing_extensions.override"
                                    | "typing.final"
                                    | "typing_extensions.final"
                                    | "abc.abstractmethod"
                                    | "functools.lru_cache"
                                    | "functools.cache"
                            )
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

    /// Check whether a Python expression's resolved candidate types guarantee an ordinary
    /// instance rather than a class object or metaclass, so indirect calls `expr(...)` can
    /// skip constructor matching.
    ///
    /// Because bare Python class references (`x = MyClass`) resolve to `type[MyClass]` rather
    /// than `MyClass`, only genuine instance types (not `type[...]`, not `"?"`, not `None`-only,
    /// and not subclasses of `type`) pass this check.
    ///
    /// Args:
    /// - `expr`: Local or field expression being called.
    /// - `types`: Resolved candidate types for `expr`.
    ///
    /// Returns:
    /// True only when all recorded evidence rules out `expr` holding a class or metaclass.
    pub(super) fn instance_only(&self, expr: &str, types: &[String]) -> bool {
        last(expr) != "cls"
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
