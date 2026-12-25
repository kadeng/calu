//! Extract file-local review facts from Java source without running a build tool or a compiler.
//!
//! [`extract()`] walks the syntax tree of one file and returns its [`codalu_core::Facts`]:
//!
//! - Classes, interfaces, enums, records, annotation types, methods, constructors, instance
//!   initializers and enum constants are units. Everything that has members is of kind `class`.
//!   A constructor and an instance initializer are named `constructor`, because both run when
//!   the class is built. Fields and static initializers belong to their class.
//! - Uses are recorded as written. Which declaration they lead to is decided in
//!   `codalu-core`, which knows the other files of the package ([`codalu_core::Scoping`]).
//!
//! Java shares its rules there with Kotlin, and the two languages can use each other's code.

mod extract;
mod library;

pub use extract::extract;

use codalu_core::join;
use codalu_tree::Problem;

/// Name the module of a file by its package and its file name.
///
/// Several files of a package can declare classes that only the package sees, so the package
/// alone does not name a file. `Store.java` in `a.b` is `a.b.StoreJava`, as `Store.kt` is
/// `a.b.StoreKt`.
///
/// Args:
/// - `path`: Path of the file with `/`; only its last part counts.
/// - `package`: Package from the file's header, empty without one.
///
/// Returns:
/// The dotted module name. Characters that no Java name has become `_`.
pub fn module(path: &str, package: &str) -> String {
    let name = path.rsplit('/').next().unwrap_or(path);
    let stem = name.strip_suffix(".java").unwrap_or(name);
    let plain = |c: char| if c.is_alphanumeric() { c } else { '_' };
    let stem: String = stem.chars().map(plain).collect();
    join(package, &format!("{stem}Java"))
}

/// Parse a file and count its declarations, for a survey of a source tree.
///
/// Args:
/// - `text`: Java source, without a byte order mark.
///
/// Returns:
/// The number of classes, methods, constructors and fields at any depth, or the first problem.
pub fn check(text: &str) -> Result<usize, Problem> {
    codalu_tree::check(&tree_sitter_java::LANGUAGE.into(), text, |kind| {
        kind.ends_with("_declaration")
            && !matches!(
                kind,
                "import_declaration" | "package_declaration" | "local_variable_declaration"
            )
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The package comes from the header and not from the directory.
    #[test]
    fn a_module_is_named_after_package_and_file() {
        assert_eq!(module("src/any/Store.java", "a.b"), "a.b.StoreJava");
        assert_eq!(module("package-info.java", ""), "package_infoJava");
    }

    /// A survey counts nested declarations and names the first error.
    #[test]
    fn check_counts_declarations() {
        let text = "import a.B;\nclass A { int x; void f() { int y; } }\nrecord R() {}";
        assert_eq!(check(text).unwrap(), 4);
        assert_eq!(check("class A { void f( { }").unwrap_err().offset, 10);
    }

    /// A sum with thousands of parts is read, and more than that is refused. Neither overflows
    /// the stack.
    #[test]
    fn deep_nesting_does_not_crash() {
        let sum = |n: usize| format!("class A {{ String s = {}\"\"; }}", "x() + ".repeat(n));
        let facts = extract(&sum(8_000));
        assert_eq!(facts.gaps, Vec::<String>::new());
        assert_eq!(facts.sites.len(), 8_000);
        let gaps = extract(&sum(30_000)).gaps;
        assert!(gaps[0].starts_with("too deeply nested"), "{gaps:?}");
    }
}
