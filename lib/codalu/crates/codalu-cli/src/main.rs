//! The command line of codalu.
//!
//! Query a checkout, serve JSON-RPC on stdio or benchmark parsers.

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

const USAGE: &str = "\
usage: codalu serve
       codalu schema
       codalu stats ROOT
       codalu query METHOD ROOT [JSON_PARAMS]
       codalu impact ROOT TARGET...
       codalu lint ROOT
       codalu parse-check [options] PATH...

parse-check parses every .py, .pyi, .ts, .tsx, .mts, .cts, .js, .jsx, .mjs and .cjs file below the
paths and prints a summary per language.

options:
  --no-ignore      also read hidden files and files that .gitignore excludes
  --only LANG      python or typescript
  --jsonl FILE     write one JSON object per file to FILE
  --list N         print the first N files that are not clean (default 20)
  --jobs N         number of worker threads (default: one per core)
  --stack-mb N     stack size of a worker thread in MiB (default 8)
";

/// The language of a file, as the parser check tells them apart.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Language {
    /// `.py` and `.pyi`.
    Python,
    /// TypeScript and JavaScript in all the extensions of the usage text.
    Typescript,
}

/// How the parse of one file ended.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
enum Outcome {
    /// No syntax problem.
    Clean,
    /// At least one syntax error; the parser returned a tree.
    Problems,
    /// No syntax error, but syntax of a Python newer than the target version.
    Unsupported,
    /// The parser gave up and returned an empty tree.
    Fatal,
    /// The bytes could not be turned into text.
    Undecodable,
    /// The file could not be read.
    Unreadable,
    /// The parser panicked.
    Panic,
}

/// A syntax problem with its line, for the report.
#[derive(Debug, Clone, Serialize)]
struct ReportedProblem {
    /// The line of the problem, 1-based; 0 if the parser gave no position.
    line: u32,
    /// The parser's message.
    message: String,
}

/// The result of the parser check for one file.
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
    /// The number of definitions the parser found.
    definitions: usize,
}

/// The options of `codalu parse-check`.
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

/// Runs the command line.
///
/// Returns:
///     Exit code 0 after a check, whatever it found, and 2 for a usage error or a file
///     that could not be written.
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

/// Reads the options of `codalu parse-check` from its arguments.
///
/// Args:
///     arguments: The arguments after the command name.
///
/// Returns:
///     The options.
///
/// Errors:
///     A message for the user if an option is unknown, lacks its value, has a value that
///     is not valid, or if no path is given.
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

/// Reads a non-negative whole number from the value of an option.
///
/// Args:
///     text: The value as typed.
///     name: The name of the option, for the message.
///
/// Returns:
///     The number.
///
/// Errors:
///     A message for the user if `text` is not a non-negative whole number.
fn number(text: &str, name: &str) -> Result<usize, String> {
    text.parse()
        .map_err(|_| format!("{name} needs a number, got {text:?}"))
}

/// Says which language the parser check uses for a path.
///
/// Args:
///     path: The path of a file.
///
/// Returns:
///     The language by the extension, or `None` for a file the check does not parse.
fn language_of(path: &Path) -> Option<Language> {
    match path.extension().and_then(|extension| extension.to_str()) {
        Some("py" | "pyi") => Some(Language::Python),
        Some("ts" | "tsx" | "mts" | "cts" | "js" | "jsx" | "mjs" | "cjs") => {
            Some(Language::Typescript)
        }
        _ => None,
    }
}

/// Lists the files below the paths that the parser check parses.
///
/// A path that is a file is taken as it is. A directory is walked; symbolic links are not
/// followed. Hidden files and files that `.gitignore` excludes are left out unless
/// `options.no_ignore` is set.
///
/// Args:
///     options: The paths, the language filter and the ignore setting.
///
/// Returns:
///     The files with their languages, sorted by path.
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

/// Counts the line feeds before a byte offset and adds one.
///
/// Args:
///     text: The text of a file.
///     offset: A byte offset into `text`; a larger offset counts as the end.
///
/// Returns:
///     The 1-based line of the offset.
fn line_of(text: &str, offset: u32) -> u32 {
    let end = (offset as usize).min(text.len());
    let feeds = text.as_bytes()[..end]
        .iter()
        .filter(|&&byte| byte == b'\n')
        .count();
    u32::try_from(feeds).unwrap_or(u32::MAX).saturating_add(1)
}

/// Parses one file and builds its record.
///
/// A panic of the parser is caught and recorded as the outcome [`Outcome::Panic`]. A stack
/// overflow cannot be caught; it ends the process.
///
/// Args:
///     path: The file.
///     language: The language its extension selected.
///
/// Returns:
///     The record of the file.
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

/// What [`parse`] found in the bytes of one file.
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

/// Decodes and parses the bytes of one file with the parser of its language.
///
/// Args:
///     bytes: The content of the file.
///     path: The path; its extension selects the dialect.
///     language: The language of the file.
///
/// Returns:
///     The outcome, the problems and the number of definitions.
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

/// Reads the largest resident memory this process has used so far.
///
/// Returns:
///     The value of `VmHWM` in `/proc/self/status` in kibibytes, or `None` where that file
///     or line does not exist.
fn peak_memory_kib() -> Option<u64> {
    let status = fs::read_to_string("/proc/self/status").ok()?;
    let line = status.lines().find(|line| line.starts_with("VmHWM:"))?;
    line.split_whitespace().nth(1)?.parse().ok()
}

/// Runs the parser check and prints its report.
///
/// Parses every file in parallel, prints a summary per language and the first files that
/// are not clean, and writes the records to `options.jsonl` if that is set.
///
/// Args:
///     options: The options of the command.
///
/// Errors:
///     A message for the user if the worker threads cannot be started or the JSON file
///     cannot be written.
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

    for language in [Language::Python, Language::Typescript] {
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
