"""A measurement, not a check: what the narrator adds to the wait of a tool call.

`CALU_MEASURE_WAIT=1 uv run pytest -m live -s tests/unit/test_narration_wait_live.py` runs
it; without the variable it is skipped. It needs what `test_edit_wait_live.py` needs: the
built codalu program, the model of `CALU_TEST_CHECKER_MODEL` and `claude` on the path. One
run of both ways makes about 50 model requests.

The task and the project are those of `test_edit_wait_live.py`, done by a real Claude Code
(Haiku) that is asked to say before each tool call what it is about to do. That file's
narrator is a stand-in that answers at once, so its waits hold no narration. Here the two
ways differ in `context.narrate`:

    narrated   the narrator is the real model; a checked call waits for it, then for
               its checkers
    words      narration is off; the checkers read Claude's words as written

Each run prints the tool calls with the seconds calu held them and the narrator's calls
from the debug log. `CALU_MEASURE_ORDER=words,narrated` turns the order round; the run
that comes first pays for the provider's cold cache.
"""

import os
import re
import shutil
import time
from dataclasses import replace
from pathlib import Path

import anyio
import pytest

from calu.config import CodaluConfig, ContextConfig, DebugLogConfig
from calu.harness.adapters.claude.sdk_runner import SdkRunner
from calu.protocol.messages import ChatSendParams, TurnResult
from calu.refindex.launch import plain
from calu.session import codalu_link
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
"""Added to the task, so that every tool call has text before it."""

NARRATOR = re.compile(r"model call: narrator on .* \(took ([\d.]+) s\)")
"""A narrator's call in the debug log, with its seconds."""


def order() -> list[str]:
    """Name the two ways in the order they run.

    Returns:
        "narrated" and "words", in the order of `CALU_MEASURE_ORDER` if that is set.
    """
    return (os.environ.get("CALU_MEASURE_ORDER") or "narrated,words").split(",")


@pytest.mark.parametrize("way", order())
async def test_measure_the_wait_with_and_without_a_narrator(
    repo: Path,  # ruff: ignore[redefined-while-unused]
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    checker_test_model: str,
    way: str,
) -> None:
    """A real Claude Code (Haiku) does the task and says before each call what it does.
    Nothing is refused, and only the narrated way asks a narrator."""
    if not os.environ.get("CALU_MEASURE_WAIT"):
        pytest.skip("a measurement with real models; set CALU_MEASURE_WAIT=1 to run it")
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    if shutil.which("claude") is None:
        pytest.skip("no `claude` on PATH")
    monkeypatch.setattr(codalu_link, "confined", plain)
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
    claude = session.config.claude.model_copy(update={"model": "haiku"})
    config = session.config.model_copy(
        update={
            "debug_log": DebugLogConfig(level="DEBUG", path=str(log_path)),
            "context": ContextConfig(narrate=way == "narrated"),
        }
    )
    session.apply_settings(replace(session.settings, config=config))
    # A reload keeps the Claude settings of the run, so the model is set here.
    session.config = session.config.model_copy(update={"claude": claude})
    assert (session.narrator is not None) == (way == "narrated")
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
    narrations = [float(found[1]) for line in lines if (found := NARRATOR.search(line))]
    print(f"\n===== {way}: the turn took {took:.1f} s")
    for line in lines:
        if line.startswith(("tool call: ", "model call: narrator", "checker ")):
            print("   ", line[:200])
    print(
        f"    calu held the tool calls for {sum(s for _tool, s in held):.1f} s in all: "
        f"{[(tool, round(seconds, 1)) for tool, seconds in held]}"
    )
    print(f"    the narrator answered {len(narrations)} times, {sum(narrations):.1f} s in all")
    decisions = [check.decision.value for check in checks(rec)]
    assert decisions and set(decisions) == {"PASS"}, decisions
    assert "double" in (repo / JOBS).read_text(encoding="utf-8")
    assert bool(narrations) == (way == "narrated")
