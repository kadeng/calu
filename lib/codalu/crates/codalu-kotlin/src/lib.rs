//! Extract file-local review facts from Kotlin source without running Gradle or a compiler.
//!
//! [`extract()`] walks the syntax tree of one file and returns its [`codalu_core::Facts`]:
//!
//! - Functions, properties with code of their own, classes, objects, constructors, `init`
//!   blocks and type aliases are units. A class, an interface, an object and an enum entry are
//!   all of kind `class`. A constructor and an `init` block are named `constructor`, because
//!   both run when the class is built.
//! - Uses are recorded as written. Which declaration they lead to is decided in
//!   `codalu-core`, which knows the other files of the package ([`codalu_core::Scoping`]).
//!
//! The parser sits behind the module `syntax` and can be replaced there.

mod extract;
mod library;
mod syntax;

pub use extract::extract;
pub use syntax::Problem;

use codalu_core::join;

/// Name the module of a file by its package and its file name.
///
/// Files of one package share its name, so the package alone cannot tell their units apart.
/// The file name is added as the Kotlin compiler does it for the class that holds a file's
/// top-level functions: `Json.kt` in `a.b` is `a.b.JsonKt`. A script is named the same way,
/// with `Kts` at the end.
///
/// Args:
/// - `path`: Path of the file with `/`; only its last part counts.
/// - `package`: Package from the file's header, empty without one.
///
/// Returns:
/// The dotted module name. Characters that no Kotlin name has become `_`.
pub fn module(path: &str, package: &str) -> String {
    let name = path.rsplit('/').next().unwrap_or(path);
    let (stem, ending) = match name.strip_suffix(".kts") {
        Some(stem) => (stem, "Kts"),
        None => (name.strip_suffix(".kt").unwrap_or(name), "Kt"),
    };
    let stem: String = stem
        .chars()
        .map(|c| if c.is_alphanumeric() { c } else { '_' })
        .collect();
    join(package, &format!("{stem}{ending}"))
}

/// Parse a file and count its declarations, for a survey of a source tree.
///
/// Args:
/// - `text`: Kotlin source, without a byte order mark.
/// - `script`: True for a `.kts` file.
///
/// Returns:
/// The number of functions, properties, classes and objects at any depth, or the first problem.
pub fn check(text: &str, script: bool) -> Result<usize, Problem> {
    syntax::with_tree(text, script, |tree, problem| match problem {
        Some(problem) => Err(problem),
        None => Ok(tree.count_declarations()),
    })?
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The package comes from the header and not from the directory, and a script's name can
    /// have dots.
    #[test]
    fn a_module_is_named_after_package_and_file() {
        assert_eq!(module("src/any/Json.kt", "a.b"), "a.b.JsonKt");
        assert_eq!(module("Main.kt", ""), "MainKt");
        assert_eq!(module("app/build.gradle.kts", ""), "build_gradleKts");
    }

    /// A survey counts nested declarations and names the first error.
    #[test]
    fn check_counts_declarations() {
        assert_eq!(
            check("class A { fun f() { val x = 1 } }\nobject B", false),
            Ok(4)
        );
        assert_eq!(check("fun f( {", false).unwrap_err().offset, 6);
    }
}
