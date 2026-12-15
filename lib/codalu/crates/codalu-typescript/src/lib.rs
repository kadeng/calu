//! The TypeScript and JavaScript adapter of codalu.
//!
//! So far it parses only: [`check`] reports the syntax problems of one file and the
//! definitions the parser found. It serves the parser check of the command line
//! (`codalu parse-check`), which measures the parser on real code before the adapter is
//! built on it.

use std::path::Path;

use oxc_allocator::Allocator;
use oxc_ast::ast::{
    Declaration, ExportDefaultDeclarationKind, Statement, TSModuleBlock, TSNamespaceDeclarationBody,
};
use oxc_parser::Parser;
use oxc_span::SourceType;

/// One syntax problem in a file.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Problem {
    /// The byte offset of the problem in the text, if the parser gave one.
    pub offset: Option<u32>,
    /// The parser's message.
    pub message: String,
}

/// What [`check`] found in one file.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Checked {
    /// Syntax errors. Empty for a file with valid syntax.
    pub problems: Vec<Problem>,
    /// True if the parser gave up and returned an empty tree.
    pub fatal: bool,
    /// The names of the functions, classes, interfaces, type aliases and enums that are
    /// declared as statements, at the top level and inside namespaces, in the order of the
    /// text. The list is filled for a file with syntax errors too.
    pub definitions: Vec<String>,
}

/// Says whether the extension of a path is one that [`check`] parses.
///
/// Args:
///     path: The path of a file.
///
/// Returns:
///     True for the extensions of TypeScript and JavaScript that the parser knows.
pub fn handles(path: &Path) -> bool {
    SourceType::from_path(path).is_ok()
}

/// Parses one TypeScript or JavaScript file and reports its syntax problems and definitions.
///
/// The extension of `path` selects the dialect: `.ts`, `.tsx`, `.d.ts`, `.mts`, `.cts`,
/// `.js`, `.jsx`, `.mjs`, `.cjs`. A JavaScript file is parsed with JSX on whatever its
/// extension is, because packages ship JSX in `.js` files. Checks that the parser leaves to
/// semantic analysis are not made, so some invalid files have no problems here.
///
/// Args:
///     source: The text of the file.
///     path: The path of the file; only its extension is read.
///
/// Returns:
///     The problems and definitions, or `None` if the extension is not known.
pub fn check(source: &str, path: &Path) -> Option<Checked> {
    let mut source_type = SourceType::from_path(path).ok()?;
    if source_type.is_javascript() {
        source_type = source_type.with_jsx(true);
    }
    let allocator = Allocator::default();
    let parsed = Parser::new(&allocator, source, source_type).parse();

    let problems = parsed
        .diagnostics
        .errors()
        .map(|diagnostic| Problem {
            offset: diagnostic.labels.first().map(|label| label.offset()),
            message: diagnostic.message.to_string(),
        })
        .collect();

    let mut definitions = Vec::new();
    for statement in &parsed.program.body {
        collect_statement(statement, &mut definitions);
    }
    Some(Checked {
        problems,
        fatal: parsed.fatal_error,
        definitions,
    })
}

/// Adds the names that one statement declares to `out`.
///
/// Args:
///     statement: A statement at the top level or inside a namespace.
///     out: The list of names; the names of this statement are appended.
fn collect_statement(statement: &Statement<'_>, out: &mut Vec<String>) {
    match statement {
        Statement::ExportDeclaration(export) => collect_declaration(&export.declaration, out),
        Statement::ExportDefaultDeclaration(export) => match &export.declaration {
            ExportDefaultDeclarationKind::FunctionDeclaration(function) => {
                out.push(
                    function
                        .id
                        .as_ref()
                        .map_or("default", |id| id.name.as_str())
                        .to_owned(),
                );
            }
            ExportDefaultDeclarationKind::ClassDeclaration(class) => {
                out.push(
                    class
                        .id
                        .as_ref()
                        .map_or("default", |id| id.name.as_str())
                        .to_owned(),
                );
            }
            ExportDefaultDeclarationKind::TSInterfaceDeclaration(interface) => {
                out.push(interface.id.name.to_string());
            }
            _ => {}
        },
        other => {
            if let Some(declaration) = other.as_declaration() {
                collect_declaration(declaration, out);
            }
        }
    }
}

/// Adds the names that one declaration declares to `out`.
///
/// A namespace and a `declare module "name"` add their own name and the names declared
/// inside them. `declare global` adds the names declared inside it. A variable declaration
/// adds nothing.
///
/// Args:
///     declaration: The declaration.
///     out: The list of names; the names of this declaration are appended.
fn collect_declaration(declaration: &Declaration<'_>, out: &mut Vec<String>) {
    match declaration {
        Declaration::FunctionDeclaration(function) => {
            if let Some(id) = &function.id {
                out.push(id.name.to_string());
            }
        }
        Declaration::ClassDeclaration(class) => {
            if let Some(id) = &class.id {
                out.push(id.name.to_string());
            }
        }
        Declaration::TSInterfaceDeclaration(interface) => out.push(interface.id.name.to_string()),
        Declaration::TSTypeAliasDeclaration(alias) => out.push(alias.id.name.to_string()),
        Declaration::TSEnumDeclaration(declared) => out.push(declared.id.name.to_string()),
        Declaration::TSNamespaceDeclaration(namespace) => {
            out.push(namespace.id.name.to_string());
            let mut body = &namespace.body;
            loop {
                match body {
                    TSNamespaceDeclarationBody::TSNamespaceDeclaration(inner) => {
                        out.push(inner.id.name.to_string());
                        body = &inner.body;
                    }
                    TSNamespaceDeclarationBody::TSModuleBlock(block) => {
                        collect_block(block, out);
                        break;
                    }
                }
            }
        }
        Declaration::TSExternalModuleDeclaration(module) => {
            // A module name with a lone surrogate is no valid text; it is listed as empty.
            out.push(module.id.value.as_str().unwrap_or("").to_owned());
            if let Some(block) = &module.body {
                collect_block(block, out);
            }
        }
        Declaration::TSGlobalDeclaration(global) => collect_block(&global.body, out),
        _ => {}
    }
}

/// Adds the names that the statements of a namespace body declare to `out`.
///
/// Args:
///     block: The body of a namespace, of a module declaration or of `declare global`.
///     out: The list of names; the names of the block are appended.
fn collect_block(block: &TSModuleBlock<'_>, out: &mut Vec<String>) {
    for statement in &block.body {
        collect_statement(statement, out);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn valid_code_has_no_problems_and_lists_its_definitions() {
        let source =
            "export class A { m(): void {} }\nfunction f() {}\ninterface I { x: number }\n";
        let checked = check(source, Path::new("a.ts")).unwrap();
        assert!(checked.problems.is_empty());
        assert_eq!(checked.definitions, ["A", "f", "I"]);
    }

    #[test]
    fn a_syntax_error_is_reported() {
        let checked = check("function f( {\n", Path::new("a.ts")).unwrap();
        assert!(!checked.problems.is_empty());
    }

    #[test]
    fn jsx_in_a_js_file_is_parsed() {
        let checked = check(
            "function App() { return <div className=\"a\" />; }\n",
            Path::new("a.js"),
        );
        let checked = checked.unwrap();
        assert!(checked.problems.is_empty());
        assert_eq!(checked.definitions, ["App"]);
    }

    #[test]
    fn an_unknown_extension_is_not_handled() {
        assert!(check("x", Path::new("a.py")).is_none());
        assert!(!handles(Path::new("a.py")));
        assert!(handles(Path::new("a.d.ts")));
    }
}
