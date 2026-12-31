//! Entry point for the `codalu` CLI: code-impact queries and parser surveys.
//!
//! `codalu` operates in two modes:
//! - **Index and query commands** (`serve`, `schema`, `protocol-version`, `stats`,
//!   `lint`, `impact`, `duck_types`, `query`): managed by [`service::run`], which reads the
//!   requested checkout (including hidden and `.gitignore`-ignored files) plus
//!   any configured dependency roots, writes JSON to stdout, and never executes
//!   project code or modifies project files.
//! - **Parser coverage survey** (`parse-check`): walks the requested paths
//!   without building a semantic index, parses each supported source file to
//!   separate syntax failures from lookup failures, prints a summary to stdout
//!   (including peak RSS from `/proc/self/status` on Linux), and optionally
//!   writes or overwrites a JSONL report at `--jsonl`.

mod protocol;
mod service;
mod type_oracle;

use std::fs;
use std::panic::{self, AssertUnwindSafe};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Instant;

use ignore::WalkBuilder;
use rayon::prelude::*;
use serde::Serialize;

/// Help text printed for `-h`/`--help`, when no argument is given, and after an
/// error in the arguments of `parse-check`.
const USAGE: &str = "\
usage: codalu serve
       codalu schema
       codalu protocol-version
       codalu stats ROOT
       codalu query METHOD ROOT [JSON_PARAMS]
       codalu impact ROOT TARGET...
       codalu lint ROOT
       codalu duck_types ROOT
       codalu parse-check [options] PATH...

parse-check parses every .py, .pyi, .ts, .tsx, .mts, .cts, .js, .jsx, .mjs, .cjs, .rs, .kt, .kts,
.java and .cs file and every C, C++ and CUDA source or header below the paths,
and prints a summary per language.

options:
  --no-ignore      also read hidden files and files that .gitignore excludes
  --only LANG      python, typescript, rust, kotlin, java, csharp or cpp
  --jsonl FILE     write one JSON object per file to FILE
  --list N         print the first N files that are not clean (default 20)
  --jobs N         number of worker threads (default: one per core)
  --stack-mb N     stack size of a worker thread in MiB (default 8)
";

/// Language adapter selected by file extension during a `parse-check` survey.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Language {
    /// Python source and stub files (`.py`, `.pyi`).
    Python,
    /// TypeScript and JavaScript files (`.ts`, `.tsx`, `.mts`, `.cts`, `.js`, `.jsx`, `.mjs`, `.cjs`).
    Typescript,
    /// Rust source files (`.rs`).
    Rust,
    /// Kotlin sources and scripts (`.kt`, `.kts`).
    Kotlin,
    /// Java sources (`.java`).
    Java,
    /// C# sources (`.cs`).
    Csharp,
    /// C, C++ and CUDA sources and headers.
    Cpp,
}

/// Most severe outcome encountered while reading, decoding, or parsing one file.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Outcome {
    /// Parsed without syntax errors (and, for Python, without unsupported-version syntax).
    Clean,
    /// At least one syntax error occurred, but the parser recovered a syntax tree.
    Problems,
    /// Python only: no syntax errors, but the file uses syntax newer than the target Python version.
    Unsupported,
    /// The parser could not produce a usable syntax tree (Rust parse errors or fatal JS/TS errors).
    Fatal,
    /// The raw bytes could not be decoded into text (or the JS/TS adapter rejected the extension).
    Undecodable,
    /// Reading the file from disk failed.
    Unreadable,
    /// The parser unwound with a panic (caught by `catch_unwind`).
    Panic,
}

/// Single diagnostic recorded for a file during a `parse-check` survey.
#[derive(Debug, Clone, Serialize)]
struct ReportedProblem {
    /// One-based line number, or `0` when no source position is available.
    line: u32,
    /// Diagnostic text from the parser, decoder, I/O error, or caught panic.
    message: String,
}

