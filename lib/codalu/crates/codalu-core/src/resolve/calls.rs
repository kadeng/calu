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

/// Recognize common Python functions and classes whose identity is known
/// without installing stubs. Check for shadowing separately.
///
/// Args:
/// - `name`: Unqualified built-in or resolved standard library spelling.
///
/// Returns:
/// True for a known callable. False leaves the use open for resolution.
fn standard(name: &str) -> bool {
    matches!(
        name.strip_prefix("builtins.").unwrap_or(name),
        "abs"
            | "aiter"
            | "all"
            | "anext"
            | "any"
            | "ascii"
            | "bin"
            | "bool"
            | "breakpoint"
            | "bytearray"
            | "bytes"
            | "callable"
            | "chr"
            | "classmethod"
            | "compile"
            | "complex"
            | "delattr"
            | "dict"
            | "dir"
            | "divmod"
            | "enumerate"
            | "eval"
            | "exec"
            | "filter"
            | "float"
            | "format"
            | "frozenset"
            | "getattr"
            | "globals"
            | "hasattr"
            | "hash"
            | "hex"
            | "id"
            | "input"
            | "int"
            | "isinstance"
            | "issubclass"
            | "iter"
            | "len"
            | "list"
            | "locals"
            | "map"
            | "max"
            | "memoryview"
            | "min"
            | "next"
            | "object"
            | "oct"
            | "open"
            | "ord"
            | "pow"
            | "print"
            | "property"
            | "range"
            | "repr"
            | "reversed"
            | "round"
            | "set"
            | "setattr"
            | "slice"
            | "sorted"
            | "staticmethod"
            | "str"
            | "sum"
            | "super"
            | "tuple"
            | "type"
            | "vars"
            | "zip"
            | "Exception"
            | "ValueError"
            | "RuntimeError"
            | "TypeError"
            | "OSError"
            | "KeyError"
            | "AssertionError"
            | "SystemExit"
            | "NotImplementedError"
            | "FileNotFoundError"
            | "PermissionError"
            | "TimeoutError"
            | "asyncio.run"
            | "asyncio.sleep"
            | "asyncio.create_task"
            | "asyncio.gather"
            | "asyncio.Event"
            | "asyncio.Lock"
            | "asyncio.wait_for"
            | "subprocess.run"
            | "pathlib.Path"
            | "os.close"
            | "os.open"
            | "os.getenv"
            | "os.environ.get"
            | "sys.exit"
            | "json.loads"
            | "json.dumps"
            | "typing.cast"
            | "re.compile"
            | "time.monotonic"
            | "time.sleep"
            | "logging.getLogger"
            | "dataclasses.replace"
    )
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

    /// Recognize a call to a standard Python function. For example a
    /// parameter named `len` may be a project functor, even if no function
    /// by that name is defined here.
    ///
    /// Args:
    /// - `file`: Python source containing the call.
    /// - `scope`: File-local lexical scope of the call.
    /// - `expr`: Callee spelling in that scope.
    /// - `direct`: Resolved name after imports and alias expansion.
    ///
    /// Returns:
    /// True for a supported name without a conflicting local or project binding.
    pub(super) fn standard_call(&self, file: &File, scope: &str, expr: &str, direct: &str) -> bool {
        if !standard(direct)
            || file.facts.imports.contains_key("*")
            || self.defs.contains_key(direct)
        {
            return false;
        }
        let head = expr.split('.').next().unwrap_or(expr);
        if self.binding(file, scope, head).is_some() {
            return false;
        }
        if let Some((module, _)) = direct.split_once('.') {
            return !self.defs.contains_key(module)
                && (direct != expr || file.facts.imports.contains_key(head));
        }
        expr == direct && !file.facts.imports.contains_key(head)
    }

    /// Test whether a named access selects an ordinary bound method.
    /// A callable field or a property that returns a functor must still
    /// be considered, even when it has the same spelling as a method.
    ///
    /// Args:
    /// - `ty`: One candidate receiver type from the call site.
    /// - `name`: Bare attribute name.
    ///
    /// Returns:
    /// True for a known built-in method or a plain method on a concrete
    /// hierarchy without a conflicting field, wrapper or attribute hook.
    pub(super) fn bound_method(&self, ty: &str, name: &str) -> bool {
        if python_builtin(ty) {
            return match last(bare(ty)) {
                "list" | "List" => matches!(name, "append" | "extend" | "insert" | "pop" | "sort"),
                "dict" | "Dict" => matches!(
                    name,
                    "get" | "items" | "keys" | "values" | "update" | "pop" | "setdefault"
                ),
                "set" | "Set" => matches!(name, "add" | "remove" | "discard" | "update"),
                "str" | "bytes" => matches!(
                    name,
                    "join" | "split" | "strip" | "startswith" | "endswith" | "replace"
                ),
                _ => false,
            };
        }
        if !self.python_instance(ty) {
            return false;
        }
        self.providers.get(ty).is_some_and(|types| {
            types.iter().all(|c| {
                self.member(c, name).is_some_and(|id| {
                    self.unit(&id)
                        .is_some_and(|u| u.kind == "method" && u.decorators.is_empty())
                }) && self.ancestors(c).iter().all(|base| {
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
            && types.iter().all(|ty| {
                self.python_instance(ty)
                    && !self
                        .ancestors(ty)
                        .iter()
                        .any(|base| matches!(base.as_str(), "type" | "builtins.type"))
            })
    }
}
