//! Python module (`.py`) and stub (`.pyi`) parsing for codalu.
//!
//! Call [`decode`] first so every byte offset refers to the same UTF-8 text:
//! stripping a UTF-8 BOM or converting Latin-1 bytes changes byte positions.
//! From there, use [`check`] for a lightweight syntax survey (which recovers
//! class and function names even from broken files) or [`extract()`] to build
//! file-local review facts (which falls back to word hits and a coverage gap
//! whenever the file has a syntax error).
//!
//! Everything here operates purely on the supplied in-memory buffer. Nothing
//! opens files on disk, follows imports, loads a Python interpreter, or
//! executes Python code.

mod extract;
pub use extract::extract;

use std::borrow::Cow;

use ruff_python_ast::statement_visitor::{StatementVisitor, walk_stmt};
use ruff_python_ast::{PySourceType, PythonVersion, Stmt};
use ruff_python_parser::{ParseOptions, parse_unchecked};
use ruff_text_size::Ranged;

/// One syntax problem in a file.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Problem {
    /// The byte offset of the problem in the decoded text.
    pub offset: u32,
    /// The parser's message.
    pub message: String,
}

/// What [`check`] found in one file.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Checked {
    /// Syntax errors reported by Ruff. Empty for a syntactically valid file.
    pub problems: Vec<Problem>,
    /// Diagnostics for syntax unsupported by Ruff's latest supported Python target version.
    pub unsupported: Vec<Problem>,
    /// Bare names of every `def` and `class` the parser recovered, in source order.
    /// Nested definitions appear under their unqualified names. Populated even when
    /// `problems` is non-empty so callers can see how much of the file recovered.
    pub definitions: Vec<String>,
}

/// Which kind of Python file a text is.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    /// A module or script (`.py`).
    Module,
    /// A stub file (`.pyi`).
    Stub,
}

/// Why [`decode`] could not turn raw file bytes into UTF-8 text.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DecodeError {
    /// The file is decoded as UTF-8 or ASCII, and its bytes are invalid for that encoding.
    NotUtf8,
    /// The file declares an encoding name that this crate does not support.
    UnknownEncoding(String),
    /// The file starts with a UTF-8 BOM and also declares a non-UTF-8 encoding.
    MarkContradictsDeclaration(String),
}

/// Decode raw Python file bytes into UTF-8 text using PEP 263 rules.
///
/// Decode before running [`check`] or [`extract()`] so all reported byte offsets
/// agree with the UTF-8 buffer: removing a UTF-8 BOM shifts offsets by 3 bytes,
/// and Latin-1 bytes `0x80..=0xFF` expand to two UTF-8 bytes each.
///
/// A recognized coding comment in the first two lines takes precedence even if
/// the bytes also happen to be valid UTF-8. Supported normalized names
/// (ASCII-lowercased with `_` turned into `-`) are UTF-8 (`utf-8`, `utf8`,
/// `u8`, `utf-8-sig`), ASCII (`ascii`, `us-ascii`), and Latin-1 (`latin-1`,
/// `latin1`, `iso-8859-1`, `iso8859-1`, `l1`). Any UTF-8 BOM is stripped; if a
/// BOM is paired with any declaration other than UTF-8, decoding fails with
/// [`DecodeError::MarkContradictsDeclaration`] before checking whether the
/// declared codec is known.
///
/// Args:
/// - `bytes`: Original file bytes, including any leading UTF-8 byte order mark.
///
/// Returns:
/// Decoded UTF-8 text (borrowed when no transcoding is needed), or a
/// [`DecodeError`] for invalid UTF-8/ASCII bytes, unsupported codecs, or a BOM
/// that contradicts the coding declaration.
pub fn decode(bytes: &[u8]) -> Result<Cow<'_, str>, DecodeError> {
    let (bytes, marked) = match bytes.strip_prefix(b"\xef\xbb\xbf") {
        Some(rest) => (rest, true),
        None => (bytes, false),
    };
    let utf8 = |bytes| {
        std::str::from_utf8(bytes)
            .map(Cow::Borrowed)
            .map_err(|_| DecodeError::NotUtf8)
    };
    let Some(name) = declared_encoding(bytes) else {
        return utf8(bytes);
    };
    let normalised = name.to_ascii_lowercase().replace('_', "-");
    match normalised.as_str() {
        "utf-8" | "utf8" | "u8" | "utf-8-sig" => utf8(bytes),
        _ if marked => Err(DecodeError::MarkContradictsDeclaration(name)),
        "ascii" | "us-ascii" => {
            if bytes.is_ascii() {
                utf8(bytes)
            } else {
                Err(DecodeError::NotUtf8)
            }
        }
        "latin-1" | "latin1" | "iso-8859-1" | "iso8859-1" | "l1" => {
            if bytes.is_ascii() {
                utf8(bytes)
            } else {
                Ok(Cow::Owned(bytes.iter().map(|&b| char::from(b)).collect()))
            }
        }
        _ => Err(DecodeError::UnknownEncoding(name)),
    }
}

