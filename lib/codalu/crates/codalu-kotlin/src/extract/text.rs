//! Write names, types and expressions in the form that `codalu-core` looks up.
//!
//! The forms are described in `codalu-core`'s module `resolve::types::scoping`.

use super::Walk;
use crate::syntax::{Kind, Node, Tree};
use codalu_core::join;

/// Longest expression that is written out. No lookup follows a longer one to its end.
const MAX_VALUE: usize = 4_000;

/// Read an identifier without backticks.
///
/// Args:
/// - `text`: Token as written.
///
/// Returns:
/// The name. Characters that structure a lookup expression become `_`: a name in backticks,
/// often that of a test, can have parentheses and commas.
pub(super) fn identifier(text: &str) -> String {
    let Some(quoted) = text.strip_prefix('`') else {
        return text.to_owned();
    };
    let is_structure = |c: char| "()[]{}<>#,|.:'\"@".contains(c);
    quoted.trim_end_matches('`').replace(is_structure, "_")
}

/// Read the dotted name of a package or import.
///
/// Args:
/// - `tree`: The file's tree.
/// - `node`: `DOT_QUALIFIED_EXPRESSION` or `REFERENCE_EXPRESSION`.
///
/// Returns:
/// The names joined with dots.
pub(super) fn path(tree: &Tree, node: Node) -> String {
    if tree.kind(node) == Kind::REFERENCE_EXPRESSION {
        return identifier(tree.text(node));
    }
    tree.children(node)
        .filter(|&child| tree.kind(child) != Kind::DOT)
        .fold(String::new(), |name, child| join(&name, &path(tree, child)))
}

/// Remove the comment signs from a KDoc comment.
///
/// Args:
/// - `text`: Comment from `/**` to `*/`.
///
/// Returns:
/// Its lines without leading asterisks, trimmed as a whole.
pub(super) fn documentation(text: &str) -> String {
    let inner = text.trim_start_matches("/**").trim_end_matches("*/");
    let lines = inner.lines().map(|line| {
        let line = line.trim();
        let line = line.strip_prefix('*').unwrap_or(line);
        line.strip_prefix(' ').unwrap_or(line)
    });
    lines.collect::<Vec<_>>().join("\n").trim().to_owned()
}

/// Name the language-wide contract of a member that library code and the language call.
///
/// Its callers are mostly places that do not name it: a comparison, a hash table, a string
/// template, a loop. The contract is the same for every class.
///
/// Args:
/// - `name`: Member name.
/// - `parameters`: Number of its parameters.
///
/// Returns:
/// The convention's ID, or `None` for a member whose callers have to be looked at.
pub(super) fn convention(name: &str, parameters: usize) -> Option<String> {
    let known = matches!(
        (name, parameters),
        ("equals" | "compareTo", 1)
            | ("hashCode" | "toString" | "iterator" | "hasNext" | "next", 0)
    );
    known.then(|| format!("convention.{name}"))
}

/// Name the function of an operator that also assigns.
///
/// Args:
/// - `token`: The operator.
///
/// Returns:
/// The function that changes the left side, and the one that makes a new value.
pub(super) fn assigning_operator(token: Kind) -> Option<(&'static str, &'static str)> {
    Some(match token {
        Kind::PLUSEQ => ("plusAssign", "plus"),
        Kind::MINUSEQ => ("minusAssign", "minus"),
        Kind::MULTEQ => ("timesAssign", "times"),
        Kind::DIVEQ => ("divAssign", "div"),
        Kind::PERCEQ => ("remAssign", "rem"),
        _ => return None,
    })
}

/// Name the function of an operator between two operands.
///
/// Args:
/// - `token`: The operator.
///
/// Returns:
/// The function, or `None` for operators without one, and for comparisons, whose functions
/// follow a [`convention`].
pub(super) fn binary_operator(token: Kind) -> Option<&'static str> {
    Some(match token {
        Kind::PLUS => "plus",
        Kind::MINUS => "minus",
        Kind::MUL => "times",
        Kind::DIV => "div",
        Kind::PERC => "rem",
        Kind::RANGE => "rangeTo",
        Kind::RANGE_UNTIL => "rangeUntil",
        _ => return None,
    })
}

