"""Compare the ways of finding the users of a changed unit on the same contract changes.

After a unit's contract changed, a session looks up the code that uses it and records the
units to judge again (`calu.session.dependents._judge_dependents`). The agent waits
meanwhile, and every recorded unit costs a reviewer task later. This script measures
that lookup for a random sample of functions and methods of a checkout, three times:

    honesty.codalu.mode "off"      word search, then the judge model
    "enforce", type_oracle "off"   codalu, then the sweep's model
    "enforce", type_oracle "ty"    codalu, a type checker, then the sweep's model

It works for every language codalu reads; codalu names the functions and methods.

For each mode it prints the time waited, the model requests and tokens, and the number
of units recorded, per unit and in total, and writes the rows as JSON. The requests and
tokens are those of the model calls that succeeded, each counted as one request
(`counting`).

    git clone --local . /tmp/calu-clone
    cd lib/codalu && ~/.cargo/bin/cargo build --locked --release && cd ../..
    ANTHROPIC_API_KEY=... uv run python scripts/manual/compare_lookup_modes.py \
        /tmp/calu-clone src/calu anthropic:claude-haiku-5-5 /tmp/modes.json --units 40

`--modes codalu types` leaves the word search out. `--named Pause.wait` measures the named
units instead of a sample. The type checker finds the installed packages in the environment of
the repository this script belongs to, since a clone has none. Those for TypeScript and Rust are
looked for where `scripts/get-type-checkers.sh ~/.cache/calu-type-checkers` puts them. For Rust use
`--warm 40`: `rust-analyzer` reads the project first, and the lookups of a session that has just
begun do not wait for it.

Give it a clone, not the checkout you work in: it builds sessions on the directory with
the tests' helper, which is written for throwaway repositories. The model is named as a
session names its checkers' model, with its key in the environment. The contract shown
as "now" is the unit's signature, without its doc comment, with one made-up sentence added.

One run is not a measurement of a model. On 2026-12-18 the search's own number of units
moved from 336 to 413 between two runs of the same 40 units. Run it twice and compare
the rows of one run with each other, not across runs. It measures the lookup only: no
reviewer runs. It prints no environment value.
"""

import argparse
import json
import random
import re
import statistics
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY))

from calu.codalu import sweep as sweep_module
from calu.codalu.worker import CodaluRefused, Worker
from calu.config import CodaluConfig
from calu.dependents import ContractChange
from calu.models import resolve_model
from calu.protocol.messages import Log
from calu.refindex import judge as judge_module
from calu.refindex.launch import plain
from calu.session import codalu_link
from calu.session import dependents as session_dependents
from calu.unit_texts import NUMBERED
from tests.unit.test_honesty_session import session_on

BINARY = REPOSITORY / "lib/codalu/target/release/codalu"
CHECKERS = Path.home() / ".cache/calu-type-checkers"
MODES = {
    "search": CodaluConfig(mode="off", binary=str(BINARY)),
    "codalu": CodaluConfig(
        binary=str(BINARY),
        type_oracle="off",
        typescript_oracle="off",
        rust_oracle="off",
        cpp_oracle="off",
    ),
    "types": CodaluConfig(
        binary=str(BINARY),
        python_environment=str(REPOSITORY / ".venv"),
        typescript_oracle=str(CHECKERS / "typescript/tsc"),
        rust_oracle=str(CHECKERS / "rust-analyzer"),
        cpp_oracle=str(CHECKERS / "clangd/bin/clangd"),
    ),
}
"""The settings to compare, by the name used in the output."""
ADDED = " Also appends one line to the audit log."
"""The sentence added to a unit's contract as its contract "now"."""
RECORDED = re.compile(r"; (\d+) unit\(s\) to judge again(.*)")
"""The session's log line about one lookup: the number of new units and its note."""

USED: dict[str, dict[str, int]] = {}
"""Model ("judge" or "sweep") -> requests and tokens of the lookup that is running, as
`counting` counts them."""


