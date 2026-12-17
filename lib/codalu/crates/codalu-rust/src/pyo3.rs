//! Extract PyO3 Python-export metadata from Rust attributes without running
//! procedural macros.
//!
//! A Python call to `Model()` can invoke a Rust struct named `PyModel` and a
//! `#[new]` method named `create` inside `#[pymethods]`. Recording each
//! declaration's exported Python spelling lets `codalu-core` link Python call
//! sites back to Rust definitions. Because static analysis cannot prove which
//! native extension a given Python process actually loads, these matches stay
//! labeled with `"PyO3"` so reviewers can verify runtime registration.

use super::id;
use codalu_core::{Facts, PythonExport, PythonOperation};
use proc_macro2::TokenTree;
use syn::{Attribute, LitStr, Meta};

/// Check whether an attribute is bare `#[name]`, `#[pyo3::name]`, or
/// `#[pyo3::prelude::...::name]`.
///
/// Rejects foreign paths (such as `#[other::name]` or `#[other::prelude::name]`)
/// so attributes from unrelated crates with the same final segment are not
/// misclassified.
///
/// Args:
/// - `attr`: Attribute attached to a Rust declaration, field, or `impl` block.
/// - `name`: Unqualified PyO3 attribute name (e.g. `"pyclass"`, `"pymethods"`, `"new"`).
///
/// Returns:
/// `true` if `attr`'s path is `name`, `pyo3::name`, or under `pyo3::prelude::...`.
pub(super) fn is(attr: &Attribute, name: &str) -> bool {
    let path = attr.path();
    if path.is_ident(name) {
        return true;
    }
    let segments = &path.segments;
    segments.len() >= 2
        && segments[0].ident == "pyo3"
        && segments.last().is_some_and(|s| s.ident == name)
        && (segments.len() == 2 || segments[1].ident == "prelude")
}

/// Inspect comma-separated top-level entries inside PyO3 attribute argument
/// lists until `inspect` returns `Some`.
///
/// Scans top-level comma-separated token entries rather than parsing every
/// option with `syn`, so PyO3-specific syntax like
/// `signature = (arg, *, name = None)` does not fail parsing or match nested
/// tokens (since `proc_macro2` wraps parenthesized tokens in a single
/// `TokenTree::Group`).
///
/// Args:
/// - `attrs`: Attributes attached to a PyO3 declaration or field.
/// - `targets`: Unqualified PyO3 attribute names whose argument lists to scan.
/// - `inspect`: Callback receiving one comma-separated top-level token slice.
///
/// Returns:
/// First non-`None` result produced by `inspect`, or `None`.
fn find_option<T>(
    attrs: &[Attribute],
    targets: &[&str],
    mut inspect: impl FnMut(&[TokenTree]) -> Option<T>,
) -> Option<T> {
    for attr in attrs {
        if !targets.iter().any(|n| is(attr, n)) {
            continue;
        }
        let Meta::List(list) = &attr.meta else {
            continue;
        };
        let tokens: Vec<TokenTree> = list.tokens.clone().into_iter().collect();
        for entry in tokens.split(|t| matches!(t, TokenTree::Punct(p) if p.as_char() == ',')) {
            if let Some(found) = inspect(entry) {
                return Some(found);
            }
        }
    }
    None
}

/// Check whether a bare flag option (such as `get_all`, `set_all`, `get`, or
/// `set`) appears at top level in any matching PyO3 attribute list.
///
/// Args:
/// - `attrs`: Attributes attached to a PyO3 struct or field.
/// - `targets`: Unqualified PyO3 attribute names to inspect.
/// - `flag`: Flag identifier to match as a standalone option entry.
///
/// Returns:
/// `true` when `flag` appears as a standalone top-level option entry.
fn has_flag(attrs: &[Attribute], targets: &[&str], flag: &str) -> bool {
    find_option(attrs, targets, |entry| {
        matches!(entry, [TokenTree::Ident(k)] if k == flag).then_some(())
    })
    .is_some()
}

/// Extract the first top-level `name = "..."` override from `#[pyclass(...)]`,
/// `#[pyfunction(...)]`, `#[pymodule(...)]`, or `#[pyo3(...)]` attributes.
///
/// Args:
/// - `attrs`: Attributes attached to a PyO3 class, module, function, method, or field.
///
/// Returns:
/// The unquoted Python name from the first matching top-level `name = "..."`,
/// or `None` if no override is present.
fn rename(attrs: &[Attribute]) -> Option<String> {
    find_option(
        attrs,
        &["pyclass", "pyfunction", "pymodule", "pyo3"],
        |entry| {
            if let [
                TokenTree::Ident(k),
                TokenTree::Punct(eq),
                TokenTree::Literal(literal),
                ..,
            ] = entry
                && k == "name"
                && eq.as_char() == '='
                && let Ok(name) = syn::parse_str::<LitStr>(&literal.to_string())
            {
                Some(name.value())
            } else {
                None
            }
        },
    )
}

