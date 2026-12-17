"""Write the string literals and doctest examples of Python files as snippet files.

The test suites of CPython and of other projects keep their hard syntax cases in strings:
code that they pass to ``compile``, and doctest examples in docstrings. This script turns
each of them into a file of its own, so that ``codalu parse-check`` and
``compare_python.py`` can compare the parsers on them::

    python -I lib/codalu/tools/extract_python_snippets.py OUT_DIR ROOT...

Most snippets are no Python at all. That does not matter: the comparison counts only the
snippets on which the two parsers disagree. The script runs no code of the files it reads.
"""

import ast
import doctest
import hashlib
import sys
import textwrap
import warnings
from pathlib import Path

MAX_CHARS = 20_000
"""A longer string is left out."""


def snippets_of(source: bytes) -> set[str]:
    """Collect string literals and doctest examples from one Python file without running it.

    Suppresses parser warnings (such as invalid escape ``SyntaxWarning``s) while
    walking the AST.

    Args:
        source: Raw bytes of the Python source file.

    Returns:
        Every string literal of 2 to ``MAX_CHARS`` characters, its dedented
        form, and the source of every doctest example found in those strings.
        Empty if CPython cannot parse the file.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return set()
    found: set[str] = set()
    parser = doctest.DocTestParser()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        text = node.value
        if not 2 <= len(text) <= MAX_CHARS:
            continue
        found.add(text)
        found.add(textwrap.dedent(text))
        if ">>>" in text:
            try:
                examples = parser.get_examples(text)
            except ValueError:
                continue
            found.update(example.source for example in examples)
    return found


def main(arguments: list[str]) -> int:
    """Write deduplicated snippets from all Python files below the roots into ``OUT_DIR``.

    Each unique snippet is written once under ``OUT_DIR/<sha1[:2]>/<sha1>.py``,
    creating parent directories as needed. Unreadable source files and snippets
    that cannot encode as UTF-8 (for example lone surrogates) are skipped. Prints
    a one-line summary to stdout.

    Args:
        arguments: The command line without the program name: the output
            directory, followed by one or more source root directories to walk.

    Returns:
        The exit code: 0 after writing, 2 for a wrong command line.
    """
    if len(arguments) < 2:
        print("usage: extract_python_snippets.py OUT_DIR ROOT...", file=sys.stderr)
        return 2
    out = Path(arguments[0])
    seen: set[str] = set()
    files = 0
    for root in arguments[1:]:
        for path in sorted(Path(root).rglob("*.py")):
            try:
                source = path.read_bytes()
            except OSError:
                continue
            files += 1
            for text in snippets_of(source):
                try:
                    data = text.encode("utf-8")
                except UnicodeEncodeError:
                    continue
                name = hashlib.sha1(data, usedforsecurity=False).hexdigest()
                if name in seen:
                    continue
                seen.add(name)
                target = out / name[:2] / f"{name}.py"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
    print(f"{len(seen)} snippets from {files} files written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
