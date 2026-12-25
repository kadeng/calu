//! Read all branches of `#if`, not only the first one.
//!
//! The grammar takes everything from `#else` or `#elif` to `#endif` for one token. A call in there
//! would be lost without a trace, and which branch is compiled depends on the build. So the lines
//! of the directives are blanked out, and what stands between them is parsed as one text:
//!
//! ```text
//! #if NET8_0              (spaces)
//!     Save(a);      ─►        Save(a);
//! #else                   (spaces)
//!     Save(b);                Save(b);
//! #endif                  (spaces)
//! ```
//!
//! That fails where the branches cut through a declaration or a statement. Then the first branch
//! counts, and every word of the others is a possible use ([`Branches::unread`]).

use std::ops::Range;
use tree_sitter_c_sharp::LANGUAGE;

/// Deepest nesting of `#if` that is followed.
const MAX_ROUNDS: usize = 16;

/// A text whose branches can be parsed.
pub(crate) struct Branches {
    /// The text to parse. Every byte has the offset it has in the source.
    pub text: String,
    /// Places in the source that are not parsed.
    pub unread: Vec<Range<usize>>,
    /// Beginnings of the blanked lines, in order.
    pub blanked: Vec<usize>,
}

/// Replace a part of a text by spaces.
///
/// Args:
/// - `text`: The text to change.
/// - `range`: Bytes to replace, on the borders of characters. Line ends stay.
fn blank(text: &mut String, range: Range<usize>) {
    let spaces: String = text[range.clone()]
        .bytes()
        .map(|byte| if byte == b'\n' { '\n' } else { ' ' })
        .collect();
    text.replace_range(range, &spaces);
}

/// Prepare a file for the parser.
///
/// Args:
/// - `source`: C# source.
///
/// Returns:
/// The text with every directive blanked out if it parses so. Else the source as it is, with the
/// branches that the grammar skips.
pub(crate) fn read(source: &str) -> Branches {
    let language = LANGUAGE.into();
    let is_directive = |kind: &str| kind.starts_with("preproc_") && kind != "preproc_arg";
    let mut text = source.to_owned();
    let mut skipped = vec![];
    let mut blanked = vec![];
    for round in 0..MAX_ROUNDS {
        let (found, is_clean) = codalu_tree::places(&language, &text, is_directive);
        if round == 0 {
            let branches = found.iter().filter(|(kind, _)| kind == "preproc_else");
            skipped = branches.map(|(_, range)| range.clone()).collect();
        }
        if found.is_empty() {
            if is_clean {
                blanked.sort_unstable();
                return Branches {
                    text,
                    unread: vec![],
                    blanked,
                };
            }
            break;
        }
        for (_, range) in found {
            // A node can begin after its `#`, and `#else` includes the code of its branch. Only
            // the line is the directive.
            let start = text[..range.start].rfind('\n').map_or(0, |at| at + 1);
            let line = text[start..].find('\n').unwrap_or(text.len() - start);
            blank(&mut text, start..start + line);
            blanked.push(start);
        }
    }
    Branches {
        text: source.to_owned(),
        unread: skipped,
        blanked: vec![],
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// All branches are in the text, at their places, also those of a nested `#if`.
    #[test]
    fn every_branch_is_read() {
        let source = "class A {\n#if X\n int a;\n#elif Y\n int b;\n#if Z\n int c;\n#else\n int d;\n#endif\n#endif\n}\n";
        let read = read(source);
        assert!(read.unread.is_empty() && !read.text.contains('#'));
        for name in ["a", "b", "c", "d"] {
            let field = format!("int {name};");
            assert_eq!(read.text.find(&field), source.find(&field), "{name}");
        }
    }

    /// Two heads for one body are no C#. The first one counts, and the other is named.
    #[test]
    fn a_cut_declaration_leaves_its_second_branch() {
        let source = "class A {\n#if X\n void F(int a)\n#else\n void F()\n#endif\n { }\n}\n";
        let read = read(source);
        assert_eq!(read.text, source);
        let unread: Vec<&str> = read.unread.iter().map(|r| &source[r.clone()]).collect();
        assert_eq!(unread.len(), 1);
        assert!(unread[0].contains("void F()"), "{unread:?}");
    }
}
