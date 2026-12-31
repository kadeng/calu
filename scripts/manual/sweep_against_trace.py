"""Measure the sweep against calls that really happened in calu's own tests.

codalu answers "unknown" for a place where it cannot tell what is used, and the sweep's
model may dismiss such a place (`calu.codalu.sweep`). A dismissed place is not judged
again. This script asks whether the model dismisses places at which a call of the unit
was observed:

    1. It runs calu's core test suites under codalu's profiler
       (`lib/codalu/tools/check_trace.py` has the suites) and keeps the observed calls
       that stand at a place codalu answers "unknown".
    2. For each unit with such a call it asks codalu for the undecided places, puts them
       to the sweep's model with the shipped instructions, and compares the dismissed
       places with the observed ones.

    cd lib/codalu && ~/.cargo/bin/cargo build --locked --release && cd ../..
    ANTHROPIC_API_KEY=... uv run python scripts/manual/sweep_against_trace.py \
        anthropic:claude-haiku-5-5 /tmp/sweep-report.json

Give the model as a session would name it for its checkers, with its key in the
environment. `--units N` takes a random sample of N units; without it every unit is
asked about. The trace takes about five minutes. Expect one model request per unit, more
for a unit with a long listing: on 2026-12-18 calu had 95 such units with 3,086 undecided
places.

It prints one line per unit and every dismissed place with an observed call, with the
model's reason, and writes the same as JSON. The last line is the sum. It exits with 1 if
such a place was dismissed or a sweep had a problem, such as a failed model request. The contract shown as "now" is the unit's contract with one
made-up sentence added, because the question to the model is what a place uses, not what
changed.

One run is not a measurement of a model: two runs differ. A place counted here is a
caller that a test has run and that calu would not judge again. A run without one does
not show that the model cannot make that mistake.

The script changes no source file. It writes the report and a temporary file, and it has the
effects of the tests it runs: their temporary files and pytest's cache in the checkout. It
prints no environment value.
"""

import argparse
import json
import random
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

import anyio
import pytest

ROOT = Path(__file__).resolve().parents[2]
ADDED = "\nAlso appends one line to the audit log."
"""The sentence added to a unit's contract as its contract "now"."""

sys.path.insert(0, str(ROOT / "lib/codalu/tools"))
sys.path.insert(0, str(ROOT / "lib/codalu/python"))

import check_trace
from codalu import Worker, compare_observations, observations

from calu.codalu import lookups
from calu.codalu.scope import scope_of
from calu.codalu.service import CodaluService
from calu.codalu.sweep import Sweep, Target
from calu.codalu.views import ViewLedger
from calu.models import resolve_model
from calu.refindex.launch import plain
from calu.refindex.search import checkout_files

BINARY = Path(check_trace.BINARY)
TESTS = [f"tests/unit/test_{name}.py" for name in check_trace.CORE_SUITES]
ANALYSIS = ["src/calu", *TESTS]


def observed_at_unknown() -> dict[str, set[tuple[str, int]]]:
    """Run the core suites under the profiler and keep the calls at "unknown" places.

    Side effects: runs the tests of `TESTS` in this process, which takes minutes and
    prints pytest's output; starts one codalu worker and ends it.

    Returns:
        codalu's id of a called unit -> (file of the caller, line of the call) for each
        observed call that codalu answers "unknown" at that line.

    Raises:
        SystemExit: The tests did not pass; a trace of a failing run says nothing.
    """
    callers = ("calu.", *(path[:-3].replace("/", ".") + "." for path in TESTS))
    found: dict[str, set[tuple[str, int]]] = defaultdict(set)
    with Worker(BINARY) as worker:
        view = worker.call("open", root=str(ROOT), analysis=ANALYSIS, source_roots=["src"])["view"]
        arguments = ["-q", "-m", "not live and not browser and not db and not fuzz"]
        arguments += ["-k", check_trace.CORE_SKIP]
        with observations(ROOT, view, source_roots=["src"]) as edges:
            status = pytest.main(arguments + [str(ROOT / path) for path in TESTS])
        if status != 0:
            raise SystemExit(f"the traced tests ended with status {status}")
        calls = [
            edge
            for edge in edges
            if edge["target"].startswith("calu.")
            and (edge["owner"].startswith(callers) or edge["owner"] + "." in callers)
        ]
        paths: dict[str, str] = {}
        for edge, match in compare_observations(worker, view, calls):
            if match != "unknown":
                continue
            owner = edge["owner"]
            if owner not in paths:
                unit = worker.call("unit", view=view, target=owner).get("definition") or {}
                paths[owner] = unit.get("path", "")
            found[edge["target"]].add((paths[owner], edge["line"]))
    return found


