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

/// Advance `i` past the closing delimiter matching `open`/`close` starting at `sig[i]`.
///
/// Args:
/// - `sig`: Source header text containing balanced brackets and optional string literals.
/// - `i`: Byte offset of the opening `open` byte in `sig`.
/// - `open`: Opening delimiter byte (`b'['` or `b'('`).
/// - `close`: Matching closing delimiter byte (`b']'` or `b')'`).
///
/// Returns:
/// Byte offset immediately after the matching `close`, or `sig.len()` if unbalanced.
fn skip_balanced(sig: &str, mut i: usize, open: u8, close: u8) -> usize {
    let bytes = sig.as_bytes();
    let mut depth = 0_usize;
    let mut quote: Option<u8> = None;
    while i < bytes.len() {
        let b = bytes[i];
        if let Some(q) = quote {
            if b == b'\\' {
                i += 2;
                continue;
            }
            if b == q {
                quote = None;
            }
        } else if b == b'\'' || b == b'"' {
            quote = Some(b);
        } else if b == open {
            depth += 1;
        } else if b == close {
            depth -= 1;
            if depth == 0 {
                return i + 1;
            }
        }
        i += 1;
    }
    bytes.len()
}

/// Extract the `metaclass=<expr>` keyword value from a Python class definition header,
/// ignoring decorators, comments, string literals, base class names containing `metaclass`,
/// and unrelated keyword arguments.
///
/// Args:
/// - `u`: Unit whose `signature` holds the declaration header.
///
/// Returns:
/// Raw metaclass expression when `u` is a class whose header specifies `metaclass=...`.
pub(super) fn class_metaclass(u: &Unit) -> Option<&str> {
    if u.kind != "class" {
        return None;
    }
    let sig = u.signature.as_str();
    let bytes = sig.as_bytes();
    let mut i = 0;
    let mut depth = 0_usize;
    let mut quote: Option<&'static [u8]> = None;
    let mut in_comment = false;
    while i < bytes.len() {
        if in_comment {
            if bytes[i] == b'\n' {
                in_comment = false;
            }
            i += 1;
            continue;
        }
        if let Some(q) = quote {
            if bytes[i] == b'\\' {
                i += 2;
                continue;
            }
            if bytes[i..].starts_with(q) {
                i += q.len();
                quote = None;
                continue;
            }
            i += 1;
            continue;
        }
        match bytes[i] {
            b'#' if depth == 0 => {
                in_comment = true;
                i += 1;
                continue;
            }
            b'\'' => {
                quote = Some(if bytes[i..].starts_with(b"'''") {
                    b"'''"
                } else {
                    b"'"
                });
                i += quote.unwrap().len();
                continue;
            }
            b'"' => {
                quote = Some(if bytes[i..].starts_with(b"\"\"\"") {
                    b"\"\"\""
                } else {
                    b"\""
                });
                i += quote.unwrap().len();
                continue;
            }
            b'(' | b'[' | b'{' => depth += 1,
            b')' | b']' | b'}' => depth = depth.saturating_sub(1),
            b'c' if depth == 0
                && bytes[i..].starts_with(b"class")
                && (i == 0 || bytes[i - 1].is_ascii_whitespace())
                && bytes.get(i + 5).is_some_and(|b| b.is_ascii_whitespace()) =>
            {
                let mut pos = i + 5;
                while bytes.get(pos).is_some_and(|b| b.is_ascii_whitespace()) {
                    pos += 1;
                }
                let name_start = pos;
                while bytes
                    .get(pos)
                    .is_some_and(|b| !b.is_ascii_whitespace() && !matches!(b, b'[' | b'(' | b':'))
                {
                    pos += 1;
                }
                if &sig[name_start..pos] != last(&u.name) {
                    i += 1;
                    continue;
                }
                while bytes.get(pos).is_some_and(|b| b.is_ascii_whitespace()) {
                    pos += 1;
                }
                if bytes.get(pos) == Some(&b'[') {
                    pos = skip_balanced(sig, pos, b'[', b']');
                    while bytes.get(pos).is_some_and(|b| b.is_ascii_whitespace()) {
                        pos += 1;
                    }
                }
                if bytes.get(pos) != Some(&b'(') {
                    return None;
                }
                let end = skip_balanced(sig, pos, b'(', b')');
                let inner = sig.get(pos + 1..end.saturating_sub(1))?;
                return types::parts(inner, ',').into_iter().find_map(|arg| {
                    transfers::split_kwarg(arg)
                        .and_then(|(k, v)| (k == "metaclass" && !v.is_empty()).then_some(v))
                });
            }
            _ => {}
        }
        i += 1;
    }
    None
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
                && (path.ends_with(".py") || path.ends_with(".pyi"))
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
                && !(path.ends_with(".py") || path.ends_with(".pyi"))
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
                    let Some((def_path, idx)) = self.defs.get(&id) else {
                        return false;
                    };
                    let def_file = &self.files[def_path];
                    let u = &def_file.facts.units[*idx];
                    u.kind == "method"
                        && u.decorators.iter().all(|d| {
                            let resolved = self.resolve(def_file, parent(&u.name), d);
                            matches!(
                                resolved.as_str(),
                                "staticmethod"
                                    | "classmethod"
                                    | "builtins.staticmethod"
                                    | "builtins.classmethod"
                                    | "typing.override"
                                    | "typing_extensions.override"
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
