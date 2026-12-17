"""Compare codalu's Python parser with CPython's own parser, file by file.

Run it with the interpreter whose grammar is the reference, in isolated mode::

    codalu parse-check --no-ignore --only python --jsonl out.jsonl DIR...
    python -I lib/codalu/tools/compare_python.py out.jsonl

The script reads the records that ``codalu parse-check`` wrote, parses each of their files
with ``ast.parse`` and prints where the two parsers disagree about valid syntax. It runs no
code of the files it reads.
"""

import ast
import json
import sys
import warnings
from collections import Counter
from pathlib import Path


def reference(path: Path) -> tuple[bool, str]:
    """Parse one file with CPython's parser without executing it.

    Suppresses Python syntax and deprecation warnings while parsing.

    Args:
        path: The file to read and parse.

    Returns:
        A ``(accepted, reason)`` pair: whether CPython accepts the file, and a
        short error description if it does not. Files that cannot be read,
        decoded, or parsed without exhausting recursion or memory count as not
        accepted.
    """
    try:
        data = path.read_bytes()
    except OSError as error:
        return False, f"unreadable: {error}"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            ast.parse(data, filename=str(path))
    except SyntaxError as error:
        return False, f"line {error.lineno}: {error.msg}"
    except (ValueError, RecursionError, MemoryError) as error:
        return False, f"{type(error).__name__}: {error}"
    return True, ""


def main(arguments: list[str]) -> int:
    """Print the parser comparison for the records of one ``codalu parse-check`` run.

    Reads the JSON-lines file and every Python file referenced in it, parses
    each with CPython's ``ast.parse``, and prints aggregate outcome counts plus
    up to ``LIMIT`` disagreements of each kind to stdout.

    Args:
        arguments: The command line without the program name: the path of the
            JSON lines file, and optionally the number of disagreements to
            print per kind (default 40).

    Returns:
        The exit code: 0 after a comparison, 2 for a wrong command line.

    Raises:
        ValueError: The optional limit wasn't an integer or a record wasn't valid JSON.
        OSError: Reading the records file failed.
    """
    if not 1 <= len(arguments) <= 2:
        print("usage: compare_python.py RECORDS.jsonl [LIMIT]", file=sys.stderr)
        return 2
    limit = int(arguments[1]) if len(arguments) == 2 else 40
    counts: Counter[str] = Counter()
    disagreements: dict[str, list[str]] = {
        "codalu rejects, CPython accepts": [],
        "codalu accepts, CPython rejects": [],
    }
    outcomes: Counter[str] = Counter()

    with Path(arguments[0]).open(encoding="utf-8") as records:
        for line in records:
            record = json.loads(line)
            if record["language"] != "python":
                continue
            outcomes[record["outcome"]] += 1
            # "unsupported" still means Codalu parsed the syntax without syntax errors.
            accepted_here = record["outcome"] in ("clean", "unsupported")
            accepted_there, reason = reference(Path(record["path"]))
            first = record["problems"][0] if record["problems"] else {"line": 0, "message": ""}
            if accepted_here and accepted_there:
                counts["both accept"] += 1
            elif not accepted_here and not accepted_there:
                counts["both reject"] += 1
            elif accepted_there:
                counts["codalu rejects, CPython accepts"] += 1
                where = f"{record['outcome']} at line {first['line']}"
                disagreements["codalu rejects, CPython accepts"].append(
                    f"{record['path']}: {where}: {first['message']}"
                )
            else:
                counts["codalu accepts, CPython rejects"] += 1
                disagreements["codalu accepts, CPython rejects"].append(
                    f"{record['path']}: CPython: {reason}"
                )

    print(f"reference: CPython {sys.version.split()[0]}")
    print(
        "codalu outcomes:", ", ".join(f"{name} {count}" for name, count in sorted(outcomes.items()))
    )
    for name in (
        "both accept",
        "both reject",
        "codalu rejects, CPython accepts",
        "codalu accepts, CPython rejects",
    ):
        print(f"{name}: {counts[name]}")
    for name, lines in disagreements.items():
        if lines:
            print(f"\n{name} ({len(lines)}):")
            for text in lines[:limit]:
                print(" ", text)
            if len(lines) > limit:
                print(f"  ... and {len(lines) - limit} more")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
