//! Read PyO3 attributes without executing procedural macros.
//!
//! A Python call to `Model()` can use a Rust struct named `PyModel` and
//! an associated function named `create`. Record both under the public
//! spelling. Only the extension's runtime registration can establish that
//! a particular Python process actually uses either definition.

use super::id;
use codalu_core::{Facts, PythonExport, PythonOperation};
use proc_macro2::TokenTree;
use syn::{Attribute, LitStr, Meta};

/// Recognize ordinary and PyO3-qualified attributes while ignoring another
/// library's attribute with the same final component.
///
/// Args:
/// - `attr`: Attribute attached to a declaration or impl block.
/// - `name`: Unqualified PyO3 attribute to look for.
///
/// Returns:
/// True for this name alone or after a single `pyo3::` prefix.
pub(super) fn is(attr: &Attribute, name: &str) -> bool {
    let path = attr.path();
    path.is_ident(name)
        || path.segments.len() == 2
            && path.segments[0].ident == "pyo3"
            && path.segments[1].ident == name
}

/// Read a literal name override without interpreting unrelated options such as
/// `signature = (arg, *, other = None)`. Nested groups are single token trees.
///
/// Args:
/// - `attrs`: Attributes of a PyO3 class, function or method.
///
/// Returns:
/// First top-level `name = "…"` on a recognized attribute, if present.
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

/// Determine a property name from an explicit argument or the method name.
///
/// Args:
/// - `attr`: Getter or setter attribute.
/// - `method`: Exposed or original method name.
/// - `prefix`: Conventional prefix, either `get_` or `set_`.
///
/// Returns:
/// The declared property name or the method name with one prefix removed.
fn property(attr: &Attribute, method: &str, prefix: &str) -> String {
    if let Ok(ident) = attr.parse_args::<syn::Ident>() {
        return id(&ident);
    }
    if let Ok(literal) = attr.parse_args::<LitStr>() {
        return literal.value();
    }
    method.strip_prefix(prefix).unwrap_or(method).to_string()
}

/// Attach a candidate Python name to an annotated class or function, or
/// to a method inside a PyO3 impl. Other Rust declarations stay unchanged.
///
/// Args:
/// - `facts`: Current file, including the declaration at `index`.
/// - `index`: Unit just defined by the Rust visitor.
/// - `attrs`: Attributes of that declaration.
/// - `methods`: Whether the enclosing impl carries `#[pymethods]`.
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

/// Give each constructor its class's exported name after visiting the whole file.
/// An impl can precede the class. A class declared elsewhere leaves only its
/// Rust spelling available here.
///
/// Args:
/// - `facts`: Declarations and candidate exports from a complete Rust file.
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
