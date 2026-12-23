"""The program that `grep_files` starts to match a regular expression.

It runs in a process of its own because Python cannot stop a regular expression that
backtracks forever; the caller kills the process instead. Standard library only.

Input on stdin, as JSON: `{"pattern": ..., "files": [[name, path], ...], "limit": N}`.
Output on stdout, as JSON: the lines that match, each as `name:line number:text`.
"""

import json
import re
import sys

MAX_FILE_BYTES = 1024 * 1024
"""A larger file is skipped, like one that is not UTF-8 text."""

MAX_LINE_CHARS = 300
"""How much of a matching line is shown."""


def matches(pattern: str, files: list[list[str]], limit: int) -> list[str]:
    """Search files line by line.

    A file is skipped without a word if it cannot be read, is larger than `MAX_FILE_BYTES`,
    contains a NUL byte or is not UTF-8.

    Args:
        pattern: The regular expression.
        files: Pairs of the name to show and the path to read.
        limit: The most lines to return.

    Returns:
        The matching lines, in the order of the files, each as `name:line number:text` with the
        text cut to `MAX_LINE_CHARS`.

    Raises:
        re.error: If `pattern` is no regular expression.
    """
    expression = re.compile(pattern)
    found: list[str] = []
    for name, path in files:
        try:
            with open(path, "rb") as handle:
                raw = handle.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES or b"\0" in raw:
                continue
            text = raw.decode("utf-8")
        except OSError, UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if expression.search(line):
                found.append(f"{name}:{number}:{line[:MAX_LINE_CHARS]}")
                if len(found) == limit:
                    return found
    return found


if __name__ == "__main__":
    asked = json.load(sys.stdin)
    try:
        json.dump(matches(asked["pattern"], asked["files"], asked["limit"]), sys.stdout)
    except re.error as exc:
        sys.exit(f"not a regular expression: {exc}")