/// Name the function of an operator with one operand.
///
/// Args:
/// - `token`: The operator.
///
/// Returns:
/// The function, or `None` for `!!`.
pub(super) fn unary_operator(token: Kind) -> Option<&'static str> {
    Some(match token {
        Kind::PLUS => "unaryPlus",
        Kind::MINUS => "unaryMinus",
        Kind::EXCL => "not",
        Kind::PLUSPLUS => "inc",
        Kind::MINUSMINUS => "dec",
        _ => return None,
    })
}

/// Find the type of an integer constant for which no other type is expected.
///
/// Args:
/// - `text`: The constant as written, such as `1_000`, `0xFFu` or `2L`.
///
/// Returns:
/// `Int` or `UInt`, and `Long` or `ULong` for one with an `L` or too large for the shorter type.
fn integer_type(text: &str) -> &'static str {
    let short = text.trim_end_matches('L');
    let digits = short.trim_end_matches(['u', 'U']);
    let is_unsigned = digits.len() < short.len();
    let plain = digits.replace('_', "").to_ascii_lowercase();
    let value = if let Some(hex) = plain.strip_prefix("0x") {
        u64::from_str_radix(hex, 16)
    } else if let Some(binary) = plain.strip_prefix("0b") {
        u64::from_str_radix(binary, 2)
    } else {
        plain.parse()
    };
    let most = if is_unsigned {
        u64::from(u32::MAX)
    } else {
        i32::MAX as u64
    };
    let is_long = short.len() < text.len() || value.is_ok_and(|value| value > most);
    match (is_unsigned, is_long) {
        (false, false) => "Int",
        (false, true) => "Long",
        (true, false) => "UInt",
        (true, true) => "ULong",
    }
}

/// Check whether an expression is a number as written, without a sign.
///
/// Args:
/// - `kind`: Kind of its node.
///
/// Returns:
/// True for integer and floating point constants, false for a character.
pub(super) fn is_number(kind: Kind) -> bool {
    matches!(kind, Kind::INTEGER_CONSTANT | Kind::FLOAT_CONSTANT)
}

