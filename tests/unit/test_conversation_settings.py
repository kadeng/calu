"""Settings a conversation holds itself.

The tests call the functions of the module `calu.conversation_settings` and
`Session.set_conversation_setting`, which carries out the protocol's request
"conversation_settings.set". The request itself is not sent here.

These tests use the in-memory store and a scripted runner; they touch no database, no
`claude` and no model, and write only below pytest's temporary directory.
"""

from pathlib import Path
from typing import get_args

import anyio
import pytest
from anyio.abc import TaskGroup

from calu import conversation_settings
from calu.checkers import Route
from calu.config import ClaudeConfig, CodaluConfig, Config, HonestyConfig, HonestyMode
from calu.context.turns import TurnRecord
from calu.harness import registry
from calu.harness.api import Fork
from calu.preflight import codalu_warnings, key_warnings
from calu.protocol.messages import (
    ConversationSettingsChanged,
    ConversationSettingSetParams,
    Log,
)
from calu.session import Session, SessionError
from tests.unit.helpers import default_settings, make_session

pytestmark = pytest.mark.anyio

STORED = Config(
    claude=ClaudeConfig(effort="high", report_verbosity="default"),
    honesty=HonestyConfig(mode="enforce", judging="units", codalu=CodaluConfig(mode="off")),
)


def test_the_judging_default_is_units() -> None:
    """The owner, 2026-12-05: "units" is the default way of judging honesty."""
    assert HonestyConfig().judging == "units"


def test_the_allowed_values_are_those_of_the_configuration() -> None:
    """`KEYS` lists the values `calu.config` accepts; a bad value's message names them."""
    judging = HonestyConfig.model_fields["judging"].annotation
    assert set(conversation_settings.KEYS["honesty.judging"]) == set(get_args(judging))
    with pytest.raises(ValueError, match="these are: off, track, enforce-commit, enforce"):
        conversation_settings.validate("honesty.mode", "strict")


def test_parse_keeps_valid_values_and_drops_the_rest() -> None:
    """A stale row cannot stop a resume: unknown keys and invalid values are left out."""
    raw = {
        "honesty.mode": "track",
        "honesty.judging": "lines",
        "claude.effort": "default",
        "claude.model": "opus",
    }
    assert conversation_settings.parse(raw) == {
        "honesty.mode": "track",
        "claude.effort": "default",
    }
    assert conversation_settings.parse(None) == {}
    assert conversation_settings.parse(["honesty.mode"]) == {}


def test_apply_lays_the_values_over_and_leaves_the_effort_alone() -> None:
    """The effort is taken at a start; `apply` changes the other three."""
    own = {
        "honesty.mode": "off",
        "honesty.judging": "edits",
        "claude.report_verbosity": "detailed",
        "claude.effort": "low",
    }
    claude = registry.get("claude").settings
    laid = conversation_settings.apply(STORED, own, claude)
    assert (laid.honesty.mode, laid.honesty.judging) == ("off", "edits")
    assert laid.claude.report_verbosity == "detailed"
    assert laid.claude.effort == "high"
    assert STORED.honesty.mode == "enforce", "the stored configuration is not changed"
    assert conversation_settings.effort_of(own, claude) == "low"
    assert conversation_settings.effort_of({}, claude) is None


@pytest.mark.parametrize("name", registry.known())
def test_the_level_and_the_effort_belong_to_the_conversations_harness(name: str) -> None:
    """Each harness has keys of its own; those of another one change nothing (R21)."""
    agent = registry.get(name).settings
    other = next(one for one in registry.known() if one != name)
    own = {f"{name}.report_verbosity": "detailed", f"{name}.effort": "low"}
    for key, value in own.items():
        assert conversation_settings.validate(key, value) == value
        assert conversation_settings.belongs(key, agent)
    laid = conversation_settings.apply(Config(), own, agent)
    assert agent.agent(laid).report_verbosity == "detailed"
    assert conversation_settings.effort_of(own, agent) == "low"
    foreign = {key.replace(name, other): value for key, value in own.items()}
    assert conversation_settings.apply(Config(), foreign, agent) == Config()
    assert conversation_settings.effort_of(foreign, agent) is None
    assert not any(conversation_settings.belongs(key, agent) for key in foreign)


def test_the_protocol_lists_the_same_keys() -> None:
    """A client that validates its request against the schema can send every key."""
    listed = ConversationSettingSetParams.model_fields["key"].annotation
    assert set(get_args(listed)) == set(conversation_settings.KEYS)


