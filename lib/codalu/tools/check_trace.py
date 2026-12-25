"""Compare a trusted Calu test run with the callers Codalu finds in source.

Run this script in Calu's test environment to validate static caller recall
against real runtime execution. It adds the target checkout's ``src/`` to
``sys.path``, runs pytest in-process while profiling the calling thread with
``sys.setprofile`` (via ``codalu.observations``), starts a local Codalu worker
(using ``CODALU`` or ``target/release/codalu``), and prints match counts plus
the unexplained call sites to stdout. With ``--core`` it lists only those that
Codalu ruled out and counts the others. The worker sees target names (and caller
IDs for convention checks) but never receives runtime observations.

Importing this script adds ``lib/codalu/python`` to ``sys.path`` and reads
``CODALU``.
"""

import argparse
import os
import sys
from collections import Counter
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
BINARY = os.getenv("CODALU", HERE / "target/release/codalu")
sys.path.insert(0, str(HERE / "python"))
from codalu import Worker, compare_observations, observations  # ruff: ignore[module-import-not-at-top-of-file]

# Each entry names a test file and the implementations it exercises. Select
# endpoints across the whole group so calls between implementations count too.
SUITES = {
    "bus": ("bus",),
    "change_queue": ("change_queue",),
    "conversation_settings": ("conversation_settings",),
    "debuglog": ("debuglog",),
    "decoys": ("decoys",),
    "dirty_files": ("dirty_files",),
    "edit_place": ("steps",),
    "honesty_graph": ("honesty_graph",),
    "machine": ("machine",),
    "model_choice": ("model_choice",),
    "narrator": ("context.narrator",),
    "projects_dir": ("projects_dir",),
    "refindex_combined": (
        "refindex.combined",
        "refindex.judge",
        "refindex.model",
        "refindex.search",
    ),
    "run_state": ("run_state",),
    "symbols": ("checkers.symbols",),
    "temp_rules": ("temp_rules",),
    "tui_model": ("tui.model", "tui.scenarios", "tui.fake", "tui.capabilities"),
    "turns": ("context.turns",),
    "unit_ledger": ("unit_ledger",),
    "unit_texts": ("unit_texts",),
    "context_limits": ("context.builder", "context.turns"),
}

# Core integration-level unit test suites exercising session orchestration,
# gate routing, honesty tracking, IDE bridge, TUI actions, and web helpers
# against the entire `src/calu` index (not a narrow file slice).
CORE_SUITES = (
    "gate",
    "dependents",
    "honesty_state",
    "honesty_scope",
    "ide_bridge",
    "ide_files",
    "ide_fs_bridge",
    "tui_actions",
    "web_git",
    "web_methods",
    "session",
)


# Timing- or sandbox-sensitive tests in CORE_SUITES skipped under sys.setprofile.
CORE_SKIP = (
    "not test_held_steps_are_held_again_when_one_of_them_escalates "
    "and not test_the_session_of_the_workspace_is_found_through_its_token_free_socket "
    "and not test_the_manifest_of_a_git_tree_leaves_out_ignored_files "
    "and not test_a_file_is_read_in_ranges"
)


