//! TypeScript, JavaScript and JSX support for codalu.
//!
//! A file can import `./store.js` while the only file in the checkout is
//! `store.ts`. Use [extract()] to record what the file says, then [link_modules]
//! on the complete view to decide which file supplies that import. Repeat
//! linking when files are added or removed, including unsaved edits.
//!
//! [check] is a separate syntax survey. No function in this crate opens a
//! project file, executes JavaScript or invokes a compiler process.

mod extract;
mod modules;
pub use extract::extract;
pub use modules::link_modules;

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

/// Decide whether the syntax adapter recognizes this filename without opening it.
///
/// Args:
/// - `path`: Source path with extension and any declaration-file suffix.
///
/// Returns:
/// True if Oxc can determine the dialect from the path.
pub fn handles(path: &Path) -> bool {
    SourceType::from_path(path).is_ok()
}

/// Survey syntax and top-level names in one buffer. Allow JSX in JavaScript.
/// Recovered names can explain a parse failure but don't establish dispatch.
///
/// Args:
/// - `source`: UTF-8 JavaScript or TypeScript source.
/// - `path`: Path used only to choose the dialect.
///
/// Returns:
/// Diagnostics, fatal status and names, or `None` for an unsupported extension.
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

/// Include declarations exposed through export syntax. Give anonymous default
/// functions and classes the survey name `default`.
///
/// Args:
/// - `statement`: Top-level or namespace statement.
/// - `out`: Receives the names this statement contributes in source order.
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

/// Keep survey names for functions, classes, interfaces, aliases, enums and
/// namespaces. Omit variables and individual class members.
///
/// Args:
/// - `declaration`: Declaration in a module or namespace.
/// - `out`: Accumulates bare declaration names, including nested namespace contents.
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

/// Include declarations inside an ambient module or namespace in the survey.
///
/// Args:
/// - `block`: Module block containing statements to inspect.
/// - `out`: Receives the names in declaration order.
fn collect_block(block: &TSModuleBlock<'_>, out: &mut Vec<String>) {
    for statement in &block.body {
        collect_statement(statement, out);
    }
}

/// Verify dialect selection and syntax diagnostics using memory buffers only.
#[cfg(test)]
mod tests {
    use super::*;

    /// Check that a valid module lists the class, function and interface without a separate method.
    #[test]
    fn valid_code_has_no_problems_and_lists_its_definitions() {
        let source =
            "export class A { m(): void {} }\nfunction f() {}\ninterface I { x: number }\n";
        let checked = check(source, Path::new("a.ts")).unwrap();
        assert!(checked.problems.is_empty());
        assert_eq!(checked.definitions, ["A", "f", "I"]);
    }

    /// Ensure an unfinished function produces a diagnostic for a supported filename.
    #[test]
    fn a_syntax_error_is_reported() {
        let checked = check("function f( {\n", Path::new("a.ts")).unwrap();
        assert!(!checked.problems.is_empty());
    }

    /// Verify that JSX in a `.js` buffer keeps the enclosing component in the outline.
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

    /// Check that a Python path is declined and a TypeScript declaration path is recognized.
    #[test]
    fn an_unknown_extension_is_not_handled() {
        assert!(check("x", Path::new("a.py")).is_none());
        assert!(!handles(Path::new("a.py")));
        assert!(handles(Path::new("a.d.ts")));
    }
}
