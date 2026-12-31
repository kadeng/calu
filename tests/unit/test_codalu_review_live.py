"""A measurement, not a check: the whole honesty review after a contract change, per mode.

`CALU_MEASURE_REVIEW=1 uv run pytest -m live -s tests/unit/test_codalu_review_live.py`
runs it; without the variable it is skipped, because it takes ten minutes or more and
makes hundreds of model requests. It needs the built codalu program and the model of
`CALU_TEST_CHECKER_MODEL` (see `tests/conftest.py`).

For each mode of `honesty.codalu.mode` it clones this repository below `tmp_path`, starts
a session with a scripted Claude on the clone, and saves a changed doc comment for each
of some functions, as a person does in an editor. After each save it waits until the
background review has judged all it has to: the changed unit, the lookup of the code
that uses it, and that code. It prints one line per save and a table per mode: the time,
the units recorded to judge again, and the requests and tokens of each model. A request
in the table is one finished agent run, which can take several requests to the model.

    off       no codalu: the word search and its judge; a file is judged whole
    outline   the search and its judge decide; units are judged one by one
    enforce   codalu and the sweep decide; units are judged one by one

What to read from it, and what not: the times of two runs of one mode differed by a third
on 2026-12-18, because the reviewer's answers take most of the time and their speed
varies. So each time is split in two: the time during which a reviewer request was
running, which is about the same work in the modes that judge unit by unit, and the time
for everything else, which is what the mode changes: the lookup with its judge or sweep,
codalu's requests, and calu's own bookkeeping. Compare that second part, the requests and
the units. `CALU_MEASURE_UNITS` sets how many
functions are changed (8), `CALU_MEASURE_MODES` which modes run ("off,outline,enforce").

The sentence added to a doc comment only weakens the promise, so that the reviewer does
not mark the changed unit itself; a marked unit has no users looked up.
"""

import ast
import os
import random
import re
import subprocess
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.checkers import checker as checker_module
from calu.checkers import honesty_review as review_module
from calu.checkers import unit_check as unit_module
from calu.codalu import sweep as sweep_module
from calu.config import CodaluConfig, CodaluMode
from calu.models import resolve_model
from calu.protocol.messages import Log
from calu.refindex import judge as judge_module
from calu.refindex.launch import plain
from calu.session import codalu_link
from calu.testing import judging_unit_checker
from tests.unit.test_codalu_real import BINARY
from tests.unit.test_honesty_session import session_on

pytestmark = [pytest.mark.anyio, pytest.mark.live]

REPOSITORY = Path(__file__).resolve().parents[2]
SENTENCE = " It may raise an exception that this text does not name."
"""Added to the first line of a unit's doc comment: a weaker promise, honest of any code."""
AGAIN = re.compile(r"; (\d+) unit\(s\) to judge again")
"""The session's log line about one lookup."""
MODELS = {
    "judge": judge_module,
    "sweep": sweep_module,
    "unit review": unit_module,
    "file review": review_module,
    "edit checker": checker_module,
}
"""What a counted model call is called here -> the module whose model call is counted."""

REVIEWERS = ("unit review", "file review", "edit checker")
"""The model calls that judge code. Their number is about the same in the modes that judge
unit by unit, and their speed is the provider's."""

type Used = dict[str, dict[str, int]]
"""Model -> its finished runs ("requests"), input tokens, input tokens read from the cache,
output tokens."""

SPANS: list[tuple[str, float, float]] = []
"""(model, start, end) of every counted model call, on the monotonic clock."""


def covered(spans: list[tuple[float, float]]) -> float:
    """Measure the time during which at least one of some spans was running.

    Args:
        spans: (start, end) of each span.

    Returns:
        The length of the union of the spans, in seconds.
    """
    total, until = 0.0, float("-inf")
    for start, end in sorted(spans):
        total += max(0.0, end - max(start, until))
        until = max(until, end)
    return total


