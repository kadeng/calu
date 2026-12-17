"""Compare static Codalu results with Calu's broad word search over src and tests.

This offline experiment reads the enclosing Calu checkout through Calu's
``SearchIndex`` (which invokes ``git``) and a local ``codalu`` worker (from
``CODALU`` or ``target/release/codalu``). It uses no model, database, or live
session, makes no edits on disk, and prints JSON-lines timings, counts, gaps,
and unmatched file/line leads to stdout for manual inspection. An unmatched
word hit may be a real miss or an unrelated identifier.

Importing this script adds ``lib/codalu/python`` to ``sys.path`` and reads
``CODALU``.
"""

import json
import os
import sys
import time
from pathlib import Path

from calu.refindex.model import Unit
from calu.refindex.search import SearchIndex, SearchMemo

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
BINARY = os.getenv("CODALU", HERE / "target/release/codalu")
sys.path.insert(0, str(HERE / "python"))
from codalu import Worker  # ruff: ignore[module-import-not-at-top-of-file]


def main():
    """Compare three process-identity lookups in the current Calu checkout.

    Read src and tests through Git, Calu's search index and a local codalu
    worker. Refresh an in-memory edit without writing to the checkout.
    Print JSON with lookup times, counts, gaps and unmatched file and line
    locations. On macOS and Linux include peak child memory in KiB. The
    differences are leads to inspect and don't cause a failing exit.
    """
    search = SearchIndex(
        ROOT, memo=SearchMemo(), left_out=lambda p, _: not p.startswith(("src/", "tests/"))
    )
    with Worker(BINARY) as worker:
        opened = worker.call(
            "open", root=str(ROOT), analysis=["src", "tests"], source_roots=["src"]
        )
        print(json.dumps(opened))
        view = opened["view"]
        path = "src/calu/machine.py"
        source = (ROOT / path).read_text()
        for update in ({}, {"full_hash": True}, {"files": {path: source + "\n"}}):
            response = worker.call("view", base=view, **update)
            print(json.dumps(dict(refresh=list(update), build_us=response["build_us"])))
            worker.call("release", view=response["view"])
        for name in ("calu_processes", "Machine.relation", "here"):
            target = "calu.machine." + name
            unit = worker.call("unit", view=view, target=target)["definition"]["unit"]
            line = source.encode()[: unit["start"]].count(b"\n") + 1
            broad = search.find(Unit(path, name, line))
            words = {(p.path, p.line) for p in broad.unclear}
            start = time.perf_counter_ns()
            result = worker.call("impact", view=view, targets=[target])
            elapsed = (time.perf_counter_ns() - start) // 1000
            sites = {(s["path"], s["line"]) for s in result["sites"]}
            print(
                json.dumps(
                    dict(
                        target=target,
                        broad_lines=len(words),
                        only_broad=sorted(words - sites),
                        only_codalu=sorted(sites - words),
                        counts=result["counts"],
                        causes=result["unknown_causes"],
                        owners=result["review_owners"],
                        obligations=len(result["obligations"]),
                        gaps=result["coverage_gaps"],
                        query_us=result["query_us"],
                        round_trip_us=elapsed,
                    )
                )
            )
    if sys.platform in {"linux", "darwin"}:
        import resource

        peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        # ru_maxrss is reported in bytes on macOS and KiB on Linux.
        print(json.dumps(dict(child_peak_kib=peak // 1024 if sys.platform == "darwin" else peak)))


if __name__ == "__main__":
    main()
