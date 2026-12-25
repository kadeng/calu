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
use std::panic::resume_unwind;
use std::thread;
use tree_sitter::{Node, Parser, Tree};

/// Deepest syntax tree that is walked. Code that people write stays below 200 levels, and a
/// generated sum of thousands of strings has one level for each.
const MAX_DEPTH: usize = 20_000;

/// Stack for each level of the tree in bytes. A walk needs less than half of it.
const LEVEL_BYTES: usize = 8 * 1024;

/// Stack for everything else in bytes.
const BASE_BYTES: usize = 2 * 1024 * 1024;

/// Why a file has no complete syntax tree.
#[derive(Debug)]
pub struct Problem {
    /// Byte offset of the first problem in the text.
    pub offset: u32,
    /// What is wrong there.
    pub message: String,
}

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
    let tree = parse(text)?;
    if let Some(problem) = problem(&tree) {
        return Err(problem);
    }
    let mut count = 0;
    each_node(&tree, |node, _| {
        count += usize::from(node.is_named() && node.kind().ends_with("_declaration"));
        count -= usize::from(matches!(
            node.kind(),
            "import_declaration" | "package_declaration" | "local_variable_declaration"
        ));
    });
    Ok(count)
}

/// Parse a text.
///
/// Args:
/// - `text`: Java source.
///
/// Returns:
/// The syntax tree, which has error nodes where the text is no Java. A problem without a place
/// if the parser gives none.
fn parse(text: &str) -> Result<Tree, Problem> {
    let mut parser = Parser::new();
    let ready = parser.set_language(&tree_sitter_java::LANGUAGE.into());
    let tree = ready.ok().and_then(|()| parser.parse(text, None));
    tree.ok_or_else(|| Problem {
        offset: 0,
        message: "the parser gave no tree".into(),
    })
}

/// Call a function for every node, parents first, without using the stack for the depth.
///
/// Args:
/// - `tree`: The tree.
/// - `then`: Gets the node and its depth.
fn each_node<'t>(tree: &'t Tree, mut then: impl FnMut(Node<'t>, usize)) {
    let mut cursor = tree.walk();
    let mut depth = 0;
    loop {
        then(cursor.node(), depth);
        if cursor.goto_first_child() {
            depth += 1;
            continue;
        }
        while !cursor.goto_next_sibling() {
            if !cursor.goto_parent() {
                return;
            }
            depth -= 1;
        }
    }
}

/// Find the first place at which the text is no Java.
///
/// Args:
/// - `tree`: The tree.
///
/// Returns:
/// The place, or `None` for a tree without errors.
fn problem(tree: &Tree) -> Option<Problem> {
    if !tree.root_node().has_error() {
        return None;
    }
    let mut first = None;
    each_node(tree, |node, _| {
        if first.is_none() && (node.is_error() || node.is_missing()) {
            first = Some(Problem {
                offset: node.start_byte() as u32,
                message: "syntax error".into(),
            });
        }
    });
    first
}

/// Parse a text and work with the tree on a thread whose stack fits its depth.
///
/// Args:
/// - `text`: Java source.
/// - `then`: Gets the root node and the first problem.
///
/// Returns:
/// What `then` returns, or the reason why there is no usable tree. A panic of `then` goes on in
/// the caller.
fn with_tree<R: Send>(
    text: &str,
    then: impl FnOnce(Node<'_>, Option<Problem>) -> R + Send,
) -> Result<R, Problem> {
    let tree = parse(text)?;
    let mut deepest = 0;
    each_node(&tree, |_, depth| deepest = deepest.max(depth));
    let refused = |message: String| Problem { offset: 0, message };
    if deepest > MAX_DEPTH {
        return Err(refused(format!("too deeply nested: {deepest} levels")));
    }
    thread::scope(|threads| {
        thread::Builder::new()
            .stack_size(BASE_BYTES + deepest * LEVEL_BYTES)
            .spawn_scoped(threads, || then(tree.root_node(), problem(&tree)))
            .map_err(|e| refused(format!("no stack to read the tree with: {e}")))?
            .join()
            .map_err(|panic| resume_unwind(panic))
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
