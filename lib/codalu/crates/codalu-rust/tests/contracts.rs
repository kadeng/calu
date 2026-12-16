//! Check the parts of Rust API documentation that a signature can establish.
//!
//! Rustdoc catches broken links and missing public docs. This test also covers
//! private helpers, trait implementations and tests. Reviewers still need to
//! check that the contracts describe the intended behavior and actual effects.

use std::fs;
use std::path::Path;
use syn::visit::{self, Visit};
use syn::{Attribute, Expr, FnArg, Lit, Meta, Pat, ReturnType, Signature};

/// Read literal doc comments without evaluating attributes or macros.
///
/// Args:
/// - `attrs`: Attributes on one file, function or method.
///
/// Returns:
/// Comment lines in declaration order, empty if no literal documentation exists.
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

/// Compare doc comments with the signatures they accompany in one source file.
struct Contracts<'a> {
    path: &'a Path,
}

impl Contracts<'_> {
    /// Require a purpose, one entry per named parameter and a description of
    /// any explicit result. Mutating methods describe their effects in prose.
    /// A mismatch fails the test with the source path and declaration name.
    ///
    /// Args:
    /// - `sig`: Parsed signature, including private and nested functions.
    /// - `attrs`: Documentation and other attributes attached to the signature.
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
    /// Check free functions and descend into their local items.
    ///
    /// Args:
    /// - `node`: Function declaration in a file, module or block.
    fn visit_item_fn(&mut self, node: &'ast syn::ItemFn) {
        self.check(&node.sig, &node.attrs);
        visit::visit_item_fn(self, node);
    }

    /// Cover both inherent methods and implementations of external traits.
    ///
    /// Args:
    /// - `node`: Method and body in an impl block.
    fn visit_impl_item_fn(&mut self, node: &'ast syn::ImplItemFn) {
        self.check(&node.sig, &node.attrs);
        visit::visit_impl_item_fn(self, node);
    }

    /// Check required methods as well as trait defaults.
    ///
    /// Args:
    /// - `node`: Method declaration inside a trait.
    fn visit_trait_item_fn(&mut self, node: &'ast syn::TraitItemFn) {
        self.check(&node.sig, &node.attrs);
        visit::visit_trait_item_fn(self, node);
    }
}

/// Read and parse the Rust sources under a crate's source or test directory.
/// Fail if a file can't be read or parsed, lacks module docs or has a missing
/// contract. Skip symlinks and don't expand macros or execute fixture text.
///
/// Args:
/// - `directory`: Existing directory within the workspace's crates tree.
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

/// Verify that each workspace crate documents its source and test APIs.
/// Read only the neighboring crates' src and tests trees, including this test.
/// A failure can print paths, identifiers and the mismatched parameter names.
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
