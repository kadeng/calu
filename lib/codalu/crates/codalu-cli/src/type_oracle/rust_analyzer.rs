//! What is particular to `rust-analyzer` (<https://rust-analyzer.github.io/>).
//!
//! It is told to run nothing of the project: no build scripts and no procedural macros. It does
//! run `cargo metadata` and `rustc`, offline, to find the packages and the standard library. Code
//! that only a build script or a procedural macro makes is unknown to it.
//!
//! It reads the whole project before it answers, which takes 10 to 20 s for a workspace of
//! 30,000 lines with large dependencies. So Codalu starts it when it opens a view, and asks
//! nothing before it is ready.
//!
//! The packages and their dependencies are those of the start. Code of a package that is added
//! later, or that uses a dependency added later, is unknown to it.
//!
//! It is given `--locked`, because `cargo metadata` would write a `Cargo.lock` where there is none.
//! Without that file it knows the project's own types and the standard library, and no other
//! package.
//!
//! The hover texts [`written_type`] reads were taken from version 1.98.1.

use super::Setup;
use super::lsp::{Answer, Dialect, Place, Sources, code_block};
use codalu_core::resolve::{Files, Meaning, Origin};
use codalu_core::{Facts, Language};
use serde_json::{Value as V, json};
use std::collections::{BTreeSet, HashMap};
use std::path::{Path, PathBuf};
use std::process::Command;

/// The language server `rust-analyzer`.
#[derive(Default)]
pub struct RustAnalyzer {
    /// The `Cargo.toml` files of the project's workspaces and of packages outside a workspace.
    /// Without them `rust-analyzer` looks in the checkout's root and one level below only.
    manifests: Vec<PathBuf>,
}

impl RustAnalyzer {
    /// Find the packages of a view's Rust files.
    ///
    /// Reads the `Cargo.toml` files above them, up to the checkout's root. For each file it takes
    /// the outermost one that names a workspace, else the nearest one.
    ///
    /// Args:
    /// - `root`: Canonical checkout root.
    /// - `files`: Files of the view.
    ///
    /// Returns:
    /// The dialect with these manifests.
    pub fn new(root: &Path, files: &Files) -> Self {
        let folders: BTreeSet<&Path> = files
            .iter()
            .filter(|(_, file)| file.language.is_rust())
            .filter_map(|(path, _)| Path::new(path).parent())
            .collect();
        let mut read = HashMap::new();
        let mut manifests = BTreeSet::new();
        for folder in folders {
            let (mut nearest, mut workspace) = (None, None);
            for above in folder.ancestors() {
                let path = root.join(above).join("Cargo.toml");
                let is_workspace = read.entry(path.clone()).or_insert_with(|| {
                    std::fs::read_to_string(&path).ok().map(|text| {
                        text.lines()
                            .any(|l| l.trim_start().starts_with("[workspace"))
                    })
                });
                match *is_workspace {
                    Some(true) => workspace = Some(path),
                    Some(false) => nearest = nearest.or(Some(path)),
                    None => {}
                }
            }
            manifests.extend(workspace.or(nearest));
        }
        Self {
            manifests: manifests.into_iter().collect(),
        }
    }
}

impl Dialect for RustAnalyzer {
    /// Prepare `rust-analyzer`. Its programs `cargo` and `rustc` are those of the environment, if
    /// one is named, and never one the project puts in between.
    ///
    /// Args:
    /// - `setup`: The program and the project's layout. `environment` is the directory of a Rust
    ///   toolchain.
    ///
    /// Returns:
    /// The command.
    fn command(&self, setup: &Setup) -> Command {
        let mut command = Command::new(&setup.program);
        command
            .env("CARGO_NET_OFFLINE", "true")
            .env("RUSTC_WRAPPER", "")
            .env("RUSTC_WORKSPACE_WRAPPER", "");
        if let Some(toolchain) = &setup.environment {
            let programs = Path::new(toolchain).join("bin");
            command
                .env("CARGO", programs.join("cargo"))
                .env("RUSTC", programs.join("rustc"));
        }
        command
    }

    /// Give the settings that keep it from running the project's code and from checking it.
    ///
    /// Args:
    /// - `_setup`: The program and the project's layout.
    /// - `section`: The section the server asks for; empty for the options at the start.
    ///
    /// Returns:
    /// The settings, null for another section.
    fn settings(&self, _setup: &Setup, section: &str) -> V {
        if !matches!(section, "" | "rust-analyzer") {
            return V::Null;
        }
        json!({
            "cargo":{"buildScripts":{"enable":false},"metadataExtraArgs":["--locked"]},
            "procMacro":{"enable":false},
            "checkOnSave":false,
            "cachePriming":{"enable":true},
            "linkedProjects":self.manifests,
        })
    }