def counting(name: str, real: Callable[..., Awaitable[Any]], used: Used) -> Any:
    """Wrap a module's model call so that its finished runs and their tokens are counted.

    "requests" grows by one per finished run, also when the run took several requests to the
    model. A run that raises is not counted. The time of every run goes into `SPANS`.

    Args:
        name: The name to count under.
        real: The module's `run_bounded`.
        used: Where the counts go.

    Returns:
        A function with the same arguments and result as `real`.
    """

    async def run(*args: Any, **kwargs: Any) -> Any:
        """Make the call and count it.

        Args:
            *args: Passed on.
            **kwargs: Passed on.

        Returns:
            The run's result.
        """
        started = time.monotonic()
        try:
            result = await real(*args, **kwargs)
        finally:
            SPANS.append((name, started, time.monotonic()))
        usage = result.usage() if callable(result.usage) else result.usage
        counts = used.setdefault(name, {"requests": 0, "input": 0, "cached": 0, "output": 0})
        counts["requests"] += 1
        counts["input"] += int(getattr(usage, "input_tokens", 0) or 0)
        counts["cached"] += int(getattr(usage, "cache_read_tokens", 0) or 0)
        counts["output"] += int(getattr(usage, "output_tokens", 0) or 0)
        return result

    return run


ASKED = re.compile(r"Say whether the unit `([^`]*)` of file \d+ \(")
"""The task that asks whether one unit's contract changed (`calu.checkers.unit_check`);
the group is the unit."""


def nothing(_path: str, _shown: str) -> list[tuple[str, str]]:
    """Find no dishonest spot: the scripted reviewer's answer to every honesty task.

    Returns:
        An empty list.
    """
    return []


def asked_unit(_path: str, shown: str) -> list[tuple[str, str, str]]:
    """Say that the contract of the unit a task asks about changed.

    Args:
        _path: The file of the task.
        shown: What the scripted reviewer is shown: the file's section and the task.

    Returns:
        (the unit, a contract before, another contract now) if the task asks about one
        unit; an empty list for a task that asks about a whole file.
    """
    asked = ASKED.search(shown)
    return [(asked[1], "before the added sentence", "with it")] if asked else []


def changed_files(root: Path, count: int) -> list[tuple[str, str, str]]:
    """Draw functions of the clone, one per file, and give each file's text with the change.

    Side effects: reads and parses the Python files below `root / "src/calu"`.

    Args:
        root: The clone.
        count: How many functions to draw.

    Returns:
        (file, dotted name, the file's text with `SENTENCE` added to the first line of
        that function's doc comment), drawn with a fixed seed from the top-level functions
        and the methods of top-level classes that have a doc comment and no name with two
        leading underscores.
    """
    found: list[tuple[str, str, str]] = []
    for path in sorted((root / "src/calu").rglob("*.py")):
        local = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text)
        scopes = [("", tree.body)] + [
            (node.name + ".", node.body) for node in tree.body if isinstance(node, ast.ClassDef)
        ]
        for prefix, body in scopes:
            for node in body:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                first = node.body[0]
                documented = (
                    isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)
                )
                if node.name.startswith("__") or not documented:
                    continue
                lines = text.split("\n")
                line = lines[first.lineno - 1].rstrip()
                if first.end_lineno != first.lineno:
                    lines[first.lineno - 1] = line + SENTENCE
                elif line.endswith('"""'):
                    lines[first.lineno - 1] = line[:-3] + SENTENCE + '"""'
                else:
                    continue
                found.append((local, prefix + node.name, "\n".join(lines)))
    random.Random(20261218).shuffle(found)
    chosen: dict[str, tuple[str, str, str]] = {}
    for entry in found:
        chosen.setdefault(entry[0], entry)
    return list(chosen.values())[:count]


