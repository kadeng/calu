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
//!        lsp::Dialect: ty (Python), typescript, rust_analyzer, clangd (C, C++, CUDA)
//! ```
//!
//! To replace a program or to add one for another language: a program with a language server
//! needs a [`lsp::Dialect`], any other one its own [`TypeOracle`]. Both get an entry in
//! [`Kind`]. Nothing else in Codalu knows which program answers.

mod clangd;
mod lsp;
mod rust_analyzer;
mod ty;
mod typescript;

use codalu_core::Language;
use codalu_core::resolve::{Files, Meaning, View};
use lsp::Dialect;
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

/// The programs Codalu can ask.
#[derive(
    Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Deserialize, Serialize, JsonSchema,
)]
#[serde(rename_all = "snake_case")]
pub enum Kind {
    /// The Python type checker `ty`.
    Ty,
    /// The TypeScript compiler's own language server, `tsc --lsp`, from version 7 on. For
    /// TypeScript and JavaScript.
    #[serde(rename = "typescript")]
    TypeScript,
    /// The Rust language server `rust-analyzer`.
    RustAnalyzer,
    /// The language server `clangd`, for C, C++ and CUDA.
    Clangd,
}

impl Kind {
    /// Say whether the program reads files of a language.
    ///
    /// Args:
    /// - `language`: A file's language.
    ///
    /// Returns:
    /// True if it does.
    pub fn reads(self, language: Language) -> bool {
        match self {
            Kind::Ty => ty::Ty.reads(language),
            Kind::TypeScript => typescript::TypeScript::default().reads(language),
            Kind::RustAnalyzer => rust_analyzer::RustAnalyzer::default().reads(language),
            Kind::Clangd => clangd::Clangd::default().reads(language),
        }
    }

    /// Say whether the program needs so long to read a project that it is worth starting before
    /// the first question.
    ///
    /// Returns:
    /// True for `rust-analyzer`.
    pub fn starts_early(self) -> bool {
        self == Kind::RustAnalyzer
    }
}

/// Which program answers for one language, and where it finds the code of a project.
///
/// A relative path is relative to the checkout's root.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Deserialize, Serialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Setup {
    /// What the program is.
    pub kind: Kind,
    /// Path of the program.
    program: String,
    /// Directories an import of the project's own code starts from, in search order. Python only. Omit to let the program find them.
    #[serde(default)]
    source_roots: Vec<String>,
    /// Where the installed packages are. For Python the environment's directory or interpreter, for Rust the directory of the toolchain. Omit to let the program look for it.
    environment: Option<String>,
    /// More directories to import from, searched before the installed packages. Python only.
    #[serde(default)]
    extra_paths: Vec<String>,
    /// Further compiler flags, such as `-DNAME`. C, C++ and CUDA only. Not used in a project with a `compile_commands.json` in its root or in `build`.
    #[serde(default)]
    flags: Vec<String>,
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
    /// is none of them. If the time ran out before some files were reached, all questions about
    /// those files count too.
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

/// Create a directory of our own below the temporary one.
///
/// Args:
/// - `purpose`: A word for its name.
///
/// Returns:
/// The new, empty directory, whose name no other call gets; `None` if it can't be created.
fn new_directory(purpose: &str) -> Option<PathBuf> {
    static LAST: AtomicU64 = AtomicU64::new(0);
    loop {
        let number = LAST.fetch_add(1, Ordering::Relaxed);
        let name = format!("codalu-{purpose}-{}-{number}", std::process::id());
        let directory = std::env::temp_dir().join(name);
        match std::fs::create_dir(&directory) {
            Ok(()) => return Some(directory),
            // An earlier process with the same ID left it behind.
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(_) => return None,
        }
    }
}

/// Start the program of a setup for a checkout.
///
/// Args:
/// - `setup`: The program and the project's layout.
/// - `root`: Canonical checkout root.
/// - `files`: Files of the view it is started for.
///
/// Returns:
/// The running program, or why it can't be used.
pub fn start(setup: &Setup, root: &Path, files: &Files) -> Result<Box<dyn TypeOracle>, String> {
    use lsp::LanguageServer;
    let places = !setup.source_roots.is_empty() || !setup.extra_paths.is_empty();
    if setup.kind != Kind::Ty && places {
        return Err("`source_roots` and `extra_paths` are for Python only".into());
    }
    if matches!(setup.kind, Kind::TypeScript | Kind::Clangd) && setup.environment.is_some() {
        return Err("`environment` is for Python and Rust only".into());
    }
    if setup.kind != Kind::Clangd && !setup.flags.is_empty() {
        return Err("`flags` are for C, C++ and CUDA only".into());
    }
    Ok(match setup.kind {
        Kind::Ty => Box::new(LanguageServer::start(ty::Ty, setup, root, files)?),
        Kind::TypeScript => Box::new(LanguageServer::start(
            typescript::TypeScript::default(),
            setup,
            root,
            files,
        )?),
        Kind::RustAnalyzer => Box::new(LanguageServer::start(
            rust_analyzer::RustAnalyzer::new(root, files),
            setup,
            root,
            files,
        )?),
        Kind::Clangd => Box::new(LanguageServer::start(
            clangd::Clangd::new(setup, root, files),
            setup,
            root,
            files,
        )?),
    })
}
