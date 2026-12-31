//! What is particular to `clangd` (<https://clangd.llvm.org/>), for C, C++ and CUDA.
//!
//! It is only asked where a name is defined. A project with a `compile_commands.json` is read as
//! that file says. For any other one this module guesses a command per file: the language by the
//! ending, and the include directories by the `#include` lines and the files they fit. That is
//! enough for most projects. Where it is not, `flags` adds what is missing, such as
//! `-DWITH_TLS`. What `clangd` still can't tell stays undecided.
//!
//! Without the CUDA SDK the files of a small stand-in are used (`cuda.h`).
//!
//! `clangd` compiles each file it is asked about, with all it includes. So it gets a few files at
//! a time, and none stays open: a hundred open files took 10 GB in a CUDA project with large
//! templates.

use super::lsp::{Answer, Dialect, Sources};
use super::{Setup, new_directory};
use codalu_core::resolve::{Files, Meaning, Origin};
use codalu_core::{Facts, Language};
use serde_json::{Value as V, json};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::Command;

/// The stand-in for the CUDA headers.
const CUDA: &str = include_str!("cuda.h");
/// The CUDA headers it stands in for.
const CUDA_HEADERS: [&str; 6] = [
    "cuda.h",
    "cuda_bf16.h",
    "cuda_fp16.h",
    "cuda_fp8.h",
    "cuda_runtime.h",
    "cuda_runtime_api.h",
];
/// Where the CUDA SDK is installed; `clangd` finds it there by itself.
const CUDA_SDK: &str = "/usr/local/cuda/include/cuda_runtime.h";
/// Most include directories that are guessed.
const MOST_DIRECTORIES: usize = 32;

/// The language server `clangd`.
#[derive(Default)]
pub struct Clangd {
    /// True if the project says itself how its files are compiled.
    has_commands: bool,
    /// True if any file is C++ or CUDA, so that a header `.h` is C++ too.
    is_cpp: bool,
    /// Include directories, absolute.
    directories: Vec<PathBuf>,
    /// Further flags from the setup.
    flags: Vec<String>,
    /// Directory with the stand-in for the CUDA headers; removed when this value is dropped.
    /// `None` if there is no CUDA code or the SDK is installed.
    cuda: Option<PathBuf>,
}

impl Drop for Clangd {
    /// Remove the directory with the stand-in.
    fn drop(&mut self) {
        if let Some(directory) = &self.cuda {
            let _ = std::fs::remove_dir_all(directory);
        }
    }
}

impl Clangd {
    /// Look at a project's files and work out how to read them.
    ///
    /// Writes the stand-in for the CUDA headers into a new temporary directory if it is needed.
    ///
    /// Args:
    /// - `setup`: The program and further flags.
    /// - `root`: Canonical checkout root.
    /// - `files`: Files of the view.
    ///
    /// Returns:
    /// The dialect for this project.
    pub fn new(setup: &Setup, root: &Path, files: &Files) -> Self {
        let ours = || files.iter().filter(|(_, f)| f.language.is_c_family());
        let is_cuda = ours().any(|(path, _)| is_cuda(path));
        let cuda = (is_cuda && !Path::new(CUDA_SDK).exists())
            .then(write_cuda)
            .flatten();
        Self {
            has_commands: ["compile_commands.json", "build/compile_commands.json"]
                .iter()
                .any(|name| root.join(name).is_file()),
            is_cpp: ours().any(|(path, _)| !path.ends_with(".c") && !path.ends_with(".h")),
            directories: directories(files)
                .into_iter()
                .map(|directory| root.join(directory))
                .collect(),
            flags: setup.flags.clone(),
            cuda,
        }
    }

    /// Write the command that would compile a file.
    ///
    /// Args:
    /// - `path`: Absolute path of the file.
    ///
    /// Returns:
    /// The compiler, its flags and the file.
    fn compile(&self, path: &str) -> Vec<String> {
        let mut command: Vec<String> = vec!["clang++".into(), "-ferror-limit=0".into()];
        let mut add = |flags: &[&str]| command.extend(flags.iter().map(|f| (*f).to_owned()));
        if is_cuda(path) {
            add(&["-xcuda", "-std=c++20", "--cuda-host-only"]);
            if let Some(directory) = self.cuda.as_ref().and_then(|d| d.to_str()) {
                add(&[
                    "-nogpuinc",
                    "-nogpulib",
                    "-include",
                    "cuda.h",
                    "-I",
                    directory,
                ]);
            }
        } else if path.ends_with(".c") || path.ends_with(".h") && !self.is_cpp {
            add(&["-xc"]);
        } else {
            add(&["-xc++", "-std=c++20"]);
        }
        for directory in self.directories.iter().filter_map(|d| d.to_str()) {
            add(&["-I", directory]);
        }
        command.extend(self.flags.iter().cloned());
        command.push(path.to_owned());
        command
    }
}

