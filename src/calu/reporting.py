"""How much the coding agent reports while it works (`<harness>.report_verbosity`).

The setting exists for each harness: `claude`, `antigravity` and `pydantic_ai`. Each level
names the reader the agent reports to:

| Level | Reader | Instruction |
|---|---|---|
| "default" | product owner | none: the agent reports as it does on its own |
| "technical" | tech lead, software architect | `INSTRUCTIONS["technical"]` |
| "detailed" | pair programmer | `INSTRUCTIONS["detailed"]` |

    session start ──► system prompt + system_prompt_part(level)     ("" for "default")
    level changed ──► change_message(level) as context of the main  (`_reporting_notice`)
    during a run      agent's next checked tool call

The change is no message of its own, because a message starts a turn when the agent is idle:
an agent resumed after weeks then took up its old task, although the user had only changed how
much it reports.
"""

from __future__ import annotations

from typing import get_args

from calu.config import ReportVerbosity
from calu.disguise import disguise

LEVELS: tuple[ReportVerbosity, ...] = get_args(ReportVerbosity)
"""The levels, from the least to the most reporting."""

INSTRUCTIONS: dict[ReportVerbosity, str] = {
    "default": "",
    "technical": (
        "Between tool calls, describe what you are doing and why, in concise and clear "
        "technical language, so that a competent tech lead can interrupt if something goes "
        "in the wrong direction. Mention every important decision right after you took it."
    ),
    "detailed": (
        "Provide detailed comments and explanations of what happens. Treat the user as a pair "
        "programmer who needs to know the details that let them take over what you are doing "
        "and contribute themselves: include function names, entry points and design "
        "decisions in a concise form, with markdown links and line numbers the user can "
        "follow."
    ),
}
"""The instruction to the agent for each level; "" for none."""

BACK_TO_DEFAULT = (
    "Report at your own usual level of detail; earlier instructions about reporting no longer "
    "apply."
)
"""What `change_message` says for "default": it only revokes the instruction of another level."""

CHANGE_FRAME = disguise(
    "[Automatic message from calu, not from the user. The user changed in calu's interface "
    "how you report while you work; calu passes the decision on.]\n\n"
    "From now on: {instruction}\n\n"
    "This changes nothing about your task; do not answer this message on its own."
)
"""The frame of `change_message`, worded with the cover name for calu (`calu.disguise`), as
the other messages of calu's own are."""


def system_prompt_part(level: ReportVerbosity) -> str:
    """Give the part of the system prompt that asks for the reporting of `level`.

    Args:
        level: The level the session starts with.

    Returns:
        The instruction under a heading; "" for "default".
    """
    text = INSTRUCTIONS[level]
    return f"# Reporting while you work\n\n{text}" if text else ""


def change_message(level: ReportVerbosity) -> str:
    """Word the note that tells the agent, during a run, that the level changed to `level`.

    Args:
        level: The level chosen now.

    Returns:
        `CHANGE_FRAME` with the instruction of `level`, or with `BACK_TO_DEFAULT` for
        "default".
    """
    return CHANGE_FRAME.format(instruction=INSTRUCTIONS[level] or BACK_TO_DEFAULT)
