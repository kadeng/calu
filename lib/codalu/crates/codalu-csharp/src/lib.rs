//! Extract file-local review facts from C# source without running a build tool or a compiler.
//!
//! [`extract()`] walks the syntax tree of one file and returns its [`codalu_core::Facts`]:
//!
//! - Classes, structs, records, interfaces, enums, methods, constructors, operators, indexers,
//!   local functions, delegates, and properties and events that have code of their own or that
//!   another class can supply are units. Everything that has members is of kind `class`. A
//!   constructor is named `constructor`, an indexer `Item`, and an operator `op_Addition`, as the
//!   compiler names it. An explicit conversion is named `op_Implicit` like an implicit one.
//!   Fields, enum members and all other properties belong to their class.
//! - Uses are recorded as written. Which declaration they lead to is decided in `codalu-core`,
//!   by the rules it has for packages, inheritance and extension functions
//!   ([`codalu_core::Scoping`]). It also joins the parts of a `partial` class.
//! - All branches of `#if` are read (`branches.rs`).

mod branches;
mod extract;
mod library;

pub use extract::extract;

use codalu_core::join;
use codalu_tree::Problem;

/// Name the module of a file by its namespace and its file name.
///
/// Several files share a namespace, and the parts of one class can be in several files. So the
/// file is a part of the name: `Store.cs` in `Shop.Data` is `Shop.Data.StoreCs`.
///
/// Args:
/// - `path`: Path of the file with `/`; only its last part counts.
/// - `package`: Namespace of the file's declarations, empty without one.
///
/// Returns:
/// The dotted module name. Characters that no C# name has become `_`.
pub fn module(path: &str, package: &str) -> String {
    let name = path.rsplit('/').next().unwrap_or(path);
    let stem = name.strip_suffix(".cs").unwrap_or(name);
    let plain = |c: char| if c.is_alphanumeric() { c } else { '_' };
    let stem: String = stem.chars().map(plain).collect();
    join(package, &format!("{stem}Cs"))
}

/// Parse a file and count its declarations, for a survey of a source tree.
///
/// Args:
/// - `text`: C# source, without a byte order mark.
///
/// Returns:
/// The number of declarations at any depth, or the first problem. Types, members, accessors such
/// as `get;` and the `(Type name)` of a `catch` count. A branch of an `#if` that cannot be read is
/// a problem.
pub fn check(text: &str) -> Result<usize, Problem> {
    let read = branches::read(text);
    if let Some(first) = read.unread.first() {
        return Err(Problem {
            offset: first.start as u32,
            message: "a branch that cuts through a declaration or statement".into(),
        });
    }
    codalu_tree::check(&tree_sitter_c_sharp::LANGUAGE.into(), &read.text, |kind| {
        kind.ends_with("_declaration")
            && !kind.contains("namespace")
            && kind != "variable_declaration"
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The namespace comes from the code and not from the directory, and a file for one part of
    /// a class has a dot in its name.
    #[test]
    fn a_module_is_named_after_namespace_and_file() {
        assert_eq!(module("src/any/Store.cs", "Shop.Data"), "Shop.Data.StoreCs");
        assert_eq!(module("Store.Async.cs", ""), "Store_AsyncCs");
    }

    /// A survey counts nested declarations and names the first problem.
    #[test]
    fn check_counts_declarations() {
        let text = "namespace N; class A { int x; void F() { int y = 1; } }\nenum E { B }";
        assert_eq!(check(text).unwrap(), 5);
        assert_eq!(check("class A { void F( { }").unwrap_err().offset, 10);
    }
}
