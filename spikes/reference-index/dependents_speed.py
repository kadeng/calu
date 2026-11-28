"""Measure how long an edit waits for the code that uses a changed unit, on calu itself.

Usage, from the repository root (ANTHROPIC_API_KEY set for the runs with the judge):

    uv run python spikes/reference-index/dependents_speed.py [MODEL] [N]

MODEL defaults to anthropic:claude-haiku-5-5; "none" skips the runs with the reference
judge. N limits the run to the first N of the spike's 50 sample units.

For each sample unit it pretends that an edit changed the unit's doc comment and runs what
a session runs then (`calu.dependents.find_dependents`), twice:

1. with the word search alone (`honesty.dependents_judge` off);
2. with the word search and the reference judge (the default settings, no language server).

It prints, per run, the time and the number of units and files to judge again (median,
90th percentile, largest), and the five slowest units. It reads the project's files and, for
the second run, makes model calls; it writes nothing.
"""

import json
import statistics
import sys
import time
from pathlib import Path

import anyio

from calu.checkers.symbols import definition_lines
from calu.dependents import ContractChange, find_dependents
from calu.models import resolve_model
from calu.refindex import SearchIndex
from calu.refindex.combined import CombinedIndex
from calu.refindex.judge import MatchJudge

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent


def changes(limit: int) -> list[ContractChange]:
    """Build one pretended contract change per sample unit that still exists.

    Args:
        limit: The largest number of sample units to read.

    Returns:
        The changes, with the unit's present line; the contract texts are placeholders.
    """
    found = []
    for sample in json.loads((HERE / "sample.json").read_text())[:limit]:
        text = (ROOT / sample["path"]).read_text("utf-8")
        line = (definition_lines(text, sample["path"]) or {}).get(sample["qualname"], 0)
        if line:
            found.append(ContractChange(sample["path"], sample["qualname"], line, "old", "new"))
    return found


def summary(label: str, rows: list[tuple[str, float, int, int]]) -> None:
    """Print the times and counts of one run.

    Args:
        label: The name of the run.
        rows: (unit, seconds, units to judge again, files) per sample unit.
    """

    def spread(values: list[float]) -> str:
        """Render median, 90th percentile and maximum of some values.

        Args:
            values: The values; at least one.

        Returns:
            The three numbers, one decimal each.
        """
        ordered = sorted(values)
        p90 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))]
        return f"median {statistics.median(ordered):.1f}, p90 {p90:.1f}, max {ordered[-1]:.1f}"

    print(f"\n{label}: {len(rows)} units, {sum(row[1] for row in rows):.0f} s in all")
    print(f"  seconds per edit:      {spread([row[1] for row in rows])}")
    print(f"  units to judge again:  {spread([float(row[2]) for row in rows])}")
    print(f"  files to judge again:  {spread([float(row[3]) for row in rows])}")
    for name, seconds, units, files in sorted(rows, key=lambda row: -row[1])[:5]:
        print(f"  slow: {seconds:6.1f} s  {units:4d} units in {files:3d} files  {name}")


async def run(label: str, index, sample: list[ContractChange]) -> None:
    """Time `find_dependents` for every sample change, one after the other, and print it.

    Args:
        label: The name of the run.
        index: The reference index to ask.
        sample: The pretended changes.
    """
    rows = []
    for change in sample:
        start = time.monotonic()
        found = await find_dependents(index, ROOT, change)
        seconds = time.monotonic() - start
        files = len({path for path, _ in found.units})
        rows.append((change.cause, seconds, len(found.units), files))
    summary(label, rows)


async def main() -> None:
    """Run both measurements as the command line asks."""
    model = sys.argv[1] if len(sys.argv) > 1 else "anthropic:claude-haiku-5-5"
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 50
    sample = changes(limit)
    await run("word search alone", SearchIndex(ROOT), sample)
    if model != "none":
        judge = MatchJudge(ROOT, resolve_model(model))
        await run(
            f"word search and judge ({model})",
            CombinedIndex(SearchIndex(ROOT), None, judge),
            sample,
        )


anyio.run(main)
