//! Extract review facts from C, C++ and CUDA source, without a preprocessor or a compiler.
//!
//! What a name means in these languages depends on macros, included files and compiler flags, so
//! this adapter does not try to find out. It does two simple things:
//!
//! - **Units.** Functions, methods, prototypes, classes and function-like macros, found by a
//!   parser that reads the text as it stands. One grammar serves all three languages.
//! - **Uses.** Every other word outside comments and strings that is no keyword of the file's
//!   language and no name of a directive, as a search for whole words (`rg -w`) would find it.
//!   That also holds where the parser gave up, in a branch of an `#if` and in the text of a macro.
//!
//! `codalu-core` answers for a name that only one function has, and leaves the others open.
//! `clangd` can then say which function a use means.

use codalu_core::resolve::parent;
use codalu_core::{Access, Facts, SiteKind, Unit, join};
use std::collections::BTreeMap;
use tree_sitter::{Node, Parser, Tree};

/// Words that are never recorded as uses: the keywords that C and C++ share.
const KEYWORDS: &[&str] = &[
    "alignas",
    "alignof",
    "asm",
    "auto",
    "bool",
    "break",
    "case",
    "char",
    "const",
    "constexpr",
    "continue",
    "default",
    "do",
    "double",
    "else",
    "enum",
    "extern",
    "false",
    "float",
    "for",
    "goto",
    "if",
    "inline",
    "int",
    "long",
    "nullptr",
    "register",
    "return",
    "short",
    "signed",
    "sizeof",
    "static",
    "static_assert",
    "struct",
    "switch",
    "true",
    "typedef",
    "union",
    "unsigned",
    "void",
    "volatile",
    "while",
];

/// Words that are keywords in C++ only.
///
/// They are recorded as uses in files that can be C ([`may_be_c`]), where a function can be called
/// `new` or `delete`. In a header the use is a reference and never a call, because
/// `static_cast<int>(x)` looks like one.
const CPP_KEYWORDS: &[&str] = &[
    "catch",
    "class",
    "concept",
    "const_cast",
    "consteval",
    "constinit",
    "decltype",
    "delete",
    "dynamic_cast",
    "explicit",
    "export",
    "friend",
    "mutable",
    "namespace",
    "new",
    "noexcept",
    "operator",
    "private",
    "protected",
    "public",
    "reinterpret_cast",
    "requires",
    "static_cast",
    "template",
    "this",
    "throw",
    "try",
    "typeid",
    "typename",
    "using",
    "virtual",
];

/// Blank out the macro in `class SHOP_API Store : public Base {`.
///
/// Most C++ libraries mark their classes so, and the parser would take the class for a function.
///
/// Args:
/// - `text`: The source.
///
/// Returns:
/// The text with spaces in place of each such macro, so that every other byte keeps its offset.
fn without_class_macros(text: &str) -> String {
    let word = |c: char| c.is_ascii_alphanumeric() || c == '_';
    let mut out = text.to_owned();
    let mut at = 0;
    while let Some(found) = text[at..].find(word) {
        let start = at + found;
        let after = |from: usize| {
            text[from..]
                .find(|c| !word(c))
                .map_or(text.len(), |n| from + n)
        };
        at = after(start);
        if !matches!(&text[start..at], "class" | "struct") {
            continue;
        }
        let next = |from: usize| {
            let start = from + text[from..].len() - text[from..].trim_start().len();
            (start, after(start))
        };
        let (mark, name) = (next(at), next(next(at).1));
        let (last, mut end) = (next(name.1), name.1);
        if &text[last.0..last.1] == "final" {
            end = last.1;
        }
        let rest = text[end..].trim_start();
        let opens = rest.starts_with('{') || rest.starts_with(':') && !rest.starts_with("::");
        if mark.0 < mark.1 && name.0 < name.1 && opens && &text[name.0..name.1] != "final" {
            out.replace_range(mark.0..mark.1, &" ".repeat(mark.1 - mark.0));
        }
    }
    out
}

