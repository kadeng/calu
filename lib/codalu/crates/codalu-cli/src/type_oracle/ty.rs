//! What is particular to `ty`, Astral's type checker for Python (<https://docs.astral.sh/ty/>).
//!
//! The texts [`arms`] reads were taken from `ty` 1.5.0. They are no stable interface, so calu
//! ships the version it was tested with. A text that is not recognized gives no answer.

use super::lsp::{Answer, Dialect, Place, Sources, Spot, code_block, split};
use super::{Setup, new_directory};
use codalu_core::resolve::{Meaning, Origin, bare, last};
use codalu_core::{Facts, Language};
use serde_json::{Value as V, json};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::OnceLock;

/// The language server `ty server`.
pub struct Ty;

impl Dialect for Ty {
    /// Prepare `ty server`, free of the variables that describe Codalu's own environment.
    ///
    /// Args:
    /// - `setup`: The program and the project's layout.
    ///
    /// Returns:
    /// The command. Its cache lies elsewhere if the usual place can't be written ([`cache`]).
    fn command(&self, setup: &Setup) -> Command {
        let mut command = Command::new(&setup.program);
        command
            .arg("server")
            .env_remove("VIRTUAL_ENV")
            .env_remove("CONDA_PREFIX")
            .env_remove("PYTHONPATH");
        let set = |name: &str| std::env::var_os(name).filter(|value| !value.is_empty());
        let usual = set("XDG_CACHE_HOME")
            .map(PathBuf::from)
            .or_else(|| set("HOME").map(|home| Path::new(&home).join(".cache")));
        if let Some(cache) = cache(usual) {
            command.env("XDG_CACHE_HOME", cache);
        }
        command
    }

    /// Word the project's layout as `ty` settings. They win over the project's own `ty.toml` and
    /// `[tool.ty]`, but only for what is set here.
    ///
    /// Args:
    /// - `setup`: The program and the project's layout.
    /// - `section`: The section `ty` asks for.
    ///
    /// Returns:
    /// The settings for the section `ty`, else null.
    fn settings(&self, setup: &Setup, section: &str) -> V {
        if section != "ty" {
            return V::Null;
        }
        let mut places = json!({});
        if !setup.source_roots.is_empty() {
            places["root"] = json!(setup.source_roots);
        }
        if let Some(environment) = &setup.environment {
            places["python"] = json!(environment);
        }
        if !setup.extra_paths.is_empty() {
            places["extra-paths"] = json!(setup.extra_paths);
        }
        json!({"diagnosticMode":"off","configuration":{"environment":places}})
    }

    /// Say whether `ty` reads files of a language.
    ///
    /// Args:
    /// - `language`: A file's language.
    ///
    /// Returns:
    /// True for Python.
    fn reads(&self, language: Language) -> bool {
        language.is_python()
    }

