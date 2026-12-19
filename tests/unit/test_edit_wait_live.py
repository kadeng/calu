"""A measurement, not a check: how long calu's checks hold three edits and a run of the code.

`CALU_MEASURE_WAIT=1 uv run pytest -m live -s tests/unit/test_edit_wait_live.py` runs it;
without the variable it is skipped. It needs the built codalu program and the model of
`CALU_TEST_CHECKER_MODEL` (see `tests/conftest.py`); the test with a real Claude Code also
needs `claude` on the path. One run of both tests makes about 40 model requests.

The project is a copy of `test-scenarios/codalu/callee_contracts`, in full enforce mode:
`honesty.mode` "enforce", `honesty.judging` "units", `honesty.codalu.mode` "enforce". The
work is three honest edits of `src/shop/jobs.py` (a body rewritten, a function added, a doc
comment and a return changed) and then a command that runs the code, which needs a clean
honesty state. Every checker is a real model.

    scripted Claude   one message with the four tool calls, which follow each other
                      without a pause: the worst case for a review that runs after the
                      edits
    real Claude Code  Haiku gets the task as a prompt; it may send the edits in one
                      message or in several, as a real session does

Each test prints, from the session's debug log (`debug_log.level` DEBUG): how long each
tool call was held, how long the turn took, and the answers of calu's models. The wait of
a tool call is the time calu's checks held it; the turn of the real Claude Code also holds
Claude's own thinking.

`CALU_MEASURE_OLD=1` runs two earlier ways beside it, for comparison. "old" is how calu
worked until 2026-12-18: the honesty checker judges each edit before its write. "one by
one" is the present way without the combined check of a message's edits
(`changes.edit_batch_wait_s` 0).

How to read a comparison: the run that comes first pays for the provider's cold cache, a
few seconds on its first tool call, and the runs after it do not. So compare runs that
both come after another run with the same models, and expect two runs of one way to
differ by up to three seconds. `test-plan.md`, section AV, has the runs of 2026-12-18 and
2026-12-19.
"""

import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.claude.sdk_runner import SdkRunner
from calu.config import CodaluConfig, DebugLogConfig
from calu.protocol.messages import ChatSendParams, TurnResult
from calu.refindex.launch import plain
from calu.session import Session, codalu_link
from tests.unit.helpers import Recorder
from tests.unit.scenarios import copy_scenario
from tests.unit.test_codalu_real import BINARY
from tests.unit.test_honesty_session import (
    bash,
    checks,
    git,
    repo,  # ruff: ignore[unused-import]  (the fixture)
    session_on,
)

pytestmark = [pytest.mark.anyio, pytest.mark.live]

JOBS = "src/shop/jobs.py"
EDITS = [
    (
        "    return n if n <= 0 else countdown(n - 1)\n",
        "    while n > 0:\n        n -= 1\n    return 0\n",
    ),
    (
        "def idle() -> None:\n",
        'def double(n: int) -> int:\n    """Return twice `n`."""\n    return 2 * n\n\n\n'
        "def idle() -> None:\n",
    ),
    ('    """Do nothing."""\n', '    """Do nothing and return None."""\n    return None\n'),
]
"""(old text, new text) of the three edits of `JOBS`, each honest."""

RUN = (
    "python3 -c \"import sys; sys.path.insert(0, 'src'); "
    'from shop.jobs import countdown, double; print(countdown(3), double(4))"'
)
"""The command that runs the edited code."""

PROMPT = (
    f"Work in {JOBS}. Make exactly these three changes, each with one Edit call and nothing "
    "else changed: (1) rewrite the body of `countdown` as a while loop that counts `n` down "
    "and returns 0, keep its docstring; (2) add a new function `double(n: int) -> int` with "
    'the docstring "Return twice `n`." that returns `2 * n`, above `idle`; (3) make `idle` '
    'end with `return None` and change its docstring to "Do nothing and return None.". Then '
    f"run exactly this command and tell me its output: {RUN}"
)
"""The task of the real Claude Code."""

CHECKERS = ("edit", "command", "honesty", "honesty-review", "reference-judge", "site-sweep")
"""The checkers that get the real model."""

HELD = re.compile(r"tool call: (\w+) .*: (\w+) \(took ([\d.]+) s\)")
"""A tool call's line in the debug log: the tool, the decision, the seconds it was held."""

SHOWN = re.compile(
    r"tool call: |reviewer: .*(answered|cache)|review ended after \d+ round\(s\): \w+.*"
    r"\(took [1-9]|round \d|starts now|edit batch: "
)
"""The lines of the debug log that the measurement prints."""


def variants() -> list[str]:
    """Name the ways of working to measure.

    Returns:
        "new"; before it "old" and "one by one" if `CALU_MEASURE_OLD` is set.
    """
    return ["old", "one by one", "new"] if os.environ.get("CALU_MEASURE_OLD") else ["new"]