/// Parse a text.
///
/// Args:
/// - `text`: The source.
///
/// Returns:
/// The syntax tree. Text that does not parse is inside its error nodes.
fn parse(text: &str) -> Tree {
    let mut parser = Parser::new();
    parser
        .set_language(&tree_sitter_cuda::LANGUAGE.into())
        .expect("the grammar fits the parser's version");
    parser
        .parse(without_class_macros(text), None)
        .expect("a parser with a language and no time limit returns a tree")
}

/// Name the module of a file by its path, with the ending as part of the name: `src/sds.h` is
/// `src.sds_h`, because `sds.c` lies beside it.
///
/// Args:
/// - `path`: Path with `/`.
///
/// Returns:
/// The dotted name.
pub fn module(path: &str) -> String {
    let (folder, name) = path.rsplit_once('/').unwrap_or(("", path));
    join(&folder.replace('/', "."), &name.replace('.', "_"))
}

/// Say whether a file is written to be included, by its ending.
///
/// Args:
/// - `path`: The file's path.
///
/// Returns:
/// False for the endings of files that are compiled by themselves.
fn is_header(path: &str) -> bool {
    !matches!(
        path.rsplit('.').next(),
        Some("c" | "cc" | "cpp" | "cxx" | "cu")
    )
}

/// Say whether a file can be written in C, by its ending.
///
/// Args:
/// - `path`: The file's path.
///
/// Returns:
/// True for `.c`, and for `.h`, which both languages use.
fn may_be_c(path: &str) -> bool {
    matches!(path.rsplit('.').next(), Some("c" | "h"))
}

/// Find the strings and `//` comments in the text of a macro, which the parser does not divide.
///
/// Args:
/// - `text`: The source.
/// - `start`: Where the macro's text starts.
/// - `end`: Where it ends. A block comment ends it too, so none is inside.
///
/// Returns:
/// Their byte ranges in ascending order. Everything from a raw string or a string without an end
/// is left out, so that its words count as uses.
fn hidden_in_macro(text: &str, start: usize, end: usize) -> Vec<(usize, usize)> {
    let bytes = &text.as_bytes()[..end];
    let mut found = vec![];
    let mut at = start;
    while at < end {
        let rest = &bytes[at..];
        if rest.starts_with(b"'\"'") {
            at += 3;
        } else if rest.starts_with(b"'\\\"'") {
            at += 4;
        } else if rest.starts_with(b"//") {
            // A line that ends with a backslash continues the comment.
            found.push((at, end));
            break;
        } else if rest[0] == b'"' {
            let from = at;
            at += 1;
            while at < end && bytes[at] != b'"' {
                at += if bytes[at] == b'\\' { 2 } else { 1 };
            }
            if at >= end || from > start && bytes[from - 1] == b'R' {
                break;
            }
            at += 1;
            found.push((from, at));
        } else {
            at += 1;
        }
    }
    found
}

/// Parse a file and count its definitions, for a survey of a source tree.
///
/// Args:
/// - `text`: The source.
///
/// Returns:
/// The number of units, and the byte offsets of the places the parser could not read.
pub fn check(text: &str) -> (usize, Vec<u32>) {
    let tree = parse(text);
    let mut problems = vec![];
    let mut open = vec![tree.root_node()];
    while let Some(node) = open.pop() {
        if node.is_error() || node.is_missing() {
            problems.push(node.start_byte() as u32);
        } else if node.has_error() {
            open.extend(children(node));
        }
    }
    problems.sort_unstable();
    (extract(text, "check.h").units.len() - 1, problems)
}

/// Extract the units and uses of one file.
///
/// Args:
/// - `text`: The source.
/// - `path`: Its path; only the ending counts.
///
/// Returns:
/// The facts. Syntax the parser does not know is no gap, because the uses in it are recorded.
pub fn extract(text: &str, path: &str) -> Facts {
    let tree = parse(text);
    let mut walk = Walk {
        text,
        header: is_header(path),
        may_be_c: may_be_c(path),
        facts: Facts::new(text),
        marks: BTreeMap::new(),
        hidden: vec![],
        macros: vec![],
    };
    let mut open = vec![(tree.root_node(), String::new(), true)];
    while let Some((node, scope, declares)) = open.pop() {
        let (scope, declares) = walk.enter(node, scope, declares);
        // Reversed, so that the first child is the next to be taken.
        let below: Vec<_> = children(node).collect();
        open.extend(
            below
                .into_iter()
                .rev()
                .map(|c| (c, scope.clone(), declares)),
        );
    }
    walk.facts.includes = includes(text).map(str::to_owned).collect();
    walk.record_words();
    walk.facts.finish(text)
}

