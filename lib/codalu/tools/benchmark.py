"""Measure two-view queries and verify them against independent cold builds.

This tool copies supported sources into a temporary directory, then edits only
that disposable copy. It starts local ``codalu`` workers (never importing or
building the target project) and prints JSON-lines timings, memory readings,
and verification results. Explicit dependency roots, if provided via
``--settings``, remain read-only. Use a directory you trust for benchmark input.

Importing this module adds ``lib/codalu/python`` to ``sys.path``.
"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "python"))
from codalu import Worker  # ruff: ignore[module-import-not-at-top-of-file]

EXTENSIONS = {
    ".py",
    ".pyi",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mts",
    ".cts",
    ".mjs",
    ".cjs",
    ".rs",
    ".kt",
    ".kts",
    ".java",
    ".cs",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".cxx",
    ".hh",
    ".hpp",
    ".hxx",
    ".inl",
    ".ipp",
    ".cu",
    ".cuh",
    ".yml",
    ".yaml",
    ".json",
    ".xml",
}


def copy_sources(source, dest):
    """Make a disposable copy for destructive edits.

    Create directories and copy supported regular files with timestamps.
    Skip symlinks and Git metadata.

    Args:
        source: Project directory to walk without running project code.
        dest: Writable, empty directory outside the source tree.

    Returns:
        LF count across copied files, including files outside the requested scope.

    Raises:
        OSError: A selected file couldn't be read or copied.
    """
    lines = 0
    for root, dirs, files in os.walk(source):
        dirs[:] = [name for name in dirs if name != ".git" and not Path(root, name).is_symlink()]
        for name in files:
            file = Path(root, name)
            if file.suffix not in EXTENSIONS or file.is_symlink() or not file.is_file():
                continue
            to = dest / file.relative_to(source)
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, to)
            lines += to.read_bytes().count(b"\n")
    return lines


def memory(worker):
    """Sample memory usage for the worker without requiring a platform package.

    Args:
        worker: Running codalu client whose process to inspect.

    Returns:
        Current and peak resident memory in KiB on Linux, otherwise an empty map.

    Raises:
        OSError: Process metadata disappeared or couldn't be read.
    """
    if sys.platform != "linux":
        return {}
    status = Path("/proc", str(worker.child.pid), "status")
    if not status.is_file():
        return {}
    return {
        row.split(":")[0]: int(row.split()[1])
        for row in status.read_text().splitlines()
        if row.startswith(("VmHWM:", "VmRSS:"))
    }


def timed(worker, method, **params):
    """Send a request and print aggregate results, memory and timings as one JSON line.

    Args:
        worker: Running codalu client.
        method: Method to measure, with its ordinary side effects on worker handles.
        params: Parameters to forward to the method.

    Returns:
        Response with machine-dependent timing fields removed for comparison.

    Raises:
        ValueError: The worker rejected the input.
        RuntimeError: The worker stopped or timed out.
        OSError: A pipe, process status read or output operation failed.
    """
    start = time.perf_counter_ns()
    result = worker.call(method, **params)
    elapsed = (time.perf_counter_ns() - start) // 1000
    info = {k: result.pop(k) for k in ("query_us", "build_us", "timings_us") if k in result}
    summary = {
        k: result[k]
        for k in (
            "counts",
            "unknown_causes",
            "review_owners",
            "files",
            "units",
            "sites",
            "obligations",
        )
        if isinstance(result.get(k), (dict, int))
    }
    if isinstance(result.get("obligations"), list):
        summary["obligations"] = len(result["obligations"])
    print(
        json.dumps(
            dict(
                method=method,
                round_trip_us=elapsed,
                **info,
                **summary,
                gaps=len(result["coverage_gaps"]),
                memory_kib=memory(worker),
            )
        ),
        flush=True,
    )
    return result


def check_review(worker, before, after, target, caller, extra):
    """Verify both the change and the review evidence on a pair of snapshots.

    Print aggregate timings for changes and impact. A covered site must
    have an active obligation in the same view.

    Args:
        worker: Running worker that owns the handles.
        before: Original snapshot ID.
        after: Edited snapshot ID.
        target: Qualified definition expected among change candidates.
        caller: Optional known caller that must reach the target in the original view.
        extra: Additional targets for the impact request.

    Returns:
        Change and impact responses with timing fields removed.

    Raises:
        AssertionError: The target, caller or supporting obligation was missing.
        ValueError: The worker rejected the query.
        RuntimeError: The worker stopped or timed out.
        OSError: A pipe, process status read or output operation failed.
    """
    changes = timed(worker, "changes", old=before, new=after)
    assert target in changes["candidates"], (target, "absent from changes")
    response = timed(worker, "impact", old=before, new=after, targets=[target, *extra])
    active = {(o["view"], o["implementation"], o["declaration"]) for o in response["obligations"]}
    for s in response["sites"]:
        if s["answer"] == "covered":
            assert (s["view"], s["target"], s["declaration"]) in active, "unwitnessed covered call"
    if caller:
        sites = [
            s
            for s in response["sites"]
            if s["view"] == before
            and s["target"] == target
            and s["owner"] == caller
            and s["answer"] in {"reaches", "covered"}
        ]
        assert sites, (target, "missing known caller", caller)
    return changes, response


def edits(unit, source):
    """Prepare independent edits of one definition without modifying any files.

    Include a same-size documentation change when its literal text can be
    located. The rename changes the function identifier in the header.
    The last edit leaves an unmatched opening parenthesis at EOF.

    Args:
        unit: Worker outline entry for a named function.
        source: Original file bytes matching the unit's UTF-8 ranges.

    Yields:
        Trial label and full replacement bytes relative to the original source.

    Raises:
        ValueError: The signature or its name couldn't be located.
    """
    start, end = unit["start"], unit["end"]
    doc = unit["doc"].splitlines()
    if doc:
        # Swap the case of one ASCII letter in the docstring to create a
        # same-byte-length edit; paired with os.utime, this tests refresh hashing.
        word = next((line.strip().encode() for line in doc if re.search(r"[A-Za-z]", line)), None)
        if word and (pos := source.find(word, start, end)) >= 0:
            letter = pos + re.search(rb"[A-Za-z]", word).start()
            yield (
                "same_size",
                source[:letter] + source[letter : letter + 1].swapcase() + source[letter + 1 :],
            )
    # Strip enclosing class prefix and `#2`-style disambiguators to match the source header.
    name = unit["name"].split(".")[-1].partition("#")[0].encode()
    signature = unit["signature"].encode()
    header = source.find(signature, start, end)
    match = re.search(rb"(?<![\w$])" + re.escape(name) + rb"(?=\s*[\[(<])", signature)
    if header < 0 or not match:
        raise ValueError("choose a named function with its own signature")
    at = header + match.start()
    yield "rename", source[:at] + b"renamed_" + source[at:]
    yield "broken", source + b"\nunfinished(\n"


def benchmark(args, root):
    """Benchmark and cross-check a disposable project across overlay, refresh and restart.

    Starts a primary local worker (180 s timeout) and, per edit trial, a second
    restarted worker to prove that in-memory overlays, same-mtime disk refreshes,
    and cold opens all produce identical view hashes and review evidence. Prints
    JSON-lines measurements to stdout and modifies only the target file inside
    ``root``, restoring its original bytes after each passing trial (a failed
    assertion may leave the disposable copy edited).

    Args:
        args: Parsed CLI options including binary, target, caller, also,
            settings and repeat.
        root: Private copy to modify, never the user's checkout.

    Raises:
        AssertionError: Snapshots disagree or a known use wasn't explained.
        ValueError: The target or settings are unsuitable for this run.
        RuntimeError: The worker stopped or timed out.
        OSError: A worker or filesystem operation failed.
    """
    settings = json.loads(args.settings)
    with Worker(args.binary, request_seconds=180) as worker:
        opened = timed(worker, "open", root=str(root), **settings)
        base = opened["view"]
        timed(worker, "stats", view=base)
        baseline = worker.call("unit", view=base, target=args.target)["definition"]
        target = baseline["id"]
        path = baseline["path"]
        if path.startswith("@deps/"):
            raise ValueError("the target must be part of the checkout")
        dest = root / path
        initial = dest.read_bytes()
        original = dest.stat()
        for name in [target, *args.also]:
            timed(worker, "impact", view=base, targets=[name])
        times = []
        for _ in range(args.repeat):
            result = worker.call("view", base=base)
            assert base == result["view"]
            times.append(result["build_us"])
            worker.call("release", view=base)
        print(json.dumps(dict(unchanged_us=times, median_us=median(times))), flush=True)
        for label, changed in edits(baseline["unit"], initial):
            print(json.dumps({"edit": label}), flush=True)
            overlay = timed(worker, "view", base=base, files={path: changed.decode()})
            new = overlay["view"]
            assert new != base
            if label == "broken":
                assert any(g.get("path") == path for g in overlay["coverage_gaps"]), (
                    "silent parse loss"
                )
            # Free the overlay before the disk update so handle reuse cannot hide stale facts.
            expected = check_review(worker, base, new, target, args.caller, [])
            worker.call("release", view=new)
            dest.write_bytes(changed)
            # Keep the old mtime so disk refresh cannot rely on timestamp change alone.
            os.utime(dest, ns=(original.st_atime_ns, original.st_mtime_ns))
            actual = timed(worker, "view", base=base)
            assert actual["view"] == new, "overlay and disk hashes differ"
            assert expected == check_review(worker, base, new, target, args.caller, []), (
                "disk differs"
            )
            with Worker(args.binary, request_seconds=180) as restarted:
                fresh = timed(restarted, "open", root=str(root), **settings)
                assert fresh["view"] == new
                dest.write_bytes(initial)
                previous = timed(restarted, "open", root=str(root), **settings)
                assert previous["view"] == base
                assert expected == check_review(restarted, base, new, target, args.caller, []), (
                    "restart differs"
                )
            restored = timed(worker, "view", base=new)
            assert restored["view"] == base
            for handle in (new, base):
                worker.call("release", view=handle)
        print(json.dumps(dict(verified=True, memory_kib=memory(worker))), flush=True)


def main():
    """Measure a project selected on the command line without changing its files.

    Create and remove a temporary copy of supported sources. Run the requested
    worker on it and print JSON lines with sizes, timings and verification
    results. An invalid invocation or failed comparison exits with an error.
    """
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("target", help="qualified name of the function to edit")
    p.add_argument("--caller", help="known direct caller that must still be found")
    p.add_argument("--also", action="append", default=[], help="measure another target")
    p.add_argument("--settings", default="{}", help="JSON object with open options")
    p.add_argument("--repeat", type=int, default=5)
    p.add_argument("--binary", default=os.getenv("CODALU", HERE / "target/release/codalu"))
    args = p.parse_args()
    if args.repeat < 1:
        p.error("--repeat must be positive")
    with tempfile.TemporaryDirectory(prefix="codalu-measure-") as tmp:
        root = Path(tmp)
        src = args.root.resolve(strict=True)
        if root.is_relative_to(src):
            p.error("choose a project outside the temporary directory containing the copy")
        lines = copy_sources(src, root)
        print(json.dumps({"copied_lines": lines}), flush=True)
        benchmark(args, root)


if __name__ == "__main__":
    main()
