//! The Kotlin syntax tree, and the only place that touches the parser.
//!
//! The parser is `ktrs-parser`, a port of the Kotlin compiler's own. Its nodes have the
//! compiler's names (`CALL_EXPRESSION`, `VALUE_PARAMETER`). Four things about it need
//! care:
//!
//! - It takes `\n` as the only line end. [`Tree`] gives it such a text and translates every
//!   position back, so that callers only see offsets of the text they passed in.
//! - It recurses once per nesting level, as the walk over the tree does, and overflows the
//!   stack of a normal thread. [`limits`] looks at the tokens first. A file that nests deeper
//!   than people write is refused, and [`with_tree`] runs the rest on a thread with enough stack.
//! - It reads some nested forms again for each level around them, so that its time doubles with
//!   each level: `(((A) -> B) -> B) -> B` and `@A(@A(@A()))`. [`limits`] refuses these early.
//! - It recovers from errors. [`with_tree`] reports the first one instead of a guessed tree.

use ktrs_parser::{FileKind, parse_file};
pub(crate) use ktrs_syntax::SyntaxKind as Kind;
use std::ops::Range;
use std::panic::resume_unwind;
use std::thread;

/// Depth of brackets above which a file is refused.
const MAX_BRACKETS: usize = 500;
/// Depth of brackets above which a file is refused if the parser may read each level twice.
const MAX_REPEATED: usize = 8;
/// Number of `<` on one line without a `>` above which a file is refused. The parser looks for
/// the end of a type argument list at each of them.
const MAX_ANGLES: usize = 100;
/// Number of tokens that can nest without brackets, such as `else` and `-`, above which a file is
/// refused. More could need a stack of more than 512 MiB.
const MAX_LEVELS: usize = 128 * 1024;
/// Stack one nesting level needs at most. Measured with the parser: 1.3 KiB in an optimized
/// build and 3 KiB without optimization.
const LEVEL_BYTES: usize = 4 * 1024;
/// Stack for everything that does not nest.
const BASE_BYTES: usize = 16 * 1024 * 1024;
/// Depth of the tree above which a file is refused. Long chains such as `a + b + c` make a deep
/// tree without nesting in the text.
const MAX_DEPTH: u32 = 2_000;

/// Position of a node in its [`Tree`].
pub(crate) type Node = u32;

/// A syntax error, or the reason why a file was not parsed.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Problem {
    /// Byte offset in the text that was passed in.
    pub offset: u32,
    /// What is wrong, for a person.
    pub message: String,
}

/// The syntax tree of one file.
pub(crate) struct Tree<'s> {
    /// Text as passed in, with its own line ends.
    text: &'s str,
    /// The parser's tree over the text with `\n` line ends.
    tree: ktrs_syntax::Tree,
    /// Positions of the line feeds in the parser's text that had a carriage return before them.
    returns: Vec<u32>,
}

