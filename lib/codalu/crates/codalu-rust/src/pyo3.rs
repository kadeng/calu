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

/// Extract the string of the first top-level `key = "..."` option in any
/// matching PyO3 attribute list.
///
/// Args:
/// - `attrs`: Attributes attached to a PyO3 declaration or field.
/// - `targets`: Unqualified PyO3 attribute names to inspect.
/// - `key`: Option name to the left of `=`.
///
/// Returns:
/// The unquoted value, or `None` if the option is absent or not a string literal.
fn text_option(attrs: &[Attribute], targets: &[&str], key: &str) -> Option<String> {
    find_option(attrs, targets, |entry| {
        if let [
            TokenTree::Ident(k),
            TokenTree::Punct(eq),
            TokenTree::Literal(literal),
            ..,
        ] = entry
            && k == key
            && eq.as_char() == '='
            && let Ok(text) = syn::parse_str::<LitStr>(&literal.to_string())
        {
            Some(text.value())
        } else {
            None
        }
    })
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
    text_option(
        attrs,
        &["pyclass", "pyfunction", "pymodule", "pyo3"],
        "name",
    )
}

/// Apply a PyO3 `rename_all` rule to a Rust field name.
///
/// Words are separated by underscores. PyO3 also starts a word at some
/// uppercase letters; that is not modelled, so a name with an uppercase letter
/// has no answer under a rule that depends on words.
///
/// Args:
/// - `rule`: Rule as written, such as `"camelCase"`.
/// - `name`: Normalized Rust field identifier.
///
/// Returns:
/// The Python name, or `None` for an unrecognized rule or a name whose words
/// are not known.
fn apply_rename_all(rule: &str, name: &str) -> Option<String> {
    match rule {
        "lowercase" => return Some(name.to_lowercase()),
        "UPPERCASE" => return Some(name.to_uppercase()),
        _ if name.chars().any(char::is_uppercase) => return None,
        _ => {}
    }
    let words: Vec<&str> = name.split('_').filter(|w| !w.is_empty()).collect();
    let capitalized = |words: &[&str]| -> String {
        words
            .iter()
            .map(|w| {
                let first = w.chars().next().map_or(0, char::len_utf8);
                w[..first].to_uppercase() + &w[first..]
            })
            .collect()
    };
    Some(match rule {
        "snake_case" => words.join("_"),
        "SCREAMING_SNAKE_CASE" => words.join("_").to_uppercase(),
        "kebab-case" => words.join("-"),
        "SCREAMING-KEBAB-CASE" => words.join("-").to_uppercase(),
        "PascalCase" => capitalized(&words),
        "camelCase" => {
            let (first, rest) = words.split_first()?;
            (*first).to_owned() + &capitalized(rest)
        }
        _ => return None,
    })
}

/// Determine whether a field on a `#[pyclass]` struct exports a Python
/// getter and/or setter via `#[pyclass(get_all, set_all)]` or `#[pyo3(get, set)]`.
///
/// An explicit `#[pyo3(name = "...")]` on the field is the Python name as
/// written. Otherwise a `rename_all` rule of the struct, in `#[pyclass(...)]`
/// or `#[pyo3(...)]`, applies to `rust_name`.
///
/// Args:
/// - `struct_attrs`: Attributes attached to the enclosing `struct`.
/// - `field_attrs`: Attributes attached to the field declaration.
/// - `rust_name`: Normalized Rust field identifier, or the index of a tuple
///   field (PyO3 accepts accessors on a tuple field only with an explicit name).
///
/// Returns:
/// `(has_getter, has_setter, python_name)`; the name is `None` when
/// [`apply_rename_all`] has no answer for the struct's rule.
pub(super) fn field_accessors(
    struct_attrs: &[Attribute],
    field_attrs: &[Attribute],
    rust_name: &str,
) -> (bool, bool, Option<String>) {
    if !struct_attrs.iter().any(|a| is(a, "pyclass")) {
        return (false, false, Some(rust_name.to_owned()));
    }
    let get =
        has_flag(struct_attrs, &["pyclass"], "get_all") || has_flag(field_attrs, &["pyo3"], "get");
    let set =
        has_flag(struct_attrs, &["pyclass"], "set_all") || has_flag(field_attrs, &["pyo3"], "set");
    let py_name = rename(field_attrs).or_else(|| {
        match text_option(struct_attrs, &["pyclass", "pyo3"], "rename_all") {
            Some(rule) => apply_rename_all(&rule, rust_name),
            None => Some(rust_name.to_owned()),
        }
    });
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
/// `#[getter("foo")]`), then for a `#[pyo3(name = "...")]` rename, which PyO3
/// uses as written. Without either, strips one conventional `get_` or `set_`
/// prefix from `method`.
///
/// Args:
/// - `attr`: The `#[getter]` or `#[setter]` attribute.
/// - `renamed`: Name from a `#[pyo3(name = "...")]` on the method, if any.
/// - `method`: Rust method name.
/// - `prefix`: Conventional Rust prefix to strip (`"get_"` or `"set_"`).
///
/// Returns:
/// The exposed Python property name.
fn property(attr: &Attribute, renamed: Option<String>, method: &str, prefix: &str) -> String {
    if let Ok(ident) = attr.parse_args::<syn::Ident>() {
        return id(&ident);
    }
    if let Ok(literal) = attr.parse_args::<LitStr>() {
        return literal.value();
    }
    renamed.unwrap_or_else(|| method.strip_prefix(prefix).unwrap_or(method).to_owned())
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
///   segment; `codalu-core` reconciles any `#[pyclass(name = "...")]` rename
///   post-link), [`PythonOperation::Getter`] (`#[getter]`),
///   [`PythonOperation::Setter`] (`#[setter]`), or [`PythonOperation::Callable`]
///   otherwise (plus an external `convention.<dunder>` obligation when
///   [`codalu_core::python_magic_convention`] recognizes the method name).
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
    let renamed = rename(attrs);
    let mut name = renamed.clone().unwrap_or_else(|| rust.to_owned());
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
                name = property(attr, renamed, rust, "get_");
                PythonOperation::Getter
            } else if let Some(attr) = attrs.iter().find(|a| is(a, "setter")) {
                name = property(attr, renamed, rust, "set_");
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
        && let Some(contract) = codalu_core::python_magic_convention(&name)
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