/// Map a Python data-model dunder method name to its language-wide convention
/// contract ID when implemented inside `#[pymethods]`.
///
/// Matches the same recognized hooks as `codalu-python` (equality/ordering,
/// hashing, string/bytes/numeric conversions, container access/iteration,
/// copying/pickling, finalization, and arithmetic operators) while excluding
/// open-ended hooks such as `__call__`, `__enter__`/`__exit__`, and `__getattr__`.
///
/// Args:
/// - `name`: Exported Python method name.
///
/// Returns:
/// `Some("convention.<name>")` for a recognized Python data-model hook, or `None`.
fn magic_convention(name: &str) -> Option<String> {
    let method = name.strip_prefix("__")?.strip_suffix("__")?;
    let arithmetic = |op: &str| {
        matches!(
            op,
            "add"
                | "sub"
                | "mul"
                | "matmul"
                | "truediv"
                | "floordiv"
                | "mod"
                | "pow"
                | "lshift"
                | "rshift"
                | "and"
                | "xor"
                | "or"
        )
    };
    let known = matches!(
        method,
        "hash"
            | "eq"
            | "ne"
            | "lt"
            | "le"
            | "gt"
            | "ge"
            | "repr"
            | "str"
            | "bytes"
            | "format"
            | "bool"
            | "len"
            | "length_hint"
            | "copy"
            | "deepcopy"
            | "del"
            | "getitem"
            | "setitem"
            | "delitem"
            | "missing"
            | "iter"
            | "next"
            | "aiter"
            | "anext"
            | "reversed"
            | "contains"
            | "index"
            | "complex"
            | "float"
            | "int"
            | "round"
            | "trunc"
            | "floor"
            | "ceil"
            | "divmod"
            | "rdivmod"
            | "neg"
            | "pos"
            | "abs"
            | "invert"
            | "fspath"
            | "sizeof"
            | "getstate"
            | "setstate"
            | "reduce"
            | "reduce_ex"
    ) || arithmetic(method)
        || method.strip_prefix(['r', 'i']).is_some_and(arithmetic);
    known.then(|| format!("convention.{name}"))
}

/// Determine whether a named field on a `#[pyclass]` struct exports a Python
/// getter and/or setter via `#[pyclass(get_all, set_all)]` or `#[pyo3(get, set)]`.
///
/// Args:
/// - `struct_attrs`: Attributes attached to the enclosing `struct`.
/// - `field_attrs`: Attributes attached to the field declaration.
/// - `rust_name`: Normalized Rust field identifier.
///
/// Returns:
/// `(has_getter, has_setter, python_name)` with any `#[pyo3(name = "...")]` applied.
pub(super) fn field_accessors(
    struct_attrs: &[Attribute],
    field_attrs: &[Attribute],
    rust_name: &str,
) -> (bool, bool, String) {
    if !struct_attrs.iter().any(|a| is(a, "pyclass")) {
        return (false, false, rust_name.to_owned());
    }
    let get =
        has_flag(struct_attrs, &["pyclass"], "get_all") || has_flag(field_attrs, &["pyo3"], "get");
    let set =
        has_flag(struct_attrs, &["pyclass"], "set_all") || has_flag(field_attrs, &["pyo3"], "set");
    let py_name = rename(field_attrs).unwrap_or_else(|| rust_name.to_owned());
    (get, set, py_name)
}

/// Record a [`PythonExport`] entry for a generated field getter or setter unit.
///
/// Args:
/// - `facts`: File-local [`Facts`] owning the field accessor unit at `index`.
/// - `index`: Index of the `"get"` or `"set"` unit in `facts.units`.
/// - `name`: Exported Python property name.
/// - `operation`: [`PythonOperation::Getter`] or [`PythonOperation::Setter`].
pub(super) fn export_field(
    facts: &mut Facts,
    index: usize,
    name: String,
    operation: PythonOperation,
) {
    let unit_name = facts.units[index].name.clone();
    facts.python_exports.insert(
        unit_name,
        PythonExport {
            library: "PyO3",
            name,
            operation,
        },
    );
}

