//! Write names, types and expressions in the form that the lookups of `codalu-core` read.

use super::Walk;
use crate::library;
use codalu_core::join;
use codalu_tree::{Node, field, named, of_kind};

/// Longest normalized expression in bytes. A longer one counts as unknown.
const MAX_VALUE: usize = 4_000;

/// Remove the comment signs from a documentation comment.
///
/// Args:
/// - `text`: Lines that begin with `///`, or a comment from `/**` to `*/`.
///
/// Returns:
/// Its lines without the signs, trimmed as a whole. The XML tags stay.
pub(super) fn documentation(text: &str) -> String {
    let sign = if text.starts_with("///") { "///" } else { "*" };
    let inner = text.trim_start_matches("/**").trim_end_matches("*/");
    let lines = inner.lines().map(|line| {
        let line = line.trim();
        let line = line.strip_prefix(sign).unwrap_or(line);
        line.strip_prefix(' ').unwrap_or(line)
    });
    lines.collect::<Vec<_>>().join("\n").trim().to_owned()
}

/// Cut the type arguments off a type.
///
/// Args:
/// - `ty`: Normalized type.
///
/// Returns:
/// The name before the first bracket.
pub(super) fn class_name(ty: &str) -> &str {
    ty.split('[').next().unwrap_or(ty)
}

/// Count the type arguments of a type.
///
/// Args:
/// - `ty`: Normalized type.
///
/// Returns:
/// The number of arguments between its brackets.
pub(super) fn type_arguments(ty: &str) -> usize {
    let Some((_, list)) = ty.split_once('[').filter(|(_, list)| *list != "]") else {
        return 0;
    };
    let mut depth = 0;
    let commas = list.chars().filter(|c| {
        depth += match c {
            '[' => 1,
            ']' => -1,
            _ => 0,
        };
        *c == ',' && depth == 0
    });
    commas.count() + 1
}

/// Name the method of an operator as the compiler does.
///
/// Args:
/// - `sign`: The operator.
/// - `operands`: Number of its operands.
///
/// Returns:
/// Such as `op_Addition`, or `None` for one that no type can define.
pub(super) fn operator(sign: &str, operands: usize) -> Option<&'static str> {
    Some(match (sign, operands) {
        ("+", 1) => "op_UnaryPlus",
        ("-", 1) => "op_UnaryNegation",
        ("!", _) => "op_LogicalNot",
        ("~", _) => "op_OnesComplement",
        ("++", _) => "op_Increment",
        ("--", _) => "op_Decrement",
        ("+" | "+=", _) => "op_Addition",
        ("-" | "-=", _) => "op_Subtraction",
        ("*" | "*=", _) => "op_Multiply",
        ("/" | "/=", _) => "op_Division",
        ("%" | "%=", _) => "op_Modulus",
        ("&" | "&=", _) => "op_BitwiseAnd",
        ("|" | "|=", _) => "op_BitwiseOr",
        ("^" | "^=", _) => "op_ExclusiveOr",
        ("<<" | "<<=", _) => "op_LeftShift",
        (">>" | ">>=", _) => "op_RightShift",
        (">>>" | ">>>=", _) => "op_UnsignedRightShift",
        ("==", _) => "op_Equality",
        ("!=", _) => "op_Inequality",
        ("<", _) => "op_LessThan",
        (">", _) => "op_GreaterThan",
        ("<=", _) => "op_LessThanOrEqual",
        (">=", _) => "op_GreaterThanOrEqual",
        ("true", _) => "op_True",
        ("false", _) => "op_False",
        _ => return None,
    })
}

/// Check whether an expression is a constant of the language, on which no operator of a project
/// type works.
///
/// Args:
/// - `node`: The expression.
///
/// Returns:
/// True for literals, `null` aside.
pub(super) fn is_constant(node: Node) -> bool {
    node.kind().ends_with("_literal") && node.kind() != "null_literal"
        || node.kind() == "interpolated_string_expression"
}