    /// Give the protocol's name for Python.
    ///
    /// Args:
    /// - `_path`: The file's path.
    ///
    /// Returns:
    /// `python`.
    fn language_id(&self, _path: &str) -> &'static str {
        "python"
    }

    /// Read the declarations of a Python file outside the view.
    ///
    /// Args:
    /// - `path`: The file; `.pyi` is a stub.
    /// - `bytes`: Its content.
    ///
    /// Returns:
    /// The decoded text and its facts, or `None` if it can't be decoded.
    fn library(&self, path: &Path, bytes: &[u8]) -> Option<(String, Facts)> {
        let text = codalu_python::decode(bytes).ok()?.into_owned();
        let stub = path.extension().is_some_and(|e| e == "pyi");
        let facts = codalu_python::extract(&text, stub);
        Some((text, facts))
    }

    /// Put the three answers about one name together. In Python any name can hold any value, so
    /// the type of the value decides, and the declaration only for a property.
    ///
    /// Args:
    /// - `sources`: Finds the declarations at the places.
    /// - `answer`: The answers.
    ///
    /// Returns:
    /// The meaning. `None` if a part of the type is not known to the type checker, or if a
    /// value's type is a protocol of a library or anything else that says too little. A protocol
    /// of the checkout is given like any other class of it.
    fn meaning(&self, sources: &mut Sources<'_>, answer: &Answer) -> Option<Meaning> {
        let shape = arms(code_block(&answer.hover)?)?;
        if let Shape::Returns(names) = shape {
            return Some(Meaning {
                values: vec![Origin::Returns(names)],
                declared: vec![],
            });
        }
        let mut values = vec![];
        for place in &answer.types {
            let named = named(sources, place)?;
            values.push(match (&shape, named) {
                (Shape::Function, Named::Unit(id, kind)) if kind != "class" => Origin::Unit(id),
                (Shape::Function, Named::Library(origin, false)) => origin,
                (Shape::Class, Named::Unit(id, "class")) => Origin::Unit(id),
                (Shape::Class, Named::Library(_, true)) => Origin::LibraryName,
                (Shape::Value, Named::Unit(id, "class")) => Origin::Instance(id),
                (Shape::Value, Named::Library(Origin::LibraryMember { open: true }, true)) => {
                    return None;
                }
                (Shape::Value, Named::Library(_, true)) => Origin::Plain,
                _ => return None,
            });
        }
        if values.is_empty() {
            return None;
        }
        let declared = answer
            .definitions
            .iter()
            .map(|place| match named(sources, place)? {
                Named::Unit(id, _) => Some(Origin::Unit(id)),
                Named::Field(class) => Some(Origin::Field(class)),
                Named::Library(origin, _) => Some(origin),
            })
            .collect::<Option<Vec<_>>>()
            .unwrap_or_default();
        Some(Meaning { values, declared })
    }
}

/// What `ty` says about the value of a name, as far as its text tells.
#[derive(Clone, Debug, PartialEq, Eq)]
enum Shape {
    /// Every alternative is one certain function or method.
    Function,
    /// Every alternative is one certain class.
    Class,
    /// Every alternative is an instance of a named type.
    Value,
    /// Some callable, of which only the return type is known: the bare name of each
    /// alternative.
    Returns(Vec<String>),
}

