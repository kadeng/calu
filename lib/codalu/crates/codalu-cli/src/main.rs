//! The `codalu` command answers code questions and measures parser coverage.
//!
//! For a one-off lookup, use `codalu impact ROOT TARGET`. For comparisons
//! across edits, use `codalu serve` and keep the handles for both versions.
//! Both modes read the requested checkout and any configured dependency
//! roots, then write JSON to stdout. Neither executes project code.
//!
//! Use `parse-check` to tell syntax failures from lookup failures. It reads
//! the selected sources, prints a report and optionally replaces the file
//! named by `--jsonl`. It doesn't build an index.

mod protocol;
mod service;

use std::fs;
use std::panic::{self, AssertUnwindSafe};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Instant;

use ignore::WalkBuilder;
use rayon::prelude::*;
use serde::Serialize;

/// Show the available commands and the options specific to the parser survey.
const USAGE: &str = "\
usage: codalu serve
       codalu schema
       codalu stats ROOT
       codalu query METHOD ROOT [JSON_PARAMS]
       codalu impact ROOT TARGET...
       codalu lint ROOT
       codalu parse-check [options] PATH...

parse-check parses every .py, .pyi, .ts, .tsx, .mts, .cts, .js, .jsx, .mjs, .cjs and .rs file below the
paths and prints a summary per language.

options:
  --no-ignore      also read hidden files and files that .gitignore excludes
  --only LANG      python, typescript or rust
  --jsonl FILE     write one JSON object per file to FILE
  --list N         print the first N files that are not clean (default 20)
  --jobs N         number of worker threads (default: one per core)
  --stack-mb N     stack size of a worker thread in MiB (default 8)
";

/// Which adapter should interpret this file in a parser survey.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Language {
    /// `.py` and `.pyi`.
    Python,
    /// TypeScript and JavaScript in all the extensions of the usage text.
    Typescript,
    /// Rust source or crate root.
    Rust,
}

/// The most serious problem encountered while reading or parsing one file.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Outcome {
    /// No syntax problem.
    Clean,
    /// At least one syntax error; the parser returned a tree.
    Problems,
    /// No syntax error, but syntax of a Python newer than the target version.
    Unsupported,
    /// The adapter couldn't produce a usable syntax tree.
    Fatal,
    /// The bytes could not be turned into text.
    Undecodable,
    /// The file could not be read.
    Unreadable,
    /// The parser panicked.
    Panic,
}

/// A parser or I/O diagnostic with a one-based line, or zero if the location is unknown.
#[derive(Debug, Clone, Serialize)]
struct ReportedProblem {
    /// The line of the problem, 1-based; 0 if the parser gave no position.
    line: u32,
    /// The parser's message.
    message: String,
}

/// A per-file measurement, including failures. Size and line count stay
/// zero when reading fails. Parser time excludes disk I/O.
#[derive(Debug, Clone, Serialize)]
struct Record {
    /// The path as it was found.
    path: String,
    /// The language the extension selected.
    language: Language,
    /// The size of the file in bytes.
    bytes: u64,
    /// The number of line feeds in the file.
    lines: u64,
    /// The time the parse took, in microseconds, without reading the file.
    micros: u64,
    /// How the parse ended.
    outcome: Outcome,
    /// The number of syntax errors.
    problem_count: usize,
    /// The first three syntax errors, or the reason for another outcome.
    problems: Vec<ReportedProblem>,
    /// Outline entries for Python and JS/TS, top-level item count for Rust.
    definitions: usize,
}

/// Inputs, resource settings and report destinations for one `parse-check` run.
struct Options {
    /// The files and directories to check.
    paths: Vec<PathBuf>,
    /// True if hidden and ignored files are read too.
    no_ignore: bool,
    /// The only language to check, if one was named.
    only: Option<Language>,
    /// Where to write one JSON object per file.
    jsonl: Option<PathBuf>,
    /// How many files that are not clean are printed.
    list: usize,
    /// The number of worker threads; `None` for one per core.
    jobs: Option<usize>,
    /// The stack size of a worker thread in MiB.
    stack_mb: usize,
}

/// Dispatch process arguments. Print help, a parser survey or JSON to stdout
/// and command errors to stderr. Commands can read checkout and dependency
/// files. Only `parse-check --jsonl` writes a report file.
///
/// Returns:
/// Exit code 0 for completed commands, including surveys with parse failures,
/// and 2 for usage or command failures.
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

/// Interpret the survey options without inspecting the paths on disk.
///
/// Args:
/// - `arguments`: Arguments after `parse-check`.
///
/// Returns:
/// Options with defaults applied, or a diagnostic for bad flags, values or missing paths.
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