impl<'t> Walk<'t> {
    /// Read the source of a node.
    ///
    /// Args:
    /// - `node`: The node.
    ///
    /// Returns:
    /// Its text. A name loses the `@` before it.
    pub(super) fn text(&self, node: Node) -> &'t str {
        let text = &self.source[node.byte_range()];
        text.strip_prefix('@')
            .filter(|_| node.kind() == "identifier")
            .unwrap_or(text)
    }

    /// Read the operator of an expression.
    ///
    /// Args:
    /// - `node`: The expression.
    ///
    /// Returns:
    /// The sign, from the grammar's field or as the first token that is no name.
    pub(super) fn sign(&self, node: Node<'t>) -> &'t str {
        if let Some(sign) = field(node, "operator") {
            return self.text(sign);
        }
        let mut cursor = node.walk();
        let mut signs = node.children(&mut cursor).filter(|child| !child.is_named());
        signs.next().map_or("", |sign| self.text(sign))
    }

    /// Write a type.
    ///
    /// Args:
    /// - `node`: Any type node, or a name that stands for a type.
    ///
    /// Returns:
    /// `Name[Argument]`, `Item[]` for an array, `tuple[A,B]`, `Nullable[int]` for `int?`, the type
    /// itself for `T?` where `T` is not known to be a value type, `var` where the source names none, and `?` for `dynamic` and pointers.
    pub(super) fn ty(&self, node: Node<'t>) -> String {
        let part = |name: &str| field(node, name).map_or_else(|| "?".into(), |ty| self.ty(ty));
        match node.kind() {
            "implicit_type" => "var".into(),
            "nullable_type" => match part("type") {
                ty if library::is_value_type(&ty) => format!("Nullable[{ty}]"),
                ty => ty,
            },
            "ref_type" | "scoped_type" => part("type"),
            "array_type" => part("type") + "[]",
            "tuple_type" => {
                let parts: Vec<String> = named(node)
                    .map(|item| field(item, "type").map_or_else(|| "?".into(), |ty| self.ty(ty)))
                    .collect();
                format!("tuple[{}]", parts.join(","))
            }
            "pointer_type" | "function_pointer_type" => "?".into(),
            "generic_name" => {
                let name = of_kind(node, "identifier").next();
                let name = name.map_or("?", |name| self.text(name));
                let list = of_kind(node, "type_argument_list").next();
                let arguments: Vec<String> = list
                    .into_iter()
                    .flat_map(named)
                    .map(|ty| self.ty(ty))
                    .collect();
                if arguments.is_empty() {
                    // `typeof(Cache<,>)`.
                    let commas = list.map_or(0, |list| self.text(list).matches(',').count());
                    return format!("{name}[{}]", vec!["?"; commas + 1].join(","));
                }
                format!("{name}[{}]", arguments.join(","))
            }
            "qualified_name" => {
                let outer = part("qualifier");
                join(class_name(&outer), &part("name"))
            }
            "alias_qualified_name" => match field(node, "alias").map(|alias| self.text(alias)) {
                Some("global") | None => part("name"),
                Some(alias) => join(alias, &part("name")),
            },
            "member_access_expression" => {
                let outer = part("expression");
                join(class_name(&outer), &part("name"))
            }
            _ => match self.text(node) {
                "dynamic" => "?".into(),
                name => name.to_owned(),
            },
        }
    }

    /// Write the arguments of a call.
    ///
    /// Args:
    /// - `list`: `argument_list` or `bracketed_argument_list`, if the call has one.
    ///
    /// Returns:
    /// One text for each: `value` or `name=value`.
    pub(super) fn arguments(&self, list: Option<Node<'t>>) -> Vec<String> {
        if list.is_some_and(|list| self.has_branches(list)) {
            return vec!["*?".into()];
        }
        let nodes = list.into_iter().flat_map(|list| of_kind(list, "argument"));
        nodes
            .map(|argument| {
                let value = self.value_of(argument);
                match field(argument, "name") {
                    Some(name) => format!("{}={value}", self.text(name)),
                    None => value,
                }
            })
            .collect()
    }

    /// Find the expression in a node that wraps one.
    ///
    /// Args:
    /// - `node`: An argument, a declarator, a clause and such.
    ///
    /// Returns:
    /// Its last child that is no name of the node itself.
    pub(super) fn expression(&self, node: Node<'t>) -> Option<Node<'t>> {
        let name = field(node, "name").map(|name| name.id());
        named(node)
            .filter(|child| Some(child.id()) != name)
            .last()
            .filter(|child| child.kind() != "bracketed_argument_list")
    }

    /// Write the expression in a node that wraps one.
    ///
    /// Args:
    /// - `node`: As for [`Walk::expression`].
    ///
    /// Returns:
    /// The normalized value, `?` without one.
    pub(super) fn value_of(&self, node: Node<'t>) -> String {
        let inner = self.expression(node);
        inner.map_or_else(|| "?".into(), |inner| self.value(inner))
    }

    /// Find the value that `?.Name` is a member of.
    ///
    /// Args:
    /// - `node`: `member_binding_expression` or `element_binding_expression`.
    ///
    /// Returns:
    /// The expression before the nearest `?` that this node stands behind.
    pub(super) fn bound_to(&self, node: Node<'t>) -> Option<Node<'t>> {
        let mut at = node;
        while let Some(outer) = at.parent() {
            if outer.kind() == "conditional_access_expression" {
                let condition = field(outer, "condition")?;
                if condition.id() != at.id() {
                    return Some(condition);
                }
            }
            at = outer;
        }
        None
    }

    /// Write an expression for lookup.
    ///
    /// Args:
    /// - `node`: The expression.
    ///
    /// Returns:
    /// Names, member accesses and calls as written, without `?` and `!`. `base` becomes `super`.
    /// A new object, a constant, a cast or a comparison becomes `as[Type]`, an expression with
    /// branches `when[a,b]`, and `await x` becomes `x#await`. An arithmetic operator becomes a call
    /// of its method, `x[i]` becomes `x[?]`, a visited lambda `literal[scope]`, and an assignment
    /// its right side. An expression without such a form, or one whose text is longer than
    /// `MAX_VALUE`, is `?`.
    pub(super) fn value(&self, node: Node<'t>) -> String {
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
    fn whole_value(&self, node: Node<'t>) -> String {
        let of = |name: &str| field(node, name).map_or_else(|| "?".into(), |n| self.value(n));
        let typed = |ty: Option<Node<'t>>| {
            ty.map_or_else(|| "?".into(), |ty| format!("as[{}]", self.ty(ty)))
        };
        match node.kind() {
            "identifier" => self.text(node).to_owned(),
            "this" => "this".into(),
            "base" => "super".into(),
            "generic_name" => {
                let ty = self.ty(node);
                match ty.split_once('[') {
                    Some((name, arguments)) => {
                        format!(
                            "{name}<{}>",
                            arguments.strip_suffix(']').unwrap_or(arguments)
                        )
                    }
                    None => ty,
                }
            }
            "predefined_type" => format!("as[{}]", self.text(node)),
            "alias_qualified_name" | "qualified_name" => class_name(&self.ty(node)).to_owned(),
            "member_access_expression" => {
                let object = field(node, "expression");
                // `Cache<int>.Shared` names a type.
                let object = match object {
                    Some(ty) if ty.kind() == "generic_name" => class_name(&self.ty(ty)).to_owned(),
                    Some(object) => self.value(object),
                    None => "?".into(),
                };
                join(&object, &of("name"))
            }
            "member_binding_expression" => {
                let object = self.bound_to(node);
                let object = object.map_or_else(|| "?".into(), |object| self.value(object));
                join(&object, &of("name"))
            }
            "conditional_access_expression" => {
                let condition = field(node, "condition").map(|condition| condition.id());
                let rest = named(node).find(|part| Some(part.id()) != condition);
                // A number behind `?.` can be null, everything else is what it is.
                rest.map_or_else(
                    || "?".into(),
                    |rest| format!("when[{},as[Nullable[?]]]", self.value(rest)),
                )
            }
            "invocation_expression" => {
                let args = self.arguments(field(node, "arguments")).join(",");
                match of("function").as_str() {
                    "nameof" => "as[string]".into(),
                    function => format!("{function}({args})"),
                }
            }
            "object_creation_expression" => typed(field(node, "type")),
            "implicit_object_creation_expression" => match self.created.get(&node.id()) {
                Some(ty) if ty.ends_with(".new") => ty.trim_end_matches(".new").to_owned(),
                Some(ty) => format!("as[{ty}]"),
                None => "?".into(),
            },
            "array_creation_expression" => typed(field(node, "type")),
            "element_access_expression" => format!("{}[?]", of("expression")),
            "element_binding_expression" => {
                let object = self.bound_to(node);
                let object = object.map_or_else(|| "?".into(), |object| self.value(object));
                format!("{object}[?]")
            }
            "parenthesized_expression"
            | "checked_expression"
            | "ref_expression"
            | "postfix_unary_expression" => self.value_of(node),
            "await_expression" => format!("{}#await", self.value_of(node)),
            "assignment_expression" => of("right"),
            "cast_expression" => typed(field(node, "type")),
            "as_expression" => typed(field(node, "right")),
            "with_expression" => {
                let first = named(node).next();
                first.map_or_else(|| "?".into(), |first| self.value(first))
            }
            "conditional_expression" => {
                format!("when[{},{}]", of("consequence"), of("alternative"))
            }
            "switch_expression" => {
                let arms = of_kind(node, "switch_expression_arm");
                let values: Vec<String> = arms.map(|arm| self.value_of(arm)).collect();
                format!("when[{}]", values.join(","))
            }
            "throw_expression" | "null_literal" => "as[Nothing]".into(),
            "lambda_expression" | "anonymous_method_expression" => {
                match self.literals.get(&node.id()) {
                    Some(scope) => format!("literal[{scope}]"),
                    None => "as[fun[?]]".into(),
                }
            }
            "prefix_unary_expression" | "unary_expression" => match self.sign(node) {
                "!" => "as[bool]".into(),
                "&" | "*" => "?".into(),
                // `-x` is an `int` for a `byte`, and for a project type what its operator says.
                sign @ ("-" | "+" | "~") if !self.expression(node).is_some_and(is_constant) => {
                    match operator(sign, 1) {
                        Some(name) => format!("{0}.{name}({0})", self.value_of(node)),
                        None => "?".into(),
                    }
                }
                _ => self.value_of(node),
            },
            "binary_expression" => match self.sign(node) {
                "??" => format!("when[{}#value,{}]", of("left"), of("right")),
                "&&" | "||" | "==" | "!=" | "<" | ">" | "<=" | ">=" => "as[bool]".into(),
                "+" if self.is_text(node) => "as[string]".into(),
                sign => match operator(sign, 2) {
                    Some(name) => {
                        let (left, right) = (of("left"), of("right"));
                        format!("when[{left}.{name}({left},{right}),{left}]")
                    }
                    None => "?".into(),
                },
            },
            "is_expression" | "is_pattern_expression" | "boolean_literal" => "as[bool]".into(),
            "string_literal" | "raw_string_literal" | "verbatim_string_literal"
                if self.text(node).ends_with("u8") =>
            {
                "?".into()
            }
            "string_literal"
            | "verbatim_string_literal"
            | "raw_string_literal"
            | "interpolated_string_expression" => "as[string]".into(),
            "character_literal" => "as[char]".into(),
            "integer_literal" => {
                let text = self.text(node).to_ascii_lowercase();
                let hex = text.starts_with("0x");
                let ty = match (
                    text.contains('u'),
                    text.ends_with(['l']) || text.contains("lu"),
                ) {
                    (true, true) => "ulong",
                    (true, false) => "uint",
                    (false, true) => "long",
                    // A number that is too big for an `int` has another type.
                    _ if hex && text.len() > 9 || text.len() > 9 => return "?".into(),
                    _ => "int",
                };
                format!("as[{ty}]")
            }
            "real_literal" => match self.text(node).to_ascii_lowercase() {
                text if text.ends_with('f') => "as[float]".into(),
                text if text.ends_with('m') => "as[decimal]".into(),
                _ => "as[double]".into(),
            },
            "typeof_expression" => "as[System.Type]".into(),
            "sizeof_expression" => "as[int]".into(),
            "default_expression" => typed(field(node, "type")),
            "declaration_expression" => match typed(field(node, "type")).as_str() {
                "as[var]" => "?".into(),
                ty => ty.to_owned(),
            },
            _ => "?".into(),
        }
    }

    /// Check whether a sum has a string literal in it, which makes it a string.
    ///
    /// Args:
    /// - `node`: The expression.
    ///
    /// Returns:
    /// True for a string literal and for a sum with one.
    fn is_text(&self, node: Node<'t>) -> bool {
        let is_literal = |node: Node| {
            node.kind().contains("string_literal")
                || node.kind() == "interpolated_string_expression"
        };
        let mut at = node;
        loop {
            if at.kind() != "binary_expression" {
                return is_literal(at);
            }
            let is_sum = self.sign(at) == "+";
            let right = field(at, "right").is_some_and(is_literal);
            match field(at, "left") {
                Some(left) if is_sum && !right => at = left,
                _ => return is_sum && right,
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Both kinds of documentation comments lose their signs and keep their tags.
    #[test]
    fn documentation_loses_its_comment_signs() {
        assert_eq!(
            documentation("/// <summary>\n    /// Saves.\n    /// </summary>"),
            "<summary>\nSaves.\n</summary>"
        );
        assert_eq!(documentation("/** Saves. */"), "Saves.");
    }
}