/// Per-file measurement emitted in `parse-check` summaries and `--jsonl` output.
///
/// Size and line count remain `0` when reading fails; `micros` measures decoding
/// and parsing only, excluding disk I/O.
#[derive(Debug, Clone, Serialize)]
struct Record {
    /// File path as discovered during traversal.
    path: String,
    /// Language adapter chosen from the file extension.
    language: Language,
    /// File size in bytes (`0` when unreadable).
    bytes: u64,
    /// Number of `\n` bytes in the file (`0` when unreadable).
    lines: u64,
    /// Decoding and parsing time in microseconds, excluding disk I/O (capped at `u64::MAX`).
    micros: u64,
    /// Final outcome of reading, decoding, and parsing.
    outcome: Outcome,
    /// Syntax error count (`0` for non-syntax failures and Python `Unsupported`; at most `1` for
    /// Rust, Kotlin, Java and C#, where only the first error is reported).
    problem_count: usize,
    /// First three syntax or unsupported-version diagnostics, or the single failure reason.
    problems: Vec<ReportedProblem>,
    /// Adapter declaration count (outline entries for Python and JS/TS, top-level items for Rust,
    /// declarations at any depth for Kotlin, Java and C#, units for C, C++ and CUDA).
    definitions: usize,
}

/// Parsed command-line options for one `parse-check` run.
struct Options {
    /// Files and directories to walk.
    paths: Vec<PathBuf>,
    /// When true, include hidden files and paths excluded by ignore files such as `.gitignore`.
    no_ignore: bool,
    /// Restrict the survey to a single language when set.
    only: Option<Language>,
    /// Optional path where one JSON object per file is written (creating or overwriting the file).
    jsonl: Option<PathBuf>,
    /// Maximum number of non-clean files to print in the stdout summary.
    list: usize,
    /// Worker thread count; `None` leaves the count to Rayon: `RAYON_NUM_THREADS` if set, else one thread per logical core.
    jobs: Option<usize>,
    /// Stack size for each worker thread, in MiB.
    stack_mb: usize,
}

/// Dispatch CLI arguments to help output, `parse-check`, or [`service::run`].
///
/// Reads `std::env::args` (and stdin in `serve` mode), may read checkout files,
/// configured dependency directories, `RAYON_NUM_THREADS`, and Linux
/// `/proc/self/status`, writes reports or JSON to stdout, and writes errors to
/// stderr, followed by the usage text when the arguments of `parse-check` are
/// invalid. Without arguments it writes only the usage text to stderr. Writes a
/// report file only when `parse-check --jsonl FILE` is specified. A request with
/// `type_oracles` starts the type checkers it names, which use cache and
/// temporary directories.
///
/// Returns:
/// Exit code `0` on success (including `parse-check` runs that find syntax
/// failures), or `2` on usage, I/O, or command errors.
fn main() -> ExitCode {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    match arguments.split_first() {
        Some((command, _)) if command == "--help" || command == "-h" => {
            println!("{USAGE}");
            ExitCode::SUCCESS
        }
        Some((command, _)) if command != "parse-check" => match service::run(&arguments) {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("codalu: {e}");
                ExitCode::from(2)
            }
        },
        Some((command, rest)) if command == "parse-check" => match parse_options(rest) {
            Ok(options) => match parse_check(&options) {
                Ok(()) => ExitCode::SUCCESS,
                Err(message) => {
                    eprintln!("codalu: {message}");
                    ExitCode::from(2)
                }
            },
            Err(message) => {
                eprintln!("codalu: {message}\n\n{USAGE}");
                ExitCode::from(2)
            }
        },
        _ => {
            eprintln!("{USAGE}");
            ExitCode::from(2)
        }
    }
}

/// Parse `parse-check` flags and positional paths without touching the filesystem.
///
/// Unknown `--` options fail; any other non-flag token is collected as an input
/// path, and at least one path is required.
///
/// Args:
/// - `arguments`: Command-line arguments following `parse-check`.
///
/// Returns:
/// Populated [`Options`] with defaults applied (`list = 20`, `stack_mb = 8`),
/// or an error describing the invalid flag, bad value, or missing path.
fn parse_options(arguments: &[String]) -> Result<Options, String> {
    let mut options = Options {
        paths: Vec::new(),
        no_ignore: false,
        only: None,
        jsonl: None,
        list: 20,
        jobs: None,
        stack_mb: 8,
    };
    let mut rest = arguments.iter();
    while let Some(argument) = rest.next() {
        let mut value = |name: &str| {
            rest.next()
                .cloned()
                .ok_or_else(|| format!("{name} needs a value"))
        };
        match argument.as_str() {
            "--no-ignore" => options.no_ignore = true,
            "--only" => {
                options.only = Some(match value("--only")?.as_str() {
                    "python" => Language::Python,
                    "typescript" => Language::Typescript,
                    "rust" => Language::Rust,
                    "kotlin" => Language::Kotlin,
                    "java" => Language::Java,
                    "csharp" => Language::Csharp,
                    "cpp" => Language::Cpp,
                    other => return Err(format!("unknown language {other:?}")),
                });
            }
            "--jsonl" => options.jsonl = Some(PathBuf::from(value("--jsonl")?)),
            "--list" => options.list = number(&value("--list")?, "--list")?,
            "--jobs" => options.jobs = Some(number(&value("--jobs")?, "--jobs")?),
            "--stack-mb" => options.stack_mb = number(&value("--stack-mb")?, "--stack-mb")?,
            other if other.starts_with("--") => return Err(format!("unknown option {other}")),
            path => options.paths.push(PathBuf::from(path)),
        }
    }
    if options.paths.is_empty() {
        return Err("no path given".to_owned());
    }
    Ok(options)
}