async def swept(
    observed: dict[str, set[tuple[str, int]]], model: str, units: int | None
) -> list[dict[str, object]]:
    """Put the undecided places of each unit to the sweep and compare with the calls.

    Side effects: starts one codalu worker for the checkout and ends it; reads the files
    of the places; makes model calls; prints one line per unit and one per dismissed
    place with an observed call.

    Args:
        observed: What `observed_at_unknown` returned.
        model: The sweep's model, as `calu.models.resolve_model` reads it.
        units: How many units to ask about, chosen at random with a fixed seed; None for
            all.

    Returns:
        One row per unit asked about: its id, the numbers of undecided, asked and
        dismissed places, the number of undecided places with an observed call, those of
        them that were dismissed (file, line, text, the model's reason), and the sweep's
        problem if it had one.
    """
    names = [
        name
        for name in checkout_files(ROOT).names
        if name in ANALYSIS or any(name.startswith(prefix + "/") for prefix in ANALYSIS)
    ]
    service = CodaluService(ROOT, BINARY, plain)
    ledger = ViewLedger(service, lambda also: scope_of(names, lambda name: False))
    sweep = Sweep(resolve_model(model))
    rows: list[dict[str, object]] = []
    try:
        view = await ledger.present()
        candidates = []
        for target in sorted(observed):
            impact = await lookups.impact_of(ledger, view, target)
            if impact is None:
                continue
            undecided = impact.undecided()
            seen = {(site.path, site.line) for site in undecided} & observed[target]
            if seen:
                candidates.append((target, undecided, seen))
        print(f"{len(candidates)} unit(s) have an observed call at an undecided place")
        if units is not None:
            random.Random(20261218).shuffle(candidates)
            candidates = candidates[:units]
        for target, undecided, seen in candidates:
            contract = await lookups.contract_of(ledger, view, target)
            lineage = await lookups.lineage(ledger, view, target)
            lines = {
                name: (ROOT / name).read_text(encoding="utf-8", errors="replace").split("\n")
                for name in {site.path for site in undecided}
            }
            defined = await lookups.definition_of(ledger, view, target)
            path = str(defined["path"]) if defined else ""
            answer = await sweep.triage(
                Target(target, path, contract, contract + ADDED, lineage), undecided, lines.get
            )
            gone = {(site.path, site.line): reason for site, reason in answer.dismissed.items()}
            wrong = [
                {
                    "path": at,
                    "line": line,
                    "text": lines[at][line - 1].strip(),
                    "reason": gone[at, line],
                }
                for at, line in sorted(set(gone) & seen)
            ]
            rows.append(
                {
                    "target": target,
                    "undecided": len(undecided),
                    "asked": answer.asked,
                    "dismissed": len(answer.dismissed),
                    "observed": len(seen),
                    "observed_dismissed": wrong,
                    "problem": answer.problem,
                }
            )
            print(
                f"{target}: undecided {len(undecided)}, dismissed {len(answer.dismissed)}, "
                f"with an observed call {len(seen)}, of these dismissed {len(wrong)}"
                + (f"; problem: {answer.problem}" if answer.problem else "")
            )
            for miss in wrong:
                print(f"    {miss['path']}:{miss['line']}  {miss['text']}")
                print(f"        reason: {miss['reason']}")
    finally:
        await service.close()
    return rows


def main() -> int:
    """Run both steps, print the sum and write the report.

    Side effects: starts this script again as a child process for step 1
    (`observed_at_unknown`), with a temporary file for its result; those of `swept`;
    writes the report file.

    Returns:
        1 if a place with an observed call was dismissed or a sweep had a problem, else 0.

    Raises:
        subprocess.CalledProcessError: The child process of step 1 failed.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("model", help="the sweep's model, such as anthropic:claude-haiku-5-5")
    parser.add_argument("report", type=Path, help="the JSON file to write")
    parser.add_argument("--units", type=int, help="ask about a random sample of this many units")
    parser.add_argument("--trace-to", type=Path, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if not BINARY.is_file():
        raise SystemExit(f"codalu is not built: {BINARY}")
    if options.trace_to is not None:
        # The child process of step 1: only the trace.
        found = {target: sorted(places) for target, places in observed_at_unknown().items()}
        options.trace_to.write_text(json.dumps(found), encoding="utf-8")
        return 0
    # The traced tests run in a process of their own. Their setup takes the model keys out
    # of the environment and forbids model requests, which step 2 has to make.
    with tempfile.TemporaryDirectory() as folder:
        trace = Path(folder) / "observed.json"
        command = [sys.executable, __file__, options.model, str(options.report)]
        subprocess.run([*command, "--trace-to", str(trace)], check=True)
        observed = {
            target: {(path, line) for path, line in places}
            for target, places in json.loads(trace.read_text(encoding="utf-8")).items()
        }
    rows = anyio.run(swept, observed, options.model, options.units)
    options.report.write_text(json.dumps(rows, indent=1), encoding="utf-8")

    def total(key: str) -> int:
        """Add up one number of the rows.

        Args:
            key: The row's key.

        Returns:
            The sum over all rows.
        """
        return sum(int(str(row[key])) for row in rows)

    missed = sum(len(list(row["observed_dismissed"])) for row in rows)  # type: ignore[call-overload]
    problems = sum(1 for row in rows if row["problem"])
    print(
        f"{len(rows)} unit(s): undecided {total('undecided')}, dismissed {total('dismissed')}, "
        f"with an observed call {total('observed')}, of these dismissed {missed}; "
        f"{problems} unit(s) with a problem of the sweep"
    )
    return 1 if missed or problems else 0


if __name__ == "__main__":
    sys.exit(main())
