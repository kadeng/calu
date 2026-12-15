"""Check known users of changed contracts in Calu history using only git and codalu.

Each case materializes selected tracked source files in a temporary checkout. The
worker only reads these files. The test neither changes the repository nor executes
historical code. Print one JSON record per case and fail on a missing use.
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
    """Return a tracked UTF-8 blob from Calu without checking out the commit."""
    return subprocess.check_output(["git", "show", f"{revision}:src/{path}"], cwd=HERE, text=True)


def check(rev, edited, caller, target, expected):
    """Query both versions in a temporary directory and print the result.

    Raises:
        AssertionError: The worker missed an expected caller.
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
