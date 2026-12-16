"""Replay Calu edits against its word search and a standalone Codalu process.

Read local Git history. Each run copies regular Python sources below src and
tests to a temporary directory. Only the installed Calu search implementation
and the current Codalu client run. Nothing imports the archived revisions.
JSON lines on stdout include unmatched positions for inspection. A word hit
can be a declaration, a local name or an unrelated call, so this comparison
cannot establish recall or count actual LLM requests.
"""

import argparse
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

from calu.refindex.model import Unit
from calu.refindex.search import SearchIndex, SearchMemo

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
BINARY = os.getenv("CODALU", HERE / "target/release/codalu")
sys.path.insert(0, str(HERE / "python"))
from codalu import Worker  # ruff: ignore[module-import-not-at-top-of-file]


def git(*args):
    """Read local history from the enclosing Calu repository.

    Args:
        args: Arguments to git, including its read-only subcommand.

    Returns:
        Unmodified stdout bytes. A failed Git command raises CalledProcessError.
    """
    return subprocess.check_output(["git", *args], cwd=ROOT)


def sources(commit):
    """Read the Python input for a revision without extracting links or running code.

    Args:
        commit: Commit hash or its parent expression.

    Returns:
        Checkout-relative paths and decoded UTF-8 text. Archive, decoding
        and Git errors propagate to the caller.

    Raises:
        ValueError: A selected file has a path outside the requested source trees.
    """
    data = git("archive", "--format=tar", commit, "src", "tests")
    result = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for entry in archive:
            path = Path(entry.name)
            if not entry.isfile() or path.suffix not in {".py", ".pyi"}:
                continue
            if path.is_absolute() or ".." in path.parts or path.parts[0] not in {"src", "tests"}:
                raise ValueError(entry.name)
            result[entry.name] = archive.extractfile(entry).read().decode()
    return result


def materialize(root, files):
    """Apply one archived revision or patch to a private temporary directory.

    Args:
        root: Directory created by the benchmark for this edit.
        files: Validated relative source paths mapped to text or None for deletion.
    """
    for name, data in files.items():
        path = root / name
        if data is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data.encode())


def choose(changes):
    """Select one changed Calu function without seeing either search result.

    Args:
        changes: Codalu's comparison of two complete Python snapshots.

    Returns:
        A pair of the changed unit and whether its signature or doc changed.
        Prefer a visible contract edit, then the first ID in lexical order.
        Return None if no ordinary function or method survived under the same ID.
    """
    candidates = []
    for row in changes["units"]:
        if not row["old"] or not row["new"] or "#" in row["id"]:
            continue
        if not row["new"]["path"].startswith("src/calu/"):
            continue
        old, new = row["old"]["unit"], row["new"]["unit"]
        if new["kind"] not in {"function", "method"} or old["kind"] != new["kind"]:
            continue
        contract = any(old[key] != new[key] for key in ("signature", "doc"))
        candidates.append((row, contract))
    return min(candidates, key=lambda c: (not c[1], c[0]["id"]), default=None)


def search(root, files, definition):
    """Run Calu's current broad search against one materialized snapshot.

    Args:
        root: Private directory containing exactly this version.
        files: Text of each archived source file.
        definition: Codalu description of the changed function in this version.

    Returns:
        Search result and wall time in microseconds. The search has a fresh memo.
    """
    unit = definition["unit"]
    path = definition["path"]
    line = files[path].encode()[: unit["start"]].count(b"\n") + 1
    start = time.perf_counter_ns()
    hits = SearchIndex(root, memo=SearchMemo()).find(Unit(path, unit["name"], line))
    return hits, (time.perf_counter_ns() - start) // 1000