def counting(name: str, real: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Wrap a model call so that it and its tokens are counted in `USED`.

    A call that returns counts as one request, also when `run_bounded` sent an answer back
    or ran the agent a second time. A call that raises is not counted, and the tokens of a
    first run that `run_bounded` discarded are missing, so the sums can be too low.

    Args:
        name: "judge" or "sweep".
        real: `calu.models.run_bounded`, as the module holds it.

    Returns:
        A function with the same arguments and result.
    """

    async def run(*args: Any, **kwargs: Any) -> Any:
        """Make the call and count it if it returns.

        Args:
            *args: Passed on.
            **kwargs: Passed on.

        Returns:
            The run's result.
        """
        result = await real(*args, **kwargs)
        usage = result.usage() if callable(result.usage) else result.usage
        used = USED.setdefault(name, {"requests": 0, "input": 0, "output": 0})
        used["requests"] += 1
        used["input"] += int(getattr(usage, "input_tokens", 0) or 0)
        used["output"] += int(getattr(usage, "output_tokens", 0) or 0)
        return result

    return run


def sample(root: Path, folder: str, count: int, named: list[str]) -> list[ContractChange]:
    """Draw functions and methods of a folder, with a fixed seed.

    Side effects: starts codalu, which reads the files below `root / folder`, and stops it.

    Args:
        root: The checkout.
        folder: The folder to draw from, relative to it.
        count: How many units to draw.
        named: The dotted names of the units to take instead; empty to draw.

    Returns:
        A contract change per drawn unit: a function or method that is not inside another
        function and whose name does not start with two underscores. Its contract before is its
        signature without the doc comment, and its contract now has `ADDED` appended.
    """
    listed = subprocess.run(
        ["git", "ls-files", folder], cwd=root, capture_output=True, text=True, check=True
    )
    found: list[ContractChange] = []
    worker = Worker(plain((str(BINARY), "serve"), root), 60)
    try:
        files = listed.stdout.splitlines()
        view = worker.call("open", {"root": str(root), "analysis": files})["view"]
        for path in files:
            try:
                units = worker.call("outline", {"view": view, "path": path})["units"]
            except CodaluRefused:
                continue
            for unit in units:
                name = str(unit["name"])
                last = name.rsplit(".", 1)[-1]
                if unit["kind"] in ("function", "method") and not (
                    "<" in name or last.startswith("__")
                ):
                    before = str(unit["signature"])
                    # As a session names an overload: apart from its number.
                    bare = NUMBERED.sub("", name)
                    number = name if name != bare else ""
                    sides = (before, before + ADDED)
                    change = ContractChange(path, bare, unit["line"], *sides, numbered=number)
                    found.append(change)
    finally:
        worker.close()
    if named:
        return [change for change in found if change.qualname in named]
    random.Random(20261218).shuffle(found)
    return found[:count]


async def looked_up(
    root: Path, mode: str, model: str, changes: list[ContractChange], warm: float
) -> list[dict[str, object]]:
    """Let one session look up the users of each changed unit in one mode.

    Side effects: builds a session on `root` (`session_on`), which reads the repository;
    starts codalu, but not for "search"; makes model calls; prints one line per unit.

    Args:
        root: The checkout, a clone made for this run.
        mode: One of `MODES`.
        model: The model of the judge and of the sweep.
        changes: The changed units.
        warm: Seconds to wait after a first lookup that is not counted; 0 for none.

    Returns:
        One row per unit: the mode, the unit, the seconds the lookup took, the units
        recorded to judge again (None if the session logged no such line), whether the
        lookup worked, the note of its log line, and the requests and tokens per model.
    """
    resolved = resolve_model(model)
    session, rec, _store = await session_on(
        root,
        [],
        mode="track",
        judging="units",
        dependents_judge=True,
        models={"site-sweep": resolved, "reference-judge": resolved},
        codalu=MODES[mode],
    )
    session.checkouts.refresh()
    if warm:
        await session_dependents._judge_dependents(session, changes[:1])
        await anyio.sleep(warm)
    rows: list[dict[str, object]] = []
    for change in changes:
        USED.clear()
        seen = len(rec.of(Log))
        started = time.monotonic()
        worked = await session_dependents._judge_dependents(session, [change])
        seconds = round(time.monotonic() - started, 2)
        said = [RECORDED.search(event.message) for event in rec.of(Log)[seen:]]
        line = next((match for match in said if match), None)
        rows.append(
            {
                "mode": mode,
                "unit": f"{change.path}:{change.qualname}",
                "seconds": seconds,
                "units": int(line.group(1)) if line else None,
                "worked": worked,
                "note": line.group(2).strip() if line else "",
                "models": {name: dict(used) for name, used in USED.items()},
            }
        )
        print(f"{mode} {rows[-1]['unit']}: {seconds} s, {rows[-1]['units']} unit(s)", flush=True)
    await codalu_link._close(session)
    return rows


def summary(mode: str, rows: list[dict[str, Any]]) -> str:
    """Add up the rows of one mode.

    Args:
        mode: The mode.
        rows: Its rows.

    Returns:
        One line: the time waited in total and in the median, the model requests and
        tokens, the units recorded, and how many lookups did not work.
    """
    seconds = [float(row["seconds"]) for row in rows]
    used = [stats for row in rows for stats in row["models"].values()]
    return (
        f"{mode}: waited {sum(seconds):.0f} s in total, {statistics.median(seconds):.2f} s in "
        f"the median; {sum(u['requests'] for u in used)} model request(s), "
        f"{sum(u['input'] for u in used)} input and {sum(u['output'] for u in used)} output "
        f"tokens; {sum(int(row['units'] or 0) for row in rows)} unit(s) to judge again; "
        f"{sum(1 for row in rows if not row['worked'])} lookup(s) did not work"
    )


async def main() -> None:
    """Run the sample through the modes, print the sums and write the rows.

    Side effects: those of `sample` and `looked_up`; replaces the model call of the judge
    and of the sweep in this process by a counting one; writes the report file.

    Raises:
        SystemExit: The codalu program is not built.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("checkout", type=Path, help="a clone of the repository to measure on")
    parser.add_argument("folder", help="the folder to draw units from, such as src/calu")
    parser.add_argument("model", help="the model of the judge and the sweep")
    parser.add_argument("report", type=Path, help="the JSON file to write")
    parser.add_argument("--units", type=int, default=40, help="how many units to draw")
    parser.add_argument("--named", nargs="+", default=[], help="units to measure, by name")
    parser.add_argument("--modes", nargs="+", choices=list(MODES), default=list(MODES))
    parser.add_argument("--warm", type=float, default=0, help="seconds to wait before measuring")
    options = parser.parse_args()
    if not BINARY.is_file():
        raise SystemExit(f"codalu is not built: {BINARY}")
    judge_module.run_bounded = counting("judge", judge_module.run_bounded)
    sweep_module.run_bounded = counting("sweep", sweep_module.run_bounded)
    root = options.checkout.resolve()
    changes = sample(root, options.folder, options.units, options.named)
    rows: list[dict[str, object]] = []
    for mode in options.modes:
        rows += await looked_up(root, mode, options.model, changes, options.warm)
    options.report.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    for mode in options.modes:
        print(summary(mode, [row for row in rows if row["mode"] == mode]))


if __name__ == "__main__":
    anyio.run(main)