/// Tell a CUDA file by its ending.
///
/// Args:
/// - `path`: The file's path.
///
/// Returns:
/// True for `.cu` and `.cuh`.
fn is_cuda(path: &str) -> bool {
    path.ends_with(".cu") || path.ends_with(".cuh")
}

/// Write the stand-in for the CUDA headers.
///
/// Returns:
/// The new directory with one file per header, all with the same content; `None` if it can't be
/// written.
fn write_cuda() -> Option<PathBuf> {
    let directory = new_directory("cuda")?;
    for name in CUDA_HEADERS {
        let content = if name == "cuda.h" {
            CUDA
        } else {
            "#include \"cuda.h\"\n"
        };
        std::fs::write(directory.join(name), content).ok()?;
    }
    Some(directory)
}

/// Guess the directories that includes start from.
///
/// `#include "spdlog/logger.h"` and a file `include/spdlog/logger.h` give `include`.
///
/// Args:
/// - `files`: Files of the view.
///
/// Returns:
/// Checkout-relative directories, the most used first, at most [`MOST_DIRECTORIES`].
fn directories(files: &Files) -> Vec<String> {
    let mut by_name: BTreeMap<&str, Vec<&str>> = BTreeMap::new();
    for (path, file) in files {
        if file.language.is_c_family() {
            let name = path.rsplit('/').next().unwrap_or(path);
            by_name.entry(name).or_default().push(path);
        }
    }
    let mut counts: BTreeMap<&str, usize> = BTreeMap::new();
    for included in files.values().flat_map(|f| &f.facts.includes) {
        let name = included.rsplit('/').next().unwrap_or(included);
        for path in by_name.get(name).into_iter().flatten() {
            if let Some(directory) = path.strip_suffix(included.as_str())
                && (directory.is_empty() || directory.ends_with('/'))
            {
                *counts.entry(directory.trim_end_matches('/')).or_default() += 1;
            }
        }
    }
    let mut found: Vec<_> = counts.into_iter().collect();
    found.sort_by_key(|(_, count)| std::cmp::Reverse(*count));
    found.truncate(MOST_DIRECTORIES);
    found.into_iter().map(|(d, _)| d.to_owned()).collect()
}

impl Dialect for Clangd {
    /// Prepare `clangd`, without its index, its checks and the project's `.clangd` files. The index
    /// would be written into the project.
    ///
    /// Args:
    /// - `setup`: The program and the project's layout.
    ///
    /// Returns:
    /// The command.
    fn command(&self, setup: &Setup) -> Command {
        let mut command = Command::new(&setup.program);
        command.args([
            "--background-index=false",
            "--clang-tidy=false",
            "--enable-config=false",
            "--offset-encoding=utf-8",
            "--pch-storage=memory",
            "--log=error",
        ]);
        command
    }

    /// Give no settings; a file's command goes with its opening ([`Clangd::before_open`]).
    ///
    /// Args:
    /// - `_setup`: The program and the project's layout.
    /// - `_section`: The section the server asks for.
    ///
    /// Returns:
    /// An empty object.
    fn settings(&self, _setup: &Setup, _section: &str) -> V {
        json!({})
    }

    /// Say whether `clangd` reads files of a language.
    ///
    /// Args:
    /// - `language`: A file's language.
    ///
    /// Returns:
    /// True for C, C++ and CUDA.
    fn reads(&self, language: Language) -> bool {
        language.is_c_family()
    }