/// Parse a nonnegative integer flag value for `parse-check`.
///
/// Args:
/// - `text`: Raw argument value from the command line.
/// - `name`: Flag name included in the error message on failure.
///
/// Returns:
/// Parsed `usize`, or an error naming the flag and rejected value.
fn number(text: &str, name: &str) -> Result<usize, String> {
    text.parse()
        .map_err(|_| format!("{name} needs a number, got {text:?}"))
}

/// Classify a path into a survey [`Language`] by its case-sensitive extension
/// without inspecting the filesystem.
///
/// Args:
/// - `path`: Candidate file path.
///
/// Returns:
/// Matching language adapter, or `None` if the extension is not part of `parse-check`.
fn language_of(path: &Path) -> Option<Language> {
    match path.extension().and_then(|extension| extension.to_str()) {
        Some("py" | "pyi") => Some(Language::Python),
        Some("rs") => Some(Language::Rust),
        Some("kt" | "kts") => Some(Language::Kotlin),
        Some("java") => Some(Language::Java),
        Some("cs") => Some(Language::Csharp),
        Some("ts" | "tsx" | "mts" | "cts" | "js" | "jsx" | "mjs" | "cjs") => {
            Some(Language::Typescript)
        }
        _ if codalu_core::Language::from_path(&path.to_string_lossy()).is_c_family() => {
            Some(Language::Cpp)
        }
        _ => None,
    }
}

/// Walk the requested paths and collect regular source files matching `options`.
///
/// Symlinks found below a requested path are skipped; a requested path that is
/// itself a symlink is followed. Hidden files and `.gitignore`-excluded paths
/// are skipped unless `options.no_ignore` is set. Directory
/// traversal errors are silently ignored so unreadable subtrees do not abort
/// the survey.
///
/// Args:
/// - `options`: Input paths, optional language filter, and ignore policy.
///
/// Returns:
/// `(path, language)` pairs sorted and deduplicated by exact `PathBuf` (without
/// canonicalization).
fn collect(options: &Options) -> Vec<(PathBuf, Language)> {
    let mut files = Vec::new();
    for root in &options.paths {
        let mut builder = WalkBuilder::new(root);
        builder
            .standard_filters(!options.no_ignore)
            .follow_links(false);
        for entry in builder.build().flatten() {
            if !entry.file_type().is_some_and(|kind| kind.is_file()) {
                continue;
            }
            let Some(language) = language_of(entry.path()) else {
                continue;
            };
            if options.only.is_none_or(|only| only == language) {
                files.push((entry.into_path(), language));
            }
        }
    }
    files.sort_by(|left, right| left.0.cmp(&right.0));
    files.dedup_by(|left, right| left.0 == right.0);
    files
}

/// Convert a byte offset in decoded source text into a one-based line number.
///
/// Counts `\n` bytes before `offset`, so both LF and CRLF line endings advance
/// the line counter while bare CR endings do not.
///
/// Args:
/// - `text`: Decoded UTF-8 source text.
/// - `offset`: Byte offset into `text`, clamped to `text.len()`.
///
/// Returns:
/// One-based line number, saturating at `u32::MAX`.
fn line_of(text: &str, offset: u32) -> u32 {
    let end = (offset as usize).min(text.len());
    let feeds = text.as_bytes()[..end]
        .iter()
        .filter(|&&byte| byte == b'\n')
        .count();
    u32::try_from(feeds).unwrap_or(u32::MAX).saturating_add(1)
}

