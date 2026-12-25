"""Golden regression tests for Claude Code hook and permission exchanges (S0 / T3).

Feeds recorded inputs to every callback `SdkRunner._options` builds (`pre_tool_use`,
`post_tool_use`, `post_command`, `post_edit`, `subagent_stop`, `pre_compact`, `can_use_tool`)
and pins the exact `Step` / `SubagentResult` handed to `ToolGate`, the notes sent via
`_send_note`, the emitted events, and the hook return values for every verdict and mode.

Golden snapshot lives at `test-scenarios/harness/hooks/exchanges.json`. Set
`CALU_UPDATE_HARNESS_GOLDENS=1` to rewrite it after an intentional, documented change.
Writes only inside `tmp_path` unless `CALU_UPDATE_HARNESS_GOLDENS=1` is set.
"""

import difflib
import json
import os
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

from calu.checkers.model import Step, SubagentResult
from calu.config import ClaudeConfig
from calu.harness.adapters.claude.sdk_runner import SdkRunner
from calu.harness.api import GateResult, HumanAnswer, Verdict
from calu.protocol.messages import AgentInfo, Event

pytestmark = pytest.mark.anyio

REPO_ROOT = Path(__file__).resolve().parents[2]
GOLDEN_PATH = REPO_ROOT / "test-scenarios" / "harness" / "hooks" / "exchanges.json"


def _update_goldens() -> bool:
    """Return True when golden regeneration is requested via env var."""
    return os.environ.get("CALU_UPDATE_HARNESS_GOLDENS") == "1"


def _normalize(obj: Any, workspace: Path, home: Path) -> Any:
    """Replace temporary directory prefixes with stable placeholders recursively.

    Args:
        obj: Any JSON-compatible structure.
        workspace: Temporary workspace directory.
        home: Temporary home directory.

    Returns:
        Normalized structure.
    """
    if isinstance(obj, str):
        return obj.replace(str(workspace), "<WORKSPACE>").replace(str(home), "<HOME>")
    if isinstance(obj, list):
        return [_normalize(v, workspace, home) for v in obj]
    if isinstance(obj, dict):
        return {k: _normalize(v, workspace, home) for k, v in obj.items()}
    return obj


class RecordingGate:
    """ToolGate stub that records every call and returns scripted verdicts/answers."""

    def __init__(
        self,
        verdict: Verdict = Verdict.PASS,
        reason: str = "",
        context: str = "",
        main_note: str = "",
        answer: HumanAnswer | None = None,
        write_set_note: str = "",
        subagent_note: str = "",
    ) -> None:
        self.verdict = verdict
        self.reason = reason
        self.context = context
        self.main_note = main_note
        self.answer = answer or HumanAnswer(allow=True)
        self.write_set_note = write_set_note
        self.subagent_note = subagent_note
        self.calls: list[dict[str, Any]] = []

    async def pre_tool_use(self, step: Step) -> GateResult:
        """Record `step` and return the configured `GateResult`."""
        self.calls.append({"method": "pre_tool_use", "step": step.model_dump(mode="json")})
        return GateResult(
            self.verdict,
            reason=self.reason,
            context=self.context,
            main_note=self.main_note,
        )

    async def ask(self, step: Step) -> HumanAnswer:
        """Record `step` and return the configured `HumanAnswer`."""
        self.calls.append({"method": "ask", "step": step.model_dump(mode="json")})
        return self.answer

    async def review_subagent_result(self, result: SubagentResult) -> GateResult:
        """Record `result` and return the configured review note."""
        self.calls.append({"method": "review_subagent_result", "result": asdict(result)})
        return GateResult(Verdict.PASS, main_note=self.subagent_note)

    async def review_write_set(self, step: Step) -> str:
        """Record `step` and return the configured write-set note."""
        self.calls.append({"method": "review_write_set", "step": step.model_dump(mode="json")})
        return self.write_set_note

    async def tool_succeeded(self, step: Step) -> None:
        """Record `step` for a succeeded edit tool."""
        self.calls.append({"method": "tool_succeeded", "step": step.model_dump(mode="json")})


