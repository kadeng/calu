//! The Python adapter of codalu.
//!
//! So far it parses only: [`decode`] turns the bytes of a file into text, and [`check`]
//! reports the syntax problems of that text and the definitions the parser found. Both serve
//! the parser check of the command line (`codalu parse-check`), which measures the parser
//! on real code before the adapter is built on it.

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

/// Turns the bytes of a Python file into text, as PEP 263 says.
///
/// The encoding that the file declares in a comment of its first two lines decides. Without
/// a declaration the file is UTF-8. codalu decodes UTF-8, ASCII and Latin-1. A byte order
/// mark at the start is dropped.
///
/// Args:
///     bytes: The content of the file.
///
/// Returns:
///     The text, borrowed from `bytes` where no conversion was needed.
///
/// Errors:
///     [`DecodeError::NotUtf8`] if the file is UTF-8 or ASCII by its declaration, or has
///     none, and its bytes are not valid for that.
///     [`DecodeError::UnknownEncoding`] if the declared encoding is another one.
///     [`DecodeError::MarkContradictsDeclaration`] if the file has a byte order mark and
///     declares an encoding other than UTF-8.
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

/// Finds the encoding that the first two lines of a Python file declare (PEP 263).
///
/// A declaration is a line that holds only a comment with `coding:` or `coding=` and a
/// name. The second line counts only if the first is blank or a comment.
///
/// Args:
///     bytes: The content of the file, without a byte order mark.
///
/// Returns:
///     The declared name as written, or `None` if there is no declaration.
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

/// Finds the first place of `needle` in `haystack`.
///
/// Args:
///     haystack: The bytes to search.
///     needle: The bytes to find; not empty.
///
/// Returns:
///     The index of the first match, or `None`.
fn find(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack
        .windows(needle.len())
        .position(|window| window == needle)
}

/// Parses one Python file and reports its syntax problems and its definitions.
///
/// The parser recovers from errors, so a file with problems still gives definitions. The
/// target version is the newest Python the parser knows; syntax of a preview version is
/// reported in [`Checked::unsupported`].
///
/// Args:
///     source: The text of the file.
///     kind: Whether the file is a module or a stub.
///
/// Returns:
///     The problems, the unsupported syntax and the names of the definitions.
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

/// Collects the names of function and class definitions of a syntax tree.
#[derive(Default)]
struct Definitions {
    /// The names found so far, in the order of the text.
    found: Vec<String>,
}

impl<'a> StatementVisitor<'a> for Definitions {
    /// Records the name of a function or class definition and goes on into its body.
    fn visit_stmt(&mut self, stmt: &'a Stmt) {
        match stmt {
            Stmt::FunctionDef(function) => self.found.push(function.name.to_string()),
            Stmt::ClassDef(class) => self.found.push(class.name.to_string()),
            _ => {}
        }
        walk_stmt(self, stmt);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn valid_code_has_no_problems_and_lists_its_definitions() {
        let checked = check(
            "class A:\n    def m(self): ...\n\ndef f(): ...\n",
            Kind::Module,
        );
        assert!(checked.problems.is_empty());
        assert_eq!(checked.definitions, ["A", "m", "f"]);
    }

    #[test]
    fn the_parser_recovers_after_an_error() {
        let checked = check("def a(): ...\n\nx = (1,\n\ndef b(): ...\n", Kind::Module);
        assert!(!checked.problems.is_empty());
        assert!(checked.definitions.contains(&"a".to_owned()));
    }

    #[test]
    fn utf8_with_a_byte_order_mark_is_decoded() {
        assert_eq!(decode(b"\xef\xbb\xbfx = 1\n").unwrap(), "x = 1\n");
    }

    #[test]
    fn latin1_is_decoded_when_declared() {
        let text = decode(b"# -*- coding: latin-1 -*-\ns = '\xe9'\n").unwrap();
        assert!(text.contains('\u{e9}'));
    }

    #[test]
    fn other_bytes_without_a_declaration_are_refused() {
        assert_eq!(decode(b"s = '\xe9'\n"), Err(DecodeError::NotUtf8));
        assert_eq!(
            decode(b"# coding: cp1252\ns = '\x80\xff'\n"),
            Err(DecodeError::UnknownEncoding("cp1252".to_owned()))
        );
    }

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

    #[test]
    fn a_declaration_needs_a_comment_line_before_any_code() {
        assert!(decode(b"x = '# coding: latin-1'\n").is_ok());
        assert_eq!(
            decode(b"x = 1\n# coding: latin-1\ns = '\xe9'\n"),
            Err(DecodeError::NotUtf8)
        );
        assert!(decode(b"#!/usr/bin/python\n# coding: latin-1\ns = '\xe9'\n").is_ok());
    }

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
