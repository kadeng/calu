"""What every runner must do alike.

Design: T4, `45923e43:agent/records/notes/harness-abstraction-design.md` sections 3.1 & 8.

Runs contracts of `calu.harness.api.Runner` against the runners that can play a script: `fake`,
`antigravity` with a scripted ACP server, `pydantic_ai` with a scripted model, inside calu and as
a process of its own. What only one of
them does is in `test_antigravity_runner.py` and `test_pydantic_ai_harness.py`. Writes only
inside `tmp_path`, except for the hook socket of the antigravity runner: the runner creates it in
a new directory below the system's temporary directory and removes both when it ends.
"""

import json
import os
import runpy
import shlex
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.checkers.model import Step, SubagentResult
from calu.harness.adapters.antigravity.acp_runner import AntigravityRunner
from calu.harness.adapters.antigravity.config import AntigravityConfig
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.harness.adapters.pydantic_ai.config import PydanticAiConfig
from calu.harness.adapters.pydantic_ai.process import AgentProcess
from calu.harness.adapters.pydantic_ai.runner import PydanticAiRunner
from calu.harness.api import (
    NOT_FROM_USER,
    GateResult,
    HumanAnswer,
    Runner,
    Verdict,
)
from calu.launch import RunAs
from calu.protocol.messages import (
    AssistantText,
    Event,
    ToolResult,
    TurnResult,
    UserInput,
)

pytestmark = pytest.mark.anyio


@dataclass
class ContractGate:
    """Minimal `ToolGate` implementation that records every call and applies fixed verdicts."""

    verdict: Verdict = Verdict.ALLOW
    reason: str = "denied by contract gate"
    context: str = ""
    main_note: str = ""
    ask_answer: HumanAnswer = field(default_factory=lambda: HumanAnswer(allow=True))
    pre_calls: list[Step] = field(default_factory=list)
    ask_calls: list[Step] = field(default_factory=list)
    write_set_calls: list[Step] = field(default_factory=list)
    succeeded_calls: list[Step] = field(default_factory=list)
    subagent_calls: list[SubagentResult] = field(default_factory=list)

    async def pre_tool_use(self, step: Step) -> GateResult:
        """Record `step` and return the configured `GateResult`."""
        self.pre_calls.append(step)
        return GateResult(
            self.verdict,
            reason=self.reason,
            context=self.context,
            main_note=self.main_note,
        )

    async def ask(self, step: Step) -> HumanAnswer:
        """Record `step` and return the configured `HumanAnswer`."""
        self.ask_calls.append(step)
        return self.ask_answer

    async def review_write_set(self, step: Step) -> str:
        """Record a post-command write-set review call."""
        self.write_set_calls.append(step)
        return ""

    async def tool_succeeded(self, step: Step) -> None:
        """Record a post-edit success notification."""
        self.succeeded_calls.append(step)

    async def review_subagent_result(self, result: SubagentResult) -> GateResult:
        """Record a subagent result review call."""
        self.subagent_calls.append(result)
        return GateResult(Verdict.PASS)


RunnerBuilder = Callable[[Path, list[list[dict[str, Any]]]], Runner]


def _build_fake_runner(workspace: Path, turns: list[list[dict[str, Any]]]) -> Runner:
    """Build a scripted `FakeRunner` for contract testing."""
    return FakeRunner(FakeScript(turns=turns), workspace)


_FAKE_ACP_SERVER = (
    Path(__file__).resolve().parents[2]
    / "test-scenarios"
    / "harness"
    / "antigravity"
    / "fake_acp_server.py"
)