async def test_a_change_applies_to_the_session_alone_and_is_audited(tmp_path: Path) -> None:
    """The mode, the judging and the reporting level change for this session; the stored
    settings stay as they were. The audit log, the run's row and every client learn of it."""
    session, rec, store = make_session(tmp_path, [], STORED)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        info = await session.set_conversation_setting("honesty.mode", "track", client="vscode")
        await session.set_conversation_setting("honesty.judging", "edits", client="vscode")
        await session.set_conversation_setting(
            "claude.report_verbosity", "technical", client="vscode"
        )
        assert info.honesty_mode == "track"
        await session.stop()
        tg.cancel_scope.cancel()
    assert session.config.honesty.mode == "track"
    assert session.config.honesty.judging == "edits"
    assert session.config.claude.report_verbosity == "technical"
    assert session.settings.config.honesty.mode == "enforce"
    assert store.own_settings == {
        "honesty.mode": "track",
        "honesty.judging": "edits",
        "claude.report_verbosity": "technical",
    }
    assert ("conversation:honesty.mode", {"value": None}, {"value": "track"}, "vscode") in (
        store.setting_changes
    )
    changed = rec.of(ConversationSettingsChanged)
    assert changed[-1].settings.own == store.own_settings
    assert session.snapshot().conversation_settings.honesty_judging == "edits"


async def test_every_client_learns_of_a_changed_model(tmp_path: Path) -> None:
    """One client changes the model of the running agent; the others show it from the event."""
    session, rec, _store = make_session(tmp_path, [], STORED)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.set_model("haiku", client="vscode")
        await session.stop()
        tg.cancel_scope.cancel()
    (changed,) = rec.of(ConversationSettingsChanged)
    assert (changed.settings.model, changed.client) == ("haiku", "vscode")
    assert changed.settings.own == {}


async def test_none_drops_the_own_value_and_an_equal_value_records_nothing(
    tmp_path: Path,
) -> None:
    """Dropping a value brings the stored one back; repeating a value is no change."""
    session, _rec, store = make_session(tmp_path, [], STORED)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.set_conversation_setting("honesty.mode", "track")
        await session.set_conversation_setting("honesty.mode", "track")
        assert len(store.setting_changes) == 1
        await session.set_conversation_setting("honesty.mode", None)
        await session.stop()
        tg.cancel_scope.cancel()
    assert session.config.honesty.mode == "enforce"
    assert store.own_settings == {}
    assert len(store.setting_changes) == 2


async def test_a_bad_key_or_value_is_refused(tmp_path: Path) -> None:
    """Only the settings of `KEYS` with their own values are accepted."""
    session, _rec, store = make_session(tmp_path, [], STORED)
    with pytest.raises(SessionError):
        await session.set_conversation_setting("claude.model", "opus")
    with pytest.raises(SessionError):
        await session.set_conversation_setting("honesty.mode", "strict")
    assert store.setting_changes == []


async def test_a_reload_of_the_stored_settings_keeps_the_values_of_the_conversation(
    tmp_path: Path,
) -> None:
    """A changed stored setting does not undo the conversation's own value."""
    session, _rec, _store = make_session(tmp_path, [], STORED)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.set_conversation_setting("honesty.mode", "track")
        reloaded = STORED.model_copy(
            update={"honesty": STORED.honesty.model_copy(update={"mode": "enforce-commit"})}
        )
        session.apply_settings(default_settings(tmp_path, reloaded))
        await session.stop()
        tg.cancel_scope.cancel()
    assert session.config.honesty.mode == "track"


async def test_the_effort_applies_from_the_next_start(tmp_path: Path) -> None:
    """The running Claude Code process keeps its effort; the resume takes the chosen one,
    also over the effort the last run recorded."""
    session, _rec, store = make_session(tmp_path, [], STORED)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        info = await session.set_conversation_setting("claude.effort", "low")
        assert (info.effort, info.own["claude.effort"]) == ("high", "low")
        await session.stop()
        store.stored_settings["old"] = dict(store.own_settings)
        store.run_settings["old"] = (None, "high")
        await session.start(tg, resume_id="old")
        await session.stop()
        tg.cancel_scope.cancel()
    assert session.config.claude.effort == "low"


async def test_a_resume_and_a_fork_inherit_and_a_new_conversation_does_not(
    tmp_path: Path,
) -> None:
    """The conversation's values follow it into a resume and a fork, not into a new one."""
    session, _rec, store = make_session(tmp_path, [], STORED)
    store.stored_settings["old"] = {"honesty.mode": "off", "claude.report_verbosity": "detailed"}
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id="old")
        await session.stop()
        assert session.config.honesty.mode == "off"
        assert session.config.claude.report_verbosity == "detailed"
        assert store.own_settings == store.stored_settings["old"], "the new row records them"

        await session.start(tg, resume_id="old", fork=Fork(), session_id="new-fork")
        await session.stop()
        assert session.config.honesty.mode == "off"

        await session.start(tg)
        await session.stop()
        tg.cancel_scope.cancel()
    assert session.config.honesty.mode == "enforce"
    assert session.config.claude.report_verbosity == "default"
    assert session.conversation_settings_info().own == {}