/// Read one file from disk and time its decoding and parsing.
///
/// Read errors, decode errors, syntax diagnostics, and unwinding panics are
/// captured inside the returned [`Record`] so one bad file cannot abort the
/// survey. A stack overflow in a parser can still abort the process.
///
/// Args:
/// - `path`: Source file to read with `std::fs::read`.
/// - `language`: Language adapter selected for the file.
///
/// Returns:
/// Size, `\n` count, parse duration (excluding disk I/O), and parser outcome.
fn check_file(path: &Path, language: Language) -> Record {
    let mut record = Record {
        path: path.display().to_string(),
        language,
        bytes: 0,
        lines: 0,
        micros: 0,
        outcome: Outcome::Clean,
        problem_count: 0,
        problems: Vec::new(),
        definitions: 0,
    };
    let bytes = match fs::read(path) {
        Ok(bytes) => bytes,
        Err(error) => {
            record.outcome = Outcome::Unreadable;
            record.problems.push(ReportedProblem {
                line: 0,
                message: error.to_string(),
            });
            return record;
        }
    };
    record.bytes = bytes.len() as u64;
    record.lines = bytes.iter().filter(|&&byte| byte == b'\n').count() as u64;

    let started = Instant::now();
    let result = panic::catch_unwind(AssertUnwindSafe(|| parse(&bytes, path, language)));
    record.micros = u64::try_from(started.elapsed().as_micros()).unwrap_or(u64::MAX);
    match result {
        Ok(parsed) => {
            record.outcome = parsed.outcome;
            record.problem_count = parsed.problem_count;
            record.problems = parsed.problems;
            record.definitions = parsed.definitions;
        }
        Err(payload) => {
            let message = payload
                .downcast_ref::<String>()
                .cloned()
                .or_else(|| {
                    payload
                        .downcast_ref::<&str>()
                        .map(|text| (*text).to_owned())
                })
                .unwrap_or_else(|| "panic without a message".to_owned());
            record.outcome = Outcome::Panic;
            record.problems.push(ReportedProblem { line: 0, message });
        }
    }
    record
}

/// Outcome of decoding and parsing one in-memory buffer.
struct Parsed {
    /// Most severe outcome for the buffer.
    outcome: Outcome,
    /// Number of syntax errors (`0` for non-syntax outcomes and Python `Unsupported`; at most `1`
    /// for Rust, Kotlin, Java and C#, where only the first error is reported).
    problem_count: usize,
    /// Up to three syntax or unsupported-version diagnostics, or the single decode error.
    problems: Vec<ReportedProblem>,
    /// Adapter-reported declaration count (`0` when decoding fails, and on a syntax error in Rust,
    /// Kotlin, Java and C#).
    definitions: usize,
}