/// Determine the Python property name for a `#[getter]` or `#[setter]` method.
///
/// Checks for an explicit argument first (`#[getter(foo)]` or
/// `#[getter("foo")]`), then falls back to stripping one conventional `get_` or
/// `set_` prefix from `method`.
///
/// Args:
/// - `attr`: The `#[getter]` or `#[setter]` attribute.
/// - `method`: Method name (after any `#[pyo3(name = "...")]` rename).
/// - `prefix`: Conventional Rust prefix to strip (`"get_"` or `"set_"`).
///
/// Returns:
/// The exposed Python property name.
fn property(attr: &Attribute, method: &str, prefix: &str) -> String {
    if let Ok(ident) = attr.parse_args::<syn::Ident>() {
        return id(&ident);
    }
    if let Ok(literal) = attr.parse_args::<LitStr>() {
        return literal.value();
    }
    method.strip_prefix(prefix).unwrap_or(method).to_string()
}

/// Record a [`PythonExport`] entry in `facts.python_exports` when a newly
/// defined Rust unit carries PyO3 export attributes, and record Python
/// data-model convention contracts for recognized dunder methods in `#[pymethods]`.
///
/// Classifies:
/// - `"class"` with `#[pyclass]` as [`PythonOperation::Class`].
/// - `"function"` with `#[pyfunction]` or `#[pymodule]` as [`PythonOperation::Callable`].
/// - `"module"` with `#[pymodule]` as [`PythonOperation::Callable`].
/// - `"method"` inside a `#[pymethods]` impl as [`PythonOperation::Constructor`]
///   (`#[new]`, provisionally named after the enclosing Rust type's final
///   segment), [`PythonOperation::Getter`] (`#[getter]`),
///   [`PythonOperation::Setter`] (`#[setter]`), or [`PythonOperation::Callable`]
///   otherwise (plus an external `convention.<dunder>` obligation when
///   [`magic_convention`] recognizes the method name).
///
/// Non-PyO3 declarations leave `facts.python_exports` unchanged. Panics if
/// `index` is out of bounds for `facts.units`.
///
/// Args:
/// - `facts`: File-local [`Facts`] containing the newly added unit at `index`.
/// - `index`: Index of the unit in `facts.units`.
/// - `attrs`: Attributes attached to that declaration.
/// - `methods`: `true` when visiting an item inside a `#[pymethods]` impl block.
pub(super) fn record(facts: &mut Facts, index: usize, attrs: &[Attribute], methods: bool) {
    let unit = &facts.units[index];
    let rust = codalu_core::resolve::last(&unit.name);
    let mut name = rename(attrs).unwrap_or_else(|| rust.to_owned());
    let operation = match unit.kind {
        "class" if attrs.iter().any(|a| is(a, "pyclass")) => PythonOperation::Class,
        "function"
            if attrs
                .iter()
                .any(|a| is(a, "pyfunction") || is(a, "pymodule")) =>
        {
            PythonOperation::Callable
        }
        "module" if attrs.iter().any(|a| is(a, "pymodule")) => PythonOperation::Callable,
        "method" if methods => {
            if attrs.iter().any(|a| is(a, "new")) {
                name = unit.name.rsplit('.').nth(1).unwrap_or(rust).to_owned();
                PythonOperation::Constructor
            } else if let Some(attr) = attrs.iter().find(|a| is(a, "getter")) {
                name = property(attr, &name, "get_");
                PythonOperation::Getter
            } else if let Some(attr) = attrs.iter().find(|a| is(a, "setter")) {
                name = property(attr, &name, "set_");
                PythonOperation::Setter
            } else {
                PythonOperation::Callable
            }
        }
        _ => return,
    };
    let unit_name = unit.name.clone();
    if methods
        && operation == PythonOperation::Callable
        && let Some(contract) = magic_convention(&name)
    {
        facts.external_contracts.insert(unit_name.clone(), contract);
    }
    facts.python_exports.insert(
        unit_name,
        PythonExport {
            library: "PyO3",
            name,
            operation,
        },
    );
}

/// Update same-file `#[new]` constructors to use their `#[pyclass]`'s exported
/// Python name after the entire Rust file has been visited.
///
/// This runs as a post-pass because a `#[pymethods]` block can appear above its
/// `#[pyclass]` definition in the same file. When the `#[pyclass]` lives in a
/// different file, the constructor keeps its Rust type name in file-local
/// [`Facts`] here and `codalu-core` resolves any cross-file class rename later
/// using linked `impl_owners`.
///
/// Args:
/// - `facts`: Completed file-local [`Facts`] whose same-file constructor exports
///   are updated in place.
pub(super) fn constructors(facts: &mut Facts) {
    let classes: std::collections::BTreeMap<_, _> = facts
        .python_exports
        .iter()
        .filter(|(_, item)| item.operation == PythonOperation::Class)
        .map(|(id, item)| (id.clone(), item.name.clone()))
        .collect();
    for (id, item) in &mut facts.python_exports {
        if item.operation == PythonOperation::Constructor
            && let Some((owner, _)) = id.rsplit_once('.')
            && let Some(name) = classes.get(owner)
        {
            item.name.clone_from(name);
        }
    }
}