def _make_runner(
    workspace: Path,
    home: Path,
    config: ClaudeConfig | None = None,
) -> tuple[SdkRunner, list[dict[str, Any]], list[dict[str, Any]]]:
    """Create an `SdkRunner` with captured `_send_note` and `_emit` hooks.

    Args:
        workspace: Temporary workspace path.
        home: Temporary home path.
        config: Optional ClaudeConfig.

    Returns:
        `(runner, sent_notes, emitted_events)`.
    """
    runner = SdkRunner(workspace, config or ClaudeConfig())
    runner.home = home
    sent_notes: list[dict[str, Any]] = []
    emitted: list[dict[str, Any]] = []

    async def fake_send_note(text: str, *, human: bool = False) -> None:
        if text:
            sent_notes.append({"text": text, "human": human})

    async def fake_emit(event: Event, sink: Any = None) -> None:
        emitted.append(event.model_dump(mode="json"))

    runner._send_note = fake_send_note  # type: ignore[method-assign]
    runner._emit = fake_emit  # type: ignore[method-assign]
    return runner, sent_notes, emitted


def _serialize_perm_result(res: Any) -> dict[str, Any]:
    """Serialize a `PermissionResultAllow` or `PermissionResultDeny` to plain JSON."""
    if isinstance(res, PermissionResultAllow):
        return {"type": "allow", "updated_input": res.updated_input}
    if isinstance(res, PermissionResultDeny):
        return {"type": "deny", "message": res.message}
    return {"type": type(res).__name__, "value": repr(res)}