impl Walk<'_> {
    /// List the arguments of a call, the function literals after the parentheses included.
    ///
    /// Args:
    /// - `node`: `CALL_EXPRESSION` or `VALUE_ARGUMENT_LIST`.
    ///
    /// Returns:
    /// `VALUE_ARGUMENT` and `LAMBDA_ARGUMENT` nodes in order.
    pub(super) fn argument_nodes(&self, node: Node) -> Vec<Node> {
        let mut out = vec![];
        for child in self.t.children(node) {
            match self.t.kind(child) {
                Kind::VALUE_ARGUMENT_LIST => out.extend(self.argument_nodes(child)),
                Kind::VALUE_ARGUMENT | Kind::LAMBDA_ARGUMENT => out.push(child),
                _ => {}
            }
        }
        out
    }

    /// Write the arguments of a call.
    ///
    /// Args:
    /// - `node`: `CALL_EXPRESSION` or `VALUE_ARGUMENT_LIST`.
    ///
    /// Returns:
    /// One text per argument: `value`, `name=value` or `*values`.
    pub(super) fn arguments(&self, node: Node) -> Vec<String> {
        let write = |argument: Node| {
            let value = self.t.expression(argument);
            let value = value.map_or_else(|| "?".into(), |value| self.value(value));
            let name = self
                .t
                .child(argument, Kind::VALUE_ARGUMENT_NAME)
                .and_then(|name| self.t.expression(name));
            match name {
                Some(name) => format!("{}={value}", identifier(self.t.text(name))),
                None if self.t.child(argument, Kind::MUL).is_some() => format!("*{value}"),
                None => value,
            }
        };
        self.argument_nodes(node).into_iter().map(write).collect()
    }

    /// Find the statement of a block or function literal that has only one.
    ///
    /// Args:
    /// - `node`: `BLOCK`, `LAMBDA_EXPRESSION`, or a branch such as `THEN`.
    ///
    /// Returns:
    /// The expression. `None` with several statements, because the last one can use variables
    /// that are not visible outside.
    pub(super) fn only_statement(&self, node: Node) -> Option<Node> {
        let node = match self.t.kind(node) {
            Kind::LAMBDA_EXPRESSION => {
                let function = self.t.child(node, Kind::FUNCTION_LITERAL)?;
                self.t.child(function, Kind::BLOCK)?
            }
            _ => node,
        };
        let is_brace = |kind: Kind| matches!(kind, Kind::LBRACE | Kind::RBRACE | Kind::SEMICOLON);
        let mut statements = self
            .t
            .children(node)
            .filter(|&child| !is_brace(self.t.kind(child)));
        let only = statements.next()?;
        if statements.next().is_some() {
            return None;
        }
        match self.t.kind(only) {
            Kind::BLOCK => self.only_statement(only),
            Kind::PROPERTY | Kind::FUN | Kind::CLASS => None,
            _ => Some(only),
        }
    }

    /// Write the value of one of several branches.
    ///
    /// Args:
    /// - `node`: The branch.
    ///
    /// Returns:
    /// The value of its only statement, else `?`.
    fn branch(&self, node: Node) -> String {
        let value = self.only_statement(node);
        value.map_or_else(|| "?".into(), |value| self.value(value))
    }

    /// Write an expression for lookup.
    ///
    /// Args:
    /// - `node`: The expression.
    ///
    /// Returns:
    /// Names, member accesses and calls as written, without `?` and `!!`. An expression whose form
    /// gives its type, such as a constant, cast, comparison or object expression, becomes
    /// `as[Type]`, one with branches `when[a,b]`, an index access `a[?]`, a function literal with
    /// a known scope `literal[scope]`, and most other operators a call of their function. `?`
    /// stands for what is not written out, and for a text longer than `MAX_VALUE`.
    pub(super) fn value(&self, node: Node) -> String {
        let text = self.whole_value(node);
        if text.len() > MAX_VALUE {
            return "?".into();
        }
        text
    }

    /// Do the work of [`Walk::value`] without the limit on the length.
    ///
    /// Args:
    /// - `node`: The expression.
    ///
    /// Returns:
    /// The normalized text.
    fn whole_value(&self, node: Node) -> String {
        let t = self.t;
        let inner = || {
            let inner = t.expression(node);
            inner.map_or_else(|| "?".into(), |inner| self.value(inner))
        };
        let branches = |kinds: &[Kind]| {
            let nodes = t.children(node).filter(|&c| kinds.contains(&t.kind(c)));
            let values: Vec<String> = nodes.map(|branch| self.branch(branch)).collect();
            format!("when[{}]", values.join(","))
        };
        match t.kind(node) {
            Kind::REFERENCE_EXPRESSION => identifier(t.text(node)),
            Kind::THIS_EXPRESSION | Kind::SUPER_EXPRESSION => {
                let word = if t.kind(node) == Kind::THIS_EXPRESSION {
                    "this"
                } else {
                    "super"
                };
                if let Some(ty) = t.child(node, Kind::TYPE_REFERENCE) {
                    return format!("{word}[{}]", self.ty(ty));
                }
                match t.child(node, Kind::LABEL_QUALIFIER) {
                    Some(label) => format!("{word}{}", t.text(label).trim()),
                    None => word.into(),
                }
            }
            Kind::DOT_QUALIFIED_EXPRESSION | Kind::SAFE_ACCESS_EXPRESSION => {
                let mut parts = t.children(node);
                let (Some(left), Some(right)) = (parts.next(), parts.next_back()) else {
                    return "?".into();
                };
                match t.kind(right) {
                    Kind::REFERENCE_EXPRESSION | Kind::CALL_EXPRESSION => {
                        join(&self.value(left), &self.value(right))
                    }
                    _ => "?".into(),
                }
            }
            Kind::CALL_EXPRESSION => {
                let Some(callee) = t.expression(node) else {
                    return "?".into();
                };
                let types = t.child(node, Kind::TYPE_ARGUMENT_LIST);
                let types = types.map_or_else(String::new, |list| {
                    format!("<{}>", self.type_arguments(list))
                });
                let args = self.arguments(node).join(",");
                format!("{}{types}({args})", self.value(callee))
            }
            Kind::ARRAY_ACCESS_EXPRESSION => {
                let indices = t.child(node, Kind::INDICES);
                let count = indices.map_or(0, |list| {
                    let commas = t.children(list).filter(|&c| t.kind(c) == Kind::COMMA);
                    commas.count() + 1
                });
                format!("{}[{}]", inner(), vec!["?"; count].join(","))
            }
            Kind::PARENTHESIZED | Kind::LABELED_EXPRESSION | Kind::ANNOTATED_EXPRESSION => inner(),
            Kind::POSTFIX_EXPRESSION => inner(),
            Kind::PREFIX_EXPRESSION => {
                let operation = t.child(node, Kind::OPERATION_REFERENCE);
                let token = operation.and_then(|operation| t.children(operation).next());
                match token.and_then(|token| unary_operator(t.kind(token))) {
                    Some("not") => "as[Boolean]".into(),
                    Some("inc" | "dec") | None => inner(),
                    Some(_) if t.expression(node).is_some_and(|e| is_number(t.kind(e))) => inner(),
                    Some(name) => format!("{}.{name}()", inner()),
                }
            }
            Kind::BINARY_EXPRESSION => self.binary_value(node),
            Kind::BINARY_WITH_TYPE => {
                let ty = t.child(node, Kind::TYPE_REFERENCE);
                ty.map_or_else(|| "?".into(), |ty| format!("as[{}]", self.ty(ty)))
            }
            Kind::IS_EXPRESSION | Kind::BOOLEAN_CONSTANT => "as[Boolean]".into(),
            Kind::INTEGER_CONSTANT => format!("as[{}]", integer_type(t.text(node))),
            Kind::FLOAT_CONSTANT if t.text(node).ends_with(['f', 'F']) => "as[Float]".into(),
            Kind::FLOAT_CONSTANT => "as[Double]".into(),
            Kind::CHARACTER_CONSTANT => "as[Char]".into(),
            Kind::STRING_TEMPLATE => "as[String]".into(),
            Kind::NULL | Kind::RETURN | Kind::THROW | Kind::BREAK | Kind::CONTINUE => {
                "as[Nothing]".into()
            }
            Kind::IF if t.child(node, Kind::ELSE).is_some() => branches(&[Kind::THEN, Kind::ELSE]),
            Kind::TRY => {
                let mut values = vec![];
                for part in t.children(node) {
                    match t.kind(part) {
                        Kind::BLOCK => values.push(self.branch(part)),
                        Kind::CATCH => {
                            let body = t.child(part, Kind::BLOCK);
                            values.push(body.map_or_else(|| "?".into(), |b| self.branch(b)));
                        }
                        _ => {}
                    }
                }
                format!("when[{}]", values.join(","))
            }
            Kind::WHEN => {
                let entries = t.children(node).filter(|&e| t.kind(e) == Kind::WHEN_ENTRY);
                let values: Vec<String> = entries
                    .map(|entry| match t.after(entry, Kind::ARROW) {
                        Some(value) if t.kind(value) == Kind::BLOCK => self.branch(value),
                        Some(value) => self.value(value),
                        None => "?".into(),
                    })
                    .collect();
                if values.is_empty() {
                    return "?".into();
                }
                format!("when[{}]", values.join(","))
            }
            Kind::CALLABLE_REFERENCE_EXPRESSION => "as[fun[?]]".into(),
            Kind::LAMBDA_EXPRESSION => match self.literals.get(&node) {
                Some(scope) => format!("literal[{scope}]"),
                None => "as[fun[?]]".into(),
            },
            Kind::CLASS_LITERAL_EXPRESSION => "as[KClass]".into(),
            Kind::OBJECT_LITERAL => match self.objects.get(&node) {
                Some(name) => format!("as[{name}]"),
                None => "?".into(),
            },
            _ => "?".into(),
        }
    }

    /// Write an expression with an operator between two operands.
    ///
    /// Args:
    /// - `node`: `BINARY_EXPRESSION`.
    ///
    /// Returns:
    /// The normalized text.
    fn binary_value(&self, node: Node) -> String {
        let t = self.t;
        let mut parts = t.children(node);
        let (Some(left), Some(operation), Some(right)) = (parts.next(), parts.next(), parts.next())
        else {
            return "?".into();
        };
        let token = t.children(operation).next().unwrap_or(operation);
        match t.kind(token) {
            Kind::ELVIS => format!("when[{},{}]", self.value(left), self.value(right)),
            Kind::IDENTIFIER => format!(
                "{}.{}({})",
                self.value(left),
                identifier(t.text(token)),
                self.value(right)
            ),
            Kind::PLUS if t.kind(left) == Kind::STRING_TEMPLATE => "as[String]".into(),
            kind => match binary_operator(kind) {
                Some(name) => format!("{}.{name}({})", self.value(left), self.value(right)),
                None if assigning_operator(kind).is_some() || kind == Kind::EQ => "?".into(),
                None => "as[Boolean]".into(),
            },
        }
    }

    /// Write a list of type arguments.
    ///
    /// Args:
    /// - `node`: `TYPE_ARGUMENT_LIST`.
    ///
    /// Returns:
    /// The types separated by commas, `?` for `*` and for `in T`.
    fn type_arguments(&self, node: Node) -> String {
        let items = self.t.children(node);
        let projections = items.filter(|&item| self.t.kind(item) == Kind::TYPE_PROJECTION);
        let write = |item: Node| {
            let modifiers = self.modifiers(item);
            let ty = self
                .t
                .child(item, Kind::TYPE_REFERENCE)
                .filter(|_| !modifiers.contains(&Kind::IN_KEYWORD));
            ty.map_or_else(|| "?".into(), |ty| self.ty(ty))
        };
        projections.map(write).collect::<Vec<_>>().join(",")
    }

    /// Write a type.
    ///
    /// Args:
    /// - `node`: `TYPE_REFERENCE` or a node inside one.
    ///
    /// Returns:
    /// `Name[Argument]` without `?`; `fun[Result,Parameter]` or
    /// `fun.this[Result,Receiver,Parameter]` for a function type; `?` for `dynamic`.
    pub(super) fn ty(&self, node: Node) -> String {
        let t = self.t;
        match t.kind(node) {
            Kind::USER_TYPE => {
                let outer = t
                    .child(node, Kind::USER_TYPE)
                    .map_or_else(String::new, |outer| {
                        let outer = self.ty(outer);
                        outer.split('[').next().unwrap_or_default().to_owned()
                    });
                let name = t.child(node, Kind::REFERENCE_EXPRESSION);
                let name = name.map_or_else(String::new, |name| identifier(t.text(name)));
                let name = join(&outer, &name);
                match t.child(node, Kind::TYPE_ARGUMENT_LIST) {
                    Some(list) => format!("{name}[{}]", self.type_arguments(list)),
                    None => name,
                }
            }
            Kind::FUNCTION_TYPE => {
                let result = t.child(node, Kind::TYPE_REFERENCE);
                let mut parts = vec![result.map_or_else(|| "?".into(), |result| self.ty(result))];
                let receiver = t.child(node, Kind::FUNCTION_TYPE_RECEIVER);
                parts.extend(receiver.map(|receiver| self.ty(receiver)));
                let list = t.child(node, Kind::VALUE_PARAMETER_LIST);
                for p in list.into_iter().flat_map(|list| t.children(list)) {
                    if t.kind(p) == Kind::VALUE_PARAMETER {
                        let ty = t.child(p, Kind::TYPE_REFERENCE);
                        parts.push(ty.map_or_else(|| "?".into(), |ty| self.ty(ty)));
                    }
                }
                let base = if receiver.is_some() {
                    "fun.this"
                } else {
                    "fun"
                };
                format!("{base}[{}]", parts.join(","))
            }
            Kind::DYNAMIC_TYPE => "?".into(),
            _ => {
                let inner = t.children(node).find(|&child| {
                    matches!(
                        t.kind(child),
                        Kind::TYPE_REFERENCE
                            | Kind::USER_TYPE
                            | Kind::NULLABLE_TYPE
                            | Kind::FUNCTION_TYPE
                            | Kind::INTERSECTION_TYPE
                            | Kind::DYNAMIC_TYPE
                    )
                });
                inner.map_or_else(|| "?".into(), |inner| self.ty(inner))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Comment signs go, the text's own asterisks and indentation stay.
    #[test]
    fn documentation_loses_its_comment_signs() {
        let text = "/**\n     * Save.\n     *\n     *   - * all\n     */";
        assert_eq!(documentation(text), "Save.\n\n  - * all");
        assert_eq!(documentation("/** One line. */"), "One line.");
    }

    /// The suffix and the size of an integer constant give its type.
    #[test]
    fn integers_have_the_type_of_the_compiler() {
        for (text, ty) in [
            ("2_147_483_647", "Int"),
            ("2_147_483_648", "Long"),
            ("0x7FFFFFFF", "Int"),
            ("0XFFFFFFFF", "Long"),
            ("0b11", "Int"),
            ("1L", "Long"),
            ("0xFFFFFFFFu", "UInt"),
            ("4294967296U", "ULong"),
            ("1uL", "ULong"),
        ] {
            assert_eq!(integer_type(text), ty, "{text}");
        }
    }

    /// A name in backticks keeps its words and loses what would split an expression.
    #[test]
    fn quoted_names_have_no_structure() {
        assert_eq!(identifier("`adds (a, b) to x.y`"), "adds _a_ b_ to x_y");
        assert_eq!(identifier("plain"), "plain");
    }
}