    /// Say whether the server reads files of a language.
    ///
    /// Args:
    /// - `language`: A file's language.
    ///
    /// Returns:
    /// True for Rust.
    fn reads(&self, language: Language) -> bool {
        language.is_rust()
    }

    /// Give the protocol's name for Rust.
    ///
    /// Args:
    /// - `_path`: The file's path.
    ///
    /// Returns:
    /// `rust`.
    fn language_id(&self, _path: &str) -> &'static str {
        "rust"
    }

    /// Say that the server announces when it has read the project.
    ///
    /// Returns:
    /// True.
    fn announces_ready(&self) -> bool {
        true
    }

    /// Say whether a file belongs to the standard library or a downloaded package.
    ///
    /// Args:
    /// - `path`: Absolute path of the file.
    ///
    /// Returns:
    /// True below the directories where `rustup` and `cargo` put them.
    fn is_installed(&self, path: &Path) -> bool {
        let parts: Vec<_> = path.iter().filter_map(|part| part.to_str()).collect();
        parts.windows(2).any(|pair| {
            matches!(
                pair,
                ["rustlib", "src"] | ["registry", "src"] | ["git", "checkouts"]
            )
        })
    }

    /// Read the declarations of a file outside the view.
    ///
    /// Args:
    /// - `_path`: The file.
    /// - `bytes`: Its content.
    ///
    /// Returns:
    /// The text and its facts, or `None` if it is not UTF-8.
    fn library(&self, _path: &Path, bytes: &[u8]) -> Option<(String, Facts)> {
        let text = std::str::from_utf8(bytes).ok()?.to_owned();
        let facts = codalu_rust::extract(&text);
        Some((text, facts))
    }

    /// Put the three answers about one name together. The definition says which item the name
    /// stands for; the type matters only for a variable or a field.
    ///
    /// Args:
    /// - `sources`: Finds the declarations at the places.
    /// - `answer`: The answers.
    ///
    /// Returns:
    /// The meaning, or `None` without a definition, for an item a macro of the project makes, and
    /// for a value that may be a function.
    fn meaning(&self, sources: &mut Sources<'_>, answer: &Answer) -> Option<Meaning> {
        let values = answer
            .definitions
            .iter()
            .map(|place| origin(sources, answer, place))
            .collect::<Option<Vec<_>>>()?;
        (!values.is_empty()).then(|| Meaning {
            declared: values.clone(),
            values,
        })
    }
}

/// Say what is declared at the place of a definition.
///
/// The hover says what kind of item it is, also for one that a macro makes and for a file of the
/// standard library, whose syntax Codalu's parser may not read.
///
/// Args:
/// - `sources`: Finds the declaration at the place.
/// - `answer`: The server's answers about the name.
/// - `place`: The place.
///
/// Returns:
/// The origin, or `None` if it isn't certain.
fn origin(sources: &mut Sources<'_>, answer: &Answer, place: &Place) -> Option<Origin> {
    let spot = sources.find(place)?;
    let in_view = spot.module.is_some();
    if in_view && spot.is_unit_name() && item_before(&spot.text[..spot.offset]).is_some() {
        return Some(Origin::Unit(spot.id(spot.around)));
    }
    let declaration = code_block(&answer.hover)?;
    if let Some(written) = written_type(declaration) {
        return plain(sources, written, &answer.types).then_some(Origin::Plain);
    }
    let rest = &spot.text[spot.offset..];
    let word = &rest[..rest.find(|c: char| !is_word(c)).unwrap_or(rest.len())];
    if !word.is_empty()
        && declaration
            .strip_prefix(word)
            .is_some_and(|rest| !rest.starts_with(is_word))
    {
        // A variant: `Kind = 9` or `Name(String)`, without a keyword.
        return Some(if in_view {
            Origin::Field(spot.id(spot.around))
        } else {
            Origin::LibraryName
        });
    }
    let first = declaration.lines().next()?;
    let is_type = !declaration.contains("fn ") && item_in(first).is_some_and(|item| item != "fn");
    if in_view {
        // `Self` leads to the name behind `impl`. Anything else here comes from a macro.
        return is_type
            .then(|| sources.type_named(&spot, word))
            .flatten()
            .map(Origin::Unit);
    }
    if is_type {
        return Some(Origin::LibraryName);
    }
    // An implementation such as `impl Iterator for &mut I` hands the call on.
    let open = item_in(first) == Some("trait")
        || first.starts_with("impl") && first.contains(" for ")
        || !declaration.contains("pub ");
    Some(Origin::LibraryMember { open })
}