/// List the direct children of a node.
///
/// Args:
/// - `node`: The node.
///
/// Returns:
/// Its children in source order.
fn children(node: Node<'_>) -> impl Iterator<Item = Node<'_>> {
    (0..node.child_count()).filter_map(move |i| node.child(i))
}

/// What the tree says about a word, apart from what follows from its text.
#[derive(Clone, Copy)]
enum Mark {
    /// The name of the unit with this index.
    Declares(usize),
    /// The function of a call; true if `::` stands before its name (`Base::draw()`).
    Called(bool),
    /// A member behind `.` or `->`; true if it is called.
    Member(bool),
}

/// State while walking one file.
struct Walk<'a> {
    /// The source.
    text: &'a str,
    /// True for a file that others include.
    header: bool,
    /// True for a file that can be C, where the keywords of C++ are names.
    may_be_c: bool,
    /// The facts so far.
    facts: Facts,
    /// Words the tree says something about, by their start.
    marks: BTreeMap<usize, Mark>,
    /// Byte ranges of comments, strings, included paths and the operator `defined`, in ascending
    /// order.
    hidden: Vec<(usize, usize)>,
    /// Byte ranges of macro bodies, in ascending order.
    macros: Vec<(usize, usize)>,
}

impl Walk<'_> {
    /// Record what one node declares or says about a name.
    ///
    /// Args:
    /// - `node`: The node.
    /// - `scope`: Dotted name of the namespaces and classes around it.
    /// - `declares`: True outside function bodies, where a function declarator is a prototype.
    ///
    /// Returns:
    /// The scope and `declares` for the node's children.
    fn enter(&mut self, node: Node<'_>, scope: String, declares: bool) -> (String, bool) {
        let named = |field: &str| node.child_by_field_name(field);
        match node.kind() {
            "comment" | "string_literal" | "raw_string_literal" | "char_literal"
            | "system_lib_string" | "defined" => {
                self.hidden.push((node.start_byte(), node.end_byte()));
            }
            "preproc_arg" => {
                let (start, end) = (node.start_byte(), node.end_byte());
                self.macros.push((start, end));
                self.hidden.extend(hidden_in_macro(self.text, start, end));
            }
            "namespace_definition" => {
                let name = named("name").map_or("", |n| &self.text[n.byte_range()]);
                return (join(&scope, &name.replace("::", ".")), declares);
            }
            "class_specifier" | "struct_specifier" | "union_specifier" | "enum_specifier" => {
                if named("body").is_some()
                    && let Some(name) = named("name").or_else(|| typedef_name(node))
                {
                    let path = self.path(name);
                    let index = self.define(node, name, join(&scope, &path), "class");
                    self.facts.units[index].bases = self.bases(node);
                    self.facts.units[index].declared.file_private = !self.header;
                    return (join(&scope, &path), true);
                }
            }
            "function_definition" => {
                if let Some(name) = named("declarator").and_then(function_name) {
                    self.define_function(node, name, &scope);
                }
                return (scope, false);
            }
            "declaration" | "field_declaration" if declares => {
                if let Some(name) = named("declarator").and_then(function_name) {
                    self.define_function(node, name, &scope);
                }
            }
            "preproc_function_def" => {
                if let Some(name) = named("name") {
                    let index =
                        self.define(node, name, self.text[name.byte_range()].into(), "function");
                    self.facts.units[index].params =
                        named("parameters").map_or_else(Vec::new, |p| self.params(p));
                }
            }
            "call_expression" => {
                if let Some(function) = named("function") {
                    let (name, member) = called(function);
                    let mark = if member {
                        Mark::Member(true)
                    } else {
                        Mark::Called(function.kind() == "qualified_identifier")
                    };
                    self.marks.insert(name.start_byte(), mark);
                }
            }
            "field_expression" => {
                if let Some(field) = named("field") {
                    let at = innermost(field).start_byte();
                    self.marks.entry(at).or_insert(Mark::Member(false));
                }
            }
            _ => {}
        }
        (scope, declares)
    }

    /// Write a possibly qualified name as a dotted path, without template arguments.
    ///
    /// Args:
    /// - `name`: The name's node.
    ///
    /// Returns:
    /// For example `Store.save` for `Store<T>::save`.
    fn path(&self, name: Node<'_>) -> String {
        let mut path = String::new();
        let mut at = Some(name);
        while let Some(node) = at {
            let (part, next) = if node.kind() == "qualified_identifier" {
                (
                    node.child_by_field_name("scope"),
                    node.child_by_field_name("name"),
                )
            } else {
                (Some(node), None)
            };
            if let Some(part) = part {
                let part = part.child_by_field_name("name").unwrap_or(part);
                path = join(&path, self.text[part.byte_range()].trim());
            }
            at = next;
        }
        path.replace("::", ".")
    }

    /// Add a unit with the comment before it.
    ///
    /// Args:
    /// - `node`: The declaration.
    /// - `name`: Node of its name.
    /// - `path`: Its dotted name in the file.
    /// - `kind`: `function`, `method` or `class`.
    ///
    /// Returns:
    /// The unit's index.
    fn define(
        &mut self,
        node: Node<'_>,
        name: Node<'_>,
        path: String,
        kind: &'static str,
    ) -> usize {
        let mut outer = node;
        while let Some(around) = outer.parent()
            && matches!(around.kind(), "template_declaration" | "type_definition")
        {
            outer = around;
        }
        if kind == "class"
            && let Some(around) = outer.parent()
            && around.kind() == "declaration"
        {
            outer = around;
        }
        let (start, doc) = self.comment_before(outer);
        let body = node
            .child_by_field_name("body")
            .or_else(|| node.child_by_field_name("value"));
        let head = body.map_or(outer.end_byte(), |b| b.start_byte());
        let unit = Unit {
            name: path,
            kind,
            start: start as u32,
            end: outer.end_byte() as u32,
            signature: self.text[start..head.max(start)].trim_end().to_owned(),
            doc,
            ..Unit::default()
        };
        let index = self.facts.define(unit, self.text);
        let word = innermost(name);
        // The word of `~Shelf` starts behind the mark.
        let mark = usize::from(word.kind() == "destructor_name");
        self.marks
            .insert(word.start_byte() + mark, Mark::Declares(index));
        index
    }

    /// Add a function, a method or a prototype.
    ///
    /// Args:
    /// - `node`: The definition or declaration.
    /// - `name`: Node of its name.
    /// - `scope`: Namespaces and classes around it.
    fn define_function(&mut self, node: Node<'_>, name: Node<'_>, scope: &str) {
        let path = self.path(name);
        let in_class = |name: &str| {
            self.facts
                .units
                .iter()
                .any(|u| u.kind == "class" && u.name == name)
        };
        let here = parent(&join(scope, &path)).to_owned();
        let of_file = in_class(&here);
        let member = path.contains('.') || of_file;
        let kind = if member { "method" } else { "function" };
        let index = self.define(node, name, join(scope, &path), kind);
        let list = node
            .child_by_field_name("declarator")
            .and_then(function_declarator)
            .and_then(|d| d.child_by_field_name("parameters"));
        let params = list.map_or_else(Vec::new, |list| self.params(list));
        let is_static = children(node).any(|c| {
            c.kind() == "storage_class_specifier" && &self.text[c.byte_range()] == "static"
        });
        let mut around = node.parent();
        while let Some(outer) = around
            && !(outer.kind() == "namespace_definition"
                && outer.child_by_field_name("name").is_none())
        {
            around = outer.parent();
        }
        let is_static = is_static || around.is_some();
        let unit = &mut self.facts.units[index];
        unit.params = params;
        unit.declared.is_abstract = node.kind() != "function_definition";
        unit.declared.file_private = !self.header && (of_file || is_static && !member);
    }

    /// List the parameters of a function or macro.
    ///
    /// Args:
    /// - `list`: The parameter list.
    ///
    /// Returns:
    /// One entry per parameter with its text as the type. `(void)` has none.
    fn params(&self, list: Node<'_>) -> Vec<(String, String)> {
        let mut params: Vec<_> = children(list)
            .filter(|c| {
                c.is_named() && c.kind() != "comment"
                    || matches!(c.kind(), "..." | "variadic_parameter")
            })
            .map(|c| (String::new(), self.text[c.byte_range()].to_owned()))
            .collect();
        if params.len() == 1 && params[0].1 == "void" {
            params.clear();
        }
        params
    }

    /// List the base classes of a class.
    ///
    /// Args:
    /// - `class`: Its node.
    ///
    /// Returns:
    /// Dotted names as written, without template arguments.
    fn bases(&self, class: Node<'_>) -> Vec<String> {
        children(class)
            .filter(|c| c.kind() == "base_class_clause")
            .flat_map(children)
            .filter(|c| {
                matches!(
                    c.kind(),
                    "type_identifier" | "qualified_identifier" | "template_type"
                )
            })
            .map(|c| {
                let name = c
                    .child_by_field_name("name")
                    .filter(|_| c.kind() == "template_type");
                self.path(name.unwrap_or(c))
            })
            .collect()
    }

    /// Find the comment directly before a declaration.
    ///
    /// Args:
    /// - `node`: The declaration, with `template <...>` if it has one.
    ///
    /// Returns:
    /// Where the comment starts, and its text without comment marks. The declaration's own
    /// start and an empty text without a comment, or with an empty line between.
    fn comment_before(&self, node: Node<'_>) -> (usize, String) {
        let mut start = node.start_byte();
        let mut first = node;
        while let Some(before) = first.prev_sibling()
            && before.kind() == "comment"
            && self.text[before.end_byte()..start].matches('\n').count() <= 1
            // A comment behind other code on its line belongs to that code.
            && self.text[..before.start_byte()]
                .rsplit('\n')
                .next()
                .is_some_and(|line| line.trim().is_empty())
        {
            first = before;
            start = before.start_byte();
        }
        let doc = self.text[start..node.start_byte()]
            .lines()
            .map(|line| {
                let line = line.trim();
                let line = line.strip_suffix("*/").unwrap_or(line);
                line.trim_start_matches(['/', '*', '!']).trim()
            })
            .collect::<Vec<_>>()
            .join("\n");
        (start, doc.trim().to_owned())
    }

    /// Record every word that is no keyword, no number, no name of a directive such as `#error`
    /// and in no comment or string.
    fn record_words(&mut self) {
        let word = |c: char| c.is_alphanumeric() || c == '_';
        let (mut hidden, mut macros) =
            (self.hidden.iter().peekable(), self.macros.iter().peekable());
        // The units around the present word, the innermost last. They are sorted by their start.
        let mut around = vec![0];
        let mut next = 1;
        let mut at = 0;
        while let Some(found) = self.text[at..].find(word) {
            let start = at + found;
            let end = self.text[start..]
                .find(|c| !word(c))
                .map_or(self.text.len(), |length| start + length);
            at = end;
            while hidden.next_if(|range| range.1 <= start).is_some() {}
            while macros.next_if(|range| range.1 <= start).is_some() {}
            if let Some(range) = hidden.peek()
                && range.0 <= start
            {
                at = range.1;
                continue;
            }
            let name = &self.text[start..end];
            if name.starts_with(|c: char| c.is_ascii_digit())
                || KEYWORDS.contains(&name)
                || !self.may_be_c && CPP_KEYWORDS.contains(&name)
                || names_directive(self.text, start)
            {
                continue;
            }
            while let Some(unit) = self.facts.units.get(next)
                && unit.start as usize <= start
            {
                around.push(next);
                next += 1;
            }
            while around.len() > 1
                && self.facts.units[around[around.len() - 1]].end as usize <= start
            {
                around.pop();
            }
            let in_macro = macros.peek().is_some_and(|range| range.0 <= start);
            // In a header such a word can be C++ itself, as in `static_cast<int>(x)`.
            let perhaps_cpp = self.header && CPP_KEYWORDS.contains(&name);
            let mark = self.marks.get(&start).copied();
            let mark = mark.filter(|m| !(perhaps_cpp && matches!(m, Mark::Called(_))));
            let (kind, owner) = match mark {
                Some(Mark::Declares(unit)) => (SiteKind::Declaration, unit),
                Some(Mark::Called(_) | Mark::Member(true)) => {
                    (SiteKind::Call, around[around.len() - 1])
                }
                _ if in_macro => (SiteKind::Macro, around[around.len() - 1]),
                _ => (SiteKind::Reference, around[around.len() - 1]),
            };
            self.facts
                .site(owner, start as u32, end as u32, kind, name, vec![]);
            let access = match mark {
                Some(Mark::Member(_)) => Access::Method,
                Some(Mark::Called(true)) => Access::Path,
                _ => Access::Unspecified,
            };
            self.facts.sites.last_mut().unwrap().access = access;
        }
    }
}

