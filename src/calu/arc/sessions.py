"""The conversations behind ARC's agent members, read from the table `sessions`.

An agent member is a conversation (the coding agent's own id of it, kept in the column
`claude_session_id` for every harness), and a conversation has one `sessions` row per run.
This module reads the newest run of a conversation: what a person picks when inviting one
into a channel (`find`), and what a member list says about an agent (`newest`). It reads
only; ARC's own tables are `calu.arc.store`'s.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from calu.arc.model import ArcError, nick_from
from calu.db import Db
from calu.herd import STALE_AFTER_S

_NEWEST = (
    "SELECT DISTINCT ON (s.claude_session_id) s.claude_session_id, s.id::text, s.name,"
    " s.state, s.directory, h.hostname, coalesce(p.name, ''), s.ended_at IS NULL"
    f" AND s.last_seen > now() - make_interval(secs => {STALE_AFTER_S}),"
    " coalesce(s.model, ''), coalesce(s.effort, '')"
    " FROM sessions s JOIN hosts h ON h.id = s.host_id"
    " LEFT JOIN projects p ON p.id = s.project_id"
    " WHERE s.claude_session_id IS NOT NULL AND {where}"
    " ORDER BY s.claude_session_id, s.started_at DESC"
)

NOT_RUNNING = "not running"
"""What `Run.state_text` says of a conversation whose newest run has ended, stopped or failed."""


@dataclass(frozen=True)
class Run:
    """The newest run of a conversation."""

    conversation: str
    """The coding agent's own id of the conversation."""
    session_id: str
    """The id of the `sessions` row."""
    name: str
    """The session's name, as a person set it; "" if none."""
    state: str
    """The row's state, e.g. "idle", "running", "escalated", "stopped"."""
    directory: str
    hostname: str
    project: str
    """The registered project's name; "" for none."""
    live: bool
    """True if the run has not ended and its process was heard within `STALE_AFTER_S`."""
    model: str = ""
    """The model of the coding agent in this run; "" if not recorded."""
    effort: str = ""
    """The reasoning effort of the run; "" if none was recorded (the harness's default)."""

    def status(self) -> str:
        """Say in one word or phrase whether the conversation works now, for `/info`.

        Returns:
            "active" while a turn runs (the states "running", "checking", "tool_call" and
            "starting"), "idle", "waiting for a decision" (the state "escalated"), or
            `NOT_RUNNING` for a run that has ended, stopped or failed.
        """
        text = self.state_text()
        return "active" if text in ("running", "checking", "tool_call", "starting") else text

    def state_text(self) -> str:
        """Say what the conversation is doing, for a member list.

        Returns:
            `NOT_RUNNING` when the run is not `live`, and when its state is "stopped" or
            "failed", even if its end is not recorded. Otherwise the state, with "waiting for
            a decision" for "escalated".
        """
        if not self.live or self.state in ("stopped", "failed"):
            return NOT_RUNNING
        return "waiting for a decision" if self.state == "escalated" else self.state

    def default_nick(self) -> str:
        """Make the nick a conversation gets when the person names none.

        Returns:
            A nick from the session's name, else from the project's name, else from the
            last part of its directory (`calu.arc.model.nick_from`).
        """
        source = self.name or self.project or PurePosixPath(self.directory).name
        return nick_from(source)


def _run(row: Sequence[Any]) -> Run:
    """Build a run from a row of `_NEWEST`.

    Args:
        row: The row.

    Returns:
        The run.
    """
    return Run(
        conversation=row[0],
        session_id=row[1],
        name=row[2],
        state=row[3],
        directory=row[4],
        hostname=row[5],
        project=row[6],
        live=row[7],
        model=row[8],
        effort=row[9],
    )


async def newest(db: Db, conversations: Sequence[str]) -> dict[str, Run]:
    """Read the newest run of each of some conversations.

    Args:
        db: The connection.
        conversations: The conversations' ids (`Run.conversation`).

    Returns:
        Conversation -> its newest run, for every conversation that has a `sessions` row.
    """
    if not conversations:
        return {}
    rows = await db.all(
        _NEWEST.format(where="s.claude_session_id = ANY(%s)"), (list(conversations),)
    )
    return {row[0]: _run(row) for row in rows}


async def find(db: Db, text: str) -> Run:
    """Find the conversation a person means.

    Args:
        db: The connection.
        text: What the person typed: the conversation's id (`Run.conversation`) or the start
            of it, the id of a `sessions` row or the start of it, or a session's name (upper
            and lower case are the same).

    Returns:
        The newest run of the one conversation that matches, also when `text` is the id or
        the name of an older run of it.

    Raises:
        ArcError: If `text` is empty, matches no conversation, or matches several; the
            message then gives their number and lists the first eight.
    """
    wanted = text.strip()
    if not wanted:
        raise ArcError("which session? give its id, the start of it, or its name")
    rows = await db.all(
        _NEWEST.format(
            where="s.claude_session_id IN (SELECT f.claude_session_id FROM sessions f"
            " WHERE starts_with(f.claude_session_id, %s) OR starts_with(f.id::text, %s)"
            " OR lower(f.name) = lower(%s))"
        ),
        (wanted, wanted, wanted),
    )
    runs = [_run(row) for row in rows]
    if not runs:
        raise ArcError(f"no session matches {wanted!r} (`calu sessions` lists them)")
    if len(runs) > 1:
        listed = "; ".join(
            f"{run.conversation[:8]} {run.name or run.directory} ({run.state_text()})"
            for run in runs[:8]
        )
        raise ArcError(f"{wanted!r} matches {len(runs)} sessions: {listed}. Give more of the id")
    return runs[0]
