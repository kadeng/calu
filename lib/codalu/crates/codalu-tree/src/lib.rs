//! Syntax trees of tree-sitter grammars, for the adapters that use one.
//!
//! [`with_tree`] parses a text and hands its tree to an adapter on a thread whose stack fits
//! the depth of the tree, because the adapters walk along it recursively. [`places`] and
//! [`check`] parse a text themselves and go through its tree without recursion. The other
//! functions are short names for what an adapter's walk does at every step.

use std::ops::Range;
use std::panic::resume_unwind;
use std::thread;
pub use tree_sitter::{Language, Node};
use tree_sitter::{Parser, Tree};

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

/// Parse a text.
///
/// Args:
/// - `language`: Grammar of the text.
/// - `text`: The source.
///
/// Returns:
/// The syntax tree, which has error nodes where the text does not follow the grammar. A problem without a place
/// if the parser gives none.
fn parse(language: &Language, text: &str) -> Result<Tree, Problem> {
    let mut parser = Parser::new();
    let ready = parser.set_language(language);
    let tree = ready.ok().and_then(|()| parser.parse(text, None));
    tree.ok_or_else(|| Problem {
        offset: 0,
        message: "the parser gave no tree".into(),
    })
}

/// List the places of the nodes of some kinds.
///
/// Args:
/// - `language`: Grammar of the text.
/// - `text`: The source.
/// - `wanted`: Says for the kind of a node whether to list it.
///
/// Returns:
/// Kind and byte range of each such node in the order of the text, and whether the text follows
/// the grammar. Nothing and `false` if the parser gives no tree.
pub fn places(
    language: &Language,
    text: &str,
    wanted: impl Fn(&str) -> bool,
) -> (Vec<(String, Range<usize>)>, bool) {
    let Ok(tree) = parse(language, text) else {
        return (vec![], false);
    };
    let mut found = vec![];
    each_node(&tree, |node, _| {
        if wanted(node.kind()) {
            found.push((node.kind().to_owned(), node.byte_range()));
        }
    });
    (found, !tree.root_node().has_error())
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

/// Find the first place at which the text does not follow the grammar.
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
/// - `language`: Grammar of the text.
/// - `text`: The source.
/// - `then`: Gets the root node and the first problem.
///
/// Returns:
/// What `then` returns, or the reason why there is no usable tree. A panic of `then` goes on in
/// the caller.
pub fn with_tree<R: Send>(
    language: &Language,
    text: &str,
    then: impl FnOnce(Node<'_>, Option<Problem>) -> R + Send,
) -> Result<R, Problem> {
    let tree = parse(language, text)?;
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

/// Parse a file and count its declarations, for a survey of a source tree.
///
/// Args:
/// - `language`: Grammar of the text.
/// - `text`: The source, without a byte order mark.
/// - `counts`: Says for the kind of a node whether it is a declaration.
///
/// Returns:
/// The number of declarations at any depth, or the first problem.
pub fn check(
    language: &Language,
    text: &str,
    counts: impl Fn(&str) -> bool,
) -> Result<usize, Problem> {
    let tree = parse(language, text)?;
    if let Some(problem) = problem(&tree) {
        return Err(problem);
    }
    let mut count = 0;
    each_node(&tree, |node, _| {
        count += usize::from(node.is_named() && counts(node.kind()));
    });
    Ok(count)
}

/// Find a part of a node by its name in the grammar.
///
/// Args:
/// - `node`: The node.
/// - `name`: Field name.
///
/// Returns:
/// The first child with this name.
pub fn field<'t>(node: Node<'t>, name: &str) -> Option<Node<'t>> {
    node.child_by_field_name(name)
}

/// List the children of a node that mean something.
///
/// Args:
/// - `node`: The node.
///
/// Returns:
/// The named children in order, without those whose kind ends in `_comment`. Nodes of the kind
/// `comment`, the ordinary comments of C#, are included.
pub fn named<'t>(node: Node<'t>) -> impl Iterator<Item = Node<'t>> {
    let mut cursor = node.walk();
    let children: Vec<Node<'t>> = node.named_children(&mut cursor).collect();
    children
        .into_iter()
        .filter(|child| !child.kind().ends_with("_comment"))
}

/// List the children of a kind.
///
/// Args:
/// - `node`: The node.
/// - `kind`: Kind in the grammar.
///
/// Returns:
/// Those children in order.
pub fn of_kind<'t>(node: Node<'t>, kind: &'static str) -> impl Iterator<Item = Node<'t>> {
    named(node).filter(move |child| child.kind() == kind)
}
