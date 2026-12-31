//! What is particular to the language server of the TypeScript compiler, `tsc --lsp`
//! (<https://www.typescriptlang.org/>). Needs version 7 or later, which is a native program.
//!
//! The hover texts [`written_type`] and [`arms`] read were taken from TypeScript 7.1.2. A text
//! that is not recognized gives no answer.
//!
//! TypeScript accepts an object wherever its members fit. So a declaration outside the units
//! Codalu knows is described by the members its type requires ([`Origin::Shape`]), whether it is
//! in a library or in a type without a name.

use super::Setup;
use super::lsp::{Answer, Dialect, Place, Sources, Spot, code_block, split};
use codalu_core::resolve::{Meaning, Origin};
use codalu_core::{Facts, Language, digest};
use codalu_typescript::Shape;
use serde_json::{Value as V, json};
use std::collections::HashMap;
use std::path::Path;
use std::process::Command;
use std::sync::{Arc, Mutex};

/// The language server `tsc --lsp --stdio`.
#[derive(Default)]
pub struct TypeScript {
    /// The object types of the files read so far, by the hash of path and text.
    shapes: Mutex<HashMap<String, Arc<Vec<Shape>>>>,
}

impl TypeScript {
    /// List the object types of the file with a place.
    ///
    /// Args:
    /// - `spot`: The place.
    ///
    /// Returns:
    /// The types, read once per path and text.
    fn shapes(&self, spot: &Spot) -> Arc<Vec<Shape>> {
        let mut key = spot.file.to_string_lossy().into_owned().into_bytes();
        key.push(0);
        key.extend_from_slice(spot.text.as_bytes());
        let mut known = self.shapes.lock().unwrap_or_else(|e| e.into_inner());
        known
            .entry(digest(&key))
            .or_insert_with(|| Arc::new(codalu_typescript::shapes(&spot.text, &spot.file)))
            .clone()
    }

    /// Say what the value of a variable, a parameter or a property is, by its type.
    ///
    /// Args:
    /// - `sources`: Finds the declarations at the places.
    /// - `answer`: The server's answers about the name.
    ///
    /// Returns:
    /// One origin per type of the value, each a plain value or an object type. `None` if one of
    /// them is unknown, or can be a function.
    fn value(&self, sources: &mut Sources<'_>, answer: &Answer) -> Option<Vec<Origin>> {
        let (mut values, mut named) = (vec![], false);
        for arm in arms(written_type(code_block(&answer.hover)?)?) {
            match arm? {
                Arm::Plain => values.push(Origin::Plain),
                Arm::Named => named = true,
            }
        }
        if named {
            let before = values.len();
            for place in &answer.types {
                let spot = sources.find(place)?;
                let shapes = self.shapes(&spot);
                let here = Some(spot.offset as u32);
                match shapes.iter().find(|shape| shape.name == here) {
                    Some(shape) if shape.callable => return None,
                    Some(shape) => values.push(Origin::Shape(shape.required())),
                    // `declare var Map: MapConstructor` beside `interface Map` is no type.
                    None if spot.text[..spot.offset].ends_with("var ") => {}
                    None => return None,
                }
            }
            if values.len() == before {
                return None;
            }
        }
        Some(values)
    }

    /// Say where a name is declared.
    ///
    /// Args:
    /// - `sources`: Finds the declaration at the place.
    /// - `place`: The place of the definition.
    ///
    /// Returns:
    /// The declaration, and whether it is also what the name's value is: true for a function or
    /// a class, false for a variable or a member that holds a value. The declaration is `None`
    /// for a variable. `None` altogether if the file can't be used.
    fn declaration(
        &self,
        sources: &mut Sources<'_>,
        place: &Place,
    ) -> Option<(Option<Origin>, bool)> {
        let spot = sources.find(place)?;
        let offset = spot.offset as u32;
        let shapes = self.shapes(&spot);
        let member = shapes
            .iter()
            .find(|shape| shape.members.iter().any(|(at, ..)| *at == offset));
        let unit = spot.unit();
        let certain = matches!(unit.kind, "function" | "method" | "class");
        if spot.module.is_none() {
            // A member of a library class can hold a function of the checkout, so only a function
            // or class at the top level is certain.
            return Some(match member {
                Some(shape) => (Some(Origin::Shape(shape.required())), false),
                None if spot.is_unit_name() => (certain.then_some(Origin::LibraryName), certain),
                None => (None, false),
            });
        }
        if spot.is_unit_name() {
            return Some((Some(Origin::Unit(spot.id(spot.around))), certain));
        }
        Some(match (member, spot.class()) {
            (Some(shape), Some(class))
                if shape.name.is_some_and(|name| {
                    let unit = &spot.facts.units[class];
                    unit.start <= name && name < unit.end
                }) =>
            {
                (Some(Origin::Field(spot.id(class))), false)
            }
            (Some(shape), _) => (Some(Origin::Shape(shape.required())), false),
            (None, _) => (None, false),
        })
    }
}