async def _collect_exchanges(tmp_path: Path) -> dict[str, Any]:
    """Execute all recorded hook exchange scenarios and return a deterministic dictionary."""
    workspace = tmp_path / "workspace"
    home = tmp_path / "home"
    workspace.mkdir()
    home.mkdir()
    results: dict[str, Any] = {}

    # 1. PreToolUse matrix: verdict x permission_mode x require_auto_mode
    for verdict in (Verdict.PASS, Verdict.ALLOW, Verdict.DENY, Verdict.ASK):
        for mode in ("auto", "default", "acceptEdits"):
            for req_auto in (False, True):
                if verdict is not Verdict.PASS and req_auto:
                    continue
                key = f"pre_{verdict.value}_{mode}_reqauto_{int(req_auto)}"
                runner, notes, emitted = _make_runner(
                    workspace, home, ClaudeConfig(require_auto_mode=req_auto)
                )
                gate = RecordingGate(
                    verdict=verdict,
                    reason="checker reason" if verdict in (Verdict.DENY, Verdict.ASK) else "",
                    context="extra context" if verdict in (Verdict.PASS, Verdict.ALLOW) else "",
                    main_note="note for main" if verdict is Verdict.ALLOW else "",
                )
                opts = runner._options(gate, None)
                assert opts.hooks is not None
                hook: Any = opts.hooks["PreToolUse"][0].hooks[0]
                out = await hook(
                    {
                        "tool_name": "Bash",
                        "tool_input": {"command": "pytest -q", "description": "Run tests"},
                        "permission_mode": mode,
                        "cwd": str(workspace),
                    },
                    "tu-1",
                    None,
                )
                results[key] = {
                    "gate_calls": gate.calls,
                    "sent_notes": notes,
                    "emitted": emitted,
                    "output": out,
                }

    # 2. PreToolUse with sandbox blocker on Bash vs Edit
    ws_blocked = tmp_path / "workspace_blocked"
    (ws_blocked / ".claude").mkdir(parents=True)
    (ws_blocked / ".claude" / "settings.json").write_text(
        json.dumps({"sandbox": {"excludedCommands": ["git"]}}),
        encoding="utf-8",
    )
    for tool_name, tool_input in (
        ("Bash", {"command": "echo hi"}),
        ("Edit", {"file_path": "a.py", "old_string": "a", "new_string": "b"}),
    ):
        runner, notes, emitted = _make_runner(ws_blocked, home)
        gate = RecordingGate(verdict=Verdict.ALLOW)
        opts = runner._options(gate, None)
        assert opts.hooks is not None
        hook = opts.hooks["PreToolUse"][0].hooks[0]
        out = await hook(
            {  # pyrefly: ignore[bad-argument-type]
                "tool_name": tool_name,
                "tool_input": tool_input,
                "permission_mode": "auto",
                "cwd": str(ws_blocked),
            },
            "tu-sb",
            None,  # pyrefly: ignore[bad-argument-type]
        )
        results[f"pre_sandbox_blocker_{tool_name.lower()}"] = {
            "gate_calls": gate.calls,
            "sent_notes": notes,
            "emitted": emitted,
            "output": _normalize(out, ws_blocked, home),
        }

    # 3. PostToolUse: Agent|Task (foreground completed, background async_launched, non-agent)
    runner, notes, emitted = _make_runner(workspace, home)
    runner.agents["ag-1"] = AgentInfo(
        agent_id="ag-1", description="Inspect", background=True, status="running", task="Check"
    )
    gate = RecordingGate(subagent_note="Subagent note")
    opts = runner._options(gate, None)
    assert opts.hooks is not None
    post_agent: Any = opts.hooks["PostToolUse"][0].hooks[0]
    out_fg = await post_agent(
        {
            "tool_name": "Agent",
            "tool_input": {"description": "Inspect", "prompt": "Check"},
            "tool_response": {"status": "completed", "content": [{"type": "text", "text": "Done"}]},
        },
        "ag-1",
        None,
    )
    out_bg = await post_agent(
        {
            "tool_name": "Agent",
            "tool_input": {"description": "Bg", "prompt": "Work"},
            "tool_response": {"status": "async_launched", "isAsync": True},
        },
        "ag-2",
        None,
    )
    results["post_agent_completed_and_bg"] = {
        "gate_calls": gate.calls,
        "sent_notes": notes,
        "emitted": emitted,
        "out_fg": out_fg,
        "out_bg": out_bg,
        "ag1_background_after": runner.agents["ag-1"].background,
    }

    # 4. PostToolUse: Bash (post_command)
    runner, notes, emitted = _make_runner(workspace, home)
    gate = RecordingGate(write_set_note="Reverted unauthorized edit")
    opts = runner._options(gate, None)
    assert opts.hooks is not None
    post_cmd: Any = opts.hooks["PostToolUse"][1].hooks[0]
    out_cmd = await post_cmd(
        {
            "tool_name": "Bash",
            "tool_input": {"command": "sed -i s/a/b/ f.txt"},
            "cwd": str(workspace),
        },
        "tu-cmd",
        None,
    )
    results["post_command"] = {
        "gate_calls": gate.calls,
        "sent_notes": notes,
        "output": out_cmd,
    }

    # 5. PostToolUse: Edit (post_edit)
    runner, notes, emitted = _make_runner(workspace, home)
    gate = RecordingGate()
    opts = runner._options(gate, None)
    assert opts.hooks is not None
    post_edit: Any = opts.hooks["PostToolUse"][2].hooks[0]
    out_edit = await post_edit(
        {
            "tool_name": "Edit",
            "tool_input": {"file_path": "a.py", "old_string": "1", "new_string": "2"},
            "cwd": str(workspace),
        },
        "tu-ed",
        None,
    )
    results["post_edit"] = {
        "gate_calls": gate.calls,
        "sent_notes": notes,
        "output": out_edit,
    }

    # 6. SubagentStop: background tracked, foreground tracked (skipped), compaction (skipped),
    #    and untracked workflow subagent
    runner, notes, emitted = _make_runner(workspace, home)
    runner.agents["ag-bg"] = AgentInfo(
        agent_id="ag-bg",
        sdk_agent_id="sdk-bg",
        description="Background job",
        background=True,
        status="running",
        task="Run analysis",
    )
    runner._task_to_tool_use["sdk-bg"] = "ag-bg"
    runner.agents["ag-fg"] = AgentInfo(
        agent_id="ag-fg",
        sdk_agent_id="sdk-fg",
        description="Foreground job",
        background=False,
        status="running",
        task="Quick check",
    )
    runner._task_to_tool_use["sdk-fg"] = "ag-fg"
    gate = RecordingGate(subagent_note="Reviewed stop")
    opts = runner._options(gate, None)
    assert opts.hooks is not None
    sub_stop: Any = opts.hooks["SubagentStop"][0].hooks[0]
    pre_compact: Any = opts.hooks["PreCompact"][0].hooks[0]

    out_bg_stop = await sub_stop(
        {"agent_id": "sdk-bg", "last_assistant_message": "All checks green"}, None, None
    )
    out_fg_stop = await sub_stop(
        {"agent_id": "sdk-fg", "last_assistant_message": "Ignored foreground"}, None, None
    )
    out_compact = await pre_compact({"trigger": "manual"}, None, None)
    out_compact_stop = await sub_stop(
        {"agent_id": "sdk-compact", "last_assistant_message": "Compaction summary"}, None, None
    )
    out_workflow_stop = await sub_stop(
        {
            "agent_id": "sdk-wf",
            "agent_type": "Explore",
            "last_assistant_message": "Workflow findings",
        },
        None,
        None,
    )
    results["subagent_stop_and_pre_compact"] = {
        "gate_calls": gate.calls,
        "sent_notes": notes,
        "outputs": {
            "bg": out_bg_stop,
            "fg": out_fg_stop,
            "pre_compact": out_compact,
            "compact_stop": out_compact_stop,
            "workflow_stop": out_workflow_stop,
        },
        "reviewed_at_stop": sorted(runner._reviewed_at_stop),
    }

    # 7. can_use_tool: allow with note (reusing stored step from pre_tool_use ASK),
    #    deny with message (fallback step with permission prompt)
    runner, notes, emitted = _make_runner(workspace, home)
    gate = RecordingGate(
        verdict=Verdict.ASK,
        reason="Need human approval",
        answer=HumanAnswer(allow=True, note="Go ahead carefully"),
    )
    opts = runner._options(gate, None)
    assert opts.hooks is not None and opts.can_use_tool is not None
    pre_hook: Any = opts.hooks["PreToolUse"][0].hooks[0]
    await pre_hook(
        {
            "tool_name": "Bash",
            "tool_input": {"command": "rm -rf build"},
            "permission_mode": "auto",
            "cwd": str(workspace),
        },
        "tu-ask-1",
        None,
    )
    ctx_allow: Any = SimpleNamespace(tool_use_id="tu-ask-1", agent_id=None, title="Confirm delete")
    allow_res = await opts.can_use_tool("Bash", {"command": "rm -rf build"}, ctx_allow)

    gate.answer = HumanAnswer(allow=False, message="Do not contact external host")
    ctx_deny: Any = SimpleNamespace(
        tool_use_id="tu-ask-2",
        agent_id=None,
        description="Allow outbound connection to api.example.test",
    )
    deny_res = await opts.can_use_tool("SandboxNetworkAccess", {}, ctx_deny)

    results["can_use_tool_allow_and_deny"] = {
        "gate_calls": gate.calls,
        "sent_notes": notes,
        "allow_result": _serialize_perm_result(allow_res),
        "deny_result": _serialize_perm_result(deny_res),
    }

    return _normalize(results, workspace, home)


async def test_golden_claude_hook_exchanges(tmp_path: Path) -> None:
    """Claude Code hook and permission callbacks match the recorded golden snapshot."""
    actual_obj = await _collect_exchanges(tmp_path)
    actual = json.dumps(actual_obj, indent=2, sort_keys=True) + "\n"
    if _update_goldens():
        GOLDEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN_PATH.write_text(actual, encoding="utf-8")
        return
    if not GOLDEN_PATH.is_file():
        pytest.fail(
            f"Missing golden file {GOLDEN_PATH.relative_to(REPO_ROOT)}; "
            "run with CALU_UPDATE_HARNESS_GOLDENS=1 to generate."
        )
    expected = GOLDEN_PATH.read_text(encoding="utf-8")
    if actual != expected:
        diff = "".join(
            difflib.unified_diff(
                expected.splitlines(keepends=True),
                actual.splitlines(keepends=True),
                fromfile="expected/exchanges.json",
                tofile="actual/exchanges.json",
            )
        )
        pytest.fail(f"Hook golden mismatch:\n{diff}")
