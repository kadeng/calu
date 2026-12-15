"""Measure two-view queries and check their answers against independent cold builds.

This tool copies supported sources into a temporary directory, then changes only
those copies. It runs local codalu workers, never imports or builds the project,
and prints JSON measurements and aggregate results. Explicit dependency roots,
if provided, remain read-only. Use a directory you trust for benchmark input.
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
    ".yml",
    ".yaml",
}


def copy_sources(source, dest):
    """Copy regular source files, preserving timestamps and skipping symlinks and Git data.

    Returns:
        Total lines copied, including files outside any requested analysis scope.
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
    """Return the worker's current and peak resident memory in KiB on Linux."""
    status = Path("/proc", str(worker.child.pid), "status")
    if not status.is_file():
        return {}
    return {
        row.split(":")[0]: int(row.split()[1])
        for row in status.read_text().splitlines()
        if row.startswith(("VmHWM:", "VmRSS:"))
    }


def timed(worker, method, **params):
    """Run one request and print the worker and end-to-end times in microseconds.

    Returns:
        Response without the variable timing fields.
    """
    start = time.perf_counter_ns()
    result = worker.call(method, **params)
    elapsed = (time.perf_counter_ns() - start) // 1000
    info = {k: result.pop(k) for k in ("query_us", "build_us", "timings_us") if k in result}
    summary = {
        k: result[k]
        for k in ("counts", "review_owners", "files", "units", "obligations")
        if isinstance(result.get(k), (dict, int))
    }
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
    """Check the binding change, old caller and active evidence behind each covered site.

    Returns:
        Responses to compare with an independently built pair.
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
    """Produce an equal-size contract edit, a rename and a syntax error from one definition.

    The target must be a named function with documentation in the same source file.

    Yields:
        Trial name and the complete edited bytes.
    """
    start, end = unit["start"], unit["end"]
    doc = unit["doc"].splitlines()
    if doc:
        word = next((line.strip().encode() for line in doc if re.search("[A-Za-z]", line)), None)
        if word and (pos := source.find(word, start, end)) >= 0:
            letter = pos + re.search(rb"[A-Za-z]", word).start()
            yield (
                "same_size",
                source[:letter] + source[letter : letter + 1].swapcase() + source[letter + 1 :],
            )
    name = unit["name"].split(".")[-1].encode()
    signature = unit["signature"].encode()
    header = source.find(signature, start, end)
    if header < 0 or name not in signature:
        raise ValueError("choose a named function with its own signature")
    at = header + signature.index(name)
    yield "rename", source[:at] + b"renamed_" + source[at:]
    yield "broken", source + b"\nunfinished(\n"


def benchmark(args, root):
    """Exercise a temporary project, including overlay, disk, restart and restoration."""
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
    """Parse the requested project and run the benchmark in a disposable checkout."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("target", help="qualified name of the function to edit")
    p.add_argument("--caller", help="known direct caller that must still be found")
    p.add_argument("--also", action="append", default=[], help="measure another target")
    p.add_argument("--settings", default="{}", help="JSON object with open options")
    p.add_argument("--repeat", type=int, default=5)
    p.add_argument("--binary", default=os.getenv("CODALU", HERE / "target/release/codalu"))
    args = p.parse_args()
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