/// Decode and syntax-check an in-memory file buffer without reading from disk
/// or executing project code.
///
/// Decoding rules follow each adapter: Python uses PEP 263 / BOM decoding and
/// separates newer-version syntax (`Unsupported`) from syntax errors
/// (`Problems`), Rust requires valid UTF-8 and reports parse errors as `Fatal`,
/// and TypeScript/JavaScript strips an optional leading UTF-8 BOM before
/// validating UTF-8.
///
/// Args:
/// - `bytes`: Exact raw bytes read from the source file.
/// - `path`: Path used only to pick the language dialect (e.g. `.pyi` or `.tsx`), never opened.
/// - `language`: Language adapter selected by the survey.
///
/// Returns:
/// Parser outcome, declaration count, and up to three diagnostics.
fn parse(bytes: &[u8], path: &Path, language: Language) -> Parsed {
    let undecodable = |message: String| Parsed {
        outcome: Outcome::Undecodable,
        problem_count: 0,
        problems: vec![ReportedProblem { line: 0, message }],
        definitions: 0,
    };
    match language {
        Language::Python => {
            let text = match codalu_python::decode(bytes) {
                Ok(text) => text,
                Err(error) => return undecodable(format!("{error:?}")),
            };
            let kind = if path.extension().is_some_and(|extension| extension == "pyi") {
                codalu_python::Kind::Stub
            } else {
                codalu_python::Kind::Module
            };
            let checked = codalu_python::check(&text, kind);
            let (source, outcome) = if !checked.problems.is_empty() {
                (&checked.problems, Outcome::Problems)
            } else if !checked.unsupported.is_empty() {
                (&checked.unsupported, Outcome::Unsupported)
            } else {
                (&checked.problems, Outcome::Clean)
            };
            Parsed {
                outcome,
                problem_count: checked.problems.len(),
                problems: source
                    .iter()
                    .take(3)
                    .map(|problem| ReportedProblem {
                        line: line_of(&text, problem.offset),
                        message: problem.message.clone(),
                    })
                    .collect(),
                definitions: checked.definitions.len(),
            }
        }
        Language::Rust => {
            let Ok(text) = std::str::from_utf8(bytes) else {
                return undecodable("invalid UTF-8".into());
            };
            match codalu_rust::check(text) {
                Ok(total) => Parsed {
                    outcome: Outcome::Clean,
                    problem_count: 0,
                    problems: vec![],
                    definitions: total,
                },
                Err((line, message)) => Parsed {
                    outcome: Outcome::Fatal,
                    problem_count: 1,
                    problems: vec![ReportedProblem { line, message }],
                    definitions: 0,
                },
            }
        }
        Language::Kotlin | Language::Java | Language::Csharp => {
            let bytes = bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(bytes);
            let Ok(text) = std::str::from_utf8(bytes) else {
                return undecodable("invalid UTF-8".into());
            };
            let script = path.extension().is_some_and(|extension| extension == "kts");
            let of_tree = |problem: codalu_tree::Problem| (problem.offset, problem.message);
            let result = match language {
                Language::Java => codalu_java::check(text).map_err(of_tree),
                Language::Csharp => codalu_csharp::check(text).map_err(of_tree),
                _ => codalu_kotlin::check(text, script)
                    .map_err(|problem| (problem.offset, problem.message)),
            };
            match result {
                Ok(total) => Parsed {
                    outcome: Outcome::Clean,
                    problem_count: 0,
                    problems: vec![],
                    definitions: total,
                },
                Err((offset, message)) => Parsed {
                    outcome: Outcome::Problems,
                    problem_count: 1,
                    problems: vec![ReportedProblem {
                        line: line_of(text, offset),
                        message,
                    }],
                    definitions: 0,
                },
            }
        }
        Language::Cpp => {
            let Ok(text) = std::str::from_utf8(bytes) else {
                return undecodable("invalid UTF-8".into());
            };
            let (definitions, problems) = codalu_cfamily::check(text);
            Parsed {
                outcome: if problems.is_empty() {
                    Outcome::Clean
                } else {
                    Outcome::Problems
                },
                problem_count: problems.len(),
                problems: problems
                    .iter()
                    .take(3)
                    .map(|offset| ReportedProblem {
                        line: line_of(text, *offset),
                        message: "not understood".into(),
                    })
                    .collect(),
                definitions,
            }
        }
        Language::Typescript => {
            let bytes = bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(bytes);
            let Ok(text) = std::str::from_utf8(bytes) else {
                return undecodable("NotUtf8".to_owned());
            };
            let Some(checked) = codalu_typescript::check(text, path) else {
                return undecodable("unknown extension".to_owned());
            };
            let outcome = if checked.fatal {
                Outcome::Fatal
            } else if checked.problems.is_empty() {
                Outcome::Clean
            } else {
                Outcome::Problems
            };
            Parsed {
                outcome,
                problem_count: checked.problems.len(),
                problems: checked
                    .problems
                    .iter()
                    .take(3)
                    .map(|problem| ReportedProblem {
                        line: problem.offset.map_or(0, |offset| line_of(text, offset)),
                        message: problem.message.clone(),
                    })
                    .collect(),
                definitions: checked.definitions.len(),
            }
        }
    }
}

/// Read this process's peak resident set size (`VmHWM`) from `/proc/self/status` on Linux.
///
/// Returns:
/// Peak resident memory in KiB, or `None` on non-Linux platforms or if `/proc/self/status`
/// cannot be read or parsed.
fn peak_memory_kib() -> Option<u64> {
    if !cfg!(target_os = "linux") {
        return None;
    }
    let status = fs::read_to_string("/proc/self/status").ok()?;
    let line = status.lines().find(|line| line.starts_with("VmHWM:"))?;
    line.split_whitespace().nth(1)?.parse().ok()
}