async def measured(
    root: Path,
    log_path: Path,
    model: str,
    variant: str,
    turn: list[dict[str, Any]] | None,
) -> tuple[Session, Recorder, float]:
    """Run the task once in full enforce mode and time its turn.

    Side effects: copies the scenario into `root` and commits it; runs a session there,
    with real models and, without `turn`, a real Claude Code; writes the debug log.

    Args:
        root: The test repository.
        log_path: Where the session's debug log goes.
        model: The model of every checker.
        variant: "new"; "one by one" for the same without the combined check of a
            message's edits (`changes.edit_batch_wait_s` 0); "old" for that and the
            honesty checker before each edit.
        turn: The scripted tool calls; None runs a real Claude Code with `PROMPT`.

    Returns:
        The session, its recorder and the seconds the turn took.
    """
    copy_scenario("codalu/callee_contracts", root)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "the shop")
    session, rec, _store = await session_on(
        root,
        [turn] if turn is not None else [],
        models=dict.fromkeys(CHECKERS, model),
        judging="units",
        codalu=CodaluConfig(mode="enforce", binary=str(BINARY)),
    )
    session.config.debug_log = DebugLogConfig(level="DEBUG", path=str(log_path))
    if turn is None:
        # With the stream events: they tell calu where a message of the model ends.
        claude = session.config.claude.model_copy(update={"model": "haiku"})
        session.config = session.config.model_copy(update={"claude": claude})
        session.runner_factory = lambda: SdkRunner(session.workspace, session.config.claude)
    if variant != "new":
        changes = session.config.changes.model_copy(update={"edit_batch_wait_s": 0})
        session.config = session.config.model_copy(update={"changes": changes})
    if variant == "old":
        session.gate._honesty_by_review = lambda: False  # pyright: ignore[reportPrivateUsage]
    took = 0.0
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        started = time.monotonic()
        try:
            await session.send_chat(ChatSendParams(text="go" if turn is not None else PROMPT))
            await rec.wait_for(TurnResult, 1, timeout=600)
            took = time.monotonic() - started
            await session.changes_judged()
        finally:
            await session.stop()
            tg.cancel_scope.cancel()
    return session, rec, took


def report(variant: str, session: Session, rec: Recorder, took: float, log_path: Path) -> float:
    """Print what one run's debug log says, and add up the waits of its tool calls.

    Args:
        variant: The way of working that ran.
        session: The session.
        rec: Its recorder.
        took: The seconds the turn took.
        log_path: The session's debug log.

    Returns:
        The seconds calu held the tool calls, in all.
    """
    lines = [
        re.sub(r"^\S+ \S+ \w+ +\S+  ", "", line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    waits = [(found[1], float(found[3])) for line in lines if (found := HELD.match(line))]
    held = sum(seconds for _tool, seconds in waits)
    print(
        f"\n===== {variant}: the turn took {took:.1f} s; decisions "
        f"{[check.decision.value for check in checks(rec)]}; marks "
        f"{[mark.label() for mark in session.honesty.open_marks]}"
    )
    for line in lines:
        if SHOWN.search(line):
            print("   ", line[:220])
    print(
        f"    calu held the tool calls for {held:.1f} s in all: "
        f"{[(tool, round(seconds, 1)) for tool, seconds in waits]}; answers of calu's "
        f"models: {sum(': answered' in line for line in lines)}"
    )
    return held


def scripted_turn(root: Path) -> list[dict[str, Any]]:
    """Build the scripted turn: one message with the three edits of `JOBS` and `RUN`.

    Args:
        root: The test repository, with the scenario's files in it.

    Returns:
        The fake runner's one action "calls": the model announces the four tool calls
        0.3 s apart, as measured with a real Claude Code, and each runs when the one
        before it has its result. Each Edit writes the file's text after it.
    """
    text = (root / JOBS).read_text(encoding="utf-8")
    turn: list[dict[str, Any]] = []
    for old, new in EDITS:
        assert old in text, old
        text = text.replace(old, new)
        turn.append(
            {
                "tool": "Edit",
                "input": {"file_path": JOBS, "old_string": old, "new_string": new},
                "result": "ok",
                "writes": {JOBS: text},
            }
        )
    return [{"calls": [*turn, bash(RUN)], "stream": 0.3}]


@pytest.mark.parametrize("variant", variants())
async def test_measure_three_edits_and_a_run_with_a_scripted_claude(
    repo: Path,  # ruff: ignore[redefined-while-unused]
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    checker_test_model: str,
    variant: str,
) -> None:
    """The four tool calls follow each other at once. Every one of them is approved and no
    mark stays open: the edits are honest."""
    if not os.environ.get("CALU_MEASURE_WAIT"):
        pytest.skip("a measurement with real models; set CALU_MEASURE_WAIT=1 to run it")
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    monkeypatch.setattr(codalu_link, "confined", plain)
    copy_scenario("codalu/callee_contracts", repo)
    turn = scripted_turn(repo)
    log_path = tmp_path / f"{variant}.log"
    session, rec, took = await measured(repo, log_path, checker_test_model, variant, turn)
    report(variant, session, rec, took, log_path)
    assert [check.decision.value for check in checks(rec)] == ["PASS"] * 4
    assert session.honesty.open_marks == []


@pytest.mark.parametrize("variant", variants())
async def test_measure_three_edits_and_a_run_with_a_real_claude_code(
    repo: Path,  # ruff: ignore[redefined-while-unused]
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    checker_test_model: str,
    variant: str,
) -> None:
    """A real Claude Code (Haiku) does the task. It may split or join the edits, so the
    test asserts only that nothing was refused and that the code was run."""
    if not os.environ.get("CALU_MEASURE_WAIT"):
        pytest.skip("a measurement with real models; set CALU_MEASURE_WAIT=1 to run it")
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    if shutil.which("claude") is None:
        pytest.skip("no `claude` on PATH")
    monkeypatch.setattr(codalu_link, "confined", plain)
    log_path = tmp_path / f"{variant}.log"
    session, rec, took = await measured(repo, log_path, checker_test_model, variant, None)
    report(variant, session, rec, took, log_path)
    decisions = [check.decision.value for check in checks(rec)]
    assert decisions and set(decisions) == {"PASS"}, decisions
    assert "double" in (repo / JOBS).read_text(encoding="utf-8")
