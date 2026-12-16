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
    """Run the Calu process-identity unit tests with current-thread profiling.

    Read the working tree and launch a local codalu worker and in-process
    pytest. Pytest can write its cache and print test diagnostics. Report
    index gaps, call counts and the names and lines of unexplained calls.
    The worker receives the target names without the expected call sites.

    Returns:
        Pytest's failure code, 1 on a gap, empty sample or unexplained edge,
        or 0 when all selected observed calls are accounted for.

    Raises:
        RuntimeError: The worker or profiler couldn't complete the check.
        OSError: Starting or communicating with the worker failed.
        ValueError: The worker rejected a request.
    """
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