/// Run the `parse-check` survey on a dedicated Rayon thread pool and print the report.
///
/// Because `panic::catch_unwind` still invokes the process-wide panic hook
/// before unwinding, this function temporarily installs a no-op hook around the
/// parallel parse so caught parser panics are recorded as [`Outcome::Panic`]
/// without flooding stderr, then restores the previous hook. Prints per-language
/// counts, throughput, wall time, Linux peak memory (when available), and up to
/// `options.list` non-clean files to stdout. When `options.jsonl` is set, writes
/// (creating or overwriting) one JSON [`Record`] per line.
///
/// Args:
/// - `options`: Source paths, filter settings, worker pool sizing, and report options.
///
/// Returns:
/// `Ok(())` even when individual files fail to read or parse, or `Err` if
/// building the thread pool, serializing a record, or writing `--jsonl` fails.
fn parse_check(options: &Options) -> Result<(), String> {
    let files = collect(options);
    let mut pool = rayon::ThreadPoolBuilder::new().stack_size(options.stack_mb * 1024 * 1024);
    if let Some(jobs) = options.jobs {
        pool = pool.num_threads(jobs);
    }
    let pool = pool
        .build()
        .map_err(|error| format!("cannot start the workers: {error}"))?;

    // `catch_unwind` still runs the global panic hook before unwinding; silence
    // it here because panics are already captured as `Outcome::Panic` records.
    let previous_hook = panic::take_hook();
    panic::set_hook(Box::new(|_| {}));
    let started = Instant::now();
    let records: Vec<Record> = pool.install(|| {
        files
            .par_iter()
            .map(|(path, language)| check_file(path, *language))
            .collect()
    });
    let wall = started.elapsed();
    panic::set_hook(previous_hook);

    for language in [
        Language::Python,
        Language::Typescript,
        Language::Rust,
        Language::Kotlin,
        Language::Java,
        Language::Csharp,
        Language::Cpp,
    ] {
        let of_language: Vec<&Record> = records
            .iter()
            .filter(|record| record.language == language)
            .collect();
        if of_language.is_empty() {
            continue;
        }
        let count = |outcome: Outcome| {
            of_language
                .iter()
                .filter(|record| record.outcome == outcome)
                .count()
        };
        let bytes: u64 = of_language.iter().map(|record| record.bytes).sum();
        let lines: u64 = of_language.iter().map(|record| record.lines).sum();
        let micros: u64 = of_language.iter().map(|record| record.micros).sum();
        let megabytes = bytes as f64 / 1e6;
        let seconds = micros as f64 / 1e6;
        println!(
            "{language:?}: {} files, {lines} lines, {megabytes:.1} MB",
            of_language.len()
        );
        println!(
            "  clean {}, problems {}, unsupported {}, fatal {}, undecodable {}, unreadable {}, panic {}",
            count(Outcome::Clean),
            count(Outcome::Problems),
            count(Outcome::Unsupported),
            count(Outcome::Fatal),
            count(Outcome::Undecodable),
            count(Outcome::Unreadable),
            count(Outcome::Panic),
        );
        if seconds > 0.0 {
            println!(
                "  parse time summed over files {seconds:.3} s: {:.0} lines/s, {:.1} MB/s on one core",
                lines as f64 / seconds,
                megabytes / seconds,
            );
        }
        if let Some(slowest) = of_language.iter().max_by_key(|record| record.micros) {
            println!(
                "  slowest file {:.1} ms, {} lines: {}",
                slowest.micros as f64 / 1e3,
                slowest.lines,
                slowest.path
            );
        }
    }
    println!(
        "wall time {:.3} s for {} files, reading included",
        wall.as_secs_f64(),
        records.len()
    );
    if let Some(peak) = peak_memory_kib() {
        println!("peak memory {:.1} MiB", peak as f64 / 1024.0);
    }

    let not_clean: Vec<&Record> = records
        .iter()
        .filter(|record| record.outcome != Outcome::Clean)
        .collect();
    for record in not_clean.iter().take(options.list) {
        let first = record.problems.first();
        println!(
            "{:?} {}:{} {}",
            record.outcome,
            record.path,
            first.map_or(0, |problem| problem.line),
            first.map_or("", |problem| problem.message.as_str()),
        );
    }
    if not_clean.len() > options.list {
        println!("... and {} more", not_clean.len() - options.list);
    }

    if let Some(path) = &options.jsonl {
        let mut out = String::new();
        for record in &records {
            let line = serde_json::to_string(record)
                .map_err(|error| format!("cannot write a record: {error}"))?;
            out.push_str(&line);
            out.push('\n');
        }
        fs::write(path, out)
            .map_err(|error| format!("cannot write {}: {error}", path.display()))?;
    }
    Ok(())
}