/// Decide from the tokens alone whether the parser can take a file, and how much stack it needs.
///
/// Args:
/// - `text`: Kotlin source.
///
/// Returns:
/// An upper bound of the nesting levels, or why the file is refused.
fn limits(text: &str) -> Result<usize, String> {
    // One entry per open bracket: whether it belongs to an annotation, and how many levels
    // inside it the parser reads twice.
    let mut open: Vec<(bool, usize)> = vec![];
    let mut repeated = 0;
    // Such levels inside a pair of parentheses that was just closed. An arrow after it makes the
    // pair one more, because it is the parameter list of a function type.
    let mut closed: Option<usize> = None;
    let mut in_annotation = false;
    let (mut angles, mut levels) = (0_usize, 0);
    let mut at = 0;
    for token in ktrs_lexer::tokens_of(text) {
        let start = at;
        at += token.len as usize;
        if token.kind.is_trivia() {
            if text[start..at].contains('\n') {
                angles = 0;
            }
            continue;
        }
        if let Some(inside) = closed.take() {
            let inside = inside + usize::from(token.kind == Kind::ARROW);
            let around = open.last_mut().map_or(&mut repeated, |entry| &mut entry.1);
            *around = inside.max(*around);
        }
        match token.kind {
            Kind::LPAR | Kind::LBRACKET | Kind::LBRACE | Kind::LONG_TEMPLATE_ENTRY_START => {
                open.push((in_annotation && token.kind == Kind::LPAR, 0));
                angles = 0;
            }
            Kind::RPAR | Kind::RBRACKET | Kind::RBRACE | Kind::LONG_TEMPLATE_ENTRY_END => {
                closed = open
                    .pop()
                    .map(|(twice, inside)| inside + usize::from(twice));
                angles = 0;
            }
            Kind::LT => angles += 1,
            Kind::GT => angles = angles.saturating_sub(1),
            Kind::IF_KEYWORD
            | Kind::ELSE_KEYWORD
            | Kind::RETURN_KEYWORD
            | Kind::THROW_KEYWORD
            | Kind::WHILE_KEYWORD
            | Kind::FOR_KEYWORD
            | Kind::DO_KEYWORD
            | Kind::FUN_KEYWORD
            | Kind::ARROW
            | Kind::EQ
            | Kind::EXCL
            | Kind::EXCLEXCL
            | Kind::PLUS
            | Kind::MINUS
            | Kind::PLUSPLUS
            | Kind::MINUSMINUS
            | Kind::AT => levels += 1,
            _ => {}
        }
        let is_name = matches!(token.kind, Kind::IDENTIFIER | Kind::DOT | Kind::COLON);
        in_annotation = token.kind == Kind::AT || in_annotation && is_name;
        if open.len() > MAX_BRACKETS || angles > MAX_ANGLES {
            return Err("too deeply nested brackets".into());
        }
    }
    // What is still open at the end was never closed. The parser reads it all the same.
    let mut inside = closed.unwrap_or(0);
    for (twice, own) in open.into_iter().rev() {
        inside = own.max(inside) + usize::from(twice);
    }
    if inside.max(repeated) > MAX_REPEATED {
        return Err("too deeply nested function types or annotations".into());
    }
    if levels > MAX_LEVELS {
        return Err(format!(
            "too large to parse: {levels} operators and statements that can nest"
        ));
    }
    Ok(MAX_BRACKETS + levels)
}

/// Parse a file and do something with its tree.
///
/// Args:
/// - `text`: Kotlin source with any line ends, without a byte order mark.
/// - `script`: True for a `.kts` file, which may have statements at the top level.
/// - `then`: Gets the tree and the first syntax error, if there is one. It runs on another
///   thread with a stack that is large enough for a walk along the tree.
///
/// Returns:
/// What `then` returns, or the reason why the text was not parsed: it nests too deeply, or the
/// system gave no memory for the stack. A panic of `then` or the parser goes on in the caller.
pub(crate) fn with_tree<R: Send>(
    text: &str,
    script: bool,
    then: impl FnOnce(&Tree, Option<Problem>) -> R + Send,
) -> Result<R, Problem> {
    let refused = |message: String| Problem { offset: 0, message };
    let levels = limits(text).map_err(refused)?;
    thread::scope(|threads| {
        let work = move || {
            let (tree, problem) = Tree::parse(text, script);
            if let Some(depth) = tree.too_deep() {
                return Err(refused(format!("too deeply nested: {depth} levels")));
            }
            Ok(then(&tree, problem))
        };
        thread::Builder::new()
            .stack_size(BASE_BYTES + levels * LEVEL_BYTES)
            .spawn_scoped(threads, work)
            .map_err(|e| refused(format!("no stack to parse with: {e}")))?
            .join()
            .unwrap_or_else(|panic| resume_unwind(panic))
    })
}

impl<'s> Tree<'s> {
    /// The node of the whole file.
    pub const ROOT: Node = ktrs_syntax::Tree::ROOT;

    /// Run the parser on the current thread.
    ///
    /// Args:
    /// - `text`: Kotlin source.
    /// - `script`: True for a `.kts` file.
    ///
    /// Returns:
    /// The tree, and the first syntax error.
    fn parse(text: &'s str, script: bool) -> (Self, Option<Problem>) {
        let mut returns = vec![];
        for (at, _) in text.match_indices("\r\n") {
            returns.push((at - returns.len()) as u32);
        }
        // The Kotlin compiler takes a lone carriage return for a line end too.
        let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
        let kind = if script {
            FileKind::Script
        } else {
            FileKind::Source
        };
        let parsed = parse_file(&normalized, kind);
        let tree = Self {
            text,
            tree: std::rc::Rc::unwrap_or_clone(parsed.tree),
            returns,
        };
        let error = (0..tree.tree.len() as Node)
            .find(|&node| tree.kind(node) == Kind::ERROR_ELEMENT)
            .map(|node| Problem {
                offset: tree.error_position(node) as u32,
                message: parsed
                    .error_messages
                    .first()
                    .cloned()
                    .unwrap_or_else(|| "syntax error".into()),
            });
        let missed = || {
            parsed.missed_tokens.first().map(|missed| Problem {
                offset: tree.range(missed.element).start as u32,
                message: "tokens the parser left out".into(),
            })
        };
        let problem = error.or_else(missed);
        (tree, problem)
    }

