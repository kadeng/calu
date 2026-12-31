"""Subagents of calu's own agent (requirement 131, D364).

The model is played (`test-scenarios/harness/pydantic_ai/played_agent.py`): a subagent plays the
script in its task. The last test runs a whole session with calu's checks, whose models are
rule-based (`calu.testing`). The tests write below `tmp_path`.
"""

from __future__ import annotations

import json
import os
import runpy
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.checkers.model import Step
from calu.config import Config
from calu.harness import registry
from calu.harness.adapters.pydantic_ai.config import PydanticAiConfig
from calu.harness.adapters.pydantic_ai.process import AgentProcess
from calu.harness.adapters.pydantic_ai.runner import PydanticAiRunner
from calu.harness.api import NOT_FROM_USER, GateResult, Verdict
from calu.harness.pydantic_ai.loop import PARALLEL_SUBAGENTS
from calu.harness.pydantic_ai.tools import NESTED, NOTE_HEAD
from calu.launch import RunAs
from calu.protocol.messages import (
    AgentsUpdate,
    AssistantText,
    CheckResult,
    ToolResult,
    ToolUse,
    TurnResult,
    UserInput,
)
from calu.session import Session
from calu.store.memory import MemorySessionStore
from calu.testing import fake_models
from tests.unit.harness_running import Gate, Running, started
from tests.unit.helpers import Recorder, default_settings
from tests.unit.test_harness_sessions import one_turn

pytestmark = pytest.mark.anyio

PLAYED = Path(__file__).resolve().parents[2] / "test-scenarios/harness/pydantic_ai/played_agent.py"
SCENARIO = runpy.run_path(str(PLAYED))
subagent = SCENARIO["subagent"]
"""Writes the call that starts a subagent which plays some actions."""


def play(project: Path, *turns: list[dict[str, Any]], **settings: Any) -> PydanticAiRunner:
    """Make a runner whose model plays turns.

    Args:
        project: The project directory; the conversations go into `.conversations` in it.
        *turns: The actions of each turn.
        **settings: Settings of the harness.

    Returns:
        The runner.
    """
    return PydanticAiRunner(
        project,
        PydanticAiConfig(sandbox=False, **settings),
        SCENARIO["played"](list(turns)),
        storage_root=project / ".conversations",
    )


def shell(command: str) -> dict[str, Any]:
    """Script a shell command.

    Args:
        command: The command line.

    Returns:
        The action.
    """
    return {"tool": "shell", "input": {"command": command}}


def text(what: str) -> dict[str, Any]:
    """Script a text.

    Args:
        what: The text.

    Returns:
        The action.
    """
    return {"text": what}


def results(running: Running[Any], agent_id: str | None = None) -> list[str]:
    """Return what the calls of one agent gave.

    Args:
        running: The session.
        agent_id: The subagent; None for the main agent.

    Returns:
        The contents, in order.
    """
    return [event.content for event in running.of(ToolResult) if event.agent_id == agent_id]


async def test_a_subagent_works_in_its_own_conversation_and_reports(tmp_path: Path) -> None:
    """What it writes and calls carries its id; the main agent gets its last message only, and
    keeps that in its conversation."""
    task = subagent("count files", text("I look."), shell("echo 3 >n.txt; cat n.txt"), text("3."))
    runner = play(tmp_path, [task, text("$RESULTS")])
    gate = Gate()
    async with started(runner, gate) as running:
        await runner.send("go", "later")
        await running.turns(1)
        (start,) = [event for event in running.of(ToolUse) if event.agent_id is None]
        assert [step.agent_id for step in gate.steps] == [None, start.tool_use_id]
        assert [(e.name, e.agent_id) for e in running.of(ToolUse)] == [
            ("start_subagent", None),
            ("shell", start.tool_use_id),
        ]
        said = [(event.text, event.agent_id) for event in running.of(AssistantText)]
        assert said == [("I look.", start.tool_use_id), ("3.", start.tool_use_id), ("3.", None)]
        lists = [[(a.description, a.status) for a in e.agents] for e in running.of(AgentsUpdate)]
        assert lists == [[("count files", "running")], [("count files", "completed")]]
        (info,) = runner.agents.values()
        assert (info.agent_id, info.background) == (start.tool_use_id, False)
        assert json.loads(info.task)[0] == text("I look.")
    (result,) = gate.results
    assert (result.agent_id, result.result) == (start.tool_use_id, "3.")
    stored = "".join(f.read_text("utf-8") for f in (tmp_path / ".conversations").glob("*.jsonl"))
    assert "n.txt; cat" in stored and stored.count('"tool_name":"shell"') == 0


