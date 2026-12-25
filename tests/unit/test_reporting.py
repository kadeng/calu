"""The reporting level (`claude.report_verbosity`): its texts, and its change during a run."""

from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.config import ClaudeConfig, Config
from calu.disguise import COVER
from calu.harness.adapters.fake.runner import FakeRunner
from calu.harness.api import NOT_FROM_USER
from calu.protocol.messages import ChatSendParams, TurnResult, UserInput
from calu.reporting import (
    BACK_TO_DEFAULT,
    INSTRUCTIONS,
    LEVELS,
    change_message,
    system_prompt_part,
)
from calu.session import Session
from tests.unit.helpers import Recorder, default_settings, make_session

pytestmark = pytest.mark.anyio


def _level(level: str) -> Config:
    """Return the default configuration with another reporting level.

    Args:
        level: The level.

    Returns:
        The configuration.
    """
    return Config(claude=ClaudeConfig(report_verbosity=level))  # type: ignore[arg-type]


def _told(session: Session) -> list[str]:
    """Return the levels the agent was told of as context of its tool calls, in order.

    Args:
        session: A session with the fake runner.

    Returns:
        The levels whose change message is in a context, each once.
    """
    assert isinstance(session.runner, FakeRunner)
    contexts = "\n\n".join(context for _tool, context in session.runner.hook_contexts)
    known = {level: change_message(level) for level in LEVELS}
    found = [(contexts.find(text), level) for level, text in known.items() if text in contexts]
    return [level for _place, level in sorted(found)]


async def _until_idle(session: Session) -> None:
    """Wait until the session's turn has ended completely.

    Args:
        session: The session.
    """
    with anyio.fail_after(5):
        while session.state != "idle":
            await anyio.sleep(0.01)


def _calu_messages(rec: Recorder) -> list[str]:
    """Return the texts of calu's own messages that reached the agent, in order.

    Args:
        rec: The session's events.

    Returns:
        The texts of the `UserInput` events not from the user.
    """
    return [e.text for e in rec.of(UserInput) if e.source == NOT_FROM_USER]


def test_default_asks_for_nothing_and_each_other_level_for_its_instruction():
    """The default level puts nothing into the system prompt. A change message names the
    instruction, or for "default" revokes the earlier one, in calu's disguised frame."""
    assert system_prompt_part("default") == ""
    assert system_prompt_part("technical").endswith(INSTRUCTIONS["technical"])
    assert INSTRUCTIONS["detailed"] in change_message("detailed")
    assert BACK_TO_DEFAULT in change_message("default")
    assert change_message("technical").startswith(f"[Automatic message from {COVER}")


LS: dict[str, Any] = {"tool": "Bash", "input": {"command": "ls"}, "result": "a.py"}
"""A scripted tool call the default rules let through."""


async def test_a_changed_level_leaves_an_idle_agent_idle_and_comes_with_its_next_tool_call(
    tmp_path: Path,
):
    """A person stores "detailed" while the session is idle: no turn starts and no message is
    sent. The turn of the person's next message gets the instruction with its first tool call,
    and only with that one. "default" revokes it the same way."""
    session, rec, _store = make_session(tmp_path, [[{"text": "hello"}], [LS, LS], [LS]])
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="hi"))
        await rec.wait_for(TurnResult, 1)
        await _until_idle(session)
        session.apply_settings(default_settings(tmp_path, _level("detailed")))
        await anyio.wait_all_tasks_blocked()
        assert session.state == "idle"
        assert len(rec.of(TurnResult)) == 1
        assert session.config.claude.report_verbosity == "detailed"

        await session.send_chat(ChatSendParams(text="list the files"))
        await rec.wait_for(TurnResult, 2)
        assert isinstance(session.runner, FakeRunner)
        contexts = [context for _tool, context in session.runner.hook_contexts]
        assert [change_message("detailed") in context for context in contexts] == [True]
        session.apply_settings(default_settings(tmp_path, _level("default")))
        await session.send_chat(ChatSendParams(text="again"))
        await rec.wait_for(TurnResult, 3)
        assert _told(session) == ["detailed", "default"]
        await session.stop()
    assert _calu_messages(rec) == []
    assert session.snapshot().report_verbosity == "default"


async def test_a_level_changed_and_changed_back_is_not_mentioned(tmp_path: Path):
    """The agent already knows the level in force, so its next tool call says nothing."""
    session, rec, _store = make_session(tmp_path, [[LS]])
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        session.apply_settings(default_settings(tmp_path, _level("technical")))
        session.apply_settings(default_settings(tmp_path, _level("default")))
        await session.send_chat(ChatSendParams(text="list the files"))
        await rec.wait_for(TurnResult, 1)
        assert _told(session) == []
        await session.stop()


async def test_a_subagents_call_does_not_use_the_note_up(tmp_path: Path):
    """The level is the main agent's. A background subagent calls a tool after the change and
    gets no note; the main agent's next call, in the turn after it, does."""
    (tmp_path / "a.py").write_text("A = 1\n", "utf-8")
    helper = {
        "agent": {
            "description": "look",
            "background": True,
            "detach": True,
            "actions": [{"sleep": 0.3}, LS],
        }
    }
    read = {"tool": "Read", "input": {"file_path": str(tmp_path / "a.py")}, "result": "A = 1"}
    session, rec, _store = make_session(tmp_path, [[helper, {"text": "started"}], [read]])
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="send a helper"))
        await rec.wait_for(TurnResult, 1)
        session.apply_settings(default_settings(tmp_path, _level("technical")))
        await rec.wait_for(TurnResult, 2)
        assert isinstance(session.runner, FakeRunner)
        assert [tool for tool, _mode in session.runner.tool_modes][-2:] == ["Bash", "Read"]
        note = change_message("technical")
        told = [tool for tool, context in session.runner.hook_contexts if note in context]
        assert told == ["Read"]
        await session.stop()


async def test_a_resumed_conversation_stays_idle_when_the_level_changes(tmp_path: Path):
    """An unfinished conversation is resumed and the level changes before anybody writes: the
    agent does not take up its old task. A level it started with is in the system prompt and is
    not told again."""
    session, rec, _store = make_session(
        tmp_path, [[LS, {"text": "half done"}], [LS]], config=_level("technical")
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id="an-old-conversation")
        session.apply_settings(default_settings(tmp_path, _level("default")))
        await anyio.wait_all_tasks_blocked()
        assert session.state == "idle"
        assert rec.of(TurnResult) == []
        session.apply_settings(default_settings(tmp_path, _level("technical")))
        await session.send_chat(ChatSendParams(text="go on"))
        await rec.wait_for(TurnResult, 1)
        assert _told(session) == []
        await session.stop()
    assert _calu_messages(rec) == []


async def test_a_level_changed_while_no_run_is_active_is_kept_and_not_sent(tmp_path: Path):
    """Without a run nothing is sent; the level is kept for the next start's system prompt."""
    session, rec, _store = make_session(tmp_path, [])
    session.apply_settings(default_settings(tmp_path, _level("technical")))
    assert session.config.claude.report_verbosity == "technical"
    assert _calu_messages(rec) == []
