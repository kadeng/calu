"""The definitions an edit changes, with their contract as it will be after the edit.

A diff shows the lines that change. The signature and the docstring of the function those
lines belong to are often outside the diff. A checker that asks whether the code still does
what it says then judges without the text that says what it should do. This module finds, for
a Python file before and after an edit, the functions, methods and classes the edit changes and
says for each which part changed:

    before, after  ->  [ChangedDefinition(name, line, header, docstring,
                                          header_changed, docstring_changed, body_changed)]

It reads only the two texts it is given and parses them with the standard library's `ast`;
nothing is imported or run. Other languages yield nothing.
"""

import ast
import copy
import re
from dataclasses import dataclass

type Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
"""A syntax node that carries a contract: a function, a method or a class."""

DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
"""The classes of `Definition`, for `isinstance`."""

MAX_SOURCE_CHARS = 1_000_000
"""Files longer than this are not parsed: a diff in such a file is judged without this help."""


@dataclass(frozen=True)
class ChangedDefinition:
    """One function, method or class that an edit changes."""

    name: str
    """Its dotted name inside the file, e.g. "Parser.parse"."""
    kind: str
    """"function" or "class"."""
    line: int
    """The line of its `def` or `class` keyword in the file after the edit (1-based)."""
    header: str
    """Its source from the first decorator up to its body, after the edit. For a body on the
    header's last line (`def f(a): return a`), that is the text before the body."""
    docstring: str | None
    """Its docstring after the edit, cleaned as `ast.get_docstring` does; None if it has none."""
    header_changed: bool
    """Whether its decorators, name, parameters, type parameters, bases or return annotation
    changed, or whether it is a function, an async function or a class."""
    docstring_changed: bool
    body_changed: bool
    """Whether its code changed, the docstring and nested definitions aside."""

    @property
    def what_changed(self) -> str:
        """One clause that says which parts changed and which did not.

        Returns:
            E.g. "the body changed; the signature and the docstring did not".
        """
        parts = (
            ("signature" if self.kind == "function" else "class line", self.header_changed),
            ("docstring", self.docstring_changed),
            ("body", self.body_changed),
        )
        changed = [name for name, flag in parts if flag]
        same = [name for name, flag in parts if not flag]
        if self.docstring is None and "docstring" in same:
            same.remove("docstring")
        clause = f"the {_and(changed)} changed"
        if same:
            clause += f"; the {_and(same)} did not"
        if self.docstring is None:
            clause += "; it has no docstring"
        return clause


def changed_definitions(before: str, after: str, path: str) -> list[ChangedDefinition]:
    """List the definitions of a Python file that differ between two versions of it.

    A definition counts when it exists in both versions under the same dotted name and its
    header, docstring or own code differs. A definition that is new in `after` is left out: an
    edit that adds it shows all of it. A change inside a nested definition counts for the
    nested one only, so a method's change does not also list its class.

    Of several definitions with one name (`if`/`else` alternatives, a property's getter and
    setter) the last one stands for the name. A change in an earlier one counts for the
    definition around them; at the top level of the file it is not listed.

    Args:
        before: The file's content before the edit.
        after: The file's content after the edit.
        path: The file's name; only `.py` and `.pyi` files are read.

    Returns:
        The changed definitions in the order of the file after the edit. [] for another file
        type, for a file over `MAX_SOURCE_CHARS`, and when either version is not valid Python
        (then there is nothing reliable to say).
    """
    if not path.endswith((".py", ".pyi")):
        return []
    if max(len(before), len(after)) > MAX_SOURCE_CHARS:
        return []
    try:
        old = _definitions(ast.parse(before))
        new_tree = ast.parse(after)
    except SyntaxError, ValueError, RecursionError:
        return []
    lines = _source_lines(after)
    found: list[ChangedDefinition] = []
    for name, node in _definitions(new_tree).items():
        earlier = old.get(name)
        if earlier is None:
            continue
        header_changed = _header_key(node) != _header_key(earlier)
        docstring = ast.get_docstring(node)
        docstring_changed = docstring != ast.get_docstring(earlier)
        body_changed = _body_key(node) != _body_key(earlier)
        if not (header_changed or docstring_changed or body_changed):
            continue
        found.append(
            ChangedDefinition(
                name=name,
                kind="class" if isinstance(node, ast.ClassDef) else "function",
                line=node.lineno,
                header=_header_text(lines, node),
                docstring=docstring,
                header_changed=header_changed,
                docstring_changed=docstring_changed,
                body_changed=body_changed,
            )
        )
    return sorted(found, key=lambda item: item.line)


def definition_names(source: str, path: str) -> list[str] | None:
    """List the dotted names of the functions, methods and classes a Python file defines.

    Args:
        source: The file's content.
        path: The file's name; only `.py` and `.pyi` files are read.

    Returns:
        The names in no particular order, e.g. `["Parser", "Parser.parse", "main"]`. None for
        another file type, for a file over `MAX_SOURCE_CHARS` and for a file that is not valid
        Python: then calu knows nothing about its definitions, which is different from knowing
        that it has none ([]).
    """
    if not path.endswith((".py", ".pyi")) or len(source) > MAX_SOURCE_CHARS:
        return None
    try:
        return list(_definitions(ast.parse(source)))
    except SyntaxError, ValueError, RecursionError:
        return None


