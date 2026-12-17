//! Enforce structural Rust API doc-comment contracts across all workspace crates.
//!
//! `cargo doc` with `-D warnings -D missing-docs` catches broken links and
//! missing public docs, whereas this test walks the parsed `syn` AST of every
//! `.rs` file under every workspace crate's `src/` and `tests/` directories
//! (including private helpers, trait impl methods, nested functions, and tests)
//! to verify module docs, `Args:` parameter coverage, and `Returns:` sections.
//! Semantic accuracy and actual side effects still require human review.

use std::fs;
use std::path::Path;
use syn::visit::{self, Visit};
use syn::{Attribute, Expr, FnArg, Lit, Meta, Pat, ReturnType, Signature};

/// Extract literal `#[doc = "..."]` attributes (including `///` and `//!`
/// comments, which `syn` parses into `doc` attributes) without expanding macros
/// or evaluating expressions like `include_str!`.
///
/// Args:
/// - `attrs`: Attributes attached to a file, function, or method.
///
/// Returns:
/// Trimmed doc comment lines joined by `\n`, or an empty string if none exist.
fn documentation(attrs: &[Attribute]) -> String {
    attrs
        .iter()
        .filter_map(|attr| {
            if attr.path().is_ident("doc")
                && let Meta::NameValue(meta) = &attr.meta
                && let Expr::Lit(value) = &meta.value
                && let Lit::Str(text) = &value.lit
            {
                return Some(text.value().trim().to_owned());
            }
            None
        })
        .collect::<Vec<_>>()
        .join("\n")
}

/// AST visitor that checks every function signature against its doc comment in
/// one `.rs` file.
struct Contracts<'a> {
    /// Path to the file being checked, included in assertion failure messages.
    path: &'a Path,
}

impl Contracts<'_> {
    /// Assert that a function or method has a non-empty doc comment, an `Args:`
    /// section listing every named non-`self` parameter (`Pat::Ident`) in exact
    /// signature order with a non-empty description, and a non-empty `Returns:`
    /// section whenever an explicit return type (`-> T`) is written.
    ///
    /// Note that `Args:` parsing scans every line after the first `"Args:\n"`
    /// for `- \`name\`: meaning`, so doc comments must not use that bullet
    /// format inside `Returns:` or later sections. Receiver parameters (`self`)
    /// and destructured parameter patterns are not checked by `Args:`. Panics
    /// with the function name and file path on any mismatch.
    ///
    /// Args:
    /// - `sig`: Parsed function or method signature (including private and nested functions).
    /// - `attrs`: Attributes attached to that declaration.
    fn check(&self, sig: &Signature, attrs: &[Attribute]) {
        let doc = documentation(attrs);
        let place = format!("{} in {}", sig.ident, self.path.display());
        assert!(!doc.is_empty(), "{place} needs a contract");
        let mut expected = Vec::new();
        for arg in &sig.inputs {
            if let FnArg::Typed(arg) = arg
                && let Pat::Ident(name) = arg.pat.as_ref()
            {
                expected.push(name.ident.to_string());
            }
        }
        let arguments = doc.split_once("Args:\n").map_or("", |(_, rest)| rest);
        let written: Vec<_> = arguments
            .lines()
            .filter_map(|line| {
                let (name, meaning) = line.strip_prefix("- `")?.split_once("`: ")?;
                assert!(
                    !meaning.trim().is_empty(),
                    "{place} needs a meaning for {name}"
                );
                Some(name)
            })
            .collect();
        assert_eq!(written, expected, "parameter documentation for {place}");
        if matches!(sig.output, ReturnType::Type(..)) {
            assert!(
                doc.split_once("Returns:\n")
                    .is_some_and(|(_, rest)| !rest.trim().is_empty()),
                "{place} needs a result description"
            );
        }
    }
}

impl<'ast> Visit<'ast> for Contracts<'_> {
    /// Check a free or nested function and descend into its body to check any
    /// inner local functions.
    ///
    /// Args:
    /// - `node`: Function item inside a file, module, or block.
    fn visit_item_fn(&mut self, node: &'ast syn::ItemFn) {
        self.check(&node.sig, &node.attrs);
        visit::visit_item_fn(self, node);
    }

    /// Check an inherent or trait-impl method and descend into its body for any
    /// nested functions.
    ///
    /// Args:
    /// - `node`: Method item inside an `impl` block.
    fn visit_impl_item_fn(&mut self, node: &'ast syn::ImplItemFn) {
        self.check(&node.sig, &node.attrs);
        visit::visit_impl_item_fn(self, node);
    }

    /// Check a trait method declaration (required or default) and descend into
    /// any default body.
    ///
    /// Args:
    /// - `node`: Method declaration inside a `trait` block.
    fn visit_trait_item_fn(&mut self, node: &'ast syn::TraitItemFn) {
        self.check(&node.sig, &node.attrs);
        visit::visit_trait_item_fn(self, node);
    }
}

/// Recursively read and parse every non-symlink `.rs` file under `directory`,
/// asserting that each file has a `//!` module doc and every function passes
/// [`Contracts::check`].
///
/// Uses `DirEntry::file_type()` (which does not follow symlinks), so symlinked
/// files and directories are skipped. Panics if a directory or `.rs` file
/// cannot be read or fails to parse with `syn`. Does not expand macros or
/// execute any code.
///
/// Args:
/// - `directory`: Existing `src` or `tests` directory within the workspace's `crates/` tree.
fn check_directory(directory: &Path) {
    for entry in fs::read_dir(directory).unwrap() {
        let entry = entry.unwrap();
        let kind = entry.file_type().unwrap();
        let path = entry.path();
        if kind.is_dir() {
            check_directory(&path);
        } else if kind.is_file() && path.extension().is_some_and(|ext| ext == "rs") {
            let file = syn::parse_file(&fs::read_to_string(&path).unwrap()).unwrap();
            assert!(
                !documentation(&file.attrs).is_empty(),
                "{} needs module docs",
                path.display()
            );
            Contracts { path: &path }.visit_file(&file);
        }
    }
}

/// Verify that every crate under the workspace `crates/` directory documents
/// its `src/` and `tests/` `.rs` files and function signatures accurately.
///
/// Reads only non-symlink crate directories and their `src/` and `tests/`
/// trees (including this test file itself; does not scan `examples/`,
/// `benches/`, or crate-root `build.rs`). On failure, assertion output prints
/// the offending file path, function identifier, and expected vs. written
/// parameter names.
#[test]
fn workspace_contracts_match_signatures() {
    let crates = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    for entry in fs::read_dir(crates).unwrap() {
        let entry = entry.unwrap();
        if entry.file_type().unwrap().is_dir() {
            for subdir in ["src", "tests"] {
                let dir = entry.path().join(subdir);
                if dir.is_dir() && !dir.is_symlink() {
                    check_directory(&dir);
                }
            }
        }
    }
}