impl Dialect for TypeScript {
    /// Prepare `tsc --lsp --stdio`.
    ///
    /// Args:
    /// - `setup`: The program and the project's layout.
    ///
    /// Returns:
    /// The command.
    fn command(&self, setup: &Setup) -> Command {
        let mut command = Command::new(&setup.program);
        command.args(["--lsp", "--stdio"]);
        command
    }

    /// Give no settings: the server reads the project's `tsconfig.json` files.
    ///
    /// Args:
    /// - `_setup`: The program and the project's layout.
    /// - `_section`: The section the server asks for.
    ///
    /// Returns:
    /// An empty object.
    fn settings(&self, _setup: &Setup, _section: &str) -> V {
        json!({})
    }

    /// Say whether the server reads files of a language.
    ///
    /// Args:
    /// - `language`: A file's language.
    ///
    /// Returns:
    /// True for TypeScript and JavaScript.
    fn reads(&self, language: Language) -> bool {
        language.is_js_ts()
    }

    /// Give the protocol's name for a file's dialect.
    ///
    /// Args:
    /// - `path`: The file's path.
    ///
    /// Returns:
    /// One of the four names for TypeScript and JavaScript, with and without JSX.
    fn language_id(&self, path: &str) -> &'static str {
        match path.rsplit('.').next() {
            Some("tsx") => "typescriptreact",
            Some("jsx") => "javascriptreact",
            Some("js" | "mjs" | "cjs") => "javascript",
            _ => "typescript",
        }
    }

    /// Say whether a file belongs to an installed package.
    ///
    /// Args:
    /// - `path`: Absolute path of the file, with links resolved by the server.
    ///
    /// Returns:
    /// True below a `node_modules` directory. A package of the project itself, linked there by a
    /// workspace, has its real path and is none.
    fn is_installed(&self, path: &Path) -> bool {
        path.components().any(|c| c.as_os_str() == "node_modules")
    }

    /// Read the declarations of a file outside the view.
    ///
    /// Args:
    /// - `path`: The file.
    /// - `bytes`: Its content.
    ///
    /// Returns:
    /// The text and its facts, or `None` if it is not UTF-8.
    fn library(&self, path: &Path, bytes: &[u8]) -> Option<(String, Facts)> {
        let text = std::str::from_utf8(bytes).ok()?.to_owned();
        let facts = codalu_typescript::extract(&text, path);
        Some((text, facts))
    }

    /// Put the three answers about one name together. The definition says which declaration the
    /// compiler chose; the type matters only if that is a variable or a property.
    ///
    /// Args:
    /// - `sources`: Finds the declarations at the places.
    /// - `answer`: The answers.
    ///
    /// Returns:
    /// The meaning, or `None` if the compiler knows no definition, as for a value of type `any`.
    fn meaning(&self, sources: &mut Sources<'_>, answer: &Answer) -> Option<Meaning> {
        let mut places = answer.definitions.clone();
        if joined(code_block(&answer.hover)?) {
            match answer.types.len() {
                0 => return None,
                1 => {}
                _ => places.extend(answer.types.iter().cloned()),
            }
        }
        // Beside the called name the server lists the signature it picked, where that is written
        // apart from the name: `json: Respond` with `interface Respond { (value): Response }`.
        let is_signature = |sources: &mut Sources<'_>, place: &Place| {
            sources
                .find(place)
                .is_some_and(|spot| spot.text[spot.offset..].starts_with(['(', '<']))
        };
        let names: Vec<_> = places
            .iter()
            .filter(|place| !is_signature(sources, place))
            .collect();
        let found = names
            .into_iter()
            .map(|place| self.declaration(sources, place))
            .collect::<Option<Vec<_>>>()?;
        if found.is_empty() {
            return None;
        }
        let declared = found
            .iter()
            .map(|(origin, _)| origin.clone())
            .collect::<Option<Vec<_>>>()
            .unwrap_or_default();
        let values = if found.iter().all(|(_, certain)| *certain) {
            declared.clone()
        } else {
            self.value(sources, answer).unwrap_or_default()
        };
        Some(Meaning { values, declared })
    }
}