/// Tell the characters of a name from others.
///
/// Args:
/// - `c`: A character.
///
/// Returns:
/// True for letters, digits and the underscore.
fn is_word(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

/// The keywords that stand before the name of an item.
const ITEMS: [&str; 9] = [
    "fn", "struct", "enum", "union", "trait", "type", "mod", "const", "static",
];

/// Find the keyword directly before a name.
///
/// Args:
/// - `before`: The text up to the name.
///
/// Returns:
/// One of [`ITEMS`], or `None` if the name is not the one an item gets.
fn item_before(before: &str) -> Option<&'static str> {
    let word = before.trim_end().rsplit(|c| !is_word(c)).next()?;
    ITEMS.into_iter().find(|item| *item == word)
}

/// Find the keyword of the item a line declares.
///
/// Args:
/// - `line`: The first line of a declaration.
///
/// Returns:
/// One of [`ITEMS`], `None` for `impl` and for anything else.
fn item_in(line: &str) -> Option<&'static str> {
    line.split_whitespace()
        .find_map(|word| ITEMS.into_iter().find(|item| *item == word))
}

/// Check that a value is no function, by its type.
///
/// Args:
/// - `sources`: Finds the declarations of the type.
/// - `written`: The type as the server writes it, with aliases replaced by what they stand for.
/// - `types`: Where the types in it are defined, the outermost first.
///
/// Returns:
/// True for a primitive type, a slice, a tuple, and a struct or enum, also behind a reference.
/// False if a function type, a trait or an unknown part occurs anywhere in it, and for a type
/// parameter.
fn plain(sources: &mut Sources<'_>, written: &str, types: &[Place]) -> bool {
    let words: Vec<&str> = written
        .split(|c| !is_word(c))
        .filter(|word| !word.is_empty())
        .collect();
    if words.iter().any(|word| {
        matches!(
            *word,
            "fn" | "Fn"
                | "FnMut"
                | "FnOnce"
                | "AsyncFn"
                | "AsyncFnMut"
                | "AsyncFnOnce"
                | "impl"
                | "dyn"
                | "unknown"
                | "_"
        )
    }) {
        return false;
    }
    let mut head = written.trim_start_matches(['&', '*']);
    if head.starts_with('\'') {
        head = head.split_once(' ').map_or("", |(_, rest)| rest);
    }
    let head = head.trim_start_matches("mut ").trim_start_matches("const ");
    let name = head.split(|c| !is_word(c)).next().unwrap_or("");
    if head.starts_with(['[', '('])
        || matches!(
            name,
            "u8" | "u16"
                | "u32"
                | "u64"
                | "u128"
                | "usize"
                | "i8"
                | "i16"
                | "i32"
                | "i64"
                | "i128"
                | "isize"
                | "f16"
                | "f32"
                | "f64"
                | "f128"
                | "bool"
                | "char"
                | "str"
        )
    {
        return true;
    }
    types.first().is_some_and(|place| {
        sources.find(place).is_some_and(|spot| {
            matches!(
                item_before(&spot.text[..spot.offset]),
                Some("struct" | "enum" | "union")
            )
        })
    })
}

/// Take the type out of a hover on a variable, field, constant or static.
///
/// | Text | Type |
/// |---|---|
/// | `let mut n: usize`, `n: &str`, `pub(crate) id: Name`, `const N: u8 = 1` | what is behind the colon |
/// | `fn f(n: usize)`, `pub struct A { n: usize }`, `Some(T)`, `Kind = 9` | none |
///
/// Args:
/// - `declaration`: The code of the hover.
///
/// Returns:
/// The type as written, or `None` for something that is declared in another way.
fn written_type(declaration: &str) -> Option<&str> {
    let (before, after) = declaration.split_once(": ")?;
    let name = before.rsplit(' ').next()?;
    let mut words = before[..before.len() - name.len()].split_whitespace();
    (name
        .chars()
        .all(|c| c.is_alphanumeric() || c == '_' || c == '#')
        && words.all(|word| {
            word.starts_with("pub") || matches!(word, "let" | "mut" | "ref" | "const" | "static")
        }))
    .then(|| after.split(" = ").next().unwrap_or(after).trim())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Only a variable, a field, a constant and a static have a type of their own.
    #[test]
    fn a_function_or_variant_has_no_written_type() {
        for (text, expected) in [
            ("let mut n: usize", Some("usize")),
            ("n: &'a str", Some("&'a str")),
            (
                "pub(crate) id: Vec<Name, Global>",
                Some("Vec<Name, Global>"),
            ),
            ("const N: u8 = 1", Some("u8")),
            ("static ALL: [u8; 2] = [1, 2]", Some("[u8; 2]")),
            ("pub fn f(n: usize) -> u8", None),
            ("pub struct A {\n    n: usize,\n}", None),
            ("Some(T)", None),
            ("Kind = 9", None),
        ] {
            assert_eq!(written_type(text), expected, "{text}");
        }
    }
}
