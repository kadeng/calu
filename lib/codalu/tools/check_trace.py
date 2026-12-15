"""Compare calls observed in Calu's process identity tests with static results.

Run with the Calu test environment. The trace stays in memory. No observed
edges are sent to the worker. A missed caller or failed test fails the script.
"""

import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
BINARY = os.getenv("CODALU", HERE / "target/release/codalu")
sys.path.insert(0, str(HERE / "python"))
from codalu import Worker, missing_edges, observations  # ruff: ignore[module-import-not-at-top-of-file]

TEST = "tests/unit/test_machine.py"
SOURCE = "src/calu/machine.py"


def main():
    """Return the test exit status or fail when a project edge is missing."""
    with Worker(BINARY) as worker:
        snapshot = worker.call(
            "open", root=str(ROOT), analysis=[SOURCE, TEST], source_roots=["src"]
        )
        if snapshot["coverage_gaps"]:
            print(snapshot["coverage_gaps"])
            return 1
        view = snapshot["view"]
        with observations(ROOT, view, source_roots=["src"]) as edges:
            status = pytest.main(["-q", str(ROOT / TEST)])
        if status:
            return status
        calls = [
            e
            for e in edges
            if e["target"].startswith("calu.machine.")
            and e["owner"].startswith(("tests.unit.test_machine.test_", "calu.machine."))
        ]
        missed = list(missing_edges(worker, view, calls))
        print(f"{len(calls)} observed calls, {len(missed)} unexplained")
        for edge in missed:
            print(edge)
        return int(not calls or bool(missed))


if __name__ == "__main__":
    sys.exit(main())