    /// Give the protocol's name for a file's language.
    ///
    /// Args:
    /// - `path`: The file's path.
    ///
    /// Returns:
    /// `c`, `cpp` or `cuda`.
    fn language_id(&self, path: &str) -> &'static str {
        if is_cuda(path) {
            "cuda"
        } else if path.ends_with(".c") {
            "c"
        } else {
            "cpp"
        }
    }

    /// Tell `clangd` how a file is compiled.
    ///
    /// Args:
    /// - `path`: Absolute path of the file.
    ///
    /// Returns:
    /// A notification with the guessed command, or `None` if the project has its own.
    fn before_open(&self, path: &Path) -> Option<(&'static str, V)> {
        let path = path.to_str().filter(|_| !self.has_commands)?;
        let folder = Path::new(path).parent().and_then(Path::to_str);
        let command = json!({"workingDirectory":folder,"compilationCommand":self.compile(path)});
        Some((
            "workspace/didChangeConfiguration",
            json!({"settings":{"compilationDatabaseChanges":{path:command}}}),
        ))
    }

    /// Limit how many files are compiled at the same time.
    ///
    /// Returns:
    /// The number of files.
    fn files_at_once(&self) -> usize {
        std::thread::available_parallelism().map_or(8, |n| n.get().clamp(4, 24))
    }

    /// Say whether a file belongs to the system or to the stand-in for the CUDA headers.
    ///
    /// Args:
    /// - `path`: Absolute path of the file.
    ///
    /// Returns:
    /// True below `/usr`, in the stand-in's directory, and for any path with a component named
    /// `clang`, as the paths of the program's own headers have.
    fn is_installed(&self, path: &Path) -> bool {
        path.starts_with("/usr")
            || path.iter().any(|part| part == "clang")
            || self.cuda.as_ref().is_some_and(|d| path.starts_with(d))
    }

    /// Read a file outside the view. Its declarations are not needed.
    ///
    /// Args:
    /// - `_path`: The file.
    /// - `bytes`: Its content.
    ///
    /// Returns:
    /// The text, with facts that have only the ends of its lines.
    fn library(&self, _path: &Path, bytes: &[u8]) -> Option<(String, Facts)> {
        let text = String::from_utf8_lossy(bytes).into_owned();
        let facts = Facts::new(&text);
        Some((text, facts))
    }

    /// Say what a name stands for, by its definition.
    ///
    /// Where `clangd` does not understand a name, it looks for one that is written alike and gives
    /// that as the definition. A hover has no such guess, so without one the definition does not
    /// count.
    ///
    /// Args:
    /// - `sources`: Finds the declarations at the places.
    /// - `answer`: The answers.
    ///
    /// Returns:
    /// The meaning, or `None` if `clangd` does not understand the name, as for one that depends
    /// on a template parameter or stands behind an `#if` that does not hold.
    fn meaning(&self, sources: &mut Sources<'_>, answer: &Answer) -> Option<Meaning> {
        if answer.hover.is_empty() {
            return None;
        }
        let values = answer
            .definitions
            .iter()
            .map(|place| {
                let spot = sources.find(place)?;
                Some(if spot.module.is_none() {
                    Origin::LibraryMember { open: true }
                } else if spot.is_unit_name() {
                    Origin::Unit(spot.id(spot.around))
                } else {
                    Origin::Field(spot.id(spot.around))
                })
            })
            .collect::<Option<Vec<_>>>()?;
        (!values.is_empty()).then(|| Meaning {
            declared: values.clone(),
            values,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The language follows the ending, a header follows the project, and the user's flags come
    /// after the guessed ones.
    #[test]
    fn a_file_is_compiled_by_its_ending() {
        let flags = |is_cpp: bool, path: &str| {
            let clangd = Clangd {
                is_cpp,
                directories: vec!["/p/include".into()],
                flags: vec!["-DX".into()],
                cuda: None,
                has_commands: false,
            };
            clangd.compile(path).join(" ")
        };
        assert_eq!(
            flags(false, "/p/a.h"),
            "clang++ -ferror-limit=0 -xc -I /p/include -DX /p/a.h"
        );
        assert!(flags(true, "/p/a.h").contains("-xc++ -std=c++20"));
        assert!(flags(true, "/p/a.c").contains("-xc "));
        assert!(flags(true, "/p/a.cuh").contains("-xcuda"));
    }

    /// The end of one `clangd` leaves the CUDA headers of another one in place. Writes both to
    /// the temporary directory and removes them.
    #[test]
    fn each_clangd_has_headers_of_its_own() {
        let clangd = || {
            let mut clangd = Clangd::default();
            clangd.cuda = write_cuda();
            clangd
        };
        let headers = |c: &Clangd| c.cuda.as_ref().unwrap().join("cuda_runtime.h");
        let (first, second) = (clangd(), clangd());
        let gone = headers(&first);
        drop(first);
        assert!(!gone.exists());
        assert!(headers(&second).is_file());
    }
}
