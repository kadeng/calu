"""Mixed-harness ARC, capabilities snapshot, tool metadata, and agent-name rendering tests.

Drives two real `Session` instances in one shared `MemoryArcStore`:
- `claude_session`: scripted Claude Code session (`FakeRunner`).
- `agy_session`: real `AntigravityRunner` backed by the scripted ACP server + real `calu-hook`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.arc.memory import MemoryArcStore
from calu.checkers.model import Step
from calu.checkers.render import render_step_cut
from calu.config import Config
from calu.harness import registry as harness_registry
from calu.harness.adapters.antigravity.acp_runner import AntigravityRunner
from calu.harness.adapters.antigravity.config import AntigravityConfig
from calu.harness.api import NOT_FROM_USER
from calu.protocol.messages import (
    ArcMessage,
    ChatSendParams,
    ToolUse,
    TurnResult,
    UserInput,
)
from calu.session import Session
from calu.store import MemorySessionStore
from calu.testing import fake_models
from calu.tui import capabilities as tui_caps
from tests.unit.helpers import Recorder, default_settings, make_session

pytestmark = pytest.mark.anyio

_FAKE_ACP_SERVER = (
    Path(__file__).resolve().parents[2]
    / "test-scenarios"
    / "harness"
    / "antigravity"
    / "fake_acp_server.py"
)


def _make_agy_session(
    directory: Path,
    script: dict[str, Any],
    arc_store: MemoryArcStore,
) -> tuple[Session, Recorder]:
    """Build a real `Session` wired to `AntigravityHarness` and a scripted ACP server."""
    directory.mkdir(parents=True, exist_ok=True)
    script_path = directory / ".acp_script.json"
    script_path.write_text(json.dumps(script), encoding="utf-8")

    cfg = Config(harness="antigravity")
    rec = Recorder()
    store = MemorySessionStore()
    agy_harness = harness_registry.get("antigravity")

    def make_runner() -> AntigravityRunner:
        return AntigravityRunner(
            directory,
            AntigravityConfig(),
            command=[sys.executable, str(_FAKE_ACP_SERVER), str(script_path)],
        )

    session = Session(
        directory,
        default_settings(directory, config=cfg),
        store,
        make_runner,
        rec,
        checker_models=fake_models(),
        harness_name="antigravity",
        harness=agy_harness,
    )
    session.arc.store = arc_store
    arc_store.on_message(lambda _channel, _message: session.arc_changed())
    arc_store.on_changed(session.arc_changed)
    return session, rec


async def _until(condition: Any, what: str, timeout: float = 10.0) -> None:
    """Wait until `condition()` becomes truthy or raise TimeoutError naming `what`."""
    try:
        with anyio.fail_after(timeout):
            while not condition():
                await anyio.sleep(0.01)
    except TimeoutError as exc:
        raise TimeoutError(f"timed out waiting for: {what}") from exc


async def test_claude_and_antigravity_sessions_exchange_arc_messages(tmp_path: Path) -> None:
    """Claude and Antigravity sessions converse over one ARC channel and settle delivery."""
    arc_store = MemoryArcStore()

    claude_dir = tmp_path / "claude_ws"
    claude_dir.mkdir()
    claude_session, claude_rec, _ = make_session(
        claude_dir,
        [
            [{"text": "Pushing now.\n/arc #dev Build is green on Claude"}],
            [{"text": "Thanks Antigravity, noted."}],
        ],
    )
    claude_session.arc.store = arc_store
    arc_store.on_message(lambda _ch, _msg: claude_session.arc_changed())
    arc_store.on_changed(claude_session.arc_changed)

    agy_session, agy_rec = _make_agy_session(
        tmp_path / "agy_ws",
        {
            "session_id": "agy-conv-42",
            "turns": [
                [
                    {
                        "tool": "run_command",
                        "input": {"CommandLine": "echo verify # calu:allow"},
                        "result": "verify",
                    },
                    {"text": "Checked.\n/arc #dev Verified from Antigravity"},
                ]
            ],
        },
        arc_store,
    )

    async with anyio.create_task_group() as tg:
        await claude_session.start(tg, session_id="claude-conv-1")
        await agy_session.start(tg)
        assert agy_session.session_id == "agy-conv-42"

        # Verify snapshot capabilities & dual conversation_id field for both harnesses.
        agy_snap = agy_session.snapshot()
        assert agy_snap.harness == "antigravity"
        assert agy_snap.agent_name == "Antigravity"
        assert agy_snap.conversation_id == "agy-conv-42"
        assert agy_snap.claude_session_id == "agy-conv-42"
        assert agy_snap.capabilities is not None
        assert agy_snap.capabilities.side_questions is False
        assert agy_snap.capabilities.modes == []

        agy_tui_caps = tui_caps.capabilities(agy_snap.model_dump())
        assert not agy_tui_caps.has("side_question")
        assert not agy_tui_caps.has("permission_mode")
        assert agy_tui_caps.has("live_model_change")

        claude_tui_caps = tui_caps.capabilities(claude_session.snapshot().model_dump())
        assert claude_tui_caps.has("side_question")
        assert claude_tui_caps.has("permission_mode")

        # Join both sessions to the same ARC channel with wake="all".
        await arc_store.join("#dev", "claude-dev", by="cli:lead", conversation="claude-conv-1")
        await arc_store.join(
            "#dev", "agy-dev", by="cli:lead", conversation="agy-conv-42", wake="all"
        )
        await arc_store.set_wake("#dev", "claude-dev", "all")

        # Claude posts to #dev -> wakes idle Antigravity session -> runs tool + replies to #dev
        # -> wakes Claude session!
        await claude_session.send_chat(ChatSendParams(text="Announce the green build."))
        await agy_rec.wait_for(TurnResult, count=1)
        await _until(
            lambda: any(
                m.text == "Verified from Antigravity" and not m.own
                for m in claude_rec.of(ArcMessage)
            ),
            "Claude session received Antigravity's ARC message",
        )
        await claude_rec.wait_for(TurnResult, count=2)

        await claude_session.stop()
        await agy_session.stop()

    # Antigravity received Claude's ARC note as NOT_FROM_USER (never as "user").
    agy_inputs = agy_rec.of(UserInput)
    assert any(
        u.source == NOT_FROM_USER and "Build is green on Claude" in u.text for u in agy_inputs
    )
    assert not any(u.source == "user" for u in agy_inputs)

    # ToolUse event from Antigravity carries neutral kind & subject decoded from ToolCall.
    agy_tools = agy_rec.of(ToolUse)
    assert any(
        t.name == "run_command" and t.kind == "command" and "echo verify" in t.subject
        for t in agy_tools
    )


def test_render_step_cut_uses_harness_agent_name(tmp_path: Path) -> None:
    """Checker step rendering uses the harness's `agent_name` ('Antigravity' vs 'Claude')."""
    agy_step = Step(
        tool_name="run_command",
        tool_input={"CommandLine": "pytest -q", "toolSummary": "Run tests"},
        cwd=str(tmp_path),
        harness="antigravity",
        narration="Checking the test suite.",
        narration_cut=120,
    )
    rendered = render_step_cut(agy_step, tmp_path).text
    assert "What Antigravity thought and wrote before this call" in rendered
    assert "Antigravity's description (Antigravity's own words, not the user's)" in rendered
    assert "120 characters of Antigravity's thinking" in rendered
    assert "Claude" not in rendered
