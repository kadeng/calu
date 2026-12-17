"""Check known users of changed contracts in Calu history using only git and codalu.

Each case materializes selected tracked source files from ``git show`` into a
temporary checkout and invokes the ``codalu`` CLI (from ``CODALU`` or
``target/release/codalu``). The worker only reads those files. This script
neither modifies the repository nor executes historical code; it prints one
JSON record per case to stdout and exits with an error if an expected caller
is missing.
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BINARY = Path(os.getenv("CODALU", HERE / "target/release/codalu"))
CASES = [
    (
        "67436087",
        "calu/machine.py",
        "calu/cli.py",
        "calu.machine.calu_processes",
        {"calu.cli.cmd_uninstall", "calu.cli._stop_db_after_serve"},
    ),
    (
        "958c6032",
        "calu/store/memory.py",
        "calu/store/__init__.py",
        "calu.store.memory",
        {"calu.store"},
    ),
]


def source(revision, path):
    """Read a tracked source file through git show without changing the checkout.

    Args:
        revision: Local Calu revision to inspect.
        path: File path relative to the historical src directory.

    Returns:
        Source text with the subprocess's newline decoding.

    Raises:
        subprocess.CalledProcessError: Git couldn't resolve the revision or path.
        OSError: Git couldn't be started.
    """
    return subprocess.check_output(["git", "show", f"{revision}:src/{path}"], cwd=HERE, text=True)


def check(rev, edited, caller, target, expected):
    """Replay an edit on a temporary two-file checkout using Git and codalu.

    Only the edited path changes. Print revision, target, site counts and
    timing after verifying the expected callers in both versions.

    Args:
        rev: Commit containing the edit. Its first parent supplies the old files.
        edited: Changed path relative to src.
        caller: Unchanged caller path relative to src.
        target: Qualified module or definition to inspect.
        expected: Caller IDs required to reach the target on both sides.

    Raises:
        AssertionError: An expected caller was missing in at least one view.
        subprocess.CalledProcessError: Git or codalu returned an error.
        ValueError: Codalu's output was not valid JSON.
        OSError: A file or subprocess operation failed.
    """
    with tempfile.TemporaryDirectory() as tmp:
        for path in (edited, caller):
            file = Path(tmp, path)
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_text(source(rev + "^", path))
        params = {"files": {edited: source(rev, edited)}, "targets": [target]}
        reply = json.loads(
            subprocess.check_output([BINARY, "query", "impact", tmp, json.dumps(params)], text=True)
        )
        for view in ("old", "view"):
            owners = {
                s["owner"]
                for s in reply["sites"]
                if s["view"] == reply[view] and s["answer"] == "reaches"
            }
            if expected - owners:
                raise AssertionError((rev, view, expected - owners))
        print(
            json.dumps(
                {
                    "revision": rev,
                    "target": target,
                    "counts": reply["counts"],
                    "query_us": reply["query_us"],
                }
            )
        )


if __name__ == "__main__":
    for case in CASES:
        check(*case)