async def test_subagents_of_one_answer_work_at_the_same_time(tmp_path: Path) -> None:
    """Each one's check waits until all are being checked, which one after another never are.
    More than `PARALLEL_SUBAGENTS` wait for their turn, and all of them report."""
    count = PARALLEL_SUBAGENTS + 2
    together = anyio.Event()
    waiting = most = 0

    async def meet(step: Step) -> None:
        """Wait in a subagent's check until as many as may work are there."""
        nonlocal waiting, most
        if step.agent_id is None:
            return
        waiting += 1
        most = max(most, waiting)
        if waiting == PARALLEL_SUBAGENTS:
            together.set()
        with anyio.fail_after(10):
            await together.wait()
        waiting -= 1

    calls = [subagent(f"part {n}", shell("true"), text(f"done {n}")) for n in range(count)]
    runner = play(tmp_path, [{"together": calls}, text("$RESULTS")])
    async with started(runner, Gate(during=meet)) as running:
        await runner.send("go", "later")
        await running.turns(1)
        (end,) = running.of(TurnResult)
        assert sorted(end.result.split("\n#####\n")) == sorted(f"done {n}" for n in range(count))
    assert most == PARALLEL_SUBAGENTS
    assert {agent.status for agent in runner.agents.values()} == {"completed"}


async def test_two_subagents_change_one_file_without_losing_an_edit(tmp_path: Path) -> None:
    """The model is told not to do this; if it does, no edit may vanish."""
    names = [f"name_{n}" for n in range(24)]
    (tmp_path / "all.py").write_text("".join(f"{name} = 0\n" for name in names), encoding="utf-8")

    def changes(mine: list[str]) -> list[dict[str, Any]]:
        """Script one edit per name."""
        return [
            {
                "tool": "edit_file",
                "input": {"path": "all.py", "old_string": f"{n} = 0", "new_string": f"{n} = 1"},
            }
            for n in mine
        ]

    calls = [subagent(f"part {n}", *changes(names[n::4]), text("done")) for n in range(4)]
    runner = play(tmp_path, [{"together": calls}])
    async with started(runner) as running:
        await runner.send("go", "later")
        await running.turns(1)
    after = (tmp_path / "all.py").read_text(encoding="utf-8")
    assert after == "".join(f"{name} = 1\n" for name in names)


async def test_a_refused_call_of_a_subagent_does_not_run(tmp_path: Path) -> None:
    """The subagent reads the reason and can go on; the main agent's call is not refused."""
    runner = play(tmp_path, [subagent("try", shell("touch x"), text("$RESULTS")), text("$RESULTS")])
    async with started(runner, Gate(denied={"shell"})) as running:
        await runner.send("go", "later")
        await running.turns(1)
        assert results(running) == ["The call was refused: not this one"]
    assert not (tmp_path / "x").exists()


async def test_a_refused_report_does_not_reach_the_main_agent(tmp_path: Path) -> None:
    """The main agent gets the note alone, and the user sees it too."""
    turn = [subagent("look", text("the secret is 42")), text("$RESULTS")]
    runner = play(tmp_path, turn)
    review = GateResult(Verdict.DENY, main_note="[refused] ask the user")
    async with started(runner, Gate(review=review)) as running:
        await runner.send("go", "later")
        await running.turns(1)
        assert running.of(TurnResult)[0].result == "[refused] ask the user"
        notes = [e.text for e in running.of(UserInput) if e.source == NOT_FROM_USER]
        assert notes == ["[refused] ask the user"]


async def test_a_remark_on_a_report_stands_below_it(tmp_path: Path) -> None:
    """The report and calu's remark on it can be told apart."""
    runner = play(tmp_path, [subagent("look", text("all fine")), text("$RESULTS")])
    review = GateResult(Verdict.PASS, main_note="check the second file")
    async with started(runner, Gate(review=review)) as running:
        await runner.send("go", "later")
        await running.turns(1)
        said = running.of(TurnResult)[0].result
        assert said == f"all fine\n\n{NOTE_HEAD}check the second file"


async def test_an_interrupt_ends_the_subagents_and_their_calls(tmp_path: Path) -> None:
    """Every call has its result, no subagent is listed as running, and the next turn works."""
    calls = [subagent(f"wait {n}", shell(f"sleep 60; touch late-{n}")) for n in range(2)]
    runner = play(tmp_path, [{"together": calls}], [text("still here")])
    async with started(runner) as running:
        await runner.send("go", "later")
        with anyio.fail_after(10):
            while sum(event.name == "shell" for event in running.of(ToolUse)) < 2:
                await anyio.sleep(0.01)
        await runner.interrupt()
        await running.turns(1)
        assert running.of(TurnResult)[0].subtype == "interrupted"
        assert {agent.status for agent in runner.agents.values()} == {"stopped"}
        began = {event.tool_use_id for event in running.of(ToolUse)}
        assert {event.tool_use_id for event in running.of(ToolResult)} == began
        await runner.send("go on", "later")
        await running.turns(2)
        assert running.of(TurnResult)[1].result == "still here"