    /// Say where to report a syntax error.
    ///
    /// Args:
    /// - `node`: `ERROR_ELEMENT`.
    ///
    /// Returns:
    /// Start of the wrong text. For something that is missing, the end of what stands before
    /// it, and not of the empty lines in between.
    fn error_position(&self, node: Node) -> usize {
        let range = self.range(node);
        if range.is_empty() {
            self.text[..range.start].trim_end().len()
        } else {
            range.start
        }
    }

    /// Check the depth of the tree.
    ///
    /// Returns:
    /// The depth if it is above [`MAX_DEPTH`].
    fn too_deep(&self) -> Option<u32> {
        let mut depths = vec![0_u32; self.tree.len()];
        for node in 1..self.tree.len() as Node {
            let parent = self.tree.parent(node).unwrap_or(0);
            depths[node as usize] = depths[parent as usize] + 1;
        }
        depths.into_iter().max().filter(|depth| *depth > MAX_DEPTH)
    }

    /// Translate a position of the parser's text.
    ///
    /// Args:
    /// - `at`: Offset in the text with `\n` line ends.
    ///
    /// Returns:
    /// Offset in the text as passed in. A line feed's position becomes that of the carriage
    /// return before it.
    fn original(&self, at: usize) -> usize {
        at + self.returns.partition_point(|&r| (r as usize) < at)
    }

    /// Return what a node is.
    ///
    /// Args:
    /// - `node`: A node of this tree.
    ///
    /// Returns:
    /// Its kind.
    pub fn kind(&self, node: Node) -> Kind {
        self.tree.kind(node)
    }

    /// Return where a node stands.
    ///
    /// Args:
    /// - `node`: A node of this tree.
    ///
    /// Returns:
    /// Byte range in the text as passed in.
    pub fn range(&self, node: Node) -> Range<usize> {
        let range = self.tree.text_range(node);
        self.original(range.start().into())..self.original(range.end().into())
    }

