//! Write names, types and expressions in the form that the lookups of `codalu-core` read.

use super::Walk;
use crate::library;
use codalu_core::join;
use codalu_tree::{Node, field, named};

/// Longest normalized expression in bytes. A longer one counts as unknown.
const MAX_VALUE: usize = 4_000;

/// Remove the comment signs from a documentation comment.
///
/// Args:
/// - `text`: Comment from `/**` to `*/`, or lines that begin with `///`.
///
/// Returns:
/// Its lines without the signs, trimmed as a whole.
pub(super) fn documentation(text: &str) -> String {
    let markdown = text.starts_with("///");
    let inner = text.trim_start_matches("/**").trim_end_matches("*/");
    let sign = if markdown { "///" } else { "*" };
    // An ordinary comment can stand between the `///` lines and the declaration.
    let own = |line: &&str| !markdown || line.trim_start().starts_with(sign);
    let lines = inner.lines().filter(own).map(|line| {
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

/// Check whether an expression is a number as written, without a sign.
///
/// Args:
/// - `node`: The expression, if there is one.
///
/// Returns:
/// True for integer and floating point literals, false for a character.
fn is_number(node: Option<Node<'_>>) -> bool {
    node.is_some_and(|node| {
        node.kind().ends_with("integer_literal") || node.kind().ends_with("floating_point_literal")
    })
}

impl<'t> Walk<'t> {
    /// Read the source of a node.
    ///
    /// Args:
    /// - `node`: The node.
    ///
    /// Returns:
    /// Its text.
    pub(super) fn text(&self, node: Node) -> &'t str {
        &self.source[node.byte_range()]
    }

    /// Read a dotted name without the spaces and comments that can be inside it.
    ///
    /// Args:
    /// - `node`: `identifier`, `scoped_identifier` or `field_access` of names.
    ///
    /// Returns:
    /// The name.
    pub(super) fn path(&self, node: Node<'t>) -> String {
        if node.child_count() == 0 {
            return self.text(node).to_owned();
        }
        let parts = named(node).map(|part| self.path(part));
        parts.collect::<Vec<_>>().join(".")
    }

    /// Write a type.
    ///
    /// Args:
    /// - `node`: Any type node, or a wildcard.
    ///
    /// Returns:
    /// `Name[Argument]`, `Item[]` for an array, and `?` for what
    /// nothing is known of.
    pub(super) fn ty(&self, node: Node<'t>) -> String {
        match node.kind() {
            "array_type" => {
                let item = field(node, "element").map_or_else(|| "?".into(), |item| self.ty(item));
                self.array(item, field(node, "dimensions"))
            }
            "annotated_type" => named(node)
                .last()
                .map_or_else(|| "?".into(), |inner| self.ty(inner)),
            "scoped_type_identifier" => {
                let parts = named(node).filter(|part| !part.kind().ends_with("annotation"));
                let parts: Vec<String> = parts
                    .map(|part| class_name(&self.ty(part)).to_owned())
                    .collect();
                parts.join(".")
            }
            "generic_type" => {
                let mut parts = named(node);
                let name = parts.next().map_or_else(String::new, |name| self.ty(name));
                let Some(list) = parts.next() else {
                    return name;
                };
                let function = library::function_type(name.rsplit('.').next().unwrap_or(&name));
                let arguments: Vec<String> = named(list)
                    .map(|argument| self.type_argument(argument, function.is_some()))
                    .collect();
                if arguments.is_empty() {
                    return name;
                }
                format!("{name}[{}]", arguments.join(","))
            }
            _ => match self.text(node) {
                "Object" => "java.lang.Object".into(),
                name => name.to_owned(),
            },
        }
    }

    /// Write a type argument.
    ///
    /// Args:
    /// - `node`: A type or a `wildcard`.
    /// - `function`: True for an argument of an interface that a lambda can be the body of. What
    ///   a `Consumer<? super Store>` gets is always a `Store`. A list with that argument can
    ///   hold anything.
    ///
    /// Returns:
    /// The type; for a wildcard its bound, or `?`.
    fn type_argument(&self, node: Node<'t>, function: bool) -> String {
        if node.kind() != "wildcard" {
            return self.ty(node);
        }
        let is_lower = named(node).any(|part| part.kind() == "super");
        let bound = named(node).find(|part| {
            part.kind() != "super" && part.is_named() && !part.kind().ends_with("annotation")
        });
        match bound {
            Some(bound) if !is_lower || function => self.ty(bound),
            _ => "?".into(),
        }
    }

    /// Write the type of an array.
    ///
    /// Args:
    /// - `item`: Normalized type before the brackets.
    /// - `dimensions`: The brackets, if there are any.
    ///
    /// Returns:
    /// The type with as many `[]` behind it.
    pub(super) fn array(&self, item: String, dimensions: Option<Node<'t>>) -> String {
        let count = dimensions.map_or(0, |node| {
            let mut cursor = node.walk();
            let signs = node.children(&mut cursor).filter(|sign| sign.kind() == "[");
            signs.count()
        });
        item + &"[]".repeat(count)
    }

    /// Write the arguments of a call.
    ///
    /// Args:
    /// - `list`: `argument_list`, if the call has one.
    ///
    /// Returns:
    /// One normalized expression for each.
    pub(super) fn arguments(&self, list: Option<Node<'t>>) -> Vec<String> {
        let nodes = list.into_iter().flat_map(named);
        nodes.map(|argument| self.value(argument)).collect()
    }

    /// Write what a member is called on or read from.
    ///
    /// Args:
    /// - `node`: `method_invocation` or `field_access`.
    ///
    /// Returns:
    /// The normalized value; `super[Base]` for `Base.super`, `super@Outer` if `Outer` is a class
    /// around the place. Empty for a bare call.
    pub(super) fn object(&self, node: Node<'t>) -> String {
        let Some(object) = field(node, "object") else {
            return String::new();
        };
        let inherited = named(node).any(|part| part.kind() == "super" && part.id() != object.id());
        if !inherited {
            return self.value(object);
        }
        let name = self.path(object);
        let mut around = node.parent();
        while let Some(outer) = around {
            if outer.kind().ends_with("_declaration")
                && field(outer, "body").is_some_and(|body| body.kind().ends_with("_body"))
                && field(outer, "name").is_some_and(|own| self.text(own) == name)
            {
                return format!("super@{name}");
            }
            around = outer.parent();
        }
        format!("super[{name}]")
    }

    /// Write an expression for lookup.
    ///
    /// Args:
    /// - `node`: The expression.
    ///
    /// Returns:
    /// Names, member accesses and calls as written. The type of a string or class literal has its
    /// package, because a project can have a `Class` of its own. A new object, a constant, a cast,
    /// a comparison or a method reference becomes `as[Type]`, and an expression with branches
    /// `when[a,b]`. Arithmetic with two operands becomes a `when` of `int`, `long`, `float` and
    /// `double`, for `+` also of a string. `&`, `|`, `^`, `~` and a sign become a call such as
    /// `a.&(b)`, whose result [`library::call`] knows; the sign of a number is left out. A lambda
    /// with a scope becomes `literal[scope]`, an array item `array[?]`, and an assignment its
    /// right side. An expression without a rule, or one that gets too long, is `?`.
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
        let first = || {
            let first = named(node).next();
            first.map_or_else(|| "?".into(), |inner| self.value(inner))
        };
        let typed = |ty: Option<Node<'t>>| {
            ty.map_or_else(|| "?".into(), |ty| format!("as[{}]", self.ty(ty)))
        };
        match node.kind() {
            "identifier" | "this" | "super" => self.text(node).to_owned(),
            "field_access" => {
                let object = self.object(node);
                let name = field(node, "field").map_or("?", |name| self.text(name));
                if name == "this" {
                    // `Outer.this`
                    let class = object.rsplit('.').next().unwrap_or(&object);
                    return format!("this@{class}");
                }
                join(&object, name)
            }
            "method_invocation" => {
                let name = field(node, "name").map_or("?", |name| self.text(name));
                let types = field(node, "type_arguments").map_or_else(String::new, |list| {
                    let types: Vec<String> = named(list).map(|ty| self.ty(ty)).collect();
                    format!("<{}>", types.join(","))
                });
                let args = self.arguments(field(node, "arguments")).join(",");
                format!("{}{types}({args})", join(&self.object(node), name))
            }
            "object_creation_expression" => match self.classes.get(&node.id()) {
                Some(class) => format!("as[{class}]"),
                None => typed(field(node, "type")),
            },
            "array_creation_expression" => {
                let item = field(node, "type").map_or_else(|| "?".into(), |ty| self.ty(ty));
                let mut cursor = node.walk();
                let sizes = node.children_by_field_name("dimensions", &mut cursor);
                let ty = sizes.fold(item, |ty, size| match size.kind() {
                    "dimensions_expr" => ty + "[]",
                    _ => self.array(ty, Some(size)),
                });
                format!("as[{ty}]")
            }
            "array_access" => format!("{}[?]", of("array")),
            "parenthesized_expression" | "update_expression" => first(),
            "assignment_expression" => of("right"),
            "cast_expression" => typed(field(node, "type")),
            "ternary_expression" => format!("when[{},{}]", of("consequence"), of("alternative")),
            "switch_expression" => self.switch_value(node),
            "lambda_expression" => match self.literals.get(&node.id()) {
                Some(scope) => format!("literal[{scope}]"),
                None => "as[fun[?]]".into(),
            },
            "method_reference" => "as[fun[?]]".into(),
            "unary_expression" => match field(node, "operator").map(|sign| self.text(sign)) {
                Some("!") => "as[boolean]".into(),
                Some(sign) if !is_number(field(node, "operand")) => {
                    format!("{}.{sign}()", of("operand"))
                }
                _ => of("operand"),
            },
            "binary_expression" => match field(node, "operator").map(|sign| self.text(sign)) {
                Some("+") if self.is_text(node) => "as[java.lang.String]".into(),
                Some("+") => {
                    "when[as[java.lang.String],as[int],as[long],as[float],as[double]]".into()
                }
                Some("-" | "*" | "/" | "%" | "<<" | ">>" | ">>>") => {
                    "when[as[int],as[long],as[float],as[double]]".into()
                }
                Some(sign @ ("&" | "|" | "^")) => {
                    format!("{}.{sign}({})", of("left"), of("right"))
                }
                _ => "as[boolean]".into(),
            },
            "instanceof_expression" | "true" | "false" => "as[boolean]".into(),
            "string_literal" => "as[java.lang.String]".into(),
            "character_literal" => "as[char]".into(),
            "null_literal" => "as[Nothing]".into(),
            "decimal_floating_point_literal" | "hex_floating_point_literal" => {
                let is_float = self.text(node).ends_with(['f', 'F']);
                if is_float { "as[float]" } else { "as[double]" }.into()
            }
            kind if kind.ends_with("integer_literal") => {
                let is_long = self.text(node).ends_with(['l', 'L']);
                if is_long { "as[long]" } else { "as[int]" }.into()
            }
            "class_literal" => {
                let ty = named(node)
                    .next()
                    .map_or_else(|| "?".into(), |ty| self.ty(ty));
                format!("as[java.lang.Class[{ty}]]")
            }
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
        let mut at = node;
        loop {
            if at.kind() != "binary_expression" {
                return at.kind() == "string_literal";
            }
            let is_sum = field(at, "operator").is_some_and(|sign| self.text(sign) == "+");
            let right = field(at, "right").is_some_and(|right| right.kind() == "string_literal");
            match field(at, "left") {
                Some(left) if is_sum && !right => at = left,
                _ => return is_sum && right,
            }
        }
    }

    /// Write the value of a `switch` that is used as an expression.
    ///
    /// Args:
    /// - `node`: `switch_expression`.
    ///
    /// Returns:
    /// The values of its rules, `?` for one with a block or for the older form with `yield`.
    fn switch_value(&self, node: Node<'t>) -> String {
        let rules = field(node, "body").into_iter().flat_map(named);
        let values: Vec<String> = rules
            .map(|rule| match named(rule).last() {
                Some(result) if result.kind() == "expression_statement" => named(result)
                    .next()
                    .map_or_else(|| "?".into(), |value| self.value(value)),
                Some(result) if result.kind() == "throw_statement" => "as[Nothing]".into(),
                _ => "?".into(),
            })
            .collect();
        format!("when[{}]", values.join(","))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Both kinds of documentation comments lose their signs.
    #[test]
    fn documentation_loses_its_comment_signs() {
        assert_eq!(
            documentation("/**\n     * Saves.\n     *\n     * @return id\n     */"),
            "Saves.\n\n@return id"
        );
        assert_eq!(
            documentation("/// Saves.\n    /// Twice."),
            "Saves.\nTwice."
        );
    }
}
