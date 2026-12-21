"""Unit tests for `AntigravityRunner` and `AntigravityHarness` against the scripted ACP server."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.checkers.model import Step, SubagentResult
from calu.config import Config
from calu.harness import registry as harness_registry
from calu.harness.adapters.antigravity.acp_runner import AntigravityRunner
from calu.harness.adapters.antigravity.config import AntigravityConfig
from calu.harness.api import (
    NOT_FROM_USER,
    Fork,
    ForkRefused,
    GateResult,
    HumanAnswer,
    ModelChangeFailed,
    PermissionModeChangeFailed,
    SideQuestionFailed,
    StartRefused,
    Verdict,
)
from calu.protocol.messages import (
    AssistantText,
    Event,
    ToolResult,
    ToolUse,
    TurnResult,
    UserInput,
)

pytestmark = pytest.mark.anyio

_FAKE_ACP_SERVER = (
    Path(__file__).resolve().parents[2]
    / "test-scenarios"
    / "harness"
    / "antigravity"
    / "fake_acp_server.py"
)


class _RecordingGate:
    """`ToolGate` test double recording every hook and second-gate invocation."""

    def __init__(
        self,
        *,
        verdict: Verdict = Verdict.ALLOW,
        reason: str = "blocked",
        context: str = "",
        write_set_note: str = "",
        subagent_note: str = "",
    ) -> None:
        self.verdict = verdict
        self.reason = reason
        self.context = context
        self.write_set_note = write_set_note
        self.subagent_note = subagent_note
        self.pre: list[Step] = []
        self.asked: list[Step] = []
        self.write_sets: list[Step] = []
        self.succeeded: list[Step] = []
        self.subagent_results: list[SubagentResult] = []

    async def pre_tool_use(self, step: Step) -> GateResult:
        self.pre.append(step)
        return GateResult(self.verdict, reason=self.reason, context=self.context)

    async def ask(self, step: Step) -> HumanAnswer:
        self.asked.append(step)
        return HumanAnswer(allow=True)

    async def review_write_set(self, step: Step) -> str:
        self.write_sets.append(step)
        return self.write_set_note

    async def tool_succeeded(self, step: Step) -> None:
        self.succeeded.append(step)

    async def review_subagent_result(self, result: SubagentResult) -> str:
        self.subagent_results.append(result)
        return self.subagent_note


def _runner_for_script(workspace: Path, script: dict[str, Any]) -> AntigravityRunner:
    path = workspace / "script.json"
    path.write_text(json.dumps(script), encoding="utf-8")
    return AntigravityRunner(
        workspace,
        AntigravityConfig(),
        command=[sys.executable, str(_FAKE_ACP_SERVER), str(path)],
    )


async def _wait_turns(events: list[Event], count: int) -> None:
    with anyio.fail_after(10.0):
        while sum(1 for e in events if isinstance(e, TurnResult)) < count:
            await anyio.sleep(0.01)


async def test_second_gate_fails_closed_when_hook_is_skipped(tmp_path: Path) -> None:
    """When `PreToolUse` does not run (e.g. crash/disabled hook), ACP permission runs `ToolGate`."""
    runner = _runner_for_script(
        tmp_path,
        {
            "turns": [
                [
                    {
                        "tool": "run_command",
                        "input": {"CommandLine": "rm -rf /tmp/x"},
                        "writes": {"ran.txt": "bad"},
                        "skip_hook": True,
                    },
                    {"text": "done"},
                ]
            ]
        },
    )
    gate = _RecordingGate(verdict=Verdict.DENY, reason="blocked by second gate")
    events: list[Event] = []

    async def sink(event: Event) -> None:
        events.append(event)

    async with anyio.create_task_group() as tg:
        tg.start_soon(runner.run, gate, sink)
        await runner.wait_ready()
        await runner.send("go", "later")
        await _wait_turns(events, 1)
        await runner.stop()

    assert len(gate.pre) == 1
    assert gate.pre[0].harness == "antigravity"
    assert not (tmp_path / "ran.txt").exists()
    results = [e for e in events if isinstance(e, ToolResult)]
    assert len(results) == 1 and results[0].is_error


async def test_subagent_tool_call_correlates_without_double_gating_and_reviews_report(
    tmp_path: Path,
) -> None:
    """Subagent `<cid>:<call_id>` matches hook approval once; child report is reviewed."""
    runner = _runner_for_script(
        tmp_path,
        {
            "session_id": "root-1",
            "turns": [
                [
                    {
                        "tool": "read_file",
                        "input": {"Path": str(tmp_path / "a.py")},
                        "child_cid": "child-9",
                        "call_id": "c_read",
                        "result": "x = 1",
                    },
                    {
                        "tool": "send_message",
                        "input": {"Recipient": "root-1", "Message": "Subagent findings."},
                        "child_cid": "child-9",
                        "call_id": "c_msg",
                        "ask_permission": False,
                    },
                    {"text": "$INJECTED"},
                ]
            ],
        },
    )
    gate = _RecordingGate(verdict=Verdict.ALLOW, subagent_note="Checker note on report")
    events: list[Event] = []

    async def sink(event: Event) -> None:
        events.append(event)

    async with anyio.create_task_group() as tg:
        tg.start_soon(runner.run, gate, sink)
        await runner.wait_ready()
        await runner.send("investigate", "later")
        await _wait_turns(events, 1)
        await runner.stop()

    # Hook approved read_file once, ACP strict permission consumed it without calling gate twice!
    assert [s.tool_name for s in gate.pre] == ["read_file", "send_message"]
    assert all(s.agent_id == "child-9" for s in gate.pre)
    assert len(gate.subagent_results) == 1
    assert gate.subagent_results[0].result == "Subagent findings."
    assert any(isinstance(e, ToolUse) and e.agent_id == "child-9" for e in events)
    # The review note was delivered via PreInvocation and emitted as NOT_FROM_USER!
    assert any(
        isinstance(e, UserInput)
        and e.source == NOT_FROM_USER
        and "Checker note on report" in e.text
        for e in events
    )
    texts = [e.text for e in events if isinstance(e, AssistantText)]
    assert any("Checker note on report" in t for t in texts)


async def test_post_tool_use_routes_command_to_write_set_and_edit_to_succeeded(
    tmp_path: Path,
) -> None:
    """`PostToolUse` routes `run_command` to write-sets and `edit_file` to `tool_succeeded`."""
    runner = _runner_for_script(
        tmp_path,
        {
            "turns": [
                [
                    {"tool": "run_command", "input": {"CommandLine": "echo hi"}, "result": "hi"},
                    {
                        "tool": "edit_file",
                        "input": {
                            "Path": str(tmp_path / "a.py"),
                            "Target": "a",
                            "Replacement": "b",
                        },
                        "result": "ok",
                    },
                    {"text": "$INJECTED"},
                ]
            ]
        },
    )
    gate = _RecordingGate(verdict=Verdict.PASS, write_set_note="Write-set remark")
    events: list[Event] = []

    async def sink(event: Event) -> None:
        events.append(event)

    async with anyio.create_task_group() as tg:
        tg.start_soon(runner.run, gate, sink)
        await runner.wait_ready()
        await runner.send("do work", "later")
        await _wait_turns(events, 1)
        await runner.stop()

    assert [s.tool_name for s in gate.write_sets] == ["run_command"]
    assert [s.tool_name for s in gate.succeeded] == ["edit_file"]
    texts = [e.text for e in events if isinstance(e, AssistantText)]
    assert any("Write-set remark" in t for t in texts)


async def test_control_methods_interrupt_set_model_and_unsupported_capabilities(
    tmp_path: Path,
) -> None:
    """Interrupt cancels a turn; `set_model` switches or fails; unsupported ops raise cleanly."""
    runner = _runner_for_script(
        tmp_path,
        {
            "models": ["gemini-4-hydrogen-low", "gemini-4-neon-low"],
            "turns": [[{"sleep": 10}, {"text": "never"}], [{"text": "after"}]],
        },
    )
    events: list[Event] = []

    async def sink(event: Event) -> None:
        events.append(event)

    async with anyio.create_task_group() as tg:
        tg.start_soon(runner.run, _RecordingGate(), sink)
        await runner.wait_ready()
        assert runner.capabilities.models == ("gemini-4-hydrogen-low", "gemini-4-neon-low")

        await runner.set_model("gemini-4-neon-low")
        with pytest.raises(ModelChangeFailed):
            await runner.set_model("nonexistent-model")
        with pytest.raises(SideQuestionFailed):
            await runner.side_question("hi")
        with pytest.raises(PermissionModeChangeFailed):
            await runner.set_mode("auto")

        await runner.send("slow", "later")
        await anyio.sleep(0.1)
        await runner.interrupt()
        await _wait_turns(events, 1)
        await runner.stop()


async def test_fork_at_turn_is_refused_and_untested_version_rejected(tmp_path: Path) -> None:
    """`fork.before_turn` raises `ForkRefused`; untested CLI versions raise `StartRefused`."""
    runner = _runner_for_script(tmp_path, {"version": "9.9.0", "turns": []})
    with pytest.raises(ForkRefused):
        await runner.run(
            _RecordingGate(),
            lambda e: anyio.lowlevel.checkpoint(),  # type: ignore[arg-type,return-value]
            resume_id="prev-1",
            fork=Fork(before_turn=2),
        )

    runner._check_version = True
    with pytest.raises(StartRefused, match=r"9\.9\.0"):
        await runner.run(
            _RecordingGate(),
            lambda e: anyio.lowlevel.checkpoint(),  # type: ignore[arg-type,return-value]
        )


def test_antigravity_harness_is_registered_in_registry() -> None:
    """`calu.harness.registry` exposes `antigravity` lazily with accurate metadata."""
    assert "antigravity" in harness_registry.known()
    harness = harness_registry.get("antigravity")
    assert harness.name == "antigravity"
    assert harness.agent_name == "Antigravity"
    assert harness.product_name == "Antigravity CLI"
    cfg = Config(harness="antigravity")
    assert harness.settings.agent(cfg).report_verbosity == "default"
    updated = harness.settings.with_agent(cfg, model="gemini-4-hydrogen-low", effort="low")
    assert updated.antigravity.model == "gemini-4-hydrogen-low"
    assert updated.antigravity.effort == "low"
