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

/// Check whether an attribute is bare `#[name]` or PyO3-qualified
/// `#[pyo3::name]`.
///
/// Rejects deeper or foreign paths (such as `#[other::name]`) so attributes
/// from unrelated crates with the same final segment are not misclassified.
///
/// Args:
/// - `attr`: Attribute attached to a Rust declaration or `impl` block.
/// - `name`: Unqualified PyO3 attribute name (e.g. `"pyclass"`, `"pymethods"`, `"new"`).
///
/// Returns:
/// `true` if `attr`'s path is `name` or `pyo3::name`.
pub(super) fn is(attr: &Attribute, name: &str) -> bool {
    let path = attr.path();
    path.is_ident(name)
        || path.segments.len() == 2
            && path.segments[0].ident == "pyo3"
            && path.segments[1].ident == name
}

/// Extract the first top-level `name = "..."` override from `#[pyclass(...)]`,
/// `#[pyfunction(...)]`, or `#[pyo3(...)]` attributes.
///
/// Scans top-level comma-separated token entries rather than parsing every
/// option with `syn`, so PyO3-specific syntax like
/// `signature = (arg, *, name = None)` does not fail parsing or match a nested
/// `name` (since `proc_macro2` wraps parenthesized tokens in a single
/// `TokenTree::Group`).
///
/// Args:
/// - `attrs`: Attributes attached to a PyO3 class, function, or method.
///
/// Returns:
/// The unquoted Python name from the first matching top-level `name = "..."`,
/// or `None` if no override is present.
fn rename(attrs: &[Attribute]) -> Option<String> {
    for attr in attrs {
        if !["pyclass", "pyfunction", "pyo3"]
            .iter()
            .any(|n| is(attr, n))
        {
            continue;
        }
        let Meta::List(list) = &attr.meta else {
            continue;
        };
        let mut tokens = list.tokens.clone().into_iter();
        while let Some(token) = tokens.next() {
            if matches!(token, TokenTree::Ident(k) if k == "name")
                && matches!(tokens.next(), Some(TokenTree::Punct(p)) if p.as_char() == '=')
                && let Some(TokenTree::Literal(literal)) = tokens.next()
                && let Ok(name) = syn::parse_str::<LitStr>(&literal.to_string())
            {
                return Some(name.value());
            }
            for token in tokens.by_ref() {
                if matches!(token, TokenTree::Punct(p) if p.as_char() == ',') {
                    break;
                }
            }
        }
    }
    None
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
/// defined Rust unit carries PyO3 export attributes.
///
/// Classifies:
/// - `"class"` with `#[pyclass]` as [`PythonOperation::Class`].
/// - `"function"` with `#[pyfunction]` as [`PythonOperation::Callable`].
/// - `"method"` inside a `#[pymethods]` impl as [`PythonOperation::Constructor`]
///   (`#[new]`, provisionally named after the enclosing Rust type's final
///   segment), [`PythonOperation::Getter`] (`#[getter]`),
///   [`PythonOperation::Setter`] (`#[setter]`), or [`PythonOperation::Callable`]
///   otherwise.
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
        "function" if attrs.iter().any(|a| is(a, "pyfunction")) => PythonOperation::Callable,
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
    facts.python_exports.insert(
        unit.name.clone(),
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