@pytest.mark.parametrize(("stored", "own"), [("off", "enforce"), ("enforce", "off")])
async def test_the_warnings_of_a_start_are_about_the_conversations_own_settings(
    tmp_path: Path, stored: HonestyMode, own: HonestyMode
) -> None:
    """The stored mode and the conversation's differ, no codalu program is in place and no
    API key is set (test run CS2). A resume and a fork warn by the conversation's mode, a new
    conversation of the same process by the stored one. The warnings about codalu and about
    the keys of the honesty models appear with a mode that tracks honesty, and only then."""
    missing = CodaluConfig(mode="outline", binary=str(tmp_path / "no-codalu"))
    config = Config(honesty=HonestyConfig(mode=stored, codalu=missing))
    session, rec, store = make_session(tmp_path, [], config)
    session.startup_warnings = lambda now: [
        *codalu_warnings(now.config),
        *key_warnings(now.config, {}),
    ]
    store.stored_settings["old"] = {"honesty.mode": own}

    async def warned(tg: TaskGroup, resume_id: str | None, fork: Fork | None = None) -> set[str]:
        """Start and stop the session, and say which of the two warnings the start gave.

        Args:
            tg: Runs the session.
            resume_id: The conversation to resume, or None for a new one.
            fork: Where to branch off, or None.

        Returns:
            "codalu" and "reviewer" (the honesty reviewer among the models without a key).
        """
        before = len(rec.of(Log))
        await session.start(tg, resume_id=resume_id, fork=fork)
        await session.stop()
        texts = [entry.message for entry in rec.of(Log)[before:] if entry.level == "warning"]
        found = {"codalu" for text in texts if "there is no codalu program at" in text}
        return found | {"reviewer" for text in texts if "honesty reviewer" in text}

    both = {"codalu", "reviewer"}
    async with anyio.create_task_group() as tg:
        assert await warned(tg, "old") == (both if own == "enforce" else set())
        assert await warned(tg, "old", Fork()) == (both if own == "enforce" else set())
        assert await warned(tg, None) == (both if stored == "enforce" else set())


async def test_a_rewind_before_a_turn_inherits_the_conversations_settings(
    tmp_path: Path,
) -> None:
    """Scenario SG2 of 45923e43:agent/ui-test/scenarios/11-scripted-gaps.md.

    A rewind (`--fork-before-turn 2`) is a fork with a fork point. The conversation set
    `honesty.mode` "enforce" and `claude.effort` "high". The stored settings say "track"
    and "low". The run branches off before turn 2 and keeps turn 1 only. It records the
    conversation's values as its own. It runs with mode "enforce" and effort "high"."""
    stored = Config(
        claude=ClaudeConfig(effort="low"),
        honesty=HonestyConfig(mode="track", codalu=CodaluConfig(mode="off")),
    )
    session, _rec, store = make_session(tmp_path, [], stored)
    original = {"honesty.mode": "enforce", "claude.effort": "high"}
    store.stored_settings["old"] = dict(original)
    store.previous["old"] = (
        [TurnRecord(index=index, user_inputs=[f"turn {index}"]) for index in (1, 2, 3)],
        "",
    )
    rewind = Fork(resume_at="entry-of-turn-1", drops_turn="prompt-of-turn-2", before_turn=2)
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id="old", fork=rewind, session_id="rewound")
        assert [turn.index for turn in session.context.turns] == [1], "no branch before turn 2"
        await session.stop()
        tg.cancel_scope.cancel()
    assert store.own_settings == original
    assert session.conversation_settings_info().own == original
    assert session.config.honesty.mode == "enforce"
    assert session.config.claude.effort == "high"


@pytest.mark.parametrize(("stored", "own"), [("off", "track"), ("track", "off")])
async def test_the_checkers_prompts_follow_the_conversations_own_honesty_mode(
    tmp_path: Path, stored: HonestyMode, own: HonestyMode
) -> None:
    """A resumed conversation with an honesty mode of its own gets the checkers' prompts of
    that mode from the first step on, and a new conversation of the same process those of the
    stored mode again."""

    def config(mode: HonestyMode) -> Config:
        """Return a configuration with this honesty mode and without codalu."""
        return Config(honesty=HonestyConfig(mode=mode, codalu=CodaluConfig(mode="off")))

    def prompts(session: Session) -> dict[Route, list[str]]:
        """Return the prompts of a session's checkers by route."""
        return {
            route: [checker.instructions for checker in checkers]
            for route, checkers in session.checkers.items()
        }

    expected = {
        mode: prompts(make_session(tmp_path, [], config(mode))[0]) for mode in (stored, own)
    }
    assert expected[stored] != expected[own]
    session, _rec, store = make_session(tmp_path, [], config(stored))
    store.stored_settings["old"] = {"honesty.mode": own}
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id="old")
        assert prompts(session) == expected[own]
        await session.stop()
        await session.start(tg)
        assert prompts(session) == expected[stored]
        await session.stop()
        tg.cancel_scope.cancel()