async def test_a_subagent_starts_no_other(tmp_path: Path) -> None:
    """It is told so at once; nobody is asked and nothing is listed."""
    inner = subagent("deeper", text("never"))
    runner = play(tmp_path, [subagent("outer", inner, text("$RESULTS")), text("$RESULTS")])
    gate = Gate()
    async with started(runner, gate) as running:
        await runner.send("go", "later")
        await running.turns(1)
        assert running.of(TurnResult)[0].result == NESTED
    assert len(gate.steps) == 1 and len(runner.agents) == 1


async def test_a_subagent_at_its_limit_is_a_failed_call_and_not_a_failed_turn(
    tmp_path: Path,
) -> None:
    """The limit counts for each agent alone: the main agent goes on and hears why."""
    many = [shell("true") for _ in range(5)]
    runner = play(
        tmp_path, [subagent("too long", *many), text("$RESULTS")], max_requests_per_turn=3
    )
    async with started(runner) as running:
        await runner.send("go", "later")
        await running.turns(1)
        (end,) = running.of(TurnResult)
        assert not end.is_error and "request_limit of 3" in end.result
    (info,) = runner.agents.values()
    assert info.status == "failed"


async def test_the_process_of_the_agent_carries_its_subagents_over(tmp_path: Path) -> None:
    """calu's list of the subagents and the review of a report work across the connection."""
    script = tmp_path / "script.json"
    turns = [[subagent("look", shell("true"), text("found it")), text("$RESULTS")]]
    script.write_text(json.dumps({"turns": turns}), encoding="utf-8")
    runner = AgentProcess(
        tmp_path,
        PydanticAiConfig(sandbox=False),
        "test:played",
        RunAs(uid=os.getuid(), gid=os.getgid(), home=str(tmp_path)),
        storage_root=tmp_path / "conversations",
        command=[sys.executable, "-I", str(PLAYED), str(script)],
    )
    gate = Gate(review=GateResult(Verdict.DENY, main_note="not that"))
    async with started(runner, gate) as running:
        await runner.send("go", "later")
        await running.turns(1)
        assert running.of(TurnResult)[0].result == "not that"
    (info,) = runner.agents.values()
    assert (info.description, info.status) == ("look", "completed")
    assert [step.agent_id for step in gate.steps] == [None, info.agent_id]


async def test_a_session_checks_the_task_the_work_and_the_report(tmp_path: Path) -> None:
    """With calu's own checks: a refused task starts nobody; a subagent's command goes to the
    command checker under its id; a refused report stays with calu."""
    project = tmp_path / "project"
    project.mkdir()
    turn = [
        subagent("bad task", text("calu:deny-task")),
        subagent("good task", shell("echo x >made.txt  # calu:allow"), text("made it")),
        subagent("bad report", text("calu:deny-result")),
        text("$RESULTS"),
    ]
    config = Config().model_copy(update={"harness": "pydantic_ai"})
    recorder, store = Recorder(), MemorySessionStore()
    session = Session(
        project,
        default_settings(project, config, honesty=False),
        store,
        lambda: play(project, turn),
        recorder,
        checker_models=fake_models(),
        snapshot_root=tmp_path / "snapshots",
        harness=registry.get("pydantic_ai"),
    )
    await one_turn(session, recorder)
    events = recorder.events
    starts = [e for e in events if isinstance(e, ToolUse) and e.name == "start_subagent"]
    assert [(e.kind, e.subject) for e in starts] == [
        ("agent_start", "bad task"),
        ("agent_start", "good task"),
        ("agent_start", "bad report"),
    ]
    listed = [e for e in events if isinstance(e, AgentsUpdate)][-1].agents
    assert [(a.description, a.status) for a in listed] == [
        ("good task", "completed"),
        ("bad report", "completed"),
    ]
    assert (project / "made.txt").read_text(encoding="utf-8") == "x\n"
    good = starts[1].tool_use_id
    checked = [e for e in events if isinstance(e, CheckResult) and e.agent_id == good]
    assert [(e.tool_name, e.decision) for e in checked] == [("shell", "PASS"), ("Agent", "PASS")]
    (end,) = [e for e in events if isinstance(e, TurnResult)]
    bad_task, made, bad_report = end.result.split("\n#####\n")
    assert "refused this task" in bad_task and made.startswith("made it")
    assert "refused the report" in bad_report and "calu:deny-result" not in bad_report
