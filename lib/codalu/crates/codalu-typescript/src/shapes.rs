//! The object types of one file, with or without a name, and their members.
//!
//! TypeScript accepts an object wherever its members fit, so the members a type requires say
//! which objects can't have it. Units ([`crate::extract()`]) describe named types only. A type
//! checker that says where a member is declared also points into types without a name:
//!
//! ```typescript
//! function mark(row: { id: string; label: string }) { row.id }   // type literal
//! const row = { id: 1, label: "x" }                              // object literal
//! ```

use oxc_allocator::Allocator;
use oxc_ast::ast::*;
use oxc_ast_visit::{Visit, walk};
use oxc_parser::Parser;
use oxc_span::{GetSpan, SourceType};
use std::path::Path;

/// One object type: an interface, a class, a type literal or an object literal.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Shape {
    /// Byte offset of the type's name, for one that has a name.
    pub name: Option<u32>,
    /// Per member the byte offset of its name, the name, and whether every value has it.
    /// Computed names and static members are left out.
    pub members: Vec<(u32, String, bool)>,
    /// True if a value of the type may be callable: its own body has a call or construct
    /// signature, or it is an interface that extends another type. The other type is not read,
    /// so this is also true if that one has no signature. What a class inherits is ignored.
    pub callable: bool,
}

impl Shape {
    /// Name the members every value of the type has. Inherited ones are left out.
    ///
    /// Returns:
    /// The names in source order.
    pub fn required(&self) -> Vec<String> {
        self.members
            .iter()
            .filter(|(_, _, required)| *required)
            .map(|(_, name, _)| name.clone())
            .collect()
    }

    /// Record a member, unless its name is computed.
    ///
    /// Args:
    /// - `key`: The written name.
    /// - `required`: Whether every value has it.
    fn add(&mut self, key: &PropertyKey<'_>, required: bool) {
        let name = match key {
            PropertyKey::PrivateIdentifier(id) => Some(format!("#{}", id.name)),
            _ => key
                .literal_name()
                .and_then(|name| name.as_str().map(str::to_owned)),
        };
        if let Some(name) = name {
            self.members.push((key.span().start, name, required));
        }
    }

    /// Record the members of an interface or type literal.
    ///
    /// Args:
    /// - `signatures`: Its body.
    fn add_signatures(&mut self, signatures: &[TSSignature<'_>]) {
        for signature in signatures {
            match signature {
                TSSignature::TSPropertySignature(x) => self.add(&x.key, !x.optional),
                TSSignature::TSMethodSignature(x) => self.add(&x.key, !x.optional),
                TSSignature::TSCallSignatureDeclaration(_)
                | TSSignature::TSConstructSignatureDeclaration(_) => self.callable = true,
                _ => {}
            }
        }
    }
}

/// Collects [`Shape`]s while walking a program.
struct Shapes {
    /// The types found so far.
    found: Vec<Shape>,
}

impl<'a> Visit<'a> for Shapes {
    /// Record an interface, then the types inside it.
    ///
    /// Args:
    /// - `x`: The declaration.
    fn visit_ts_interface_declaration(&mut self, x: &TSInterfaceDeclaration<'a>) {
        let mut shape = Shape {
            name: Some(x.id.span.start),
            callable: !x.extends.is_empty(),
            ..Shape::default()
        };
        shape.add_signatures(&x.body.body);
        self.found.push(shape);
        walk::walk_ts_interface_declaration(self, x);
    }

    /// Record a class, then the types inside it.
    ///
    /// Args:
    /// - `x`: The class.
    fn visit_class(&mut self, x: &Class<'a>) {
        let mut shape = Shape {
            name: x.id.as_ref().map(|id| id.span.start),
            ..Shape::default()
        };
        for element in &x.body.body {
            match element {
                ClassElement::MethodDefinition(m) if !m.r#static => {
                    if m.kind == MethodDefinitionKind::Constructor {
                        for p in &m.value.params.items {
                            // `constructor(private row: Row)` declares the member `row`.
                            if (p.accessibility.is_some() || p.readonly)
                                && let Some(id) = p.pattern.get_binding_identifier()
                            {
                                shape.members.push((
                                    id.span.start,
                                    id.name.to_string(),
                                    !p.optional,
                                ));
                            }
                        }
                    } else {
                        shape.add(&m.key, !m.optional);
                    }
                }
                ClassElement::PropertyDefinition(p) if !p.r#static => {
                    shape.add(&p.key, !p.optional);
                }
                ClassElement::AccessorProperty(p) if !p.r#static => {
                    shape.add(&p.key, true);
                }
                _ => {}
            }
        }
        self.found.push(shape);
        walk::walk_class(self, x);
    }

    /// Give a type literal the name of the alias that stands for it, then record what is inside.
    ///
    /// Args:
    /// - `x`: The declaration.
    fn visit_ts_type_alias_declaration(&mut self, x: &TSTypeAliasDeclaration<'a>) {
        if let Some(parameters) = &x.type_parameters {
            self.visit_ts_type_parameter_declaration(parameters);
        }
        let before = self.found.len();
        self.visit_ts_type(&x.type_annotation);
        if matches!(x.type_annotation, TSType::TSTypeLiteral(_))
            && let Some(shape) = self.found.get_mut(before)
        {
            shape.name = Some(x.id.span.start);
        }
    }

    /// Record a type literal, then the types inside it.
    ///
    /// Args:
    /// - `x`: The literal.
    fn visit_ts_type_literal(&mut self, x: &TSTypeLiteral<'a>) {
        let mut shape = Shape::default();
        shape.add_signatures(&x.members);
        self.found.push(shape);
        walk::walk_ts_type_literal(self, x);
    }

    /// Record an object literal, then the literals inside it. What a spread adds is left out.
    ///
    /// Args:
    /// - `x`: The literal.
    fn visit_object_expression(&mut self, x: &ObjectExpression<'a>) {
        let mut shape = Shape::default();
        for property in &x.properties {
            if let ObjectPropertyKind::ObjectProperty(p) = property {
                shape.add(&p.key, true);
            }
        }
        self.found.push(shape);
        walk::walk_object_expression(self, x);
    }
}

