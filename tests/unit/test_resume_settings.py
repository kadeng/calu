"""A resumed or forked conversation runs with the model and effort it ran with last.

These tests use the in-memory store and a scripted runner; they touch no database, no
`claude` and no model, and write only below pytest's temporary directory.
"""

from pathlib import Path

import anyio
import pytest

from calu.claude.runner import Fork
from calu.config import ClaudeConfig, Config
from tests.unit.helpers import make_session

pytestmark = pytest.mark.anyio

CONFIGURED = Config(claude=ClaudeConfig(model="opus", effort="high"))


async def test_a_resume_takes_the_model_and_effort_of_the_last_run(tmp_path: Path):
    """Without a model or an effort from the caller, the newest run's values apply."""
    session, _, store = make_session(tmp_path, [], CONFIGURED)
    store.run_settings["old"] = ("sonnet", "low")
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id="old")
        await session.stop()
    assert (session.config.claude.model, session.config.claude.effort) == ("sonnet", "low")
    assert store.identity is not None
    assert (store.identity.model, store.identity.effort) == ("sonnet", "low")


async def test_a_model_or_effort_the_caller_names_wins(tmp_path: Path):
    """An explicit value replaces the stored one; the other one still comes from the store."""
    session, _, store = make_session(tmp_path, [], CONFIGURED)
    store.run_settings["old"] = ("sonnet", "low")
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id="old", model="haiku")
        await session.stop()
        assert (session.config.claude.model, session.config.claude.effort) == ("haiku", "low")
        await session.start(tg, resume_id="old", effort="default")
        await session.stop()
    assert (session.config.claude.model, session.config.claude.effort) == ("sonnet", None)


async def test_a_fork_takes_the_settings_of_the_conversation_it_forks(tmp_path: Path):
    """A fork runs as the conversation it branches off ran last."""
    session, _, store = make_session(tmp_path, [], CONFIGURED)
    store.run_settings["old"] = ("sonnet", "max")
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id="old", fork=Fork(), session_id="new-fork")
        await session.stop()
    assert (session.config.claude.model, session.config.claude.effort) == ("sonnet", "max")


async def test_only_a_resume_of_a_known_run_with_known_values_changes_the_settings(
    tmp_path: Path,
):
    """A new conversation, an unknown one, a NULL model and an unknown effort keep the
    configuration; the stored values of a known run apply."""
    session, _, store = make_session(tmp_path, [], CONFIGURED)
    store.run_settings["other"] = ("sonnet", "low")
    store.run_settings["odd"] = (None, "extreme")
    store.run_settings["known"] = ("sonnet", "medium")
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.stop()
        assert (session.config.claude.model, session.config.claude.effort) == ("opus", "high")
        await session.start(tg, resume_id="unknown")
        await session.stop()
        assert (session.config.claude.model, session.config.claude.effort) == ("opus", "high")
        await session.start(tg, resume_id="odd")
        await session.stop()
        assert (session.config.claude.model, session.config.claude.effort) == ("opus", "high")
        await session.start(tg, resume_id="known")
        await session.stop()
    assert (session.config.claude.model, session.config.claude.effort) == ("sonnet", "medium")


async def test_a_failed_read_of_the_last_run_keeps_the_configured_settings(tmp_path: Path):
    """The start goes on with the configuration when the store cannot answer, and the next
    start whose read works takes the stored values."""
    session, _, store = make_session(tmp_path, [], CONFIGURED)
    store.run_settings["old"] = ("sonnet", "low")
    working = store.last_run_settings

    async def broken(claude_session_id: str) -> tuple[str | None, str | None]:
        raise RuntimeError("database gone")

    store.last_run_settings = broken  # type: ignore[method-assign]
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id="old")
        assert session.state == "idle"
        await session.stop()
        assert (session.config.claude.model, session.config.claude.effort) == ("opus", "high")
        store.last_run_settings = working  # type: ignore[method-assign]
        await session.start(tg, resume_id="old")
        await session.stop()
    assert (session.config.claude.model, session.config.claude.effort) == ("sonnet", "low")


async def test_a_model_change_during_the_session_is_recorded(tmp_path: Path):
    """`model.set` writes the new model to the session's row, for a later resume."""
    session, _, store = make_session(tmp_path, [], CONFIGURED)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.set_model("haiku", "test")
        await session.set_model(None, "test")
        await session.stop()
    assert store.model_changes == ["haiku", None]