async def reviewed(
    root: Path, mode: CodaluMode, model: str | None, count: int, used: Used
) -> list[str]:
    """Save each changed file in a session on the clone and wait for its review.

    Side effects: starts a session and, with codalu in use, a codalu worker; writes the
    changed files into the clone; makes model calls if `model` names one; prints one line
    per save.

    Args:
        root: The clone.
        mode: `honesty.codalu.mode`.
        model: The model of the reviewer, the judge and the sweep. None runs without a
            model: a scripted reviewer finds every unit honest at once and says of every
            unit it is asked about that its contract changed (`asked_unit`), and neither
            the judge nor the sweep is asked (`honesty.dependents_judge` off), so every
            place the lookup could not decide counts.
        count: How many functions to change.
        used: The counts of this mode's model calls; emptied first.

    Returns:
        The lines of the mode's table.
    """
    models: dict[str, Any] = {"honesty-review": judging_unit_checker(nothing, asked_unit)}
    if model is not None:
        resolved = resolve_model(model)
        models = dict.fromkeys(
            ("honesty", "honesty-review", "reference-judge", "site-sweep"), resolved
        )
    session, rec, _store = await session_on(
        root,
        [],
        mode="track",
        judging="units",
        settle_s=0.05,
        check_human_edits=True,
        dependents=True,
        dependents_judge=model is not None,
        models=models,
        codalu=CodaluConfig(mode=mode, binary=str(BINARY)),
    )
    used.clear()
    seconds, reviewing, again, lookups = 0.0, 0.0, 0, 0
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        for local, name, text in changed_files(root, count):
            before = (root / local).read_text(encoding="utf-8")
            seen = len(rec.of(Log))
            SPANS.clear()
            started = time.monotonic()
            (root / local).write_text(text, encoding="utf-8")
            await session.human_diff(local, before, text, client="measurement")
            with anyio.fail_after(900):
                await session.changes_judged()
                while session._pending:
                    await session._quiet.wait()
                await session.changes_judged()
            took = time.monotonic() - started
            found = [
                int(match.group(1))
                for event in rec.of(Log)[seen:]
                if (match := AGAIN.search(event.message))
            ]
            judging = covered([(a, b) for kind, a, b in SPANS if kind in REVIEWERS])
            seconds, reviewing = seconds + took, reviewing + judging
            again, lookups = again + sum(found), lookups + len(found)
            print(
                f"{mode} {local}:{name}: {took:.1f} s, of which {took - judging:.1f} s outside "
                f"the reviewer's requests; {sum(found)} unit(s) to judge again"
            )
        await codalu_link._close(session)
        await session.stop()
    lines = [
        f"{mode}: {seconds:.0f} s = {reviewing:.0f} s with a reviewer request running + "
        f"{seconds - reviewing:.0f} s for everything else; {lookups} lookup(s), {again} unit(s) "
        f"to judge again, {len(session.honesty.open_marks)} open mark(s)"
    ]
    for name, counts in sorted(used.items()):
        lines.append(
            f"    {name}: {counts['requests']} request(s), {counts['input']} input tokens "
            f"({counts['cached']} read from the cache), {counts['output']} output tokens"
        )
    return lines


async def test_measure_the_review_after_a_contract_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checker_test_model: str
) -> None:
    """Run the measurement for each mode and print the tables.

    The one thing it asserts is what the modes are defined by: in enforce mode the judge of
    the word search is asked only where codalu does not decide, so less often than in the
    mode before it; and every mode has looked up the users of a changed unit."""
    if not os.environ.get("CALU_MEASURE_REVIEW"):
        pytest.skip("a measurement of ten minutes or more; set CALU_MEASURE_REVIEW=1 to run it")
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    used: Used = {}
    for name, module in MODELS.items():
        monkeypatch.setattr(module, "run_bounded", counting(name, module.run_bounded, used))
    monkeypatch.setattr(codalu_link, "confined", plain)
    count = int(os.environ.get("CALU_MEASURE_UNITS", "8"))
    modes = os.environ.get("CALU_MEASURE_MODES", "off,outline,enforce").split(",")
    tables: list[str] = []
    judge_requests: dict[str, int] = {}
    for mode in modes:
        assert mode in ("off", "outline", "enforce"), mode
        root = tmp_path / mode
        subprocess.run(["git", "clone", "-q", "--local", str(REPOSITORY), str(root)], check=True)
        lines = await reviewed(root, mode, checker_test_model, count, used)
        assert " 0 lookup(s)" not in lines[0], lines[0]
        judge_requests[mode] = used.get("judge", {}).get("requests", 0)
        tables += lines
    print("\n".join(tables))
    if "enforce" in judge_requests and "outline" in judge_requests:
        assert judge_requests["enforce"] < judge_requests["outline"], judge_requests