def main():
    """Profile the process identity tests or a larger selection of unit tests.

    Read the checkout named by --root (the parent Calu tree by default).
    Add its source directory to the import path and run pytest in this
    process, including normal test fixtures and cache writes. --expanded
    exercises all twenty-one leaf unit test suites in SUITES. --core indexes
    the entire `src/calu` tree and traces core orchestration suites (gate,
    session, dependents, honesty, IDE bridge, TUI actions, web). Print counts
    by static answer and list each unexplained caller and line. With --core,
    list only the unexplained calls at a line that Codalu ruled out. The
    others, including those whose impact request failed, are only counted, as
    "without static site", and don't fail the run. With --ty, the answers are those
    codalu gives with the help of a type checker.

    Returns:
        Pytest's failure code, 1 on a gap, changed input, empty sample or
        unexplained edge (with --core: a ruled-out one), or 0 otherwise.

    Raises:
        RuntimeError: The worker or profiler couldn't complete the check.
        OSError: Starting or communicating with the worker failed.
        ValueError: The worker rejected a request.
        SystemExit: Help was requested or a required file is missing.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=HERE.parents[1], help="trusted Calu checkout")
    parser.add_argument(
        "--expanded", action="store_true", help="trace all twenty-one leaf unit test suites"
    )
    parser.add_argument(
        "--core",
        action="store_true",
        help="index all of src/calu and trace core Calu orchestration suites",
    )
    parser.add_argument(
        "--ty",
        type=Path,
        help="also ask this `ty` program about the sites codalu can't decide",
    )
    parser.add_argument(
        "--suites", nargs="+", metavar="NAME", help="with --core: trace tests/unit/test_NAME.py"
    )
    options = parser.parse_args()
    root = options.root.resolve()
    asked = {}
    if options.ty:
        setup = {
            "kind": "ty",
            "program": str(options.ty.resolve()),
            "source_roots": ["src", "."],
            "environment": str(root / ".venv"),
        }
        asked["type_oracles"] = {"python": setup}
    if options.core:
        tests = [f"tests/unit/test_{name}.py" for name in options.suites or CORE_SUITES]
        analysis = ["src/calu", *tests]
        for path in tests:
            if not (root / path).is_file():
                parser.error(f"missing {root / path}")
        targets = ("calu.",)
        callers = ("calu.", *(path[:-3].replace("/", ".") + "." for path in tests))
    else:
        suites = SUITES if options.expanded else {"machine": SUITES["machine"]}
        tests = [f"tests/unit/test_{name}.py" for name in suites]
        modules = sorted({f"calu.{mod}" for group in suites.values() for mod in group})
        sources = ["src/" + m.replace(".", "/") + ".py" for m in modules]
        if options.expanded:
            # Include package initializers and shared helpers imported through
            # re-exports so the full call paths remain indexed without gaps.
            sources.extend(
                [
                    "src/calu/context/__init__.py",
                    "src/calu/lazy.py",
                    "src/calu/refindex/__init__.py",
                ]
            )
        for path in tests + sources:
            if not (root / path).is_file():
                parser.error(f"missing {root / path}")
        analysis = sources + tests
        targets = tuple(m + "." for m in modules)
        callers = targets + tuple(path[:-3].replace("/", ".") + "." for path in tests)
    sys.path.insert(0, str(root / "src"))
    with Worker(BINARY) as worker:
        snapshot = worker.call("open", root=str(root), analysis=analysis, source_roots=["src"])
        if snapshot["coverage_gaps"]:
            print(snapshot["coverage_gaps"])
            return 1
        view = snapshot["view"]
        pytest_args = ["-q", "-m", "not live and not browser and not db and not fuzz"]
        if options.core:
            pytest_args.extend(["-k", CORE_SKIP])
        with observations(root, view, source_roots=["src"]) as edges:
            status = pytest.main(pytest_args + [str(root / path) for path in tests])
        if status:
            return status
        # Re-hash all indexed files after pytest so we only compare traces that
        # actually ran against the snapshot we indexed.
        after = worker.call("view", base=view, full_hash=True)
        if after["view"] != view or after["coverage_gaps"]:
            print("The indexed sources changed during the test run.")
            return 1
        # `callers` entries end with "." to avoid prefix collisions (e.g. bus vs bus_extra);
        # checking `owner + "."` also matches top-level module frames such as `calu.machine`.
        calls = [
            e
            for e in edges
            if e["target"].startswith(targets)
            and (e["owner"].startswith(callers) or e["owner"] + "." in callers)
        ]
        counts = Counter()
        missed = []
        for edge, match in compare_observations(worker, view, calls, **asked):
            if match is None:
                missed.append(edge)
            else:
                counts[match] += 1
        print(f"{len(calls)} observed calls to {len({e['target'] for e in calls})} targets")
        print(f"{dict(counts)}, {len(missed)} unexplained")
        if options.core and missed:
            ruled_out = []
            for target in sorted({e["target"] for e in missed}):
                try:
                    imp = worker.call("impact", view=view, targets=[target], **asked)
                except (RuntimeError, ValueError):
                    continue
                ruled_keys = {
                    (s["owner"], s["line"]) for s in imp["sites"] if s["answer"] == "ruled_out"
                }
                for edge in missed:
                    if edge["target"] == target and (edge["owner"], edge["line"]) in ruled_keys:
                        ruled_out.append(edge)
            print(
                f"  breakdown: {len(ruled_out)} falsely ruled_out, "
                f"{len(missed) - len(ruled_out)} without static site (callbacks/wrappers/aliases)"
            )
            for edge in ruled_out:
                print(f"  RULED_OUT: {edge['owner']} line {edge['line']} -> {edge['target']}")
            return int(not calls or bool(ruled_out))
        for edge in missed:
            location = f"{edge['owner']} line {edge['line']}"
            if "column" in edge:
                location += f" column {edge['column']}"
            print(f"{location} -> {edge['target']}")
        return int(not calls or bool(missed))


if __name__ == "__main__":
    sys.exit(main())