/// A declaration an answer points to.
enum Named {
    /// A unit of the checkout: its ID and kind.
    Unit(String, &'static str),
    /// A field of a class of the checkout, by the class's ID.
    Field(String),
    /// A declaration in a library file; true if it is a class. A class counts as a member of
    /// itself here, so that `open` tells whether it is a protocol.
    Library(Origin, bool),
}

/// Find the declaration at a place an answer names.
///
/// Args:
/// - `sources`: Finds the place.
/// - `place`: File, line and column.
///
/// Returns:
/// The unit whose name stands there; else the class around the place, whose field the name is.
/// `None` outside every class, inside a function that is no method, and for a file
/// [`Sources::find`] gives nothing for.
fn named(sources: &mut Sources<'_>, place: &Place) -> Option<Named> {
    let spot = sources.find(place)?;
    let declares = spot.is_unit_name() && declares(&spot.text, spot.offset);
    if spot.module.is_some() {
        return if declares {
            Some(Named::Unit(spot.id(spot.around), spot.unit().kind))
        } else {
            Some(Named::Field(spot.id(spot.class()?)))
        };
    }
    let class = spot.class();
    if !declares && class.is_none() {
        return None;
    }
    Some(Named::Library(
        class.map_or(Origin::LibraryName, |i| Origin::LibraryMember {
            open: is_protocol(&spot, i),
        }),
        declares && spot.unit().kind == "class",
    ))
}

/// Check that `def` or `class` stands before a name.
///
/// Args:
/// - `text`: The file's text.
/// - `offset`: Byte offset of the name.
///
/// Returns:
/// True if one of the two words does.
fn declares(text: &str, offset: usize) -> bool {
    let before = text[..offset].trim_end();
    before.len() < offset
        && ["def", "class"].iter().any(|word| {
            before
                .strip_suffix(word)
                .is_some_and(|rest| !rest.ends_with(|c: char| c.is_alphanumeric() || c == '_'))
        })
}

/// Check whether a class is a protocol: whether it names `Protocol` among its own bases, also
/// when that was imported under another name.
///
/// Args:
/// - `spot`: A place in the class's file.
/// - `class`: The class's unit index.
///
/// Returns:
/// True if it is.
fn is_protocol(spot: &Spot, class: usize) -> bool {
    let facts = &spot.facts;
    facts.units[class].bases.iter().any(|written| {
        let base = bare(written);
        let (first, rest) = base.split_once('.').unwrap_or((base, ""));
        let meant = facts.imports.get(first).map_or_else(
            || base.to_owned(),
            |target| {
                if rest.is_empty() {
                    target.clone()
                } else {
                    format!("{target}.{rest}")
                }
            },
        );
        last(&meant) == "Protocol"
    })
}

/// Find a place for `ty`'s cache if the usual one can't be written.
///
/// `ty` unpacks its description of the standard library there and names files of it in its
/// answers. In a sandbox the home directory is read-only, and without these files every
/// standard class would be unknown. Tries to create a file in the usual place and removes it.
///
/// Args:
/// - `usual`: The user's cache directory, if one is known.
///
/// Returns:
/// `None` if the usual place can be written. Otherwise a directory below the temporary one, which
/// a sandbox gives this process alone. It is created by the first call that needs it, shared by
/// every `ty` this process starts, and not removed. `None` too if it can't be created.
fn cache(usual: Option<PathBuf>) -> Option<PathBuf> {
    static OWN: OnceLock<Option<PathBuf>> = OnceLock::new();
    if let Some(directory) = usual.map(|cache| cache.join("ty")) {
        let probe = directory.join(format!("codalu-{}", std::process::id()));
        if std::fs::create_dir_all(&directory).is_ok() && std::fs::write(&probe, "").is_ok() {
            let _ = std::fs::remove_file(probe);
            return None;
        }
    }
    OWN.get_or_init(|| new_directory("ty")).clone()
}

/// Read how `ty` writes the type of a name.
///
/// | Text | Shape |
/// |---|---|
/// | `def run(...) -> int`, `bound method A.go() -> int` | function |
/// | `class A()`, `<class 'A'>` | class |
/// | `int`, `dict[str, Any]`, `Literal[1]`, `Step`, `str & ~AlwaysFalsy` | value |
/// | `(int, /) -> str \| None` | returns `str`, `None` |
/// | a union of one of these, or of one of these with `None` | the same |
/// | `Any`, `Unknown`, `type[A]`, `T@f`, a mixed union | none |
///
/// `ty` puts a function type inside a union into parentheses, so a text that starts with a
/// function is that function alone, whatever its return type contains.
///
/// Args:
/// - `declaration`: The code of a hover.
///
/// Returns:
/// The shape, or `None` if any part of the type is unknown or says too little.
fn arms(declaration: &str) -> Option<Shape> {
    let text = declaration.replace('\n', " ");
    let text = text.trim();
    if let Some(alone) = callee(text) {
        return alone;
    }
    if text.starts_with("class ") {
        return Some(Shape::Class);
    }
    let mut parts = split(text, '|');
    if parts.len() > 1 {
        // `None` is neither a function nor a class, so it adds nothing to the other parts.
        parts.retain(|part| *part != "None");
    }
    let mut shape = None;
    for part in parts {
        let inner = part.strip_prefix('(').and_then(|t| t.strip_suffix(')'));
        let one = if let Some(inner) = inner {
            callee(inner)??
        } else if part.starts_with("<class ") {
            Shape::Class
        } else {
            instance(part).then_some(Shape::Value)?
        };
        if shape.as_ref().is_some_and(|s| *s != one) {
            return None;
        }
        shape = Some(one);
    }
    shape
}

/// Read the type of something that can be called and is no class.
///
/// Args:
/// - `text`: A type without parentheses around it.
///
/// Returns:
/// `None` if it is no such type. Otherwise its shape, which is `None` if the return type of a
/// callable without a name is not known.
fn callee(text: &str) -> Option<Option<Shape>> {
    if ["def ", "bound method ", "Overload["]
        .iter()
        .any(|start| text.starts_with(start))
    {
        return Some(Some(Shape::Function));
    }
    let mut depth = 0usize;
    let end = text.starts_with('(').then(|| {
        text.char_indices().find_map(|(i, c)| {
            match c {
                '(' | '[' => depth += 1,
                ')' | ']' => depth -= 1,
                _ => {}
            }
            (depth == 0).then_some(i + 1)
        })
    })??;
    let returned = text[end..].strip_prefix(" -> ")?;
    let names: Option<Vec<String>> = split(returned, '|')
        .into_iter()
        .map(|part| instance(part).then(|| bare(part).to_owned()))
        .collect();
    Some(names.map(Shape::Returns))
}

/// Check that a type is an instance of a type with a name.
///
/// Args:
/// - `part`: One alternative of a union.
///
/// Returns:
/// False if it or a part of an intersection is unknown, a type variable, a class object or
/// `object`, which says nothing.
fn instance(part: &str) -> bool {
    let mut positive = split(part, '&')
        .into_iter()
        .filter(|part| !part.starts_with('~'))
        .peekable();
    positive.peek().is_some()
        && positive.all(|part| {
            let name = part.split('[').next().unwrap_or(part);
            !name.is_empty()
                && name
                    .chars()
                    .all(|c| c.is_alphanumeric() || matches!(c, '_' | '.'))
                && !matches!(
                    last(name),
                    "Any" | "Unknown" | "Todo" | "Never" | "Divergent" | "type" | "object"
                )
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Every `ty` gets a cache where the usual one can't be written, also the second one. Creates
    /// directories below the temporary one and removes them.
    #[test]
    fn each_start_has_a_cache_that_can_be_written() {
        let file = Path::new(env!("CARGO_MANIFEST_DIR")).join("Cargo.toml");
        let first = cache(Some(file.clone())).unwrap();
        let second = cache(Some(file)).unwrap();
        let is_there = first.is_dir() && second.is_dir();
        std::fs::remove_dir(&first).unwrap();
        assert!(is_there);
        let usual = new_directory("usual").unwrap();
        let other = cache(Some(usual.clone()));
        std::fs::remove_dir_all(usual).unwrap();
        assert_eq!(other, None);
    }

    /// The texts `ty` 1.5.0 writes, each with the shape it has to give.
    #[test]
    fn a_type_with_an_unknown_part_has_no_shape() {
        let returns = |names: &[&str]| {
            Some(Shape::Returns(
                names.iter().map(|n| (*n).to_owned()).collect(),
            ))
        };
        for (text, shape) in [
            ("bound method A.go() -> int | None", Some(Shape::Function)),
            ("def run(\n    x: int\n) -> Any", Some(Shape::Function)),
            (
                "(bound method A.go() -> int | None) | (bound method B.go() -> str)",
                Some(Shape::Function),
            ),
            (
                "(bound method A.go() -> int) | (Overload[(x: int) -> int, (x: str) -> str])",
                Some(Shape::Function),
            ),
            ("(bound method A.go() -> int | None) | Any", None),
            ("Unknown & (bound method (Unknown & A).go() -> int)", None),
            ("class A()", Some(Shape::Class)),
            ("<class 'A'> | <class 'B'>", Some(Shape::Class)),
            ("<class 'A'> | None", Some(Shape::Class)),
            ("<class 'A'> | int", None),
            ("dict[str, Any] | None", Some(Shape::Value)),
            ("str & ~AlwaysFalsy", Some(Shape::Value)),
            ("Literal[\"a | Any\", 'b']", Some(Shape::Value)),
            ("Step | Unknown", None),
            ("typing.Any", None),
            ("(Change, /) -> None", returns(&["None"])),
            (
                "((int) -> str | Step[int]) | None",
                returns(&["str", "Step"]),
            ),
            ("(( (int) -> str, /) -> bool)", returns(&["bool"])),
            ("() -> Any", None),
            ("((x: int) -> str) | (() -> int)", None),
            ("(def run() -> int) | None", Some(Shape::Function)),
            ("None", Some(Shape::Value)),
            ("type[A]", None),
            ("T@f", None),
            ("object", None),
            ("Never", None),
            ("", None),
        ] {
            assert_eq!(arms(text), shape, "{text}");
        }
    }
}
