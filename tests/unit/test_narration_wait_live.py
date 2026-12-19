"""A measurement, not a check: what a narration that begins early takes off a tool call's wait.

`CALU_MEASURE_WAIT=1 uv run pytest -m live -s tests/unit/test_narration_wait_live.py` runs
it; without the variable it is skipped. It needs what `test_edit_wait_live.py` needs: the
built codalu program, the model of `CALU_TEST_CHECKER_MODEL` and `claude` on the path. One
run of both ways makes about 50 model requests.

The task and the project are those of `test_edit_wait_live.py`, done by a real Claude Code
(Haiku) that is asked to say before each tool call what it is about to do. The narrator is
the real model here, which it is not in that file. The two ways differ in one thing:

    late    the narration begins when the tool call's check begins, as calu did before
    early   the narration begins when a block of Claude's text arrives, so it runs
            while the model writes the tool call (`calu.session.events._narrate_early`)

Each run prints the tool calls with the seconds calu held them, and the debug log's line
of every narration: how long before its use it began, how long it took and how long the
call waited for it. `CALU_MEASURE_ORDER=early,late` turns the order round; the run that
comes first pays for the provider's cold cache.
"""

import os
import re
import shutil
import time
from pathlib import Path

import anyio
import pytest

from calu.claude.sdk_runner import SdkRunner
from calu.config import CodaluConfig, DebugLogConfig
from calu.protocol.messages import ChatSendParams, TurnResult
from calu.refindex.launch import plain
from calu.session import codalu_link, events
from tests.unit.scenarios import copy_scenario
from tests.unit.test_codalu_real import BINARY
from tests.unit.test_edit_wait_live import CHECKERS, HELD, JOBS, PROMPT
from tests.unit.test_honesty_session import (
    checks,
    git,
    repo,  # ruff: ignore[unused-import]  (the fixture)
    session_on,
)

pytestmark = [pytest.mark.anyio, pytest.mark.live]

SAY_FIRST = (
    " Before each tool call, write two or three sentences about what you are about to do and why."
)
"""Added to the task, so that every tool call has text before it to narrate."""

NARRATED = re.compile(
    r"narration: began (?:([\d.]+) s before it was needed|when it was needed), "
    r"took ([\d.]+) s, was waited for ([\d.]+) s"
)
"""A narration's line in the debug log: its lead, its duration and the wait for it."""


def order() -> list[str]:
    """Name the two ways in the order they run.

    Returns:
        "late" and "early", in the order of `CALU_MEASURE_ORDER` if that is set.
    """
    return (os.environ.get("CALU_MEASURE_ORDER") or "late,early").split(",")


@pytest.mark.parametrize("way", order())
async def test_measure_the_wait_for_narrations_with_a_real_claude_code(
    repo: Path,  # ruff: ignore[redefined-while-unused]
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    checker_test_model: str,
    way: str,
) -> None:
    """A real Claude Code (Haiku) does the task and says before each call what it does.
    Nothing is refused, and every narration that began early was used."""
    if not os.environ.get("CALU_MEASURE_WAIT"):
        pytest.skip("a measurement with real models; set CALU_MEASURE_WAIT=1 to run it")
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    if shutil.which("claude") is None:
        pytest.skip("no `claude` on PATH")
    monkeypatch.setattr(codalu_link, "confined", plain)
    monkeypatch.setattr(events, "EARLY_NARRATION", way == "early")
    copy_scenario("codalu/callee_contracts", repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "the shop")
    session, rec, _store = await session_on(
        repo,
        [],
        models=dict.fromkeys((*CHECKERS, "narrator"), checker_test_model),
        judging="units",
        codalu=CodaluConfig(mode="enforce", binary=str(BINARY)),
    )
    log_path = tmp_path / f"{way}.log"
    session.config.debug_log = DebugLogConfig(level="DEBUG", path=str(log_path))
    claude = session.config.claude.model_copy(update={"model": "haiku"})
    session.config = session.config.model_copy(update={"claude": claude})
    session.runner_factory = lambda: SdkRunner(session.workspace, session.config.claude)
    took = 0.0
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        started = time.monotonic()
        try:
            await session.send_chat(ChatSendParams(text=PROMPT + SAY_FIRST))
            await rec.wait_for(TurnResult, 1, timeout=600)
            took = time.monotonic() - started
            await session.changes_judged()
        finally:
            await session.stop()
            tg.cancel_scope.cancel()

    lines = [
        re.sub(r"^\S+ \S+ \w+ +\S+  ", "", line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    held = [(found[1], float(found[3])) for line in lines if (found := HELD.match(line))]
    narrations = [
        (float(found[1] or 0), float(found[2]), float(found[3]))
        for line in lines
        if (found := NARRATED.search(line))
    ]
    print(f"\n===== {way}: the turn took {took:.1f} s")
    for line in lines:
        if line.startswith(("tool call: ", "narration: ")):
            print("   ", line[:200])
    print(
        f"    calu held the tool calls for {sum(s for _tool, s in held):.1f} s in all: "
        f"{[(tool, round(seconds, 1)) for tool, seconds in held]}"
    )
    print(
        f"    {len(narrations)} narrations took {sum(n[1] for n in narrations):.1f} s in all; "
        f"the calls waited {sum(n[2] for n in narrations):.1f} s for them; they began "
        f"{[n[0] for n in narrations]} s before they were needed"
    )
    decisions = [check.decision.value for check in checks(rec)]
    assert decisions and set(decisions) == {"PASS"}, decisions
    assert "double" in (repo / JOBS).read_text(encoding="utf-8")
    begun = sum("narration: begins early" in line for line in lines)
    used = sum("before it was needed" in line for line in lines)
    unused = sum("is not used" in line for line in lines)
    print(f"    {begun} narrations began early: {used} were used, {unused} were not")
    assert begun == used + unused, (begun, used, unused)
    assert (begun > 0) == (way == "early")
