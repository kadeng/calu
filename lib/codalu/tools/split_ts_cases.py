"""Split the test cases of the TypeScript compiler into the files they stand for.

A case of the compiler's test suite is one text that can hold several files. A comment
``// @filename: name.ts`` starts each of them. A parser has to get each file on its own,
because a case mixes TypeScript, JavaScript, JSX and JSON. This script writes them out::

    python -I lib/codalu/tools/split_ts_cases.py OUT_DIR CASES_DIR...

Each case becomes a directory ``OUT_DIR/<suite>/<case>/`` with its files. ``<suite>`` is the
last component of the resolved ``CASES_DIR``, and ``<case>`` is the path of the case below
it with its ending, so that ``a/x.ts``, ``b/x.ts`` and ``b/x.tsx`` stay apart. A case without
the comment becomes one file with the case's own name. Only files that a TypeScript parser
reads are written. The script runs no code of the files it reads.
"""

import re
import sys
from pathlib import Path, PurePosixPath

FILENAME = re.compile(r"^[ \t]*//[ \t]*@filename[ \t]*:[ \t]*(\S.*?)[ \t]*$", re.IGNORECASE)
"""A line that starts a new file inside a case."""

PARSED = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
"""The endings of the files that are written."""


def split(text: str, own_name: str) -> list[tuple[str, str]]:
    """Split the text of one case into its files.

    Args:
        text: The text of the case.
        own_name: The file name of the case, used when the text names no file.

    Returns:
        The files as pairs of name and content, in the order of the text. The lines before
        the first ``@filename`` comment hold options only and belong to no file, unless
        there is no such comment at all.
    """
    files: list[tuple[str, list[str]]] = []
    for line in text.splitlines(keepends=True):
        found = FILENAME.match(line.rstrip("\r\n"))
        if found:
            files.append((found.group(1), []))
        elif files:
            files[-1][1].append(line)
    if not files:
        return [(own_name, text)]
    return [(name, "".join(lines)) for name, lines in files]


def safe_relative(name: str) -> PurePosixPath | None:
    """Turn a file name from a test case into a relative path confined below the case directory.

    Replaces backslashes with ``/``, drops empty, ``.``, and ``..`` path
    components (so ``/abs`` and ``//server`` become relative), and replaces ``:``
    with ``_`` (sanitizing Windows drive prefixes such as ``C:``) so writing under
    ``OUT_DIR`` stays portable and cannot escape the output directory.

    Args:
        name: The file name as written in ``@filename``, absolute or relative,
            with either slash convention.

    Returns:
        A sanitized relative ``PurePosixPath``, or ``None`` if no path segments
        remain.
    """
    parts = [
        part.replace(":", "_")
        for part in name.replace("\\", "/").split("/")
        if part not in ("", "..", ".")
    ]
    return PurePosixPath(*parts) if parts else None


def main(arguments: list[str]) -> int:
    """Write the parsed TS/JS files of all cases below the given directories into ``OUT_DIR``.

    Reads each file as UTF-8 (stripping an optional BOM and skipping non-UTF-8
    files), creates ``OUT_DIR/<suite>/<case>/...`` directories as needed (the layout
    of the module docstring), writes matching TypeScript/JavaScript files, and prints
    a one-line summary to stdout. Two case directories with the same last component
    would write to the same place, so they are refused before anything is written.

    Args:
        arguments: The command line without the program name: the output
            directory, followed by one or more case directories to walk.

    Returns:
        The exit code: 0 after writing, 2 for a wrong command line, which includes
        case directories with the same last component.
    """
    if len(arguments) < 2:
        print("usage: split_ts_cases.py OUT_DIR CASES_DIR...", file=sys.stderr)
        return 2
    out = Path(arguments[0])
    roots = [Path(argument).resolve() for argument in arguments[1:]]
    if len({root.name for root in roots}) < len(roots):
        print("the case directories need different last components", file=sys.stderr)
        return 2
    cases = written = 0
    for root in roots:
        for case in sorted(path for path in root.rglob("*") if path.is_file()):
            try:
                text = case.read_bytes().decode("utf-8-sig")
            except UnicodeDecodeError:
                continue
            cases += 1
            for name, content in split(text, case.name):
                relative = safe_relative(name)
                if relative is None or not relative.name.endswith(PARSED):
                    continue
                target = out / root.name / case.relative_to(root) / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                written += 1
    print(f"{written} files from {cases} cases written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
