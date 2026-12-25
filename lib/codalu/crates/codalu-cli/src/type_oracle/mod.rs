//! Ask another program what the names at `unknown` sites stand for.
//!
//! Codalu infers few types itself. A type checker of the language knows more, so it is asked
//! about the sites Codalu can't decide. It is asked for the meaning of one name at a time, and
//! Codalu's own rules decide what follows from it (`View::settle`).
//!
//! ```text
//!   impact ── unknown sites ──► TypeOracle::ask ──► Meaning per site ──► View::settle
//!                                    ▲
//!               ┌────────────────────┴───────────────┐
//!        lsp::LanguageServer                  another way to ask
//!        (point lookups over the              (none so far)
//!         Language Server Protocol)
//!               ▲
//!        lsp::Dialect: ty (Python)
//! ```
//!
//! To replace a program or to add one for another language: a program with a language server
//! needs a [`lsp::Dialect`], any other one its own [`TypeOracle`]. Both get an entry in
//! [`Kind`]. Nothing else in Codalu knows which program answers.

mod lsp;
mod ty;

use codalu_core::resolve::{Meaning, View};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::Path;

/// The programs Codalu can ask.
#[derive(
    Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Deserialize, Serialize, JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub enum Kind {
    /// The Python type checker `ty`.
    Ty,
}

/// Which program answers for one language, and where it finds the code of a project.
///
/// A relative path is relative to the checkout's root.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Deserialize, Serialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Setup {
    /// What the program is.
    kind: Kind,
    /// Path of the program.
    program: String,
    /// Directories an import of the project's own code starts from, in search order. Omit to let the program find them.
    #[serde(default)]
    source_roots: Vec<String>,
    /// The environment with the installed packages, for Python its directory or its interpreter. Omit to let the program look for it.
    environment: Option<String>,
    /// More directories to import from, searched before the installed packages.
    #[serde(default)]
    extra_paths: Vec<String>,
}

/// One `unknown` site whose name is to be looked up.
pub struct Question {
    /// Checkout-relative path of the file.
    pub path: String,
    /// Byte offset of the first byte of the site's expression.
    pub start: usize,
    /// The expression, as the site reports it. Its last name is asked about.
    pub expression: String,
}

/// What one round of questions gave.
#[derive(Default)]
pub struct Answers {
    /// The meaning per question, by index. A question without a certain answer is missing.
    pub meanings: HashMap<usize, Meaning>,
    /// How many of the questions were put to the program. A site in a language it doesn't read
    /// is none of them.
    pub asked: usize,
    /// Why the program gave nothing or not everything; empty if all went well.
    pub problem: String,
    /// True if the program has ended, so that it has to be started again.
    pub ended: bool,
}

/// A program that knows the types of one checkout.
pub trait TypeOracle {
    /// Look up the names at some sites of a view.
    ///
    /// An answer is given only if it is certain. A site in a file whose text on disk is not the
    /// view's gets none, and neither does a name whose type is known only in part. The time
    /// one round takes is limited; what is not answered by then is missing.
    ///
    /// Args:
    /// - `root`: Canonical checkout root.
    /// - `view`: The present view of the checkout, as it is on disk.
    /// - `questions`: The sites.
    ///
    /// Returns:
    /// The certain answers, and what went wrong if anything did.
    fn ask(&mut self, root: &Path, view: &View, questions: &[Question]) -> Answers;
}

/// Start the program of a setup for a checkout.
///
/// Args:
/// - `setup`: The program and the project's layout.
/// - `root`: Canonical checkout root.
///
/// Returns:
/// The running program, or why it can't be used.
pub fn start(setup: &Setup, root: &Path) -> Result<Box<dyn TypeOracle>, String> {
    match setup.kind {
        Kind::Ty => Ok(Box::new(lsp::LanguageServer::start(ty::Ty, setup, root)?)),
    }
}