/// Check whether a word is the name of a directive, such as `error` in `#error`.
///
/// Args:
/// - `text`: The source.
/// - `start`: Where the word starts.
///
/// Returns:
/// True if only a `#` stands before the word on its line. A `#` later in a line turns a macro's
/// parameter into a string.
fn names_directive(text: &str, start: usize) -> bool {
    text[..start]
        .trim_end_matches([' ', '\t'])
        .strip_suffix('#')
        .is_some_and(|before| {
            let before = before.trim_end_matches([' ', '\t']);
            before.is_empty() || before.ends_with('\n')
        })
}

/// Find the last name of a possibly qualified or templated one.
///
/// Args:
/// - `name`: The name's node.
///
/// Returns:
/// The node of `save` in `Store<T>::save<int>`.
fn innermost(name: Node<'_>) -> Node<'_> {
    let mut node = name;
    while matches!(
        node.kind(),
        "qualified_identifier" | "template_function" | "template_method" | "template_type"
    ) && let Some(inner) = node.child_by_field_name("name")
    {
        node = inner;
    }
    node
}

/// Find the name a call runs.
///
/// Args:
/// - `function`: What stands before the arguments.
///
/// Returns:
/// The name's node, and whether it is a member behind `.` or `->`.
fn called(function: Node<'_>) -> (Node<'_>, bool) {
    match function.child_by_field_name("field") {
        Some(field) if function.kind() == "field_expression" => (innermost(field), true),
        _ => (innermost(function), false),
    }
}

/// Find the function declarator of a declaration.
///
/// Args:
/// - `declarator`: The declaration's declarator.
///
/// Returns:
/// The declarator with the parameters, also for a pointer to a function such as
/// `(*handler)(int)`, which [`function_name`] rejects. `None` for any other variable.
fn function_declarator(declarator: Node<'_>) -> Option<Node<'_>> {
    let mut node = declarator;
    while node.kind() != "function_declarator" {
        node = match node.kind() {
            "pointer_declarator" | "attributed_declarator" | "reference_declarator" => node
                .child_by_field_name("declarator")
                .or_else(|| children(node).find(|c| c.kind().ends_with("declarator")))?,
            _ => return None,
        };
    }
    Some(node)
}

/// Find the name of the function a declarator declares.
///
/// Args:
/// - `declarator`: The declaration's declarator.
///
/// Returns:
/// The name, or `None` for a variable. An operator and a destructor have names too, though no
/// use is written with them.
fn function_name(declarator: Node<'_>) -> Option<Node<'_>> {
    let name = function_declarator(declarator)?.child_by_field_name("declarator")?;
    matches!(
        name.kind(),
        "identifier"
            | "field_identifier"
            | "qualified_identifier"
            | "destructor_name"
            | "operator_name"
            | "template_function"
    )
    .then_some(name)
}

/// Find the name that `typedef struct { ... } name;` gives to a type without one.
///
/// Args:
/// - `class`: The type.
///
/// Returns:
/// The name, or `None` if there is none.
fn typedef_name(class: Node<'_>) -> Option<Node<'_>> {
    let around = class.parent().filter(|p| p.kind() == "type_definition")?;
    around
        .child_by_field_name("declarator")
        .filter(|d| d.kind() == "type_identifier")
}

/// List the files a text includes with quotes or angle brackets, also with `#include_next`.
///
/// Args:
/// - `text`: The source.
///
/// Returns:
/// The paths as written, in source order. An include that names a macro is left out.
pub fn includes(text: &str) -> impl Iterator<Item = &str> {
    text.lines().filter_map(|line| {
        let rest = line.trim_start().strip_prefix('#')?.trim_start();
        let rest = rest.strip_prefix("include")?;
        let rest = rest.strip_prefix("_next").unwrap_or(rest).trim_start();
        let (path, end) = match rest.strip_prefix('<') {
            Some(path) => (path, '>'),
            None => (rest.strip_prefix('"')?, '"'),
        };
        path.split(end).next()
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Units with their kind, parameters and documentation, for each form of declaration.
    #[test]
    fn functions_classes_prototypes_and_macros_are_units() {
        let text = r#"
/** Save it. */
int save(const char *path, int size);
typedef struct { int fd; } file;
#define SQUARE(x) ((x) * (x))
static void (*handler)(int);
namespace shop::store {
// A shelf.
// It keeps books.
template <typename T>
class Shelf : public Base<T>, other::Kept {
public:
    Shelf();
    ~Shelf() {}
    int size() const { return 0; } // how many
    T &get(int at);
};
template <typename T> T &Shelf<T>::get(int at) { int local(int); return items[at]; }
}
template <int N> __global__ void kernel(float *out) {}
"#;
        let facts = extract(text, "a.cu");
        let found: Vec<(&str, &str, usize, &str)> = facts.units[1..]
            .iter()
            .map(|u| (u.name.as_str(), u.kind, u.params.len(), u.doc.as_str()))
            .collect();
        assert_eq!(
            found,
            [
                ("save", "function", 2, "Save it."),
                ("file", "class", 0, ""),
                ("SQUARE", "function", 1, ""),
                ("shop.store.Shelf", "class", 0, "A shelf.\nIt keeps books."),
                ("shop.store.Shelf.Shelf", "method", 0, ""),
                ("shop.store.Shelf.~Shelf", "method", 0, ""),
                ("shop.store.Shelf.size", "method", 0, ""),
                ("shop.store.Shelf.get", "method", 1, ""),
                ("shop.store.Shelf.get#2", "method", 1, ""),
                ("kernel", "function", 1, ""),
            ]
        );
        assert_eq!(facts.units[4].bases, ["Base", "other.Kept"]);
    }

    /// The words are those of a search for whole words, less comments, strings and keywords.
    /// Text the parser can't read and the body of a macro count.
    #[test]
    fn every_word_of_the_code_is_a_use() {
        let text = "#define RUN(x) do { save(x); } while (0)\n\
                    // save in a comment\n\
                    void go(S *s) { save(\"save\"); s->save(); auto f = save; ::save(1); }\n\
                    @@@ save(( @@@\n";
        let facts = extract(text, "a.cpp");
        let kinds: Vec<(SiteKind, Access)> = facts
            .sites
            .iter()
            .filter(|s| s.expr == "save")
            .map(|s| (s.kind, s.access))
            .collect();
        assert_eq!(kinds.len(), 6);
        assert_eq!(kinds[0].0, SiteKind::Macro);
        assert_eq!(kinds[1], (SiteKind::Call, Access::Unspecified));
        assert_eq!(kinds[2], (SiteKind::Call, Access::Method));
        assert_eq!(kinds[3], (SiteKind::Reference, Access::Unspecified));
        assert_eq!(kinds[4], (SiteKind::Call, Access::Path));
    }

    /// The macro before a class's name is no name of the class, and everything keeps its place.
    #[test]
    fn a_class_with_a_macro_is_a_class() {
        let text = "class API_1 Store : public Base { int get(); };\nstruct X final { };\n\
                    class API Y final { };\nclass Z;\nclass A::B { };\nenum class E { };\n";
        let facts = extract(text, "a.h");
        let names: Vec<_> = facts.units[1..].iter().map(|u| u.name.as_str()).collect();
        assert_eq!(names, ["Store", "Store.get", "X", "Y", "A.B", "E"]);
        assert_eq!(facts.units[1].bases, ["Base"]);
        assert!(facts.sites.iter().any(|s| s.expr == "API_1"));
    }

    /// Both forms of an include are listed, and spaces around the `#` do not matter. The macro of
    /// a computed include is no path.
    #[test]
    fn includes_are_listed_as_written() {
        let text = "#include <a/b.h>\n  # include \"c.cuh\"\nint include;\n\
                    #include CONFIG_H\n#include_next <d.h>\n#include_next \"e.h\"\n#include\n";
        assert_eq!(
            includes(text).collect::<Vec<_>>(),
            ["a/b.h", "c.cuh", "d.h", "e.h"]
        );
    }

    /// The lines on which a word is recorded.
    ///
    /// Args:
    /// - `text`: The source.
    /// - `path`: The file's path.
    /// - `word`: The word.
    ///
    /// Returns:
    /// One-based numbers, one per use.
    fn lines(text: &str, path: &str, word: &str) -> Vec<usize> {
        let facts = extract(text, path);
        let sites = facts.sites.iter().filter(|s| s.expr == word);
        sites
            .map(|s| text[..s.start as usize].matches('\n').count() + 1)
            .collect()
    }

    /// The name of a directive is no use of a function with that name, but a call is, also in a
    /// macro. The operator `defined` is told from a function in the same way.
    #[test]
    fn functions_can_be_named_like_directives() {
        let text = "void error(int n);\n#error error\n  # error \"no\"\n\
                    #define FAIL(n) error(n)\n#define TEXT(error) #error\n\
                    void go(void) {\n  error(1);\n}\n#if defined(A) && defined B\n#endif\n\
                    int defined(int n);\nint k(void) { return defined(1); }\n";
        for path in ["a.c", "a.cpp"] {
            assert_eq!(lines(text, path, "error"), [1, 2, 4, 5, 5, 7]);
            assert_eq!(lines(text, path, "defined"), [11, 12]);
        }
    }

    /// `new` is a name in a file that can be C, and a keyword in C++.
    #[test]
    fn keywords_of_cpp_are_names_in_c() {
        let text = "int new(int size);\nint go(void) { return new(1); }\n";
        assert_eq!(lines(text, "a.c", "new"), [1, 2]);
        assert_eq!(lines(text, "a.h", "new"), [1, 2]);
        assert_eq!(lines(text, "a.cpp", "new"), [0; 0]);
        assert_eq!(lines(text, "a.c", "return"), [0; 0]);
    }

    /// A cast in a C++ header is no call of a function, and a call beside it is one. A C source
    /// file has no casts of that form, so there it is a call.
    #[test]
    fn casts_in_headers_are_no_calls() {
        let text = "inline int go(int x) { return static_cast<int>(x) + typeid(x) + size(x); }\n";
        for (path, expected) in [
            ("a.h", vec!["size"]),
            ("a.c", vec!["static_cast", "typeid", "size"]),
        ] {
            let facts = extract(text, path);
            let calls = facts.sites.iter().filter(|s| s.kind == SiteKind::Call);
            let names: Vec<_> = calls.map(|s| s.expr.as_str()).collect();
            assert_eq!(names, expected, "{path}");
            assert_eq!(lines(text, path, "typeid"), [1]);
        }
    }

    /// Strings and comments in the text of a macro hold no uses, and the code beside them does.
    /// Where the end of a string is not certain, every word counts.
    #[test]
    fn strings_and_comments_in_macros_are_no_uses() {
        for (body, uses) in [
            (r#"print("save %d", save(x)) // save it"#, 1),
            (r#"print("a \" save") + save('"') + save("save")"#, 2),
            (r#"print('\"', save(1), "save")"#, 1),
            ("save(x) \\\n  // save \\\n  save", 1),
            ("save(x) /* save */", 1),
            (r##"print(R"(")", save(1), ")")"##, 1),
            (r#"print(" save(1)"#, 1),
        ] {
            let text = format!("#define LOG(x) {body}\n");
            assert_eq!(lines(&text, "a.cpp", "save").len(), uses, "{body}");
        }
    }
}
