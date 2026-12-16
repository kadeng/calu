//! Python source and stub support for codalu.
//!
//! Start with [decode] so all positions refer to the same UTF-8 text. Use
//! [check] for a syntax survey or [extract()] for the review index. A survey
//! can show names recovered from a broken file. The index instead retains
//! current word hits and a gap until that file parses.
//!
//! These functions operate on the supplied buffer. They don't read imports,
//! load a Python interpreter or evaluate the program.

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
    /// Syntax errors. Empty for a file with valid syntax.
    pub problems: Vec<Problem>,
    /// Syntax that is valid only in a Python newer than the target version.
    pub unsupported: Vec<Problem>,
    /// The names of the functions and classes the parser found, in the order of the text.
    /// A nested definition is listed with its bare name. The list is filled for a file with
    /// syntax errors too: it shows how much the parser recovered.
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

/// Why [`decode`] could not turn bytes into text.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DecodeError {
    /// The file is to be read as UTF-8 or ASCII, and its bytes are not that.
    NotUtf8,
    /// The file declares an encoding that codalu does not decode.
    UnknownEncoding(String),
    /// The file starts with a UTF-8 byte order mark and declares another encoding.
    MarkContradictsDeclaration(String),
}

/// Decode Python source before calculating any offsets. A recognized
/// encoding declaration takes precedence even when the bytes are also
/// valid UTF-8. Accept UTF-8, ASCII and Latin-1 and strip a UTF-8 BOM.
///
/// Args:
/// - `bytes`: Original file bytes, including any byte order mark.
///
/// Returns:
/// Decoded text, borrowed if no conversion is needed. A [DecodeError]
/// distinguishes invalid bytes, unknown codecs and contradictory declarations.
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

/// Identify a coding comment in the first two lines. Ignore the second
/// line if the first contains code.
///
/// Args:
/// - `bytes`: Undecoded file contents after removing any byte order mark.
///
/// Returns:
/// Declared encoding as written, or `None` if no supported comment form matches.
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

/// Locate a byte sequence without needing to know the file's encoding.
///
/// Args:
/// - `haystack`: Bytes to search.
/// - `needle`: Nonempty marker. Passing an empty marker panics.
///
/// Returns:
/// Zero-based offset of its first occurrence or `None`.
fn find(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack
        .windows(needle.len())
        .position(|window| window == needle)
}

/// Measure syntax coverage with Ruff's newest supported Python version.
/// A recovered outline helps diagnose broken input but can't prove a use is absent.
///
/// Args:
/// - `source`: Decoded Python buffer.
/// - `kind`: Module or stub grammar.
///
/// Returns:
/// Syntax errors, version diagnostics and recovered class and function names.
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

/// Names recovered for the syntax survey, including declarations nested inside others.
#[derive(Default)]
struct Definitions {
    /// The names found so far, in the order of the text.
    found: Vec<String>,
}

impl<'a> StatementVisitor<'a> for Definitions {
    /// Keep bare class and function names in source order, including nested ones.
    ///
    /// Args:
    /// - `stmt`: Statement and its child statements from the recovered tree.
    fn visit_stmt(&mut self, stmt: &'a Stmt) {
        match stmt {
            Stmt::FunctionDef(function) => self.found.push(function.name.to_string()),
            Stmt::ClassDef(class) => self.found.push(class.name.to_string()),
            _ => {}
        }
        walk_stmt(self, stmt);
    }
}

/// Check syntax recovery and decoding with in-memory examples only.
#[cfg(test)]
mod tests {
    use super::*;

    /// Check that a valid in-memory module reports both top-level names and a method in order.
    #[test]
    fn valid_code_has_no_problems_and_lists_its_definitions() {
        let checked = check(
            "class A:\n    def m(self): ...\n\ndef f(): ...\n",
            Kind::Module,
        );
        assert!(checked.problems.is_empty());
        assert_eq!(checked.definitions, ["A", "m", "f"]);
    }

    /// Check that a later syntax error doesn't erase a valid earlier definition from the survey.
    #[test]
    fn the_parser_recovers_after_an_error() {
        let checked = check("def a(): ...\n\nx = (1,\n\ndef b(): ...\n", Kind::Module);
        assert!(!checked.problems.is_empty());
        assert!(checked.definitions.contains(&"a".to_owned()));
    }

    /// Check that the UTF-8 marker contributes no characters or offsets to the decoded text.
    #[test]
    fn utf8_with_a_byte_order_mark_is_decoded() {
        assert_eq!(decode(b"\xef\xbb\xbfx = 1\n").unwrap(), "x = 1\n");
    }

    /// Check that a coding comment permits a Latin-1 byte that UTF-8 alone would reject.
    #[test]
    fn latin1_is_decoded_when_declared() {
        let text = decode(b"# -*- coding: latin-1 -*-\ns = '\xe9'\n").unwrap();
        assert!(text.contains('\u{e9}'));
    }

    /// Distinguish invalid default UTF-8 from a declared codec the adapter doesn't support.
    #[test]
    fn other_bytes_without_a_declaration_are_refused() {
        assert_eq!(decode(b"s = '\xe9'\n"), Err(DecodeError::NotUtf8));
        assert_eq!(
            decode(b"# coding: cp1252\ns = '\x80\xff'\n"),
            Err(DecodeError::UnknownEncoding("cp1252".to_owned()))
        );
    }

    /// Verify that even valid UTF-8 bytes obey a different or misspelled encoding declaration.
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

    /// Accept a declaration after a shebang but ignore one in a string or after a statement.
    #[test]
    fn a_declaration_needs_a_comment_line_before_any_code() {
        assert!(decode(b"x = '# coding: latin-1'\n").is_ok());
        assert_eq!(
            decode(b"x = 1\n# coding: latin-1\ns = '\xe9'\n"),
            Err(DecodeError::NotUtf8)
        );
        assert!(decode(b"#!/usr/bin/python\n# coding: latin-1\ns = '\xe9'\n").is_ok());
    }

    /// Reject a UTF-8 marker paired with a Latin-1 declaration and identify the conflict.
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
