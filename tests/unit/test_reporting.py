"""The reporting level (`claude.report_verbosity`): its texts, and its change during a run."""

from pathlib import Path

import anyio
import pytest

from calu.claude.runner import NOT_FROM_USER
from calu.config import ClaudeConfig, Config
from calu.disguise import COVER
from calu.protocol.messages import ChatSendParams, TurnResult, UserInput
from calu.reporting import BACK_TO_DEFAULT, INSTRUCTIONS, change_message, system_prompt_part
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


def _notes(rec: Recorder) -> list[str]:
    """Return the texts of calu's own messages that reached Claude, in order.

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


async def test_a_changed_level_reaches_claude_at_once_and_back_to_default_revokes_it(
    tmp_path: Path,
):
    """A person stores "detailed" while the session is idle: Claude gets the instruction
    as a message of calu's own, which starts a turn. Storing "default" again sends the
    revocation. Storing other settings with the same level sends nothing."""
    session, rec, _store = make_session(
        tmp_path, [[{"text": "hello"}], [{"text": "noted"}], [{"text": "noted again"}]]
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="hi"))
        await rec.wait_for(TurnResult, 1)
        session.apply_settings(default_settings(tmp_path, _level("detailed")))
        await rec.wait_for(TurnResult, 2)
        assert session.config.claude.report_verbosity == "detailed"
        session.apply_settings(default_settings(tmp_path, _level("detailed")))
        session.apply_settings(default_settings(tmp_path, _level("default")))
        await rec.wait_for(TurnResult, 3)
        await session.stop()
    assert _notes(rec) == [change_message("detailed"), change_message("default")]
    assert session.snapshot().report_verbosity == "default"


async def test_a_level_changed_while_no_run_is_active_is_kept_and_not_sent(tmp_path: Path):
    """Without a run nothing is sent; the level is kept for the next start's system prompt."""
    session, rec, _store = make_session(tmp_path, [])
    session.apply_settings(default_settings(tmp_path, _level("technical")))
    assert session.config.claude.report_verbosity == "technical"
    assert _notes(rec) == []
