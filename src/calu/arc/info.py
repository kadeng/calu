"""What `/info <nick>` tells about a member of an ARC channel.

Design: 45923e43:agent/records/notes/arc-design.md, section 15.

Everything but `extra` is read at the moment of asking: from the member's row and, for an
agent, from the newest run of its conversation in the table `sessions`. So it is never
stale. `extra` is the JSON object a member or a person attached (`/info set`), shown as text
and never interpreted.

    field        a person              an agent
    nick         the nick              the nick
    channel      the channel's name    the channel's name
    authority    "person"              "agent"   (who wrote; no message carries authority)
    status       -                     active | idle | waiting for a decision | not running
    model        -                     the model and effort of the newest run
    folder       -                     the session's directory
    host         -                     the machine it runs on
    session-id   -                     the `sessions` row of the newest run
    conversation -                     The conversation id
    wake         -                     off | mention | all
    joined       the time it joined    the time it joined
    extra        the attached object   the attached object

Pure: no I/O, no import of the store.
"""

from __future__ import annotations

import json
from typing import Any

from calu.arc.model import Member
from calu.arc.sessions import NOT_RUNNING, Run

NOT_YOURS = (
    "Another member's folder is not yours to edit: ask it in the channel, or tell your user."
)
"""The sentence the agent's `/info` answer ends with when it shows another agent's folder."""


def member_info(member: Member, run: Run | None) -> dict[str, Any]:
    """Collect what `/info` tells about a member (the module's table).

    Args:
        member: The member.
        run: The newest run of an agent's conversation; None for a person, or for an agent
            whose conversation has no `sessions` row.

    Returns:
        The fields that apply, in the table's order. A field that is not known is left out.
    """
    info: dict[str, Any] = {
        "nick": member.nick,
        "channel": member.channel,
        "authority": "person" if member.kind == "user" else "agent",
    }
    if member.kind == "agent":
        info["status"] = run.status() if run else NOT_RUNNING
        if run is not None:
            info["model"] = f"{run.model} ({run.effort})" if run.effort else run.model
            info["folder"] = run.directory
            info["host"] = run.hostname
            info["session-id"] = run.session_id
        info["conversation"] = member.conversation
        info["wake"] = member.wake
    info["joined"] = member.joined_at.isoformat(timespec="seconds")
    if member.extra:
        info["extra"] = member.extra
    return {key: value for key, value in info.items() if value not in ("", None)}


def info_text(info: dict[str, Any]) -> str:
    """Render what `member_info` collected as lines of "field: value".

    Args:
        info: The fields.

    Returns:
        One line per field; `extra` as JSON text on one line.
    """
    lines = []
    for key, value in info.items():
        shown = json.dumps(value, ensure_ascii=False) if key == "extra" else str(value)
        lines.append(f"{key}: {shown}")
    return "\n".join(lines)