    /// Return a node's source.
    ///
    /// Args:
    /// - `node`: A node of this tree.
    ///
    /// Returns:
    /// The text as passed in.
    pub fn text(&self, node: Node) -> &'s str {
        &self.text[self.range(node)]
    }

    /// List the direct children of a node without white space and comments.
    ///
    /// Args:
    /// - `node`: A node of this tree.
    ///
    /// Returns:
    /// Child nodes and tokens in source order.
    pub fn children(&self, node: Node) -> impl DoubleEndedIterator<Item = Node> + '_ {
        let children: Vec<Node> = self
            .tree
            .children(node)
            .filter(|&child| !self.kind(child).is_trivia())
            .collect();
        children.into_iter()
    }

    /// Find the first direct child of a kind.
    ///
    /// Args:
    /// - `node`: A node of this tree.
    /// - `kind`: The wanted kind.
    ///
    /// Returns:
    /// The child, or `None`.
    pub fn child(&self, node: Node, kind: Kind) -> Option<Node> {
        self.tree
            .children(node)
            .find(|&child| self.kind(child) == kind)
    }

    /// Find the first direct child that is an expression.
    ///
    /// Args:
    /// - `node`: A node of this tree.
    ///
    /// Returns:
    /// The first child that is no token, type, label or argument name. `None` for a node
    /// without one, such as `return` alone.
    pub fn expression(&self, node: Node) -> Option<Node> {
        self.children(node).find(|&child| {
            !self.tree.is_token(child)
                && !matches!(
                    self.kind(child),
                    Kind::TYPE_REFERENCE
                        | Kind::OPERATION_REFERENCE
                        | Kind::LABEL_QUALIFIER
                        | Kind::VALUE_ARGUMENT_NAME
                        | Kind::ANNOTATION_ENTRY
                        | Kind::ANNOTATION
                        | Kind::MODIFIER_LIST
                )
        })
    }

    /// Find the first child that comes after a token.
    ///
    /// Args:
    /// - `node`: A node of this tree.
    /// - `token`: Kind of the token.
    ///
    /// Returns:
    /// The next child after the first such token, or `None`.
    pub fn after(&self, node: Node, token: Kind) -> Option<Node> {
        self.children(node)
            .skip_while(|&child| self.kind(child) != token)
            .nth(1)
    }

    /// Check whether a node has a descendant of a kind.
    ///
    /// Args:
    /// - `node`: A node of this tree.
    /// - `kind`: The wanted kind.
    ///
    /// Returns:
    /// True if one is anywhere below the node.
    pub fn contains(&self, node: Node, kind: Kind) -> bool {
        self.tree.has_descendant_of_kind(node, kind)
    }

    /// Count the declarations at any depth.
    ///
    /// Returns:
    /// Number of functions, properties, local variables, classes, objects and enum entries.
    pub fn count_declarations(&self) -> usize {
        let kinds = [
            Kind::FUN,
            Kind::PROPERTY,
            Kind::CLASS,
            Kind::OBJECT_DECLARATION,
            Kind::ENUM_ENTRY,
        ];
        self.tree.find_kinds(Self::ROOT, kinds, []).count()
    }

    /// Return the one-based line of a node's start.
    ///
    /// Args:
    /// - `node`: A node of this tree.
    ///
    /// Returns:
    /// The line number.
    pub fn line(&self, node: Node) -> usize {
        self.text[..self.range(node).start].matches('\n').count() + 1
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Positions count the carriage returns that the parser does not see, also after several
    /// lines and characters of more than one byte.
    #[test]
    fn positions_are_those_of_the_original_text() {
        let text = "// \u{e9}\r\n\r\nval a = 1\r\nval b = \"\u{e9}\"; val c = a\r\n";
        let names = with_tree(text, false, |tree, problem| {
            assert_eq!(problem, None);
            tree.children(Tree::ROOT)
                .filter(|&node| tree.kind(node) == Kind::PROPERTY)
                .map(|node| (tree.text(node).to_owned(), tree.range(node).start))
                .collect::<Vec<_>>()
        });
        let expected = ["val a = 1", "val b = \"\u{e9}\";", "val c = a"]
            .map(|part| (part.to_owned(), text.find(part).unwrap()));
        assert_eq!(names.unwrap(), expected);
    }

    /// Nesting that overflows a normal stack or takes the parser hours is refused, and does not
    /// end the process: by brackets, by operators without brackets, by a long chain, and by the
    /// forms that the parser reads twice per level, complete and while they are typed.
    #[test]
    fn deep_nesting_is_refused() {
        let nested = |open: &str, close: &str, n: usize| {
            format!("val x = {}1{}", open.repeat(n), close.repeat(n))
        };
        for (text, message) in [
            (nested("(", ")", 60_000), "too deeply nested brackets"),
            (nested("f { ", " }", 501), "too deeply nested brackets"),
            (nested("\"${", "}\"", 501), "too deeply nested brackets"),
            (nested("a < ", "", 101), "too deeply nested brackets"),
            (nested("- ", "", 50_000), "too deeply nested: "),
            (nested("", ".b()", 3_000), "too deeply nested: "),
            (nested("@A(", ") 1", 30), "too deeply nested function types"),
            (nested("@A(", "", 30), "too deeply nested function types"),
            (nested("- ", "", MAX_LEVELS + 1), "too large"),
            (nested("if (a) ", "", MAX_LEVELS + 1), "too large"),
            (
                nested("(", ") -> A", 30).replace("val x =", "val x:"),
                "too deeply nested function types",
            ),
        ] {
            let refused = with_tree(&text, false, |_, _| ()).unwrap_err();
            assert!(
                refused.message.starts_with(message),
                "{message}: {refused:?}"
            );
        }
    }

    /// Each `if` without braces counts as a level, for which [`with_tree`] adds stack.
    #[test]
    fn an_if_without_braces_is_a_level() {
        let chain = |n: usize| format!("fun f() {{ {}b }}", "if (a) ".repeat(n));
        let levels = |n| limits(&chain(n)).unwrap();
        assert_eq!(levels(20_000) - levels(0), 20_000);
    }

    /// Code as people write it is not refused: brackets in strings and comments, many
    /// comparisons and lambdas side by side, and function types of functions.
    #[test]
    fn ordinary_code_is_parsed() {
        let text = [
            "val open = \"(\" /* ((( */ // (((\n".repeat(1_000),
            "val less = a < b && c < d\n".repeat(1_000),
            "val handler: (((A) -> B) -> C) -> D = { f -> f { it } }\n".repeat(200),
            "@A(B(C(1)), [D(2)]) fun f() = listOf({ (1) }, { (2) })\n".repeat(200),
        ];
        assert_eq!(
            with_tree(&text.concat(), false, |_, problem| problem),
            Ok(None)
        );
        let shallow = format!("val x = {}1{}", "(".repeat(300), ")".repeat(300));
        assert_eq!(with_tree(&shallow, false, |_, problem| problem), Ok(None));
    }
}