/// Check whether a member may be put together from several types, so that the definition names
/// only one of them.
///
/// For a call of `x.go()` with `x: A | B` the server gives one of the two definitions, but shows
/// the member without the name of its owner: `(property) go: () => void`, where one method would
/// be `(method) A.go(): void`. The type definition then has a place for each alternative of a
/// union, and none for an intersection. It has one place for a member of a type without a name,
/// which is shown in the same way.
///
/// Args:
/// - `declaration`: The code of the hover.
///
/// Returns:
/// True for a property with a function type and no owner.
fn joined(declaration: &str) -> bool {
    declaration.strip_prefix("(property) ").is_some_and(|rest| {
        let (name, written) = rest.split_once(": ").unwrap_or((rest, ""));
        !name.contains('.') && written.contains("=>")
    })
}

/// One alternative of a type.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Arm {
    /// A value that is no function: a primitive, an array or a tuple.
    Plain,
    /// A type with a name, whose definition says more.
    Named,
}

/// Take the type out of a hover on a variable, parameter or property.
///
/// | Text | Type |
/// |---|---|
/// | `const n: number`, `(parameter) n?: number`, `(property) Row.n: number` | `number` |
/// | `function f(): void`, `(method) A.f(): void`, `class A` | none |
///
/// Args:
/// - `declaration`: The code of the hover.
///
/// Returns:
/// The type as written, or `None` for something that is declared in another way.
fn written_type(declaration: &str) -> Option<&str> {
    let rest = ["(parameter) ", "(property) ", "const ", "let ", "var "]
        .iter()
        .find_map(|start| declaration.strip_prefix(start))?;
    let colon = rest.find(": ")?;
    // A type parameter list such as `Emitter<T>.event` may stand before the colon, a call may not.
    (!rest[..colon].contains('(')).then(|| rest[colon + 2..].trim())
}

/// Read the alternatives of a type.
///
/// Args:
/// - `written`: The type as the server writes it.
///
/// Returns:
/// Per alternative what it is; `None` for one that is unknown, can be a function, or is written
/// in a way this function doesn't read. `null` and `undefined` are plain.
fn arms(written: &str) -> Vec<Option<Arm>> {
    split(written, '|')
        .into_iter()
        .map(|arm| {
            let arm = arm.strip_prefix("readonly ").unwrap_or(arm);
            let first = arm.chars().next()?;
            // `() => string[]` is a function. An array of anything written with a space outside
            // brackets has parentheses around it.
            let is_array = arm.ends_with("[]") && split(arm, ' ').len() == 1;
            if is_array || matches!(first, '"' | '\'' | '`' | '[' | '-' | '0'..='9') {
                return Some(Arm::Plain);
            }
            match arm {
                "string" | "number" | "boolean" | "bigint" | "symbol" | "true" | "false"
                | "null" | "undefined" | "void" => return Some(Arm::Plain),
                "any" | "unknown" | "never" | "object" => return None,
                _ => {}
            }
            let name = arm.split('<').next()?;
            (name
                .chars()
                .all(|c| c.is_alphanumeric() || matches!(c, '_' | '$' | '.'))
                && (name.len() == arm.len() || arm.ends_with('>')))
            .then_some(Arm::Named)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Only a variable, parameter or property has a written type, and every alternative of it is
    /// read on its own.
    #[test]
    fn a_function_type_is_never_a_plain_value() {
        use Arm::{Named, Plain};
        for (text, expected) in [
            ("const n: number", Some(vec![Some(Plain)])),
            (
                "(parameter) row?: Row | undefined",
                Some(vec![Some(Named), Some(Plain)]),
            ),
            (
                "(property) Emitter<T>.event: Listen<T>",
                Some(vec![Some(Named)]),
            ),
            (
                "(property) kind: \"a | b\" | \"c\"",
                Some(vec![Some(Plain); 2]),
            ),
            (
                "const all: Map<string, () => void>",
                Some(vec![Some(Named)]),
            ),
            ("const all: (() => void)[]", Some(vec![Some(Plain)])),
            ("(parameter) done: () => void", Some(vec![None])),
            ("(parameter) load: () => string[]", Some(vec![None])),
            (
                "const make: <T>(from: T[]) => Map<string, T>[] | null",
                Some(vec![None, Some(Plain)]),
            ),
            ("let New: new () => Row[]", Some(vec![None])),
            (
                "const rows: readonly Map<string, () => Row[]>[][]",
                Some(vec![Some(Plain)]),
            ),
            (
                "(parameter) done: (() => void) | null",
                Some(vec![None, Some(Plain)]),
            ),
            ("let x: any", Some(vec![None])),
            ("let x: typeof Store", Some(vec![None])),
            ("const x: { a: number; }", Some(vec![None])),
            ("function run(a: number): void", None),
            ("(method) Store.get(key: string): string", None),
            ("class Store", None),
        ] {
            assert_eq!(written_type(text).map(arms), expected, "{text}");
        }
    }
}
