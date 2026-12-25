//! TypeScript, JavaScript, and JSX parsing and module linking for codalu.
//!
//! Indexing is split into two phases because ECMAScript/TypeScript import
//! specifiers often do not match source filenames one-to-one (for example,
//! importing `./store.js` when the checkout holds `store.ts`), and adding,
//! removing, or overlaying files changes what an import points to without
//! changing the importing file itself:
//! 1. Call [`extract()`] on each decoded file to collect file-local units,
//!    use sites, and raw module specifiers.
//! 2. Call [`link_modules`] on the full snapshot to resolve those specifiers
//!    and `export *` chains against the files and `tsconfig.json` configs
//!    present in that view.
//!
//! [`shapes()`] lists the object types of one file for the type oracle.
//!
//! [`check`] is a separate lightweight syntax survey. Nothing in this crate
//! opens files on disk, executes JavaScript, or invokes `tsc` or Node.

mod extract;
mod modules;
mod shapes;
pub use extract::extract;
pub use modules::link_modules;
pub use shapes::{Shape, shapes};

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
    /// Syntax errors reported by Oxc. Empty for a syntactically valid file.
    pub problems: Vec<Problem>,
    /// `true` if Oxc hit an unrecoverable error and abandoned the AST (in which
    /// case `definitions` is typically empty).
    pub fatal: bool,
    /// Declaration names collected in source order at the top level and inside
    /// namespaces, `declare module` blocks, and `declare global` blocks:
    /// functions, classes, interfaces, type aliases, enums, namespace segments,
    /// ambient module names, and anonymous default functions/classes (recorded
    /// as `"default"`). Variable declarations and class members are omitted.
    /// Populated on non-fatal syntax errors too.
    pub definitions: Vec<String>,
}

/// Check whether Oxc recognizes a filename as JavaScript, TypeScript, JSX, or
/// a `.d.ts` declaration file based solely on its extension. Does not touch
/// the filesystem.
///
/// Args:
/// - `path`: File path whose extension (including `.d.ts` suffixes) is inspected.
///
/// Returns:
/// `true` if Oxc can determine a source dialect from `path`.
pub fn handles(path: &Path) -> bool {
    SourceType::from_path(path).is_ok()
}

/// Survey syntax diagnostics and top-level/namespace declaration names in one
/// UTF-8 buffer without touching the filesystem.
///
/// Enables JSX parsing automatically for JavaScript files (`.js`, `.mjs`,
/// `.cjs`) because many React/JS codebases write JSX in plain `.js` files.
/// Recovered names help diagnose parse errors but cannot prove dispatch or
/// absence of callers.
///
/// Args:
/// - `source`: Decoded UTF-8 JavaScript or TypeScript source (must fit in Oxc's `u32` spans).
/// - `path`: Path used only to pick the parser dialect; never opened on disk.
///
/// Returns:
/// `Some(Checked)` with diagnostics, fatal flag, and declaration names, or
/// `None` if `path` does not have a recognized JS/TS extension.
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

/// Collect declaration names from one top-level or namespace statement,
/// unwrapping `export` and `export default` wrappers.
///
/// Anonymous `export default function` and `export default class` declarations
/// are recorded under the synthetic name `"default"`. Other default-exported
/// expressions (such as object literals or arrow functions) are skipped.
///
/// Args:
/// - `statement`: Top-level or namespace/ambient-module statement to inspect.
/// - `out`: List receiving declaration names in source order.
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

/// Collect bare declaration names for functions, classes, interfaces, type
/// aliases, enums, namespaces, ambient `declare module` blocks, and `declare
/// global` blocks.
///
/// Variable declarations (including `const fn = () => {}`) and individual class
/// members are omitted. For dotted namespaces (`namespace A.B`), each segment
/// is pushed before descending into the body; for `declare module "name"`, the
/// string module name is pushed (falling back to `""` if it contains a lone
/// UTF-16 surrogate) before descending into its block.
///
/// Args:
/// - `declaration`: Declaration statement in a module, namespace, or ambient block.
/// - `out`: List accumulating bare names in source order.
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

/// Descend into the statements of a `namespace`, `declare module`, or
/// `declare global` block and append their declaration names to `out`.
///
/// Args:
/// - `block`: Module block whose body statements are inspected.
/// - `out`: List accumulating declaration names in source order.
fn collect_block(block: &TSModuleBlock<'_>, out: &mut Vec<String>) {
    for statement in &block.body {
        collect_statement(statement, out);
    }
}

/// Unit tests for [`handles`] and [`check`] using in-memory source buffers only.
#[cfg(test)]
mod tests {
    use super::*;

    /// Verify that a valid TypeScript module reports top-level class, function, and interface names while omitting class methods.
    #[test]
    fn valid_code_has_no_problems_and_lists_its_definitions() {
        let source =
            "export class A { m(): void {} }\nfunction f() {}\ninterface I { x: number }\n";
        let checked = check(source, Path::new("a.ts")).unwrap();
        assert!(checked.problems.is_empty());
        assert_eq!(checked.definitions, ["A", "f", "I"]);
    }

    /// Verify that a broken function header produces at least one syntax diagnostic.
    #[test]
    fn a_syntax_error_is_reported() {
        let checked = check("function f( {\n", Path::new("a.ts")).unwrap();
        assert!(!checked.problems.is_empty());
    }

    /// Verify that JSX inside a plain `.js` file parses cleanly and records the component function.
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

    /// Verify that non-JS/TS paths return `None`/`false` while `.d.ts` declaration files are recognized.
    #[test]
    fn an_unknown_extension_is_not_handled() {
        assert!(check("x", Path::new("a.py")).is_none());
        assert!(!handles(Path::new("a.py")));
        assert!(handles(Path::new("a.d.ts")));
    }
}