/// List the object types of a file. Reads only the text it is given.
///
/// Args:
/// - `text`: The file's text.
/// - `path`: Its path, which picks the dialect.
///
/// Returns:
/// The types in the order they start. Empty for a file that does not parse, or with another
/// extension than TypeScript's and JavaScript's.
pub fn shapes(text: &str, path: &Path) -> Vec<Shape> {
    let Ok(source_type) = SourceType::from_path(path) else {
        return vec![];
    };
    let jsx = source_type.is_javascript() || source_type.is_jsx();
    let allocator = Allocator::default();
    let parsed = Parser::new(&allocator, text, source_type.with_jsx(jsx)).parse();
    if parsed.fatal_error {
        return vec![];
    }
    let mut shapes = Shapes { found: vec![] };
    shapes.visit_program(&parsed.program);
    shapes.found
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Every kind of object type gives its own members; optional and inherited ones are not
    /// required, and a nested type does not lend its members to the one around it. An interface
    /// that extends another type may be callable.
    #[test]
    fn a_type_requires_its_own_members_that_are_not_optional() {
        let text = r#"
            interface Row extends Base { id: string; label?: string; at(): void }
            interface Call { (x: number): string; id: string }
            type Alias = { "quoted": number; inner: { deep: string } }
            type Several = Row | { other: 1 }
            class Store { static shared = 1; #key = 2; rows?: Row[]; constructor(private db: Row, plain: Row) {} get size() { return 1 } }
            const made = { id: 1, ...rest, [computed]: 2, short };
        "#;
        let found: Vec<(bool, Vec<String>, bool)> = shapes(text, Path::new("a.ts"))
            .iter()
            .map(|s| (s.name.is_some(), s.required(), s.callable))
            .collect();
        let names = |all: &[&str]| all.iter().map(|n| (*n).to_owned()).collect::<Vec<_>>();
        assert_eq!(
            found,
            [
                (true, names(&["id", "at"]), true),
                (true, names(&["id"]), true),
                (true, names(&["quoted", "inner"]), false),
                (false, names(&["deep"]), false),
                (false, names(&["other"]), false),
                (true, names(&["#key", "db", "size"]), false),
                (false, names(&["id", "short"]), false),
            ]
        );
    }

    /// An alias names its own body, not a type literal in a constraint or default of its type
    /// parameters. An alias whose body is no type literal names none.
    #[test]
    fn an_alias_names_its_body_and_not_a_literal_in_its_type_parameters() {
        let text = r#"
            type Box<T extends { a: string }> = { b: T; inner: { deep: T } }
            type Call<T = { c: string }> = { (x: T): void; d: T }
            type Other<T = { e: string }> = T | { f: T }
        "#;
        let found: Vec<(Option<&str>, Vec<String>, bool)> = shapes(text, Path::new("a.ts"))
            .iter()
            .map(|s| {
                let name = s.name.map(|at| &text[at as usize..]);
                let name = name.and_then(|rest| rest.split('<').next());
                (name, s.required(), s.callable)
            })
            .collect();
        let names = |all: &[&str]| all.iter().map(|n| (*n).to_owned()).collect::<Vec<_>>();
        assert_eq!(
            found,
            [
                (None, names(&["a"]), false),
                (Some("Box"), names(&["b", "inner"]), false),
                (None, names(&["deep"]), false),
                (None, names(&["c"]), false),
                (Some("Call"), names(&["d"]), true),
                (None, names(&["e"]), false),
                (None, names(&["f"]), false),
            ]
        );
    }
}
