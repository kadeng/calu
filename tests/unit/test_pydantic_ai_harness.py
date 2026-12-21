"""Unit tests for calu's Pydantic AI coding harness and adapter (Phase 3).

Runs entirely offline on `pydantic_ai.models.function.FunctionModel` (zero paid API calls)
and writes only inside `tmp_path`.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import pytest
from pydantic import ValidationError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo as PaiAgentInfo
from pydantic_ai.models.function import FunctionModel

from calu.checkers.model import Step, SubagentResult
from calu.config import Config
from calu.harness.adapters.pydantic_ai.archive import PydanticAiArchive
from calu.harness.adapters.pydantic_ai.config import (
    PYDANTIC_AI_SETTINGS_BRIDGE,
    PydanticAiConfig,
)
from calu.harness.adapters.pydantic_ai.harness import PYDANTIC_AI_HARNESS
from calu.harness.adapters.pydantic_ai.runner import PydanticAiRunner
from calu.harness.adapters.pydantic_ai.vocabulary import PYDANTIC_AI_VOCABULARY
from calu.harness.api import (
    NOT_FROM_USER,
    Flag,
    Fork,
    ForkRefused,
    GateResult,
    HumanAnswer,
    ModelChangeFailed,
    PermissionModeChangeFailed,
    SideQuestionFailed,
    ToolKind,
    Verdict,
)
from calu.harness.pydantic_ai.loop import compact_history
from calu.harness.pydantic_ai.prompts import build_system_prompt
from calu.harness.pydantic_ai.sandbox import (
    clean_shell_env,
    run_shell_command,
    sandbox_prefix,
)
from calu.harness.pydantic_ai.storage import ConversationStore, normalize_id
from calu.harness.pydantic_ai.tools import confine_path
from calu.protocol.messages import (
    AssistantText,
    AssistantThinking,
    Event,
    ToolResult,
    ToolUse,
    TurnResult,
    UserInput,
)

pytestmark = pytest.mark.anyio


# ---------------------------------------------------------------------------- Sandbox & env


def test_clean_shell_env_strips_secrets_and_bash_env() -> None:
    """`clean_shell_env` strips API keys, `BASH_ENV`, `hidden_env`, and sets session marker."""
    source = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/home/tester",
        "ANTHROPIC_API_KEY": "sk-ant-secret",
        "OPENAI_API_KEY": "sk-openai-secret",
        "MISTRAL_API_KEY": "sk-mistral-secret",
        "BASH_ENV": "/tmp/evil.sh",
        "MY_CUSTOM_SECRET": "hidden-value",
        "SAFE_BUILD_FLAG": "1",
    }
    cleaned = clean_shell_env(
        base_env=source,
        hidden_env=frozenset({"MY_CUSTOM_SECRET"}),
        pass_env=("SAFE_BUILD_FLAG", "ANTHROPIC_API_KEY", "BASH_ENV", "MY_CUSTOM_SECRET"),
    )
    assert cleaned["PATH"] == "/usr/bin:/bin"
    assert cleaned["SAFE_BUILD_FLAG"] == "1"
    assert cleaned["CALU_INSIDE_SESSION"] == "1"
    assert "ANTHROPIC_API_KEY" not in cleaned
    assert "OPENAI_API_KEY" not in cleaned
    assert "MISTRAL_API_KEY" not in cleaned
    assert "BASH_ENV" not in cleaned
    assert "MY_CUSTOM_SECRET" not in cleaned


def test_sandbox_prefix_mount_order_and_network_toggle(tmp_path: Path) -> None:
    """`sandbox_prefix` binds workspace after `--tmpfs /tmp` and hides sensitive paths after it."""
    fake_home = tmp_path / "home"
    ssh_dir = fake_home / ".ssh"
    ssh_dir.mkdir(parents=True)
    netrc_file = fake_home / ".netrc"
    netrc_file.write_text("machine example password secret", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()

    args_offline = sandbox_prefix(ws, network=False, home=fake_home)
    args_online = sandbox_prefix(ws, network=True, home=fake_home)

    assert "--unshare-net" in args_offline
    assert "--unshare-net" not in args_online
    assert "--die-with-parent" in args_offline

    # Verify mount ordering: --tmpfs /tmp -> --bind <workspace> -> hide mounts
    tmpfs_tmp_idx = next(
        i
        for i in range(len(args_offline) - 1)
        if args_offline[i] == "--tmpfs" and args_offline[i + 1] == "/tmp"
    )
    ws_str = str(ws.resolve())
    bind_ws_idx = next(
        i
        for i in range(len(args_offline) - 2)
        if args_offline[i] == "--bind" and args_offline[i + 1] == ws_str
    )
    hide_dir_idx = next(
        i
        for i in range(len(args_offline) - 1)
        if args_offline[i] == "--tmpfs" and args_offline[i + 1] == str(ssh_dir.resolve())
    )
    hide_file_idx = next(
        i
        for i in range(len(args_offline) - 2)
        if args_offline[i] == "--ro-bind"
        and args_offline[i + 1] == "/dev/null"
        and args_offline[i + 2] == str(netrc_file.resolve())
    )
    assert tmpfs_tmp_idx < bind_ws_idx < hide_dir_idx
    assert bind_ws_idx < hide_file_idx


async def test_run_shell_command_refuses_when_sandbox_required_and_unavailable(
    tmp_path: Path,
) -> None:
    """`sandbox_fail_if_unavailable=True` refuses execution rather than falling back."""
    code, out = await run_shell_command(
        "echo hi",
        tmp_path,
        sandbox_available=False,
        sandbox_requested=True,
        sandbox_fail_if_unavailable=True,
        sandbox_reason="bwrap missing",
        network=False,
        env=clean_shell_env(),
    )
    assert code == 126
    assert "bwrap missing" in out


async def test_run_shell_command_runs_and_enforces_timeout(tmp_path: Path) -> None:
    """`run_shell_command` runs unsandboxed when sandbox is off and terminates timed-out jobs."""
    code, out = await run_shell_command(
        "echo hello-from-shell",
        tmp_path,
        sandbox_available=False,
        sandbox_requested=False,
        sandbox_fail_if_unavailable=False,
        sandbox_reason="",
        network=True,
        env=clean_shell_env(),
    )
    assert code == 0
    assert "hello-from-shell" in out

    code_timeout, timed_out = await run_shell_command(
        "sleep 30",
        tmp_path,
        sandbox_available=False,
        sandbox_requested=False,
        sandbox_fail_if_unavailable=False,
        sandbox_reason="",
        network=True,
        env=clean_shell_env(),
        timeout_s=1,
    )
    assert code_timeout != 0
    assert "timed out" in timed_out.lower()


# ---------------------------------------------------------------------------- Path confinement


def test_confine_path_blocks_traversal_and_escaping_symlinks(tmp_path: Path) -> None:
    """`confine_path` allows in-workspace files and rejects traversal/symlinks escaping root."""
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")

    inside = ws / "ok.txt"
    inside.write_text("safe", encoding="utf-8")
    assert confine_path(ws, "ok.txt") == inside.resolve()

    escape_link = ws / "link.txt"
    os.symlink(outside, escape_link)

    with pytest.raises(ValueError, match="resolves outside workspace"):
        confine_path(ws, "../secret.txt")
    with pytest.raises(ValueError, match="resolves outside workspace"):
        confine_path(ws, str(outside))
    with pytest.raises(ValueError, match="resolves outside workspace"):
        confine_path(ws, "link.txt")


# ---------------------------------------------------------------------------- Config & vocabulary


def test_pydantic_ai_config_validates_pass_env_and_network_policy() -> None:
    """`pass_env` rejects secrets and `BASH_ENV`; `with_network_policy('none')` disables net."""
    with pytest.raises(ValidationError, match="may not expose"):
        PydanticAiConfig(pass_env=["ANTHROPIC_API_KEY"])
    with pytest.raises(ValidationError, match="may not expose"):
        PydanticAiConfig(pass_env=["BASH_ENV"])
    with pytest.raises(ValidationError, match="not valid"):
        PydanticAiConfig(pass_env=["FOO=BAR"])

    cfg = Config(harness="pydantic_ai")
    assert cfg.pydantic_ai.sandbox_network is True
    offline = PYDANTIC_AI_SETTINGS_BRIDGE.with_network_policy(cfg, "none")
    assert offline.pydantic_ai.sandbox_network is False
    assert PYDANTIC_AI_SETTINGS_BRIDGE.sandbox_enabled(cfg) is True


def test_vocabulary_decodes_all_seven_tools_and_flags(tmp_path: Path) -> None:
    """All 7 built-in tools decode to the expected `ToolKind`, `Flag`s, and payloads."""
    v = PYDANTIC_AI_VOCABULARY

    sh = v.call("shell", {"command": "pytest -q", "description": "Run tests", "timeout_s": 30})
    assert sh.kind is ToolKind.COMMAND
    assert sh.command is not None and sh.command.line == "pytest -q"
    assert sh.command.timeout_ms == 30_000

    rd = v.call("read_file", {"path": "a.py", "offset": 5, "limit": 20})
    assert rd.kind is ToolKind.READ
    assert rd.flags == frozenset(
        {Flag.UNCHECKED_BY_DEFAULT, Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE}
    )
    assert rd.read is not None and rd.read.first_line == 5 and rd.read.line_count == 20
    assert rd.paths[0].path == "a.py" and rd.paths[0].write is False

    ed = v.call(
        "edit_file",
        {"path": "a.py", "old_string": "foo", "new_string": "bar", "replace_all": True},
    )
    assert ed.kind is ToolKind.EDIT
    assert ed.change is not None and ed.change.result("foo and foo") == "bar and bar"
    assert ed.paths[0].write is True

    wr = v.call("write_file", {"path": "b.py", "content": "x = 1\n"})
    assert wr.kind is ToolKind.EDIT
    assert wr.change is not None and wr.change.result("old") == "x = 1\n"

    gl = v.call("glob_files", {"pattern": "*.py", "path": "src"})
    assert gl.kind is ToolKind.SEARCH
    assert Flag.UNCHECKED_BY_DEFAULT in gl.flags
    assert gl.read is not None and gl.read.pattern_is_glob is True

    gr = v.call("grep_files", {"pattern": "def main", "path": "src", "glob": "*.py"})
    assert gr.kind is ToolKind.SEARCH
    assert Flag.UNCHECKED_BY_DEFAULT in gr.flags
    assert gr.read is not None and gr.read.only_files == "*.py"

    aq = v.call(
        "ask_user",
        {"questions": [{"question": "Pick one?", "options": ["A", "B"]}]},
    )
    assert aq.kind is ToolKind.QUESTION
    assert aq.flags == frozenset({Flag.NEVER_EXECUTES, Flag.WRITES_NO_PROJECT_FILE})
    assert len(aq.questions) == 1 and [o.label for o in aq.questions[0].options] == ["A", "B"]

    assert v.whole_file("c.py", "pass\n") == ("write_file", {"path": "c.py", "content": "pass\n"})
    assert v.isolation_note(sh, Config()) == ""
    unsandboxed = Config(pydantic_ai=PydanticAiConfig(sandbox=False))
    assert "bubblewrap sandbox is off" in v.isolation_note(sh, unsandboxed)


def test_harness_start_warnings_cover_keys_oauth_and_sandbox(tmp_path: Path) -> None:
    """`start_warnings` flags missing provider API keys, `openai-chatgpt:`, and disabled sandbox."""
    cfg_openai = Config(
        harness="pydantic_ai",
        pydantic_ai=PydanticAiConfig(model="openai:gpt-4.1", sandbox=False),
    )
    warnings = PYDANTIC_AI_HARNESS.start_warnings(cfg_openai, environ={}, workspace=tmp_path)
    assert any("OPENAI_API_KEY" in w for w in warnings)
    assert any("sandbox is off" in w for w in warnings)

    cfg_oauth = Config(
        harness="pydantic_ai",
        pydantic_ai=PydanticAiConfig(model="openai-chatgpt:gpt-5", sandbox=False),
    )
    oauth_warnings = PYDANTIC_AI_HARNESS.start_warnings(cfg_oauth, environ={}, workspace=tmp_path)
    assert any("openai-chatgpt" in w for w in oauth_warnings)


# ---------------------------------------------------------------------------- Storage & Archive


def test_storage_deltas_fork_at_turn_and_archive_queries(tmp_path: Path) -> None:
    """`ConversationStore` stores $O(N)$ deltas, forks at exact turns, and queries via stdlib."""
    store = ConversationStore(tmp_path / "conv")
    archive = PydanticAiArchive(tmp_path / "conv")

    with pytest.raises(ValueError, match="UUID"):
        normalize_id("../escape")

    ws = tmp_path / "repo"
    ws.mkdir()
    cid = store.create(ws)

    turn1_msgs = [
        ModelRequest(parts=[UserPromptPart("first prompt")]),
        ModelResponse(parts=[ThinkingPart("thought 1"), TextPart("reply 1")]),
    ]
    turn2_msgs = [
        ModelRequest(parts=[UserPromptPart("second prompt")]),
        ModelResponse(parts=[TextPart("reply 2")]),
    ]
    turn3_msgs = [
        ModelRequest(parts=[UserPromptPart("[Automatic message from calu]\nnote")]),
        ModelResponse(parts=[TextPart("reply 3")]),
    ]
    store.append_turn(
        cid,
        turn=1,
        prompt_uuid="p-1",
        source="user",
        user_text="first prompt",
        assistant_text="reply 1",
        thinking=["thought 1"],
        new_messages=turn1_msgs,
    )
    store.append_turn(
        cid,
        turn=2,
        prompt_uuid="p-2",
        source="user",
        user_text="second prompt",
        assistant_text="reply 2",
        thinking=[],
        new_messages=turn2_msgs,
    )
    store.append_turn(
        cid,
        turn=3,
        prompt_uuid="p-3",
        source=NOT_FROM_USER,
        user_text="note",
        assistant_text="reply 3",
        thinking=[],
        new_messages=turn3_msgs,
    )

    # Verify delta storage: each JSONL turn record contains only its own 2 messages, not 4 or 6.
    lines = [
        json.loads(line)
        for line in (tmp_path / "conv" / f"{cid}.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    turn_lines = [rec for rec in lines if rec["type"] == "turn"]
    assert [len(rec["new_messages"]) for rec in turn_lines] == [2, 2, 2]

    loaded, count = store.load_messages(cid)
    assert count == 3 and len(loaded) == 6

    # Archive queries (stdlib only): list, user_inputs (excludes NOT_FROM_USER), turn_texts.
    listed = archive.list_conversations(ws)
    assert [t.session_id for t in listed] == [cid]
    assert listed[0].first_input == "first prompt"
    assert archive.user_inputs(cid, ws) == ["first prompt", "second prompt"]

    texts = archive.turn_texts(cid, ["p-1"], ws)
    assert [(t.prompt_uuid, t.kind, t.text) for t in texts] == [
        ("p-1", "thinking", "thought 1"),
        ("p-1", "text", "reply 1"),
    ]

    # Fork before turn 2 keeps only turn 1.
    fork_id, forked_msgs, kept = store.fork(cid, ws, before_turn=2)
    assert fork_id != cid
    assert kept == 1 and len(forked_msgs) == 2
    assert archive.user_inputs(fork_id, ws) == ["first prompt"]

    with pytest.raises(ForkRefused):
        store.fork(cid, ws, before_turn=99)


# ---------------------------------------------------------------------------- Compaction & prompts


def test_compact_history_keeps_turn_one_and_recent_complete_turns() -> None:
    """`compact_history` preserves Turn 1 and recent complete turns with intact tool pairs."""
    messages: list[ModelMessage] = []
    # Turn 1 (4 messages: prompt -> tool call -> tool return -> final text)
    messages.extend(
        [
            ModelRequest(parts=[UserPromptPart("turn 1")]),
            ModelResponse(parts=[ToolCallPart("read_file", {"path": "a.py"}, tool_call_id="c1")]),
            ModelRequest(parts=[ToolReturnPart("read_file", "ok", tool_call_id="c1")]),
            ModelResponse(parts=[TextPart("turn 1 done")]),
        ]
    )
    # Turns 2..6 (2 messages each)
    for i in range(2, 7):
        messages.extend(
            [
                ModelRequest(parts=[UserPromptPart(f"turn {i}")]),
                ModelResponse(parts=[TextPart(f"reply {i}")]),
            ]
        )

    compacted = compact_history(messages, max_messages=8)
    assert len(compacted) == 8  # Turn 1 (4) + Turn 5 (2) + Turn 6 (2)
    first_prompt = compacted[0].parts[0]
    assert isinstance(first_prompt, UserPromptPart) and first_prompt.content == "turn 1"
    fifth_prompt = compacted[4].parts[0]
    assert isinstance(fifth_prompt, UserPromptPart) and fifth_prompt.content == "turn 5"
    last_reply = compacted[-1].parts[0]
    assert isinstance(last_reply, TextPart) and last_reply.content == "reply 6"


def test_build_system_prompt_includes_agents_md_honesty_and_append(tmp_path: Path) -> None:
    """`build_system_prompt` loads workspace `AGENTS.md`, honest-code rules, and `system_append`."""
    (tmp_path / "AGENTS.md").write_text("Project rule: keep functions small.\n", encoding="utf-8")
    prompt = build_system_prompt(tmp_path, system_append="ARC briefing here.")
    assert "Project rule: keep functions small." in prompt
    assert "## Honest code guide" in prompt
    assert "ARC briefing here." in prompt


# ---------------------------------------------------------------------------- End-to-end tool loop


@dataclass
class OrderingGate:
    """`ToolGate` that records exact call/event order and supports custom answers & notes."""

    events: list[str] = field(default_factory=list)
    context: str = ""
    write_set_note: str = ""
    ask_answer: HumanAnswer = field(default_factory=lambda: HumanAnswer(allow=True))
    ask_tools: set[str] = field(default_factory=set)

    async def pre_tool_use(self, step: Step) -> GateResult:
        """Record `pre_tool_use` and return ASK or ALLOW."""
        self.events.append(f"pre:{step.tool_name}")
        if step.tool_name in self.ask_tools:
            return GateResult(Verdict.ASK)
        return GateResult(Verdict.ALLOW, context=self.context)

    async def ask(self, step: Step) -> HumanAnswer:
        """Record `ask` and return `ask_answer`."""
        self.events.append(f"ask:{step.tool_name}")
        return self.ask_answer

    async def review_write_set(self, step: Step) -> str:
        """Record `review_write_set` and return `write_set_note`."""
        self.events.append(f"review_write_set:{step.tool_name}")
        return self.write_set_note

    async def tool_succeeded(self, step: Step) -> None:
        """Record `tool_succeeded`."""
        self.events.append(f"tool_succeeded:{step.tool_name}")

    async def review_subagent_result(self, result: SubagentResult) -> str:
        """Unused in v1."""
        _ = result
        return ""


async def _wait_turns(events: list[Event], count: int, timeout: float = 5.0) -> None:
    """Wait until `events` holds at least `count` `TurnResult` events."""
    with anyio.fail_after(timeout):
        while sum(1 for e in events if isinstance(e, TurnResult)) < count:
            await anyio.sleep(0.01)


async def test_all_seven_tools_hook_ordering_ask_user_and_silent_context(tmp_path: Path) -> None:
    """Exercises write, edit, read, glob, grep, shell, ask_user, hook order, and silent notes."""
    tool_returns: list[tuple[str, str]] = []
    step_idx = 0
    sequence = [
        ("write_file", {"path": "src/demo.py", "content": "alpha = 1\nbeta = 2\n"}),
        (
            "edit_file",
            {"path": "src/demo.py", "old_string": "alpha = 1", "new_string": "alpha = 42"},
        ),
        ("read_file", {"path": "src/demo.py", "offset": 1, "limit": 10}),
        ("glob_files", {"pattern": "*.py", "path": "src"}),
        ("grep_files", {"pattern": "alpha = 42", "path": "src", "glob": "*.py"}),
        ("ask_user", {"questions": [{"question": "Which colour?", "options": ["Blue", "Green"]}]}),
        ("shell", {"command": "echo shell-done"}),
    ]

    def _model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        nonlocal step_idx
        _ = info
        for part in messages[-1].parts:
            if isinstance(part, ToolReturnPart):
                tool_returns.append((part.tool_name, str(part.content)))
        if step_idx < len(sequence):
            name, args = sequence[step_idx]
            step_idx += 1
            parts: list[Any] = [ToolCallPart(name, args, tool_call_id=f"c-{step_idx}")]
            if step_idx == 1:
                parts.insert(0, ThinkingPart("Planning write_file."))
            return ModelResponse(parts=parts)
        return ModelResponse(
            parts=[ThinkingPart("Checked everything."), TextPart("All 7 tools succeeded.")]
        )

    gate = OrderingGate(
        context="silent checker note",
        ask_tools={"ask_user"},
        # EscalationDesk returns allow=False + answer=<text> for answered questions!
        ask_answer=HumanAnswer(allow=False, answer="Blue", note="silent user note"),
    )
    events: list[Event] = []

    async def sink(event: Event) -> None:
        events.append(event)
        if isinstance(event, ToolResult):
            gate.events.append(f"ToolResult:{event.tool_use_id}")

    runner = PydanticAiRunner(
        tmp_path,
        PydanticAiConfig(sandbox=False),
        effective_model="test",
        storage_root=tmp_path / ".store",
        model_override=FunctionModel(_model),
    )

    async with anyio.create_task_group() as tg:
        tg.start_soon(runner.run, gate, sink)
        await runner.wait_ready()
        await runner.send("exercise every tool", "later")
        await _wait_turns(events, 1)
        await runner.stop()

    # File was written and edited accurately.
    assert (tmp_path / "src/demo.py").read_text(encoding="utf-8") == "alpha = 42\nbeta = 2\n"

    # All 7 tools returned expected content, including ask_user returning "Blue" (not a denial!).
    by_name = dict(tool_returns)
    assert "alpha = 42" in by_name["read_file"]
    assert "src/demo.py" in by_name["glob_files"]
    assert "demo.py:1:alpha = 42" in by_name["grep_files"]
    assert by_name["ask_user"] == "Blue"
    assert "shell-done" in by_name["shell"]
    assert "silent checker note" in by_name["write_file"]

    # Silent context/note did NOT emit noisy UserInput(NOT_FROM_USER) rows.
    user_inputs = [e for e in events if isinstance(e, UserInput)]
    assert len(user_inputs) == 1 and user_inputs[0].source == "user"

    # Post-tool hooks fired strictly BEFORE ToolResult was emitted!
    assert gate.events.index("tool_succeeded:write_file") < gate.events.index(
        "ToolResult:pai-tool-1"
    )
    assert gate.events.index("tool_succeeded:edit_file") < gate.events.index(
        "ToolResult:pai-tool-2"
    )
    assert gate.events.index("review_write_set:shell") < gate.events.index("ToolResult:pai-tool-7")

    # Pre-step thinking arrives strictly BEFORE the tool call it precedes (for checker narration).
    think_idx = next(
        i
        for i, e in enumerate(events)
        if isinstance(e, AssistantThinking) and "Planning write_file." in e.text
    )
    first_tool_idx = next(
        i for i, e in enumerate(events) if isinstance(e, ToolUse) and e.name == "write_file"
    )
    assert think_idx < first_tool_idx

    # Thinking and final text emitted cleanly.
    assert any(isinstance(e, AssistantThinking) and "Checked everything." in e.text for e in events)
    assert any(isinstance(e, AssistantText) and "All 7 tools succeeded." in e.text for e in events)
    assert len([e for e in events if isinstance(e, ToolUse)]) == 7


async def test_interrupt_rollback_resume_fork_and_unsupported_ops(tmp_path: Path) -> None:
    """`interrupt()` rolls back partial history; `resume`/`fork` and capability errors work."""
    started_slow = anyio.Event()
    turn_calls = 0

    async def _slow_then_fast(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        nonlocal turn_calls
        _ = info
        turn_calls += 1
        last_part = messages[-1].parts[0]
        prompt = str(getattr(last_part, "content", ""))
        if "slow" in prompt:
            started_slow.set()
            await anyio.sleep(10)
            return ModelResponse(parts=[TextPart("never reached")])
        return ModelResponse(parts=[TextPart(f"answered:{prompt}")])

    store_dir = tmp_path / ".store"
    runner = PydanticAiRunner(
        tmp_path,
        PydanticAiConfig(sandbox=False),
        effective_model="test",
        storage_root=store_dir,
        model_override=FunctionModel(_slow_then_fast),
    )
    events: list[Event] = []

    async def sink(event: Event) -> None:
        events.append(event)

    cid: str | None = None
    async with anyio.create_task_group() as tg:
        tg.start_soon(runner.run, OrderingGate(), sink)
        await runner.wait_ready()
        cid = runner.session_id
        assert cid is not None

        # Unsupported operations raise typed exceptions / return problem report.
        with pytest.raises(SideQuestionFailed):
            await runner.side_question("status?")
        with pytest.raises(PermissionModeChangeFailed):
            await runner.set_mode("auto")
        assert (await runner.usage_report()).problem
        assert await runner.context_usage() is None
        with pytest.raises(ModelChangeFailed):
            await runner.set_model("   ")
        await runner.set_model("openai:gpt-4.1")
        # Restore FunctionModel for the rest of the test via internal attribute.
        assert runner._agent is not None
        runner._agent._model = FunctionModel(_slow_then_fast)

        # Turn 1 succeeds, Turn 2 is interrupted and rolled back, Turn 3 still works cleanly!
        await runner.send("first", "later")
        await _wait_turns(events, 1)

        await runner.send("slow", "later")
        await started_slow.wait()
        await runner.interrupt()
        await _wait_turns(events, 2)

        await runner.send("second", "later")
        await _wait_turns(events, 3)
        await runner.stop()

    assert cid is not None
    # Only the 2 completed turns were persisted; interrupted turn was rolled back.
    archive = PydanticAiArchive(store_dir)
    assert archive.user_inputs(cid, tmp_path) == ["first", "second"]

    # Fork before turn 2 on a fresh runner keeps only Turn 1!
    seen_history_lengths: list[int] = []

    def _inspect_model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        _ = info
        seen_history_lengths.append(len(messages))
        return ModelResponse(parts=[TextPart("forked-reply")])

    fork_runner = PydanticAiRunner(
        tmp_path,
        PydanticAiConfig(sandbox=False),
        effective_model="test",
        storage_root=store_dir,
        model_override=FunctionModel(_inspect_model),
    )
    fork_events: list[Event] = []

    async def fork_sink(event: Event) -> None:
        fork_events.append(event)

    async with anyio.create_task_group() as tg:
        tg.start_soon(
            fork_runner.run,
            OrderingGate(),
            fork_sink,
            cid,
            Fork(before_turn=2),
        )
        await fork_runner.wait_ready()
        assert fork_runner.session_id != cid
        await fork_runner.send("branch-prompt", "later")
        await _wait_turns(fork_events, 1)
        await fork_runner.stop()

    # Turn 1 (2 messages) + new branch prompt (1 message) = 3 messages seen by the model.
    assert seen_history_lengths == [3]