/// Check a numeric survey option before configuring workers or the report.
///
/// Args:
/// - `text`: Value supplied on the command line.
/// - `name`: Flag to mention in a diagnostic.
///
/// Returns:
/// Nonnegative integer fitting in `usize`, or an error naming the flag and value.
fn number(text: &str, name: &str) -> Result<usize, String> {
    text.parse()
        .map_err(|_| format!("{name} needs a number, got {text:?}"))
}

/// Select the parser without opening the file.
///
/// Args:
/// - `path`: Path to classify by its case-sensitive extension.
///
/// Returns:
/// A language adapter, or `None` to omit the file from this survey.
fn language_of(path: &Path) -> Option<Language> {
    match path.extension().and_then(|extension| extension.to_str()) {
        Some("py" | "pyi") => Some(Language::Python),
        Some("rs") => Some(Language::Rust),
        Some("ts" | "tsx" | "mts" | "cts" | "js" | "jsx" | "mjs" | "cjs") => {
            Some(Language::Typescript)
        }
        _ => None,
    }
}

/// Discover regular files without following nested symlinks. Hidden and
/// ignored paths are filtered by default. Traversal errors are skipped,
/// so totals cover discovered files only.
///
/// Args:
/// - `options`: Input paths, language filter and ignore policy.
///
/// Returns:
/// Unique file paths with their adapters, sorted by path.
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

/// Locate a parser diagnostic in the original decoded text.
///
/// Args:
/// - `text`: Decoded source with LF line terminators.
/// - `offset`: Byte position, clamped to the end of the source.
///
/// Returns:
/// One-based line number, capped at `u32::MAX`.
fn line_of(text: &str, offset: u32) -> u32 {
    let end = (offset as usize).min(text.len());
    let feeds = text.as_bytes()[..end]
        .iter()
        .filter(|&&byte| byte == b'\n')
        .count();
    u32::try_from(feeds).unwrap_or(u32::MAX).saturating_add(1)
}

/// Read one file and measure decoding and parsing. Record read errors,
/// syntax failures and unwinding panics so the rest of the survey can
/// continue. A stack overflow can still abort the process.
///
/// Args:
/// - `path`: Source file to read.
/// - `language`: Adapter chosen for the file.
///
/// Returns:
/// File size, line count, timing and parser outcome for the survey.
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

/// A parser outcome with adapter-specific declaration counts and up to three diagnostics.
struct Parsed {
    /// How the parse ended.
    outcome: Outcome,
    /// The number of syntax errors.
    problem_count: usize,
    /// The first three syntax errors, or the reason for the outcome.
    problems: Vec<ReportedProblem>,
    /// The number of definitions found.
    definitions: usize,
}

/// Check a memory buffer in its source dialect. Keep version warnings
/// separate from syntax errors. No project code runs.
///
/// Args:
/// - `bytes`: Unmodified file contents.
/// - `path`: Path selecting a dialect, never opened here.
/// - `language`: Adapter selected by the survey.
///
/// Returns:
/// Outcome, declaration count and up to three diagnostics.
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

/// Read this process's memory high-water mark from Linux `/proc/self/status`.
///
/// Returns:
/// Peak resident memory in KiB, or `None` if unavailable.
fn peak_memory_kib() -> Option<u64> {
    if !cfg!(target_os = "linux") {
        return None;
    }
    let status = fs::read_to_string("/proc/self/status").ok()?;
    let line = status.lines().find(|line| line.starts_with("VmHWM:"))?;
    line.split_whitespace().nth(1)?.parse().ok()
}

/// Measure syntax coverage with a local worker pool. Temporarily silence
/// the process-wide panic hook while recording parser failures. Print
/// timings, peak memory when available, filenames and selected diagnostics
/// to stdout. Replace the optional JSONL file with one record per file.
///
/// Args:
/// - `options`: Source selection, thread settings and output options.
///
/// Returns:
/// Success even on individual parse failures, or an error starting workers or writing the file.
fn parse_check(options: &Options) -> Result<(), String> {
    let files = collect(options);
    let mut pool = rayon::ThreadPoolBuilder::new().stack_size(options.stack_mb * 1024 * 1024);
    if let Some(jobs) = options.jobs {
        pool = pool.num_threads(jobs);
    }
    let pool = pool
        .build()
        .map_err(|error| format!("cannot start the workers: {error}"))?;

    // A panic is part of the report, so its default message on stderr is switched off.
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

    for language in [Language::Python, Language::Typescript, Language::Rust] {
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