/// Look for a PEP 263 coding comment (`coding:` or `coding=`) in the first two
/// `\n`-delimited lines.
///
/// Blank lines and an earlier comment (such as a `#!` shebang on line 1) are
/// skipped, but once a non-blank line begins with code rather than `#`, scanning
/// stops so comments after code cannot override the file's encoding. Only the
/// first `coding` occurrence on each candidate comment line is inspected.
///
/// Args:
/// - `bytes`: Raw file bytes with any leading UTF-8 BOM already stripped.
///
/// Returns:
/// The declared encoding name as written (ASCII alphanumeric plus `-`, `_`, `.`),
/// or `None` if no valid coding comment is found in the first two lines.
fn declared_encoding(bytes: &[u8]) -> Option<String> {
    for line in bytes.split(|&b| b == b'\n').take(2) {
        let content = line.trim_ascii_start();
        if content.is_empty() {
            continue;
        }
        if content[0] != b'#' {
            // Code on this line: neither it nor a later line can declare the encoding.
            return None;
        }
        let comment = content;
        let Some(at) = find(comment, b"coding") else {
            continue;
        };
        let rest = &comment[at + b"coding".len()..];
        let Some((&separator, rest)) = rest.split_first() else {
            continue;
        };
        if separator != b':' && separator != b'=' {
            continue;
        }
        let name: String = rest
            .iter()
            .skip_while(|b| b.is_ascii_whitespace())
            .take_while(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.'))
            .map(|&b| char::from(b))
            .collect();
        if !name.is_empty() {
            return Some(name);
        }
    }
    None
}

/// Search raw bytes for an ASCII marker before the file's encoding is known.
///
/// Operating on `&[u8]` avoids requiring valid UTF-8 while locating `coding`
/// inside a PEP 263 header comment. Panics if `needle` is empty because
/// `slice::windows(0)` panics.
///
/// Args:
/// - `haystack`: Raw bytes to search.
/// - `needle`: Non-empty byte sequence to locate; passing an empty slice panics.
///
/// Returns:
/// Zero-based byte offset of the first match, or `None` if not found.
fn find(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack
        .windows(needle.len())
        .position(|window| window == needle)
}

/// Parse one decoded Python buffer for syntax diagnostics and a recovered
/// class/function outline using Ruff's newest supported Python version.
///
/// Unlike [`extract()`], this never discards definitions when parsing fails:
/// recovered names help diagnose broken input, though they cannot prove a
/// caller or use is absent. Panics if `source.len()` exceeds `u32::MAX`
/// (Ruff's `TextSize` limit).
///
/// Args:
/// - `source`: Decoded UTF-8 Python source whose length fits in `u32`.
/// - `kind`: Whether to parse with `.py` module or `.pyi` stub grammar.
///
/// Returns:
/// Syntax errors, version diagnostics, and recovered class/function names in
/// source order.
pub fn check(source: &str, kind: Kind) -> Checked {
    let source_type = match kind {
        Kind::Module => PySourceType::Python,
        Kind::Stub => PySourceType::Stub,
    };
    let options = ParseOptions::from(source_type).with_target_version(PythonVersion::latest());
    let parsed = parse_unchecked(source, options);

    let problems = parsed
        .errors()
        .iter()
        .map(|error| Problem {
            offset: error.location.start().to_u32(),
            message: error.error.to_string(),
        })
        .collect();
    let unsupported = parsed
        .unsupported_syntax_errors()
        .iter()
        .map(|error| Problem {
            offset: error.range().start().to_u32(),
            message: error.to_string(),
        })
        .collect();

    let mut names = Definitions::default();
    if let Some(module) = parsed.syntax().as_module() {
        names.visit_body(&module.body);
    }
    Checked {
        problems,
        unsupported,
        definitions: names.found,
    }
}

/// Visitor that gathers bare `def` and `class` names for [`check`],
/// including definitions nested inside classes, functions, or control flow.
#[derive(Default)]
struct Definitions {
    /// Unqualified names collected so far, in source order.
    found: Vec<String>,
}

impl<'a> StatementVisitor<'a> for Definitions {
    /// Record bare class and function names in source order, then descend into
    /// child statements so nested declarations are included.
    ///
    /// Args:
    /// - `stmt`: Statement from the parsed (or partially recovered) syntax tree.
    fn visit_stmt(&mut self, stmt: &'a Stmt) {
        match stmt {
            Stmt::FunctionDef(function) => self.found.push(function.name.to_string()),
            Stmt::ClassDef(class) => self.found.push(class.name.to_string()),
            _ => {}
        }
        walk_stmt(self, stmt);
    }
}

/// Unit tests for [`check`] and [`decode`] using in-memory byte and string fixtures only.
#[cfg(test)]
mod tests {
    use super::*;

    /// Verify that a valid module parses cleanly and lists class, method, and function names in source order.
    #[test]
    fn valid_code_has_no_problems_and_lists_its_definitions() {
        let checked = check(
            "class A:\n    def m(self): ...\n\ndef f(): ...\n",
            Kind::Module,
        );
        assert!(checked.problems.is_empty());
        assert_eq!(checked.definitions, ["A", "m", "f"]);
    }

    /// Verify that a syntax error mid-file still leaves earlier valid definitions in the survey output.
    #[test]
    fn the_parser_recovers_after_an_error() {
        let checked = check("def a(): ...\n\nx = (1,\n\ndef b(): ...\n", Kind::Module);
        assert!(!checked.problems.is_empty());
        assert!(checked.definitions.contains(&"a".to_owned()));
    }

    /// Verify that a leading UTF-8 BOM is stripped cleanly from the decoded text.
    #[test]
    fn utf8_with_a_byte_order_mark_is_decoded() {
        assert_eq!(decode(b"\xef\xbb\xbfx = 1\n").unwrap(), "x = 1\n");
    }

    /// Verify that a Latin-1 coding comment decodes high bytes that UTF-8 would reject.
    #[test]
    fn latin1_is_decoded_when_declared() {
        let text = decode(b"# -*- coding: latin-1 -*-\ns = '\xe9'\n").unwrap();
        assert!(text.contains('\u{e9}'));
    }

    /// Verify that invalid UTF-8 without a declaration returns `NotUtf8`, while an unsupported declared codec returns `UnknownEncoding`.
    #[test]
    fn other_bytes_without_a_declaration_are_refused() {
        assert_eq!(decode(b"s = '\xe9'\n"), Err(DecodeError::NotUtf8));
        assert_eq!(
            decode(b"# coding: cp1252\ns = '\x80\xff'\n"),
            Err(DecodeError::UnknownEncoding("cp1252".to_owned()))
        );
    }

    /// Verify that a coding declaration wins even when the bytes are valid UTF-8, and a misspelled name is rejected.
    #[test]
    fn the_declaration_decides_also_for_bytes_that_are_valid_utf8() {
        // "\xc3\xa9" is one character in UTF-8 and two in Latin-1.
        let text = decode(b"# coding: latin-1\ns = '\xc3\xa9'\n").unwrap();
        assert!(text.contains("\u{c3}\u{a9}"));
        assert_eq!(
            decode("# coding: uft-8\ns = 'é'\n".as_bytes()),
            Err(DecodeError::UnknownEncoding("uft-8".to_owned()))
        );
    }

    /// Verify that a coding comment on line 2 works after a shebang, but coding text inside a string or after code is ignored.
    #[test]
    fn a_declaration_needs_a_comment_line_before_any_code() {
        assert!(decode(b"x = '# coding: latin-1'\n").is_ok());
        assert_eq!(
            decode(b"x = 1\n# coding: latin-1\ns = '\xe9'\n"),
            Err(DecodeError::NotUtf8)
        );
        assert!(decode(b"#!/usr/bin/python\n# coding: latin-1\ns = '\xe9'\n").is_ok());
    }

    /// Verify that a UTF-8 BOM paired with a Latin-1 declaration fails with `MarkContradictsDeclaration`.
    #[test]
    fn a_byte_order_mark_contradicts_a_declaration_of_another_encoding() {
        assert_eq!(
            decode(b"\xef\xbb\xbf# coding: latin-1\n"),
            Err(DecodeError::MarkContradictsDeclaration(
                "latin-1".to_owned()
            ))
        );
    }
}