def parsed_definitions(source: str, path: str) -> tuple[ast.Module, dict[str, Definition]] | None:
    """Parse a Python file and map its functions, methods and classes to their syntax nodes.

    Args:
        source: The file's content.
        path: The file's name; only `.py` and `.pyi` files are read.

    Returns:
        The module's syntax tree and dotted name -> node. None in the cases where
        `definition_names` returns None.
    """
    if not path.endswith((".py", ".pyi")) or len(source) > MAX_SOURCE_CHARS:
        return None
    try:
        tree = ast.parse(source)
        return tree, _definitions(tree)
    except SyntaxError, ValueError, RecursionError:
        return None


def definition_lines(source: str, path: str) -> dict[str, int] | None:
    """Map the functions, methods and classes of a Python file to the lines they start on.

    Args:
        source: The file's content.
        path: The file's name; only `.py` and `.pyi` files are read.

    Returns:
        Dotted name -> the 1-based line of its `def` or `class` keyword. None in the cases
        where `definition_names` returns None.
    """
    if not path.endswith((".py", ".pyi")) or len(source) > MAX_SOURCE_CHARS:
        return None
    try:
        return {name: node.lineno for name, node in _definitions(ast.parse(source)).items()}
    except SyntaxError, ValueError, RecursionError:
        return None


def _definitions(tree: ast.AST, prefix: str = "") -> dict[str, Definition]:
    """Collect the definitions of a syntax tree by dotted name.

    Args:
        tree: A module or a definition.
        prefix: The dotted name of `tree`, with a trailing dot, or "" for a module.

    Returns:
        Dotted name -> node, for every function, method and class at any depth. Of two
        definitions with the same name (an overload, a property setter) the last one is kept,
        which is the one the name refers to at run time.
    """
    found: dict[str, Definition] = {}
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, DEFINITIONS):
            name = prefix + node.name
            found[name] = node
            found.update(_definitions(node, name + "."))
        elif not isinstance(node, ast.expr):
            # Definitions inside `if`, `try` and `with` blocks belong to the enclosing scope.
            found.update(_definitions(node, prefix))
    return found


def _source_lines(source: str) -> list[str]:
    """Split a Python file into the lines that the syntax tree counts.

    `str.splitlines` also splits at a form feed and at other characters that end no line in
    Python, so its line numbers can differ from those of the tree.

    Args:
        source: The file's content.

    Returns:
        The lines without their line ends.
    """
    return re.split(r"\r\n|\r|\n", source)


def _first_line(node: ast.stmt) -> int:
    """Return the line a statement starts on, its decorators included.

    Args:
        node: A statement.

    Returns:
        The 1-based line.
    """
    if isinstance(node, DEFINITIONS):
        return min([node.lineno, *(d.lineno for d in node.decorator_list)])
    return node.lineno


def _header_text(lines: list[str], node: Definition) -> str:
    """Cut the header of a definition out of its file.

    Args:
        lines: The file's lines (`_source_lines`).
        node: A definition of that file.

    Returns:
        The text from the first decorator up to the body, as written, without trailing
        whitespace. A body that starts on a line of the header is left out.
    """
    body = node.body[0]
    end = _first_line(body) - 1
    header = lines[_first_line(node) - 1 : end]
    if end == body.lineno - 1:  # else the body starts with a decorator, on a line of its own
        # The column counts UTF-8 bytes.
        header.append(lines[end].encode()[: body.col_offset].decode())
    return "\n".join(header).rstrip()


def _header_key(node: Definition) -> str:
    """Render what a definition's header says, independent of layout.

    Args:
        node: A function or class definition.

    Returns:
        A text that is equal for two headers that differ only in formatting.
    """
    header = copy.copy(node)
    header.body = []
    return ast.dump(header)


def _body_key(node: Definition) -> str:
    """Render a definition's own code, without its docstring and nested definitions.

    Args:
        node: A function or class definition.

    Returns:
        A text that is equal for two bodies that differ only in formatting, comments, the
        docstring, or the inside of a nested definition, also one inside an `if`, `try` or
        `with` block. Of nested definitions with the same name only the last is left out this
        way, the one `_definitions` keeps; the others belong to this body.
    """
    body: list[ast.stmt] = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    nested = {id(definition) for definition in _definitions(node).values()}
    return "|".join(ast.dump(_without_definitions(part, nested)) for part in body)


def _without_definitions(node: ast.AST, nested: set[int]) -> ast.AST:
    """Replace chosen definitions in a statement by their names.

    Args:
        node: A statement or a part of one, such as an `except` clause. It is not changed.
        nested: The `id` of each definition to replace.

    Returns:
        For a definition of `nested`, a syntax node with only its name. For an expression,
        `node` itself. Otherwise a copy in which the definitions of `nested`, at any depth, are
        replaced this way.
    """
    if isinstance(node, DEFINITIONS) and id(node) in nested:
        return ast.Name(f"<definition {node.name}>")
    if isinstance(node, ast.expr):
        return node
    result = copy.copy(node)
    for name, value in ast.iter_fields(node):
        if isinstance(value, list):
            parts = [
                _without_definitions(p, nested) if isinstance(p, ast.AST) else p for p in value
            ]
            setattr(result, name, parts)
    return result


def _and(words: list[str]) -> str:
    """Join words as an English list.

    Args:
        words: One or more words.

    Returns:
        "a", "a and b" or "a, b and c".
    """
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]