def _translate_turn_for_agy(turn: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Map generic Claude-shaped contract turn entries into Antigravity tool shapes."""
    out: list[dict[str, Any]] = []
    for item in turn:
        if item.get("tool") == "Bash":
            inp = item.get("input") or {}
            out.append(
                {
                    **item,
                    "tool": "run_command",
                    "input": {"CommandLine": inp.get("command", "")},
                }
            )
        else:
            out.append(item)
    return out


def _build_antigravity_runner(workspace: Path, turns: list[list[dict[str, Any]]]) -> Runner:
    """Build an `AntigravityRunner` on the scripted ACP server, with the real hook program."""
    script_path = workspace / ".acp_contract_script.json"
    script_path.write_text(
        json.dumps(
            {
                "session_id": "agy-contract-1",
                "turns": [_translate_turn_for_agy(t) for t in turns],
            }
        ),
        encoding="utf-8",
    )
    return AntigravityRunner(
        workspace,
        AntigravityConfig(),
        command=[sys.executable, str(_FAKE_ACP_SERVER), str(script_path)],
    )


_PLAYED_AGENT = _FAKE_ACP_SERVER.parents[1] / "pydantic_ai" / "played_agent.py"


def _translate_turn_for_pydantic_ai(turn: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Map generic Claude-shaped contract turn entries to the `shell` tool of calu's own agent.

    Its tools really run, so a command that is to write a file writes it itself.
    """
    out: list[dict[str, Any]] = []
    for item in turn:
        if "tool" in item:
            line = str(item.get("input", {}).get("command", ""))
            if writes := item.get("writes"):
                line = " && ".join(
                    f"printf %s {shlex.quote(str(content))} > {shlex.quote(str(rel))}"
                    for rel, content in writes.items()
                )
            item = {"tool": "shell", "input": {"command": line}}
        out.append(item)
    return out


def _build_pydantic_ai_runner(workspace: Path, turns: list[list[dict[str, Any]]]) -> Runner:
    """Build a `PydanticAiRunner` whose model plays the turns."""
    played = runpy.run_path(str(_PLAYED_AGENT))["played"]
    return PydanticAiRunner(
        workspace,
        PydanticAiConfig(sandbox=False),
        played([_translate_turn_for_pydantic_ai(turn) for turn in turns]),
        storage_root=workspace / ".pai_store",
    )


def _build_agent_process(workspace: Path, turns: list[list[dict[str, Any]]]) -> Runner:
    """Build an `AgentProcess` that runs as the tests' own user, with the same played model."""
    script = workspace / ".pai_contract_script.json"
    played = [_translate_turn_for_pydantic_ai(turn) for turn in turns]
    script.write_text(json.dumps({"turns": played}), encoding="utf-8")
    return AgentProcess(
        workspace,
        PydanticAiConfig(sandbox=False),
        "test:played",
        RunAs(uid=os.getuid(), gid=os.getgid(), home=str(workspace)),
        storage_root=workspace / ".pai_store",
        command=[sys.executable, "-I", str(_PLAYED_AGENT), str(script)],
    )


HARNESS_BUILDERS: list[tuple[str, RunnerBuilder]] = [
    ("fake", _build_fake_runner),
    ("antigravity", _build_antigravity_runner),
    ("pydantic_ai", _build_pydantic_ai_runner),
    ("pydantic_ai as a process", _build_agent_process),
]


@pytest.fixture(params=HARNESS_BUILDERS, ids=lambda item: item[0])
def build_runner(request: pytest.FixtureRequest) -> RunnerBuilder:
    """Return a runner builder for each adapter registered in `HARNESS_BUILDERS`."""
    return request.param[1]


async def _wait_for_turns(events: list[Event], count: int, timeout: float = 5.0) -> None:
    """Wait until `events` contains at least `count` `TurnResult` entries."""
    with anyio.fail_after(timeout):
        while sum(1 for e in events if isinstance(e, TurnResult)) < count:
            await anyio.sleep(0.01)


async def test_contract_session_id_is_set_before_wait_ready_returns(
    tmp_path: Path, build_runner: RunnerBuilder
) -> None:
    """`Runner.session_id` is populated by the time `wait_ready()` returns."""
    runner = build_runner(tmp_path, [[{"text": "ok"}]])
    events: list[Event] = []

    async def sink(event: Event) -> None:
        events.append(event)

    async with anyio.create_task_group() as tg:
        tg.start_soon(runner.run, ContractGate(), sink)
        await runner.wait_ready()
        assert runner.session_id is not None and runner.session_id != ""
        budget = runner.gate_budget_s
        assert budget is None or budget > 0
        await runner.stop()


async def test_contract_gate_decides_every_tool_call_and_deny_stops_execution(
    tmp_path: Path, build_runner: RunnerBuilder
) -> None:
    """`pre_tool_use` runs before every tool call; DENY prevents side effects."""
    marker = tmp_path / "should_not_exist.txt"
    runner = build_runner(
        tmp_path,
        [
            [
                {
                    "tool": "Bash",
                    "input": {"command": "touch should_not_exist.txt"},
                    "writes": {"should_not_exist.txt": "bad"},
                    "result": "ok",
                },
                {"text": "Finished."},
            ]
        ],
    )
    gate = ContractGate(verdict=Verdict.DENY, reason="forbidden command")
    events: list[Event] = []

    async def sink(event: Event) -> None:
        events.append(event)

    async with anyio.create_task_group() as tg:
        tg.start_soon(runner.run, gate, sink)
        await runner.wait_ready()
        await runner.send("run command", "later")
        await _wait_for_turns(events, 1)
        await runner.stop()

    assert len(gate.pre_calls) == 1
    assert gate.write_set_calls == []
    assert not marker.exists()
    results = [e for e in events if isinstance(e, ToolResult)]
    assert len(results) == 1 and results[0].is_error
    assert "forbidden command" in results[0].content


@pytest.mark.parametrize(
    "answer",
    [
        HumanAnswer(allow=True),
        HumanAnswer(allow=False, message="not on a Friday"),
        HumanAnswer(allow=False, message="try it again", cancelled=True),
    ],
    ids=["allowed", "refused", "nobody decided"],
)
async def test_contract_ask_verdict_waits_for_human_answer(
    tmp_path: Path, build_runner: RunnerBuilder, answer: HumanAnswer
) -> None:
    """After ASK the runner asks `ToolGate.ask`; the command runs if the person allows it, and
    not if they refuse it. The agent reads the message of a call that did not run, also when
    nobody decided about it: calu then says what to do."""
    marker = tmp_path / "allowed.txt"
    runner = build_runner(
        tmp_path,
        [
            [
                {
                    "tool": "Bash",
                    "input": {"command": "echo hi > allowed.txt"},
                    "writes": {"allowed.txt": "hi"},
                    "result": "ok",
                },
                {"text": "Done."},
            ]
        ],
    )
    gate = ContractGate(verdict=Verdict.ASK, ask_answer=answer)
    events: list[Event] = []

    async def sink(event: Event) -> None:
        events.append(event)

    async with anyio.create_task_group() as tg:
        tg.start_soon(runner.run, gate, sink)
        await runner.wait_ready()
        await runner.send("write file", "later")
        await _wait_for_turns(events, 1)
        await runner.stop()

    assert len(gate.pre_calls) == 1
    assert len(gate.ask_calls) == 1
    assert marker.exists() == answer.allow
    (result,) = (event for event in events if isinstance(event, ToolResult))
    assert result.is_error == (not answer.allow)
    assert answer.message in result.content
    (end,) = (event for event in events if isinstance(event, TurnResult))
    assert end.result == "Done.", "the answer that is stored with the turn"


async def test_contract_send_note_wakes_idle_and_reports_not_from_user(
    tmp_path: Path, build_runner: RunnerBuilder
) -> None:
    """`send_note` starts a turn when idle and reports `UserInput` with `NOT_FROM_USER`."""
    runner = build_runner(tmp_path, [[{"text": "Acknowledged."}]])
    events: list[Event] = []

    async def sink(event: Event) -> None:
        events.append(event)

    async with anyio.create_task_group() as tg:
        tg.start_soon(runner.run, ContractGate(), sink)
        await runner.wait_ready()
        await runner.send_note("ARC note from #dev")
        await _wait_for_turns(events, 1)
        await runner.stop()

    inputs = [e for e in events if isinstance(e, UserInput)]
    assert any(u.text == "ARC note from #dev" and u.source == NOT_FROM_USER for u in inputs)
    assert not any(u.source == "user" for u in inputs)
    texts = [e for e in events if isinstance(e, AssistantText) and e.agent_id is None]
    assert [t.text for t in texts] == ["Acknowledged."]
    assert sum(1 for e in events if isinstance(e, TurnResult)) == 1


async def test_contract_sink_exception_never_ends_stream(
    tmp_path: Path, build_runner: RunnerBuilder
) -> None:
    """A raising sink does not abort the stream or suppress subsequent events / TurnResult."""
    runner = build_runner(
        tmp_path,
        [
            [
                {"text": "first"},
                {"tool": "Bash", "input": {"command": "echo ok"}, "result": "ok"},
                {"text": "second"},
            ]
        ],
    )
    events: list[Event] = []

    async def flaky_sink(event: Event) -> None:
        events.append(event)
        if isinstance(event, AssistantText) and event.text == "first":
            raise RuntimeError("transient sink failure")

    async with anyio.create_task_group() as tg:
        tg.start_soon(runner.run, ContractGate(), flaky_sink)
        await runner.wait_ready()
        await runner.send("hello", "later")
        await _wait_for_turns(events, 1)
        await runner.stop()

    texts = [e.text for e in events if isinstance(e, AssistantText)]
    assert texts == ["first", "second"]
    assert sum(1 for e in events if isinstance(e, TurnResult)) == 1
