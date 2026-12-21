"""Settings a conversation holds itself, over the stored settings of its project.

A client of a running session (the chat pane, VSCode) chooses some settings for this one
conversation: the honesty mode, how honesty is judged, the reporting level and the effort.
They do not change calu's stored settings, so other sessions keep the stored values:

    config rows (global, project) ──► Config ──► apply(config, own, agent) ──► the session's config
                                                       ▲
    sessions.settings of the conversation's newest run ┘   (a resume and a fork inherit it)

The values live in the column `sessions.settings` (migration 0012) of the run's row. A
resume and a fork read them from the conversation's newest run, as they read its model and
effort. A new conversation starts without values of its own.

The reporting level and the effort belong to the agent, so their keys begin with the section
of the conversation's harness: `claude.effort`, `antigravity.effort`, `pydantic_ai.effort`.

The effort is the exception among the four. A harness fixes it when a run starts. So a
changed effort applies from the next start of the conversation (a resume or a fork), not to
the running one. `apply` therefore leaves the effort alone; the session reads it at `start`
(`effort_of`).
"""

import logging
from collections.abc import Mapping
from typing import Any, Literal, cast, get_args

from calu.config import Config, Effort, HonestyMode, ReportVerbosity
from calu.harness import registry as harness_registry
from calu.harness.api import SettingsBridge

log = logging.getLogger(__name__)

DEFAULT_EFFORT = "default"
"""The effort that asks for the harness's own default (`<section>.effort` None)."""

KEYS: dict[str, tuple[str, ...]] = {
    "honesty.mode": get_args(HonestyMode),
    "honesty.judging": ("edits", "units"),
    **{f"{name}.report_verbosity": get_args(ReportVerbosity) for name in harness_registry.known()},
    **{f"{name}.effort": (*get_args(Effort), DEFAULT_EFFORT) for name in harness_registry.known()},
}
"""The settings a conversation may hold, each with its allowed values (from `calu.config`'s
types; `tests/unit/test_conversation_settings.py` checks `honesty.judging` against the field).
The protocol's `ConversationSettingSetParams.key` lists the same names."""


def validate(key: str, value: object) -> str:
    """Check one value of a conversation's own settings.

    Args:
        key: One of `KEYS`.
        value: The value a client asked for.

    Returns:
        The value as it is stored (each of them is a string).

    Raises:
        ValueError: If `key` is not in `KEYS` (the message names the settings) or `value` is
            not one of its values (the message names that setting's values).
    """
    allowed = KEYS.get(key)
    if allowed is None:
        raise ValueError(f"{key!r} is no setting of a conversation (these are: {', '.join(KEYS)})")
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"{value!r} is no value of {key} (these are: {', '.join(allowed)})")
    return value


def belongs(key: str, agent: SettingsBridge) -> bool:
    """Tell whether a key means something to a conversation on one harness.

    Args:
        key: One of `KEYS`.
        agent: The settings bridge of the conversation's harness.

    Returns:
        False for the reporting level or the effort of another harness; True otherwise.
    """
    return key.partition(".")[0] in ("honesty", agent.section)


def parse(raw: object) -> dict[str, str]:
    """Read the stored settings of a conversation, dropping what is not valid.

    A key that is not in `KEYS` or a value that is no longer valid (a value a later calu
    removed) is left out and logged, so that a stale row cannot stop a resume.

    Args:
        raw: The column `sessions.settings` as the database returned it; None or a value
            that is no JSON object counts as no settings.

    Returns:
        The valid settings, key -> value.
    """
    if not isinstance(raw, Mapping):
        return {}
    own: dict[str, str] = {}
    for key, value in raw.items():
        try:
            own[str(key)] = validate(str(key), value)
        except ValueError as exc:
            log.warning("a stored setting of the conversation is left out: %s", exc)
    return own


def apply(config: Config, own: Mapping[str, str], agent: SettingsBridge) -> Config:
    """Lay a conversation's own settings over a configuration.

    The effort is not applied: it is fixed for a running program, and the session takes it at
    `start` (`effort_of`).

    Args:
        config: The stored configuration (it is not changed).
        own: Valid settings of the conversation (`parse`, `validate`).
        agent: The settings bridge of the conversation's harness.

    Returns:
        A copy of `config` with the honesty mode, the way of judging and the reporting level
        of `own` where it names them; `config` itself when `own` names none of them.
    """
    honesty: dict[str, Any] = {}
    if "honesty.mode" in own:
        honesty["mode"] = own["honesty.mode"]
    if "honesty.judging" in own:
        honesty["judging"] = own["honesty.judging"]
    if honesty:
        config = config.model_copy(update={"honesty": config.honesty.model_copy(update=honesty)})
    level = own.get(f"{agent.section}.report_verbosity")
    return config if level is None else agent.with_agent(config, report_verbosity=level)


def effort_of(own: Mapping[str, str], agent: SettingsBridge) -> Effort | Literal["default"] | None:
    """Return the effort a conversation chose for its next start.

    Args:
        own: Valid settings of the conversation.
        agent: The settings bridge of the conversation's harness.

    Returns:
        The effort, "default" for the harness's default effort, or None if the conversation
        chose none.
    """
    return cast("Effort | Literal['default'] | None", own.get(f"{agent.section}.effort"))