def compare_positions(worker, view, files, broad, impact):
    """Group word hits by enclosing declaration and compare exact byte locations.

    The smallest containing unit approximates the owner of each broad hit.
    This can differ from where a decorator or default expression executes.
    Keep the positions of all unmatched and excluded words for manual checks.

    Args:
        worker: Codalu process holding the indexed revision.
        view: Snapshot ID for the broad search.
        files: Archived source text of the same version.
        broad: Calu search result and elapsed microseconds.
        impact: The two-view response for the selected target.

    Returns:
        Per-version counts, timings and discrepancies. An overlapping range
        can contain nested expressions and does not prove that the names bind.
    """
    hits, elapsed = broad
    by_path = defaultdict(list)
    for hit in hits.unclear:
        by_path[hit.path].append(hit)
    sites = [s for s in impact["sites"] if s["view"] == view]
    indexed = defaultdict(list)
    for site in sites:
        indexed[site["path"]].append(site)
    owners, unmatched, excluded = set(), [], []
    for path, words in by_path.items():
        outline = worker.call("outline", view=view, path=path)
        lines = files[path].split("\n")
        starts = [0]
        for line in lines:
            starts.append(starts[-1] + len(line.encode()) + 1)
        for word in words:
            offset = starts[word.line - 1] + len(lines[word.line - 1][: word.column].encode())
            owner = next(u for u in reversed(outline["units"]) if u["start"] <= offset < u["end"])
            owners.add((path, owner["name"]))
            answers = {s["answer"] for s in indexed[path] if s["start"] <= offset < s["end"]}
            if not answers:
                unmatched.append((path, word.line, word.column))
            elif answers == {"ruled_out"}:
                excluded.append((path, word.line, word.column))
    return dict(
        broad_us=elapsed,
        broad_complete=hits.complete,
        broad_hits=len(hits.unclear),
        broad_owners=len(owners),
        unmatched=unmatched,
        excluded=excluded,
        answers=Counter(s["answer"] for s in sites),
        review_owners=len({s["owner"] for s in sites if s["review"]}),
        obligations=sum(o["view"] == view for o in impact["obligations"]),
        gaps=Counter(g["cause"] for g in impact["coverage_gaps"] if g["view"] == view),
    )


def replay(root, commit):
    """Apply one first-parent edit by overlay and on disk. Verify a fresh reopen.

    Args:
        root: Empty temporary checkout that can be populated and edited.
        commit: Full hash of a non-merge commit with a parent.

    Returns:
        One JSON-ready record, or None if no eligible definition changed.

    Raises:
        AssertionError: Refresh or fresh indexing disagreed with the overlay.
        RuntimeError: The worker failed. Git and filesystem failures also propagate.
    """
    before, after = sources(commit + "^"), sources(commit)
    edits = {p: after.get(p) for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    materialize(root, before)
    options = dict(root=str(root), source_roots=["src"])
    with Worker(BINARY, request_seconds=180) as worker:
        opened = worker.call("open", **options)
        old = opened["view"]
        update = worker.call("view", base=old, files=edits)
        new = update["view"]
        changes = worker.call("changes", old=old, new=new)
        choice = choose(changes)
        if choice is None:
            return None
        row, contract = choice
        target = row["id"]
        start = time.perf_counter_ns()
        impact = worker.call("impact", old=old, view=new, targets=[target])
        round_trip = (time.perf_counter_ns() - start) // 1000
        previous = search(root, before, row["old"])
        materialize(root, edits)
        current = search(root, after, row["new"])
        disk = worker.call("view", base=old)
        fresh = worker.call("open", **options)
        for other in (disk, fresh):
            if other["view"] != new or other["coverage_gaps"] != update["coverage_gaps"]:
                raise AssertionError((commit, "snapshot mismatch"))
        checked = worker.call("impact", old=old, view=new, targets=[target])
        if any(checked[key] != impact[key] for key in ("sites", "obligations", "coverage_gaps")):
            raise AssertionError((commit, "impact mismatch"))
        return dict(
            commit=commit,
            target=target,
            changed_signature_or_doc=contract,
            paths=len(edits),
            files=len(after),
            cold_us=opened["build_us"],
            overlay_us=update["build_us"],
            disk_us=disk["build_us"],
            changes_us=changes["query_us"],
            impact_us=impact["query_us"],
            round_trip_us=round_trip,
            old=compare_positions(worker, old, before, previous, impact),
            new=compare_positions(worker, new, after, current, impact),
        )


def main():
    """Print one JSON line per eligible commit in reverse chronological order.

    Read --start and --count from the command line. Use a new temporary
    directory and worker for every commit. Abort on verification failure
    or if the requested sample is larger than the available history.

    Raises:
        SystemExit: Invalid arguments or too few eligible edits.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="HEAD", help="local revision to start from")
    parser.add_argument("--count", type=int, default=36, help="number of eligible edits")
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count must be positive")
    start = (
        git("rev-parse", "--verify", "--end-of-options", args.start + "^{commit}").decode().strip()
    )
    commits = (
        git(
            "log",
            "--no-merges",
            "--first-parent",
            "--min-parents=1",
            "--format=%H",
            start,
            "--",
            "src/calu/*.py",
        )
        .decode()
        .splitlines()
    )
    remaining = args.count
    for commit in commits:
        with tempfile.TemporaryDirectory() as root:
            record = replay(Path(root), commit)
        if record:
            print(json.dumps(record), flush=True)
            remaining -= 1
            if not remaining:
                return
    raise SystemExit(f"History was short by {remaining} eligible edits.")


if __name__ == "__main__":
    main()
