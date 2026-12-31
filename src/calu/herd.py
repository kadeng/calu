"""Watching and unblocking sessions through the database.

See 45923e43:agent/records/PLAN.md §8, REQUIREMENTS 12, 13.

These queries need no running session: they work from any machine that can reach the database.
Besides the database, they read the local process table to judge whether the process of a
session on this machine is gone. `stored_conversations` reads the transcripts that Claude
Code keeps below the user's home. `resolve` calls `calu_resolve_escalation`, which notifies
the waiting session, so the session continues within a second.

`calu sessions`, `calu escalations`, `calu resolve` and `calu token` use the user login (the role
`calu_admin`, agent/records/PLAN.md D265).

`calu token` is the other half of D30: a session accepts every non-revoked token of its own
session, so a token minted here lets a client (an editor's ACP adapter, a local command, a
remote interface) attach without the terminal that started the session. Revoking it closes
that access again.
"""

import dataclasses
import getpass
import json
import logging
import os
import socket
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from calu import machine
from calu.context.foreign import own_words
from calu.context.turns import TurnRecord
from calu.db import Db
from calu.harness import registry as harness_registry
from calu.harness.api import Question, ToolCall, ToolKind, Transcript
from calu.store import lineage
from calu.store.session import turn_record
from calu.tokens import new_token, token_hash

log = logging.getLogger(__name__)

HISTORY_TURN_COLUMNS = (
    b"t.number, t.user_inputs, t.steps, t.answer, t.narrated_answer, t.narrated,"
    b" t.started_at, t.ended_at"
)
"""The columns of a turn that the history page reads (`turns`), in the order of
`turn_record`."""

HISTORY_STEP_COLUMNS = (
    b"st.seq, st.turn, st.tool_name,"
    b" CASE WHEN st.decision = 'pass' AND st.judged IS FALSE THEN 'unjudged'"
    b" ELSE st.decision END, coalesce(st.reason, ''),"
    b" coalesce(st.summary, ''), coalesce(st.result_summary, ''), st.created_at, st.agent_id,"
    b" st.wrote, st.tool_input, coalesce(st.narration, ''), st.id,"
    b" coalesce(st.git_commit, '')"
)
"""The columns of a step that the history page reads (`steps`), in the order of `StepRow`."""

ESCALATED_WHAT = (
    " coalesce(nullif(e.context->>'subject', ''),"
    "          e.context->'tool_input'->>'command',"
    "          e.context->'tool_input'->>'file_path',"
    "          e.context->>'tool_name', '')"
)
"""The column for `EscalationRow.about`, from the escalation `e`. A context from before calu
had other harnesses holds no `subject`; its step is one of Claude Code's."""

STALE_AFTER_S = 60.0
"""Silence after which a session is called stale (agent/records/PLAN.md D56, D237).

A session stamps `last_seen` every `HEARTBEAT_S` seconds, so one minute is six missed beats.
That is long enough that a slow machine, a paused process or a short database outage is not
called dead. It is short enough that a session whose machine or container went away is marked
within a minute. The value was three minutes before, and an editor's session list showed such
a session as running in the meantime. A session whose process is known to be gone is stale at
once (`SessionRow.gone`)."""

HEARTBEAT_S = 10.0
"""Seconds between two `last_seen` stamps of a running session.

A constant of its own, not a setting: the staleness threshold above is fixed, so an interval
that an operator could raise (or switch off, as `clock.check_interval_s` allows for the clock
watch) would make live sessions look dead and their escalations unanswerable."""

assert HEARTBEAT_S * 3 <= STALE_AFTER_S, "a session must be able to miss two beats"

CLOSE_SILENT_AFTER_S = 24 * 3600.0
"""Silence after which the open escalations of a session are closed without further evidence
that its process is gone (`close_gone`). Much longer than `STALE_AFTER_S`: a session that is
still alive after a silence (a suspended machine, a network that was away) would find its
question cancelled, so the lists only mark a stale session as gone until then."""


@dataclass(frozen=True)
class SessionRow:
    """One session as the herd commands show it."""

    id: str
    hostname: str
    os_user: str
    directory: str
    state: str
    state_since: datetime
    started_at: datetime
    ended_at: datetime | None
    conversation_id: str | None
    open_escalations: int
    address: str = ""
    """Where the session's process listens for clients (D29); "" if it serves no clients."""
    last_seen: datetime | None = None
    """When the process last said it was running (D56); None for a row from before that."""
    silent_for_s: float = 0.0
    """Seconds since `last_seen`, measured by the database, so a reader needs no clock of its
    own and clock differences between hosts do not matter."""
    name: str = ""
    """The name a person gave the session (`rename_session`); "" for none."""
    gone: bool = False
    """Whether the reader found the session's process gone: the session ran in the reader's
    process table and no process has its pid, or it ran on the reader's machine before the
    last reboot (`process_gone`). False when that cannot be judged from the reader's side."""
    pid: int | None = None
    """The pid of the session's calu process (`calu run` or `calu serve`); None if unknown."""
    machine: str | None = None
    """Where that process runs (`sessions.machine`, `calu.machine`); None if not recorded. A
    client checks both again when its connection breaks (`process_gone`)."""
    harness: str = "claude"
    """The coding agent's name in the settings (`sessions.harness`), e.g. "antigravity"."""

    @property
    def agent(self) -> str:
        """Name the session's coding agent for people.

        Returns:
            As `agent_name`, e.g. "Claude Code".
        """
        return agent_name(self.harness)

    @property
    def stale(self) -> bool:
        """Whether this session looks like a process that is gone.

        A session writes `last_seen` every `HEARTBEAT_S` seconds, so a silence beyond
        `STALE_AFTER_S` means the process is not running any more (or cannot reach the
        database) -- it cannot set its own state when it is killed. A process the reader found
        gone (`gone`; a `calu serve` restarted on the same machine, for one) makes the session
        stale at once, without waiting for the silence. A session that **ended** is never
        stale: it said so.

        Returns:
            True if the session has not ended and its process is gone or it has been silent
            for longer than `STALE_AFTER_S`.
        """
        return self.ended_at is None and (self.gone or self.silent_for_s > STALE_AFTER_S)

    def shown_state(self) -> str:
        """Put the session's state into words for a list.

        Returns:
            `state`; for a session whose process is known to be gone (`gone`), "gone, was "
            and the state it recorded last, because a killed process cannot change its row.
        """
        return f"gone, was {self.state}" if self.gone and self.ended_at is None else self.state

    def line(self) -> str:
        """Return the session as one terminal line.

        Returns:
            Id, the session's name if it has one, state (`shown_state`), host and directory,
            the number of open escalations if there are any, the conversation id, which
            `calu run --resume` takes (D27), the address its clients connect to while it runs
            (a port on its host's loopback interface, or a socket; a client on another machine
            forwards it), and a mark when the process has stopped saying it is there (D56).
        """
        name = f'  "{self.name}"' if self.name else ""
        waiting = f" ({self.open_escalations} open)" if self.open_escalations else ""
        resume = f"  resume {self.conversation_id}" if self.conversation_id else ""
        clients = f"  clients {self.address}" if self.address and self.ended_at is None else ""
        silent = f"  SILENT for {self.silent_for_s / 60:.0f} min" if self.stale else ""
        return (
            f"{self.id}{name}  {self.shown_state()}{waiting}  {self.hostname}:{self.directory}"
            f"  since {self.state_since:%Y-%m-%d %H:%M:%S}{resume}{clients}{silent}"
        )


@dataclass(frozen=True)
class EscalationRow:
    """One escalation as the herd commands show it."""

    id: int
    session_id: str
    state: str
    reason: str
    created_at: datetime
    rendered: str
    hostname: str
    directory: str
    resolved_by: str = ""
    """Who answered it: an operator's name, or "client:<name>" for a decision a session's own
    client made (D28). Empty while it is open."""
    note: str = ""
    """What the human said when they answered ("" if nothing or still open)."""
    session_silent_for_s: float = 0.0
    """Seconds since the session's process last said it was running (D56)."""
    session_ended: bool = False
    """Whether the session has ended; then the silence means nothing."""
    about: str = ""
    """What the step is: the command, the edited path, or the tool's name. A queue of reasons
    without the steps they are about cannot be triaged. A reader had to open every entry to
    see what it was (agent/records/PLAN.md D127)."""

    @property
    def unanswerable(self) -> bool:
        """Whether nobody is waiting for this answer any more.

        A decision reaches the session through a notification, and a process that is gone
        cannot act on it (D56): the escalation can still be recorded for the history, but the
        step will never run and the session will never continue. An operator working through a
        list should know which entries are in that state before spending attention on them.

        Returns:
            True if the session has ended or has been silent beyond `STALE_AFTER_S`.
        """
        return self.session_ended or self.session_silent_for_s > STALE_AFTER_S

    def line(self) -> str:
        """Return the escalation as one terminal line.

        Returns:
            Id, session, host and directory, the time it was asked, what the step is, the
            reason, and a mark when answering it cannot reach anybody (D56).
        """
        gone = "  [the session is gone: answering changes nothing]" if self.unanswerable else ""
        about = f"\n    {' '.join(self.about.split())[:200]}" if self.about.strip() else ""
        return (
            f"{self.id}  session {self.session_id}  {self.hostname}:{self.directory}"
            f"  {self.created_at:%Y-%m-%d %H:%M:%S}{gone}{about}"
            f"\n    {' '.join(self.reason.split())[:300]}"
        )


@dataclass(frozen=True)
class TokenRow:
    """One client token as `calu token list` shows it (never the token itself)."""

    id: int
    session_id: str
    label: str
    address: str
    created_at: datetime
    last_used_at: datetime | None
    revoked: bool
    relay_of: str = ""
    """The id of the `calu serve` whose relay uses this token: the session's own token,
    which `calu.run` makes for a session it runs under a server and hands to the relay in
    memory (D242 (6)); "" for every other token."""

    def line(self) -> str:
        """Return the token as one terminal line.

        Returns:
            Id, state, session, address, label and when it was last used. The session's own
            token under a server has no label; it is described as "relay of server <id>".
        """
        used = f"{self.last_used_at:%Y-%m-%d %H:%M:%S}" if self.last_used_at else "never used"
        state = "revoked" if self.revoked else "valid"
        label = self.label or (f"relay of server {self.relay_of}" if self.relay_of else "")
        label = f"  {label}" if label else ""
        return (
            f"{self.id}  {state}  session {self.session_id}  {self.address or '-'}  {used}{label}"
        )


async def close_gone(db: Db) -> int:
    """Close the open escalations of sessions that are known to be gone.

    An escalation is closed and recorded as "cancelled", with a note that says why, because
    nobody decided it (agent/records/PLAN.md D57). That happens when its session

    1. has ended (`sessions.ended_at`), or
    2. recorded this machine's process table and a pid, and no process with that pid exists
       here any more. That is certain, so it holds at once, also when the session wrote a
       heartbeat a moment ago: a `kill -9` ends it between two of them. Or
    3. is stale (silent for more than `STALE_AFTER_S`, D56) and ran on this machine before
       its last reboot (`calu.machine`, D202), or recorded only a host name, this one, and a
       pid that no process here has, or
    4. has been silent for more than `CLOSE_SILENT_AFTER_S` while the database server was up.

    A stale session of another machine is only marked as gone in the lists until rule 4
    applies: silence does not prove that its process is gone (a suspended machine, a network
    that was away), and a process that is still alive treats a cancelled escalation as "not
    allowed". The same host name does not make it this machine: a session that recorded where
    it runs (`sessions.machine`) is judged by that, and only a session of a calu that recorded
    nothing is judged by the host name.

    Side effects: updates `escalations` through `calu_close_gone_escalations` and
    `calu_close_session_escalations`, which send `escalation_resolved` for each closed row.

    Args:
        db: A connection of the user login or the database owner.

    Returns:
        How many escalations were closed; 0 as well when the connection's role may not close
        them (a role that only reads) or the database is read-only, because listing must
        still work then.

    Raises:
        psycopg.Error: On other database errors.
    """
    try:
        closed = int(
            await db.scalar("SELECT calu_close_gone_escalations(%s)", (CLOSE_SILENT_AFTER_S,))
        )
        rows = await db.all(
            "SELECT s.id::text, s.pid, s.machine,"
            " coalesce(s.last_seen < now() - make_interval(secs => %s), false)"
            " FROM sessions s JOIN hosts h ON h.id = s.host_id"
            " WHERE s.ended_at IS NULL AND h.hostname = %s"
            " AND EXISTS (SELECT 1 FROM escalations e"
            "             WHERE e.session_id = s.id AND e.state = 'open')",
            (STALE_AFTER_S, socket.gethostname()),
        )
        this = machine.here()
        for session_id, pid, recorded_text, silent in rows:
            recorded = machine.Machine.parse(recorded_text)
            relation = "same" if recorded is None else this.relation(recorded)
            if relation == "other" or (relation == "same" and (pid is None or process_exists(pid))):
                continue
            if not silent and (recorded is None or relation != "same"):
                continue  # a host name or a machine id can belong to two machines
            note = (
                f"the session's process (pid {pid}) is gone"
                if relation == "same"
                else f"the session's process (pid {pid}) ended when its machine was restarted"
            )
            closed += int(
                await db.scalar(
                    "SELECT calu_close_session_escalations(%s::uuid, %s)", (session_id, note)
                )
            )
        return closed
    except (psycopg.errors.InsufficientPrivilege, psycopg.errors.ReadOnlySqlTransaction) as exc:
        log.debug("not closing the escalations of gone sessions: %s", exc)
        return 0


def process_exists(pid: int) -> bool:
    """Tell whether a process with this pid exists on this machine.

    Args:
        pid: The process id.

    Returns:
        False only if the operating system says there is no such process. True otherwise,
        including when the process belongs to another user or the pid is not a usable number,
        so that a doubt never counts as "gone".
    """
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


async def sessions(db: Db, active_only: bool = True, recent_ended: int = 0) -> list[SessionRow]:
    """List the sessions of all hosts, newest first.

    Side effects: closes the open escalations of sessions that are known to be gone first
    (`close_gone`), so `open_escalations` does not count them. Those of a session that is only
    silent still count.

    Args:
        db: A connection with read access to `sessions` (the user login or the owner).
        active_only: Only sessions that have not ended, plus the `recent_ended` ones.
        recent_ended: With `active_only`, also the sessions that ended last, at most this
            many (by `ended_at`, the newest first); 0 for none. Ignored without
            `active_only`, which lists every session.

    Returns:
        The sessions, newest start first.

    Raises:
        psycopg.Error: On database errors.
    """
    await close_gone(db)
    where = (
        " WHERE (NOT %s::boolean OR s.ended_at IS NULL OR s.id IN (SELECT e.id FROM sessions e"
        " WHERE e.ended_at IS NOT NULL ORDER BY e.ended_at DESC LIMIT %s))"
        " ORDER BY s.started_at DESC"
    )
    params = (active_only, max(recent_ended, 0))
    try:
        rows = await db.all(_session_query("s.name") + where, params)
    except psycopg.errors.UndefinedColumn:
        # A schema from before migration 0036 (a newer calu on a database nobody ran `calu
        # setup` on since): the sessions are listed without names rather than left out.
        rows = await db.all(_session_query("''") + where, params)
    return _session_rows(rows)


def agent_name(harness: str) -> str:
    """Name a coding agent for people.

    Args:
        harness: Its name in the settings and in the database, e.g. "claude".

    Returns:
        Its product name, e.g. "Claude Code"; `harness` itself for one this calu does not know,
        because another version of calu that writes to the database may know other agents.
    """
    if harness in harness_registry.known():
        return harness_registry.get(harness).product_name
    return harness


def _session_query(name: str) -> str:
    """Build the SELECT of `SessionRow`'s columns, without a WHERE clause.

    Args:
        name: The SQL expression of the session's name.

    Returns:
        The statement up to and including its FROM clause (`sessions s`, `hosts h`).
    """
    return (
        "SELECT s.id::text, h.hostname, s.os_user, s.directory, s.state, s.state_since,"
        " s.started_at, s.ended_at, s.conversation_id,"
        " (SELECT count(*) FROM escalations e"
        "  WHERE e.session_id = s.id AND e.state = 'open') AS open_escalations,"
        " coalesce(s.address, ''), s.last_seen,"
        # The database measures the silence, so a reader needs no clock of its own.
        f" extract(epoch FROM (now() - s.last_seen))::float8, {name}, s.harness, s.pid, s.machine"
        " FROM sessions s JOIN hosts h ON h.id = s.host_id"
    )


def _session_rows(rows: Sequence[Sequence[Any]]) -> list[SessionRow]:
    """Turn the rows of `_session_query` into `SessionRow`s, judging local processes.

    Args:
        rows: The database rows, in the column order of `_session_query`.

    Returns:
        One `SessionRow` per row, in the same order; `gone` is set for a session of this host
        that has not ended and whose process is known to be gone (`process_gone`).
    """
    this, host = machine.here(), socket.gethostname()
    listed = []
    for *fields, harness, pid, recorded in rows:
        row = SessionRow(*fields, pid=pid, machine=recorded, harness=harness)
        if row.ended_at is None and row.hostname == host:
            row = dataclasses.replace(row, gone=process_gone(pid, recorded, this))
        listed.append(row)
    return listed


async def outlived_by_server(db: Db, session_id: str) -> bool:
    """Say whether the `calu serve` that ran a session still runs, so that the session ended alone.

    A client that loses a session can't tell a stopped server from a session that somebody ended:
    nothing answers at the session's address in both cases.

    Args:
        db: A connection that may read `sessions` and `servers`.
        session_id: The id of the `sessions` row.

    Returns:
        True if a server that was there when the session started has the session's process and
        is alive. False for a `calu run` session, for a server that has ended, and where the
        process cannot be looked at from here.

    Raises:
        psycopg.Error: On database errors.
    """
    # The start times tell a server from a later one that got the same pid, as in a container.
    rows = await db.all(
        "SELECT x.pid, x.machine FROM sessions x"
        " JOIN servers s ON s.pid = x.pid AND s.machine = x.machine"
        " WHERE x.id = %s::uuid AND s.started_at <= x.started_at AND calu_server_live(s)",
        (session_id,),
    )
    this = machine.here()
    for pid, recorded in rows:
        # Only a process of this process table can be asked whether it lives. A container that was
        # killed and started again has another one, and its server's row looks alive for a while.
        where = machine.Machine.parse(recorded)
        if where is not None and this.relation(where) == "same" and process_exists(pid):
            return True
    return False


async def dormant_session(
    db: Db,
    hostname: str,
    os_user: str,
    directories: Sequence[str] | None,
    hint: str | None = None,
) -> SessionRow | None:
    """Find the newest session of a directory whose conversation can be resumed (D280).

    A session is dormant when its calu process ended or is gone (`calu serve` or `calu run`
    was stopped) while its conversation stays in the database and in Claude Code's
    transcript. This returns the newest candidate; the caller decides whether it is dormant:
    a row that has not ended and is not `stale` still runs.

    Candidates: sessions of `hostname` and `os_user` with a conversation id (Claude Code
    keeps the transcript in that user's home directory on that host). With `directories`, only
    those of the first listed directory that has any (the nearest project directory wins
    over the one above it); with `hint`, only those whose id starts with it.

    Args:
        db: A connection with read access to `sessions` (the user login or the owner).
        hostname: The host whose sessions are meant.
        os_user: The OS user the sessions worked for (`sessions.os_user`).
        directories: Project directories, nearest first (the current directory, then its
            parents); None for any directory.
        hint: The beginning of a session id, or None.

    Returns:
        The newest candidate, or None if there is none.

    Raises:
        psycopg.Error: On database errors.
    """
    where = " WHERE h.hostname = %s AND s.os_user = %s AND s.conversation_id IS NOT NULL"
    params: list[Any] = [hostname, os_user]
    order = " ORDER BY s.started_at DESC LIMIT 1"
    if directories is not None:
        where += " AND s.directory = ANY(%s)"
        params.append(list(directories))
        # The nearest directory first: its position in the list, then the newest start.
        order = " ORDER BY array_position(%s, s.directory), s.started_at DESC LIMIT 1"
    if hint:
        where += " AND s.id::text LIKE %s"
        params.append(hint.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%")
    if directories is not None:
        params.append(list(directories))
    rows = await db.all(_session_query("s.name") + where + order, tuple(params))
    listed = _session_rows(rows)
    return listed[0] if listed else None


def process_gone(pid: int | None, recorded: str | None, this: machine.Machine) -> bool:
    """Tell whether a session of this host name is known to have lost its process.

    Only positive evidence counts, so that a session that still runs is never called gone:

        recorded identity (`sessions.machine`) vs. `this`    gone if
        same process table                                   no process has `pid`
        same machine, another boot                           always
        another process table, or nothing recorded          never (cannot be judged here)

    Args:
        pid: The pid the session recorded (the `calu run` or `calu serve` process); None if
            none was recorded.
        recorded: The session's `sessions.machine` value; None or "" if it recorded none.
        this: The identity of the reader's process table (`calu.machine.here`).

    Returns:
        True if the session's process is gone for certain.
    """
    identity = machine.Machine.parse(recorded)
    if identity is None:
        return False
    relation = this.relation(identity)
    if relation == "rebooted":
        return True
    return relation == "same" and pid is not None and not process_exists(pid)


MAX_NAME_CHARS = 80
"""How long a session's name may be (the database checks the same limit, migration 0036)."""


async def rename_session(db: Db, session_id: str, name: str) -> str:
    """Give a session a name, or take its name away.

    Side effect: writes `sessions.name`. The name is for people who watch several sessions;
    the session itself does not read it. "" also takes the name from the earlier runs of the
    conversation, from which the next one would take it over (`SessionStore.keep_name`).

    Args:
        db: A connection of the user login or the owner.
        session_id: Id of the `sessions` row.
        name: The name; surrounding white space is removed, and "" removes the name.

    Returns:
        The stored name.

    Raises:
        ValueError: If the name is longer than `MAX_NAME_CHARS` characters or holds a line
            break.
        LookupError: If no session has that id.
        psycopg.Error: On database errors, among them a schema older than migration 0036 and
            an id that is not a UUID.
    """
    cleaned = name.strip()
    if len(cleaned) > MAX_NAME_CHARS:
        raise ValueError(
            f"a session's name has at most {MAX_NAME_CHARS} characters, not {len(cleaned)}"
        )
    if "\n" in cleaned or "\r" in cleaned:
        raise ValueError("a session's name is one line")
    row = await db.one(
        "UPDATE sessions SET name = %s WHERE id = %s::uuid RETURNING name", (cleaned, session_id)
    )
    if row is None:
        raise LookupError(f"no session with id {session_id}")
    if not cleaned:
        await db.execute(
            "UPDATE sessions p SET name = '' FROM sessions s"
            " WHERE s.id = %s::uuid AND p.conversation_id = s.conversation_id",
            (session_id,),
        )
    return str(row[0])


def age_text(seconds: float) -> str:
    """Say how long ago something happened, in the largest unit that fits.

    Args:
        seconds: The age in seconds; a negative value counts as 0.

    Returns:
        For example "40 s", "12 min", "5 h" or "3 d". Below two minutes in seconds, below two
        hours in minutes, below two days in hours, else in days; each rounded down.
    """
    seconds = max(0.0, seconds)
    if seconds < 120:
        return f"{int(seconds)} s"
    if seconds < 7200:
        return f"{int(seconds // 60)} min"
    if seconds < 172_800:
        return f"{int(seconds // 3600)} h"
    return f"{int(seconds // 86_400)} d"


@dataclass(frozen=True)
class ConversationRow:
    """One conversation with a coding agent in a directory, as `calu list-sessions` shows it (D203).

    A conversation is what one conversation id names. It may span several `sessions` rows,
    one per `calu run` that started or resumed it.
    """

    conversation_id: str
    """The id `calu run --resume` and `calu run --fork` take."""
    age_s: float
    """Seconds since the last activity, measured by the database."""
    last_input: str
    """The last message of the user in the conversation; "" if no turn holds one."""
    turns: int
    """Number of the last stored turn."""
    running: bool
    """Whether a session of this conversation has not ended and still says it is running
    (silent for no longer than `STALE_AFTER_S`): attach to it instead of resuming it."""
    outside: bool = False
    """Whether the conversation was started with `claude` itself and calu has no record of
    it (D209): it is read from Claude Code's transcript, and none of its steps was checked."""
    agent: str = ""
    """The coding agent it runs on and stays on, by its name for people, e.g. "Claude Code", or
    by the stored name if this calu does not know the agent; "" from `conversations` and
    `with_transcripts`, which do not know it."""
    name: str = ""
    """The name a person gave the conversation's newest session with one; "" for none."""

    def line(self, width: int = 100) -> str:
        """Return the conversation as one terminal line.

        Args:
            width: The length the line is cut to; the last input is what is shortened.

        Returns:
            The age, the conversation id, "running" if a process still has the
            conversation, "outside calu" if calu has no record of it, the name if it has
            one, and the last user input, on one line. Whitespace runs of the input
            are one space, and a character that is not printable (control characters, escape
            sequences) is shown as U+FFFD. The length is counted in characters, so a line
            with wide characters can be wider than `width` columns.
        """
        mark = "  running" if self.running else "  outside calu" if self.outside else ""
        head = f"{age_text(self.age_s):>7}  {self.conversation_id}{mark}  "
        # The input is text somebody typed or pasted: no character of it may steer the
        # terminal it is printed to.
        text = "".join(
            char if char.isprintable() else "\N{REPLACEMENT CHARACTER}"
            for char in " ".join(self.last_input.split())
        )
        text = f"{self.name}: {text}" if self.name else text or "(no user input stored)"
        room = max(10, width - len(head))
        if len(text) > room:
            text = text[: room - 1] + "…"
        return head + text


async def conversations(
    db: Db, directory: str, hostname: str, os_user: str, limit: int = 5
) -> list[ConversationRow]:
    """List the conversations of one directory that have a stored turn, of every agent (D203).

    Only the runs of one host and one OS user count: Claude Code keeps a conversation's
    transcript in that user's home directory on that host, so a conversation recorded for the
    same path elsewhere cannot be resumed here.

    The last activity of a conversation is the latest of: the start of one of its `calu run`s
    and the start or end of one of its stored turns. A turn is stored when it starts, with
    the user's input, and again when it ends. So a conversation is listed from its first
    input on, also when it was stopped during its first turn. The input of a running
    turn is the "last input". A conversation without a stored turn has nothing to resume.
    A fork stores the turns it inherits when it starts, so it is listed from then on, with
    the last input of the conversation it copied until it has a turn of its own.

    Args:
        db: A connection with read access to `sessions`, `hosts` and `turns` (owner or
            `calu_operator`).
        directory: The project directory as `calu run` recorded it: the resolved absolute
            path.
        hostname: The host name `calu run` recorded (`socket.gethostname()`).
        os_user: The OS user `calu run` recorded (`getpass.getuser()`).
        limit: How many conversations to return at most; at least 1.

    Returns:
        The conversations, the one with the latest activity first.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        "WITH runs AS ("
        "  SELECT s.id, s.conversation_id, s.started_at, s.ended_at, s.last_seen, s.name"
        "    FROM sessions s JOIN hosts h ON h.id = s.host_id"
        "   WHERE s.directory = %s AND h.hostname = %s AND s.os_user = %s"
        "     AND s.conversation_id IS NOT NULL),"
        " stored AS ("
        "  SELECT r.conversation_id, t.number, t.user_inputs, r.started_at AS run_started,"
        "         greatest(t.started_at, t.ended_at, t.created_at) AS at"
        "    FROM turns t JOIN runs r ON r.id = t.session_id),"
        " per AS ("
        "  SELECT conversation_id, max(at) AS last_turn, max(number) AS turns"
        "    FROM stored GROUP BY conversation_id),"
        " started AS ("
        "  SELECT conversation_id, max(started_at) AS last_start,"
        "         bool_or(ended_at IS NULL"
        "                 AND last_seen > now() - make_interval(secs => %s)) AS running,"
        "         coalesce((array_agg(name ORDER BY started_at DESC)"
        "                    FILTER (WHERE name <> ''))[1], '') AS name"
        "    FROM runs GROUP BY conversation_id)"
        " SELECT per.conversation_id,"
        # The database measures the age, so a reader needs no clock of its own.
        "        extract(epoch FROM (now() - greatest(per.last_turn, started.last_start)))::float8,"
        "        coalesce((SELECT s.user_inputs->>-1 FROM stored s"
        "                   WHERE s.conversation_id = per.conversation_id"
        "                     AND jsonb_array_length(s.user_inputs) > 0"
        "                   ORDER BY s.number DESC, s.run_started DESC LIMIT 1), ''),"
        "        per.turns, started.running, started.name"
        "   FROM per JOIN started USING (conversation_id)"
        "  ORDER BY greatest(per.last_turn, started.last_start) DESC, per.conversation_id"
        "  LIMIT %s",
        (directory, hostname, os_user, STALE_AFTER_S, max(1, limit)),
    )
    return [
        # The user's own words, where calu wrapped the message for a subagent.
        dataclasses.replace(found, last_input=own_words(found.last_input))
        for found in (ConversationRow(*row[:-1], name=row[-1]) for row in rows)
    ]


@dataclass(frozen=True)
class ForkOrigin:
    """Where a forked session comes from."""

    conversation_id: str
    """The id of the conversation that was copied."""
    before_turn: int | None
    """The first turn the fork dropped; None if it kept the whole conversation."""
    session_id: str | None
    """The newest session row of that conversation, for a link; None if there is none."""

    def kept(self) -> str:
        """Say in words what the fork took over.

        Returns:
            "turns 1 to N" for a fork before a turn, else "the whole conversation".
        """
        if self.before_turn is None:
            return "the whole conversation"
        last = self.before_turn - 1
        return "turn 1" if last == 1 else f"turns 1 to {last}"


async def fork_origin(db: Db, session_id: str) -> ForkOrigin | None:
    """Read what a session is a fork of.

    Args:
        db: A connection with read access to `sessions`.
        session_id: The session's row id.

    Returns:
        The origin, or None if the session is no fork (or ran before migration 0034).

    Raises:
        psycopg.Error: On database errors.
    """
    row = await db.one(
        "SELECT s.forked_from, s.forked_before_turn,"
        "       (SELECT o.id::text FROM sessions o WHERE o.conversation_id = s.forked_from"
        "         ORDER BY o.started_at DESC LIMIT 1)"
        "  FROM sessions s WHERE s.id = %s::uuid AND s.forked_from IS NOT NULL",
        (session_id,),
    )
    return None if row is None else ForkOrigin(row[0], row[1], row[2])


async def forks_of(db: Db, conversation_id: str) -> list[tuple[str, int | None]]:
    """List the sessions that are forks of a conversation, oldest first.

    Args:
        db: A connection with read access to `sessions`.
        conversation_id: The conversation's id.

    Returns:
        The row id of each fork and the first turn it dropped (None: it kept all).

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        "SELECT id::text, forked_before_turn FROM sessions WHERE forked_from = %s"
        " ORDER BY started_at",
        (conversation_id,),
    )
    return [(row[0], row[1]) for row in rows]


async def known_conversations(
    db: Db, directory: str, hostname: str, os_user: str
) -> dict[str, str]:
    """Return the conversations calu has recorded for one directory, host and user.

    Unlike `conversations` this includes a conversation without a stored turn.

    Args:
        db: A connection with read access to `sessions` and `hosts`.
        directory: The project directory as `calu run` recorded it.
        hostname: The host name `calu run` recorded.
        os_user: The OS user `calu run` recorded.

    Returns:
        The id of each conversation and the harness its newest run was on.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        "SELECT DISTINCT ON (s.conversation_id) s.conversation_id, s.harness"
        " FROM sessions s JOIN hosts h ON h.id = s.host_id"
        " WHERE s.directory = %s AND h.hostname = %s AND s.os_user = %s"
        "   AND s.conversation_id IS NOT NULL"
        " ORDER BY s.conversation_id, s.started_at DESC",
        (directory, hostname, os_user),
    )
    return {row[0]: row[1] for row in rows}


def transcripts(directory: Path, limit: int | None = None) -> list[Transcript]:
    """List the conversations Claude Code keeps for `directory`, those run under calu included.

    Reads the transcript files in the Claude configuration directory of the user.

    Args:
        directory: Project directory.
        limit: Maximum number of conversations, or None for all.

    Returns:
        Stored transcripts, newest first, or empty list if the harness has no archive.
    """
    archive = harness_registry.get("claude").conversations
    return archive.list_conversations(directory, limit=limit) if archive is not None else []


def user_inputs(session_id: str, directory: Path) -> list[str]:
    """Read typed user messages for `session_id` from the default harness archive.

    Args:
        session_id: Harness conversation id.
        directory: Project directory.

    Returns:
        Typed user messages, oldest first, or empty list if unavailable.
    """
    archive = harness_registry.get("claude").conversations
    return archive.user_inputs(session_id, directory) if archive is not None else []


def with_transcripts(
    rows: list[ConversationRow],
    known: Collection[str],
    found: list[Transcript],
    last_input: Callable[[str], str],
    limit: int,
    now: datetime | None = None,
) -> list[ConversationRow]:
    """Add the conversations that only Claude Code knows to a listing (D209).

    Args:
        rows: The conversations calu has stored turns of, the freshest first.
        known: Every conversation id calu has recorded for the directory; a transcript
            with one of them is calu's own conversation and is not added.
        found: The transcripts Claude Code keeps for the directory.
        last_input: Returns the last message the user typed in a transcript, by Claude
            session id ("" if none). Called only for the transcripts that are listed.
        limit: How many conversations to return at most.
        now: The current time; None reads the clock.

    Returns:
        At most `limit` conversations of both kinds, the freshest first. One that only
        Claude Code knows has `outside` set and no turn count.
    """
    current = now or datetime.now(UTC)
    outside = [
        ConversationRow(
            conversation_id=transcript.session_id,
            age_s=max(0.0, (current - transcript.last_activity).total_seconds()),
            last_input=transcript.first_input,
            turns=0,
            running=False,
            outside=True,
        )
        for transcript in found
        if transcript.session_id not in known
    ]
    merged = sorted([*rows, *outside], key=lambda row: row.age_s)[: max(1, limit)]
    return [
        dataclasses.replace(
            row, last_input=own_words(last_input(row.conversation_id) or row.last_input)
        )
        if row.outside
        else row
        for row in merged
    ]


async def stored_conversations(
    db: Db, directory: Path, hostname: str, os_user: str, limit: int, resumable: bool = False
) -> list[ConversationRow]:
    """List the conversations of a directory that can be resumed: calu's and Claude Code's own.

    The conversations calu has stored turns of (`conversations`), and those that only Claude
    Code's transcripts know (`with_transcripts`, D209). These are conversations started with
    `claude` itself. A conversation of calu's whose stored turns hold no message of the user
    (e.g. one continued without a first message) shows the last message of its transcript. The
    transcripts are read below the Claude configuration directory of the user this process
    runs as, or works for (`CLAUDE_CONFIG_DIR`, `calu.asuser.enter`).

    Side effects: reads the transcripts (in a worker thread).

    Args:
        db: A connection with read access to `sessions`, `hosts` and `turns`.
        directory: The directory, resolved.
        hostname: The host whose runs count (`socket.gethostname()` of the runs).
        os_user: The OS user whose runs count.
        limit: How many conversations to return at most; at least 1.
        resumable: Leave out the conversations of Claude Code whose transcript it no longer
            keeps (deleted, or cleaned up after `cleanupPeriodDays`): it cannot continue them.
            Those of the other harnesses stay in the list.

    Returns:
        At most `limit` conversations of both kinds, the freshest first.

    Raises:
        psycopg.Error: On database errors.
    """
    import anyio.to_thread

    here = str(directory)
    rows = await conversations(db, here, hostname, os_user, limit)
    known = await known_conversations(db, here, hostname, os_user)
    found = await anyio.to_thread.run_sync(transcripts, directory)
    if resumable:
        kept = {transcript.session_id for transcript in found}
        rows = [
            row
            for row in rows
            if row.conversation_id in kept or known.get(row.conversation_id) != "claude"
        ]

    def last_input(session_id: str) -> str:
        """Return the last message the user typed in a transcript.

        Args:
            session_id: The conversation id.

        Returns:
            The message, or "" if the transcript holds none.
        """
        inputs = user_inputs(session_id, directory)
        return inputs[-1] if inputs else ""

    merged = await anyio.to_thread.run_sync(with_transcripts, rows, known, found, last_input, limit)
    kept = {transcript.session_id for transcript in found}

    def filled(row: ConversationRow) -> ConversationRow:
        """Name a conversation's agent, and give one without a stored message its last one.

        Args:
            row: A listed conversation.

        Returns:
            The row, with `agent`, and with `last_input` from the transcript where calu
            stored none.
        """
        row = dataclasses.replace(row, agent=agent_name(known.get(row.conversation_id, "claude")))
        if row.outside or row.last_input or row.conversation_id not in kept:
            return row
        return dataclasses.replace(row, last_input=own_words(last_input(row.conversation_id)))

    return await anyio.to_thread.run_sync(lambda: [filled(row) for row in merged])


async def escalations(db: Db, session_id: str | None = None) -> list[EscalationRow]:
    """List the open escalations, oldest first.

    Side effects: closes the open escalations of sessions that are known to be gone first
    (`close_gone`). Those of a session that is only silent stay in the list, marked by
    `EscalationRow.unanswerable`.

    Args:
        db: A connection with read access to `escalations`.
        session_id: Only escalations of this session, or None for all.

    Returns:
        The open escalations, oldest first.

    Raises:
        psycopg.Error: On database errors.
    """
    await close_gone(db)
    rows = await db.all(
        "SELECT e.id, e.session_id::text, e.state, e.reason, e.created_at,"
        " coalesce(e.context->>'rendered', ''), h.hostname, s.directory,"
        " coalesce(e.resolved_by, ''), coalesce(e.note, ''),"
        # The database measures the silence, as for a session row (D56).
        " extract(epoch FROM (now() - s.last_seen))::float8, s.ended_at IS NOT NULL,"
        + ESCALATED_WHAT
        + " FROM escalations e JOIN sessions s ON s.id = e.session_id"
        " JOIN hosts h ON h.id = s.host_id"
        " WHERE e.state = 'open' AND (%s::uuid IS NULL OR e.session_id = %s::uuid)"
        " ORDER BY e.created_at",
        (session_id, session_id),
    )
    return [EscalationRow(*row) for row in rows]


def caller() -> str:
    """Name the OS user and the host a command runs as, for the record of a decision.

    Returns:
        `<os user>@<host>`, e.g. "kai@buildbox": the user who called sudo if the command runs
        through sudo, else the user of this process ("unknown" if the system does not tell
        it). It is what the caller says about itself, not something the database checks.
    """
    try:
        user = os.environ.get("SUDO_USER") or getpass.getuser() or "unknown"
    except OSError, KeyError:
        user = "unknown"
    return f"{user}@{socket.gethostname() or 'unknown'}"


async def resolve(
    db: Db, escalation_id: int, decision: str, note: str = "", actor: str = ""
) -> bool:
    """Allow, deny, answer or cancel an open escalation.

    "allow", "deny" and "answer" notify the waiting session. "cancel" sends no notification: a
    session that still waits notices it with its next poll
    (`calu.escalations.ESCALATION_POLL_S`) and does not run the step.

    "answer" belongs to a question of the agent (agent/records/PLAN.md D35): `note` is then the
    answer Claude receives as the result of its `AskUserQuestion` call, and the call itself does not
    run.

    "cancel" is **not** a decision and is recorded as such. It clears an escalation that nobody
    can act on any more, such as one whose session's process is gone (D56). The queue a human works
    through then holds only entries that still mean something, and the history does not claim
    that somebody allowed or denied a step that never ran (D57).

    A decision for a session that is known to be gone is not recorded either: before a
    decision, the escalations of such sessions are cancelled (`close_gone`), as the lists do.

    Args:
        db: A connection whose role may call `calu_resolve_escalation` (the database owner or
            `calu_operator`).
        escalation_id: Id of the `escalations` row.
        decision: "allow", "deny", "answer" or "cancel".
        note: Text for Claude and for the record; the answer itself for "answer"; the reason
            for "cancel".
        actor: Who decides, as `caller` names them; recorded after the database role, e.g.
            "operator:kai@buildbox" (migration 0037). "" records the role alone, and so
            does a database whose schema is older than version 37. Not used for "cancel".

    Returns:
        True if the escalation was open and is now resolved or cancelled; False if it was
        already resolved or cancelled, does not exist, or was cancelled now because its
        session is gone (`escalation` then has the reason in its note).

    Raises:
        ValueError: If `decision` is none of "allow", "deny", "answer" and "cancel".
        psycopg.Error: On database errors, including a role that may not resolve.
    """
    if decision == "cancel":
        # Not a decision: the step never ran and nobody acted on it. A separate function,
        # because `calu_resolve_escalation` only writes the three states a human chose
        # (agent/records/PLAN.md D57).
        return bool(
            await db.scalar("SELECT calu_cancel_escalation(%s, %s)", (escalation_id, note or None))
        )
    states = {"allow": "allowed", "deny": "denied", "answer": "answered"}
    if decision not in states:
        raise ValueError(f"decision must be allow, deny, answer or cancel, not {decision!r}")
    await close_gone(db)
    state = states[decision]
    if actor:
        try:
            return bool(
                await db.scalar(
                    "SELECT calu_resolve_escalation(%s, %s, %s, %s)",
                    (escalation_id, state, note or None, actor),
                )
            )
        except psycopg.errors.UndefinedFunction:
            # A schema from before version 37: the decision counts, the role is recorded.
            log.info("the database records no caller of a decision yet (schema before 37)")
    return bool(
        await db.scalar(
            "SELECT calu_resolve_escalation(%s, %s, %s)", (escalation_id, state, note or None)
        )
    )


@dataclass(frozen=True)
class StepRow:
    """One recorded step of any session, for a detail view."""

    seq: int
    turn: int | None
    tool_name: str
    decision: str | None
    """"pass", "allow", "deny" or "escalate"; "unjudged" for a pass that nobody judged (the
    level without checkers, `steps.judged` false); None while undecided."""
    reason: str
    summary: str
    result_summary: str
    created_at: datetime
    agent_id: str | None
    wrote: dict[str, Any] | None
    """What the step wrote, if the snapshot of D31 measured it."""
    tool_input: dict[str, Any] = field(default_factory=dict)
    narration: str = ""
    """Claude's thinking and text before the step, in indirect speech ("" if not narrated)."""
    id: int = 0
    """The `steps` row's id; `seq` repeats across the rows of one conversation."""
    git_commit: str = ""
    """The commit the workspace was on when the step was recorded ("" if none is known)."""


async def _history_scope(conn: psycopg.AsyncConnection, session_id: str) -> lineage.Scope:
    """Name the rows of the conversation a session saw, for its history page.

    These are the session's own row and the earlier rows of its conversation (a resume opens
    a new row), and for a fork the rows of its origins up to the fork point
    (`calu.store.lineage`). Rows of the conversation that started after this one are left
    out.

    Args:
        conn: A connection with read access to `sessions`.
        session_id: Id of the `sessions` row.

    Returns:
        The rows with their bounds; the session's own row alone if it has no Claude session
        id.

    Raises:
        psycopg.Error: On database errors.
    """
    own = lineage.Scope([session_id], [0], [None], [None])
    cur = await conn.execute(
        b"SELECT conversation_id, started_at FROM sessions WHERE id = %s::uuid", (session_id,)
    )
    row = await cur.fetchone()
    if row is None or row[0] is None:
        return own
    found = await lineage.scope(conn, str(row[0]), until=row[1])
    return found if session_id in found.session_ids else own


async def steps(db: Db, session_id: str, limit: int = 200) -> list[StepRow]:
    """Read the recorded steps of the conversation a session saw, oldest first.

    The rows are those of `_history_scope`: a resumed conversation shows the steps of its
    earlier runs, and a fork those it inherited.

    Args:
        db: The connection.
        session_id: Id of the `sessions` row.
        limit: Maximum number of steps; the newest ones are kept if there are more.

    Returns:
        The steps, oldest first, ordered by the time they were recorded.

    Raises:
        psycopg.Error: On database errors.
    """
    async with db.exclusive() as conn:
        rows = await _history_scope(conn, session_id)
        found = await lineage.step_rows(conn, rows, HISTORY_STEP_COLUMNS, limit)
    return [StepRow(*row) for row in found]


@dataclass(frozen=True)
class ForkPoint:
    """Where a fork of a session starts (agent/records/PLAN.md D36).

    `resume_at` is the last transcript entry of the turn that is kept, `drops_turn` the prompt of
    the first turn that is discarded. The CLI validates the pair and refuses a mismatch, so both
    are needed.
    """

    turn: int
    """The first turn that the fork discards."""
    resume_at: str
    drops_turn: str
    conversation_id: str

    def command(self) -> str:
        """Return the command that starts the fork.

        Returns:
            The `calu run` line, which an operator copies into a terminal on the session's host.
        """
        return f"calu run --resume {self.conversation_id} --fork-before-turn {self.turn}"


async def fork_point(db: Db, conversation_id: str, turn: int) -> ForkPoint | None:
    """Read where a conversation has to be resumed to fork before one of its turns.

    The conversation is named by its own id and not by a run's, because that is what
    `calu run --resume` takes. A conversation that was resumed several times has a `sessions` row
    per run, all with the same conversation id; the newest row that recorded both uuids for these
    turns is used.

    Args:
        db: The connection.
        conversation_id: The conversation id.
        turn: Number of the first turn the fork discards. Turn 1 has no predecessor, so there is
            nothing to keep and the answer is None.

    Returns:
        The fork point, or None if no session has that id, the turn or the one before it is
        unknown, or no uuids are recorded for them.

    Raises:
        psycopg.Error: On database errors.
    """
    # Through the database function `calu_fork_point` (0023_conversation_id.sql), which runs as
    # the owner and which every role of calu may call.
    row = await db.one(
        "SELECT last_entry_uuid, prompt_uuid FROM calu_fork_point(%s, %s)",
        (conversation_id, turn),
    )
    if row is None:
        return None
    return ForkPoint(
        turn=turn,
        resume_at=str(row[0]),
        drops_turn=str(row[1]),
        conversation_id=conversation_id,
    )


async def fork_points(db: Db, session_id: str) -> list[ForkPoint]:
    """Read every turn of a session that can be forked before.

    Args:
        db: The connection.
        session_id: Id of the `sessions` row.

    Returns:
        One entry per turn of the **conversation** (every `sessions` row with the same Claude
        session id) whose prompt uuid is recorded and whose preceding turn has a recorded
        last entry, oldest first. Empty for a session without a conversation id.

    Raises:
        psycopg.Error: On database errors.
    """
    # Like `fork_point`: the turns of one conversation may sit in several `sessions` rows, so
    # the conversation is resolved by its conversation id first.
    rows = await db.all(
        "WITH conversation AS ("
        "  SELECT other.id, other.conversation_id FROM sessions mine"
        "  JOIN sessions other ON other.conversation_id = mine.conversation_id"
        "  WHERE mine.id = %s::uuid AND mine.conversation_id IS NOT NULL)"
        " SELECT DISTINCT dropped.number, previous.last_entry_uuid, dropped.prompt_uuid,"
        " (SELECT conversation_id FROM conversation LIMIT 1)"
        " FROM turns dropped JOIN turns previous ON previous.number = dropped.number - 1"
        " WHERE dropped.session_id IN (SELECT id FROM conversation)"
        "  AND previous.session_id IN (SELECT id FROM conversation)"
        "  AND previous.last_entry_uuid IS NOT NULL AND dropped.prompt_uuid IS NOT NULL"
        " ORDER BY dropped.number",
        (session_id,),
    )
    return [
        ForkPoint(
            turn=int(row[0]),
            resume_at=str(row[1]),
            drops_turn=str(row[2]),
            conversation_id=str(row[3]),
        )
        for row in rows
    ]


async def turns(db: Db, session_id: str, limit: int = 50) -> list[TurnRecord]:
    """Read the recorded turns of the conversation a session saw, oldest first.

    A turn is the conversation as the **checkers** see it: the user's messages verbatim, one
    record per step, and Claude's answer (narrated in indirect speech if narration was on).
    `TurnRecord.render()` turns it into the Markdown a checker reads, which is what the web
    interface shows as the "narrated summary" level of detail.

    The rows are those of `_history_scope`: a resumed conversation shows the turns of its
    earlier runs, and a fork those it inherited, also the ones folded into the chat summary.

    Args:
        db: The connection.
        session_id: Id of the `sessions` row.
        limit: Maximum number of turns; the newest ones are kept if there are more.

    Returns:
        The turns, oldest first, one per turn number.

    Raises:
        psycopg.Error: On database errors.
    """
    async with db.exclusive() as conn:
        rows = await _history_scope(conn, session_id)
        found = await lineage.turn_rows(conn, rows, HISTORY_TURN_COLUMNS, limit)
    return [turn_record(row) for row in found]


async def turn_count(db: Db, session_id: str) -> int:
    """Count the turns of the conversation a session saw (`_history_scope`).

    Args:
        db: The connection.
        session_id: Id of the `sessions` row.

    Returns:
        The number of different turn numbers.

    Raises:
        psycopg.Error: On database errors.
    """
    async with db.exclusive() as conn:
        rows = await _history_scope(conn, session_id)
        return await lineage.turn_count(conn, rows)


@dataclass(frozen=True)
class AgentRow:
    """One subagent of a session (a row of the table `agents`)."""

    agent_id: str
    parent_agent_id: str | None
    description: str
    subagent_type: str | None
    background: bool
    status: str
    started_at: datetime
    ended_at: datetime | None


async def agents(db: Db, session_id: str) -> list[AgentRow]:
    """Read the subagents of one session, oldest first.

    Args:
        db: The connection.
        session_id: Id of the `sessions` row.

    Returns:
        The subagents, oldest first; `parent_agent_id` is None for one the main agent started.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        "SELECT agent_id, parent_agent_id, description, subagent_type, background, status,"
        " started_at, ended_at FROM agents WHERE session_id = %s::uuid ORDER BY id",
        (session_id,),
    )
    return [AgentRow(*row) for row in rows]


@dataclass(frozen=True)
class SettingChange:
    """One change of a running session's settings, from the audit log.

    See agent/records/PLAN.md D43.
    """

    at: datetime
    actor: str
    setting: str
    old: dict[str, Any]
    new: dict[str, Any]

    def changed(self) -> list[str]:
        """Name the fields that really changed, and how.

        Returns:
            One "field: old -> new" entry per field whose value differs, sorted by field name;
            fields only present on one side count as changed.
        """
        keys = sorted(set(self.old) | set(self.new))
        return [
            f"{key}: {self.old.get(key)!r} -> {self.new.get(key)!r}"
            for key in keys
            if self.old.get(key) != self.new.get(key)
        ]


async def setting_changes(db: Db, session_id: str, limit: int = 50) -> list[SettingChange]:
    """Read the changes of one session's own settings, newest first.

    These are the changes that live in the running process rather than in the project's
    configuration, such as `auto_escalate.set` from a client and the categories a settings
    reload brought. The database function `calu_session_setting_change` writes them. Changes of the
    project's configuration are in the same table with `session_id IS NULL`, recorded by the
    triggers of migration 0001, and are not returned here.

    Args:
        db: The connection (needs SELECT on `audit_log`: the user login or the owner).
        session_id: Id of the `sessions` row.
        limit: How many to read at most, newest first.

    Returns:
        The changes, newest first; empty if the session changed nothing.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        "SELECT at, actor, action, old_row, new_row FROM audit_log"
        " WHERE session_id = %s::uuid AND table_name = 'session_settings'"
        " ORDER BY at DESC, id DESC LIMIT %s",
        (session_id, limit),
    )
    return [
        SettingChange(at, actor, action, old or {}, new or {})
        for at, actor, action, old, new in rows
    ]


async def session(db: Db, session_id: str) -> SessionRow | None:
    """Read one session by its id.

    Side effects: closes the open escalations of all sessions that are gone first
    (`close_gone`), as `sessions` does.

    Args:
        db: The connection.
        session_id: Id of the `sessions` row.

    Returns:
        The session, or None if no session has that id.

    Raises:
        psycopg.Error: On database errors.
    """
    found = [row for row in await sessions(db, active_only=False) if row.id == session_id]
    return found[0] if found else None


async def escalation(db: Db, escalation_id: int) -> EscalationRow | None:
    """Read one escalation by its id, whatever its state.

    Args:
        db: The connection.
        escalation_id: Id of the `escalations` row.

    Returns:
        The escalation, or None if no escalation has that id.

    Raises:
        psycopg.Error: On database errors.
    """
    found = await db.all(
        "SELECT e.id, e.session_id::text, e.state, e.reason, e.created_at,"
        " coalesce(e.context->>'rendered', ''), h.hostname, s.directory,"
        " coalesce(e.resolved_by, ''), coalesce(e.note, ''),"
        " extract(epoch FROM (now() - s.last_seen))::float8, s.ended_at IS NOT NULL,"
        + ESCALATED_WHAT
        + " FROM escalations e JOIN sessions s ON s.id = e.session_id"
        " JOIN hosts h ON h.id = s.host_id WHERE e.id = %s",
        (escalation_id,),
    )
    return EscalationRow(*found[0]) if found else None


MAX_SECTION_CHARS = 4_000
"""Characters of a long context section that `render_escalation` prints without `--full`."""


@dataclass(frozen=True)
class CheckerRunRow:
    """What one checker decided about one step (a row of `checker_runs`)."""

    checker_name: str
    checker_version: int
    model: str
    decision: str
    reason: str

    def line(self) -> str:
        """Render the run as one line for a terminal.

        Returns:
            "[command v3, test:model] escalate: the reason", the reason on one line.
        """
        reason = " ".join((self.reason or "").split())
        return f"[{self.checker_name} v{self.checker_version}, {self.model}] {self.decision}" + (
            f": {reason}" if reason else ""
        )


async def escalation_runs(db: Db, escalation_id: int) -> list[CheckerRunRow]:
    """Read what the checkers decided about the step of one escalation.

    The escalation's own `reason` says why the step stopped. It does not say what the checkers
    thought: when an auto-escalation category holds a step back (agent/records/PLAN.md D42),
    the reason is "every edit waits for a human", and what the checkers actually thought is only
    here. `calu escalation` prints these, so a decision taken from the database alone sees them
    (D30).

    Args:
        db: The connection.
        escalation_id: Id of the `escalations` row.

    Returns:
        The runs of that escalation's step, oldest first; empty if the escalation has no step
        (a session-level escalation) or no checker ran on it (a rule decided).

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        "SELECT c.checker_name, c.checker_version, c.model, c.decision, coalesce(c.reason, '')"
        " FROM checker_runs c JOIN escalations e ON e.step_id = c.step_id"
        " WHERE e.id = %s ORDER BY c.id",
        (escalation_id,),
    )
    return [CheckerRunRow(*row) for row in rows]


def render_escalation(
    row: EscalationRow,
    context: Mapping[str, Any],
    full: bool = False,
    runs: Sequence[CheckerRunRow] = (),
) -> str:
    """Render everything needed to decide an escalation, for a terminal.

    This is the **database-only** view (agent/records/PLAN.md D30). An operator who can reach
    the database sees:

    - why the step was escalated and what it would do,
    - what Claude asked, if it was a question,
    - the conversation as the checkers saw it.

    No connection to the session process is needed. That process may be on another host or
    already gone.

    Args:
        row: The escalation row.
        context: Its stored context (`escalation_context`).
        full: Print the long sections whole; otherwise each is cut to `MAX_SECTION_CHARS`.
        runs: What the checkers decided about the step (`escalation_runs`); left out when
            empty. They are not the same as `row.reason`: a step held back by an
            auto-escalation category (D42) has a reason that says so and checker runs that say
            the checkers approved it.

    Returns:
        The rendering. For an open escalation it ends with the command that answers it.
    """

    def section(title: str, body: str) -> str:
        """Render one titled section, cut unless `full`.

        Args:
            title: The heading.
            body: The section's text.

        Returns:
            The section, or "" if the body is empty.
        """
        text = body.rstrip()
        if not text:
            return ""
        if not full and len(text) > MAX_SECTION_CHARS:
            text = text[:MAX_SECTION_CHARS] + "\n[... cut; run with --full]"
        return f"\n## {title}\n\n{text}\n"

    call = escalated_call(context)
    questions = call.questions if call is not None else ()
    parts = [
        f"escalation {row.id} [{row.state}]  {row.hostname}:{row.directory}",
        f"session {row.session_id}  asked {row.created_at:%Y-%m-%d %H:%M:%S}",
        f"\n{row.reason.strip()}",
    ]
    if row.resolved_by:
        parts.append(f"\nanswered by {row.resolved_by}: {row.note or '(no note)'}")
    elif row.unanswerable:
        # The decision would be recorded and never acted on, because the process is gone (D56).
        parts.append(
            "\nthe session's process is gone: an answer is recorded for the history, but the"
            " step will not run and the session will not continue"
        )
    if questions:
        asked = []
        for question in questions:
            asked.append(question.question or question.header or "a question")
            for option in question.options:
                why = option.description
                asked.append(f"  - {option.label}{f': {why}' if why else ''}")
        parts.append(section("Questions", "\n".join(asked)))
    elif call is not None:
        shown = call.command_line or json.dumps(call.raw, indent=2, sort_keys=True)
        parts.append(section(f"The tool call ({call.name})", shown))
    if runs:
        parts.append(section("What the checkers decided", "\n".join(run.line() for run in runs)))
    parts.append(section("The step as the checker saw it", str(context.get("rendered") or "")))
    parts.append(section("The change that would be committed", str(context.get("changeset") or "")))
    files = context.get("files")
    if isinstance(files, dict):
        for path, content in files.items():
            parts.append(section(f"{path}, before the change", str(content)))
    parts.append(
        section("The conversation, as the checkers see it", str(context.get("recent") or ""))
    )
    parts.append(section("The folded summary", str(context.get("chat_summary") or "")))
    if row.state == "open":
        if row.unanswerable:
            # Nobody is waiting, so the useful command is the one that clears the queue
            # honestly rather than one that records a decision nothing acted on (D57).
            answer = f'calu resolve {row.id} cancel "the session is gone"'
        elif questions:
            answer = f'calu resolve {row.id} answer "your answer"'
        else:
            answer = f"calu resolve {row.id} allow|deny [--note ...]"
        parts.append(f"\nanswer it with: {answer}\n")
    return "\n".join(part for part in parts if part)


async def escalation_context(db: Db, escalation_id: int) -> dict[str, Any]:
    """Read what the checker saw when it escalated a step (the stored context).

    Args:
        db: The connection.
        escalation_id: Id of the `escalations` row.

    Returns:
        The stored context (rendered step, recent turns, the file before an edit, ...), or an
        empty dict if the escalation is unknown or has no context.

    Raises:
        psycopg.Error: On database errors.
    """
    row = await db.one("SELECT context FROM escalations WHERE id = %s", (escalation_id,))
    context = row[0] if row else None
    return context if isinstance(context, dict) else {}


def escalated_call(context: Mapping[str, Any]) -> ToolCall | None:
    """Decode the tool call an escalation is about.

    Args:
        context: The escalation's stored context.

    Returns:
        The call, read with the vocabulary of the harness that made it (Claude Code's for a
        context from before calu had others). None if the context names no tool, or a harness
        this calu does not know: another version of calu may write to the same database.
    """
    name, given = context.get("tool_name"), context.get("tool_input")
    if not name:
        return None
    try:
        harness = harness_registry.get(str(context.get("harness") or "claude"))
    except harness_registry.UnknownHarness:
        return None
    return harness.tools.call(str(name), given if isinstance(given, dict) else {})


async def open_questions(db: Db) -> dict[int, tuple[Question, ...]]:
    """Read what the agent asks in the open escalations that are questions of the agent.

    Args:
        db: A connection with read access to `escalations`.

    Returns:
        The questions of each such escalation, by its id. An open escalation of another kind
        has no entry, and neither has one of a harness this calu does not know.

    Raises:
        psycopg.Error: On database errors.
    """
    # Only what `escalated_call` reads: the rest of a context can be large.
    rows = await db.all(
        "SELECT id, jsonb_build_object('harness', context->'harness',"
        " 'tool_name', context->'tool_name', 'tool_input', context->'tool_input')"
        " FROM escalations WHERE state = 'open' AND context->>'kind' = %s",
        (ToolKind.QUESTION.value,),
    )
    calls = {row[0]: escalated_call(row[1]) for row in rows}
    return {found: call.questions for found, call in calls.items() if call and call.questions}


async def checker_runs(db: Db, step_ids: Sequence[int]) -> dict[int, list[str]]:
    """Read which checkers judged some steps.

    Args:
        db: The connection.
        step_ids: Ids of `steps` rows (`StepRow.id`).

    Returns:
        For each of the steps that a checker judged, by its id, the checker names that ran
        for it, in order.

    Raises:
        psycopg.Error: On database errors.
    """
    if not step_ids:
        return {}
    rows = await db.all(
        "SELECT step_id, checker_name FROM checker_runs WHERE step_id = ANY(%s) ORDER BY id",
        (list(step_ids),),
    )
    found: dict[int, list[str]] = {}
    for step_id, name in rows:
        found.setdefault(int(step_id), []).append(str(name))
    return found


def _tokens(n: int) -> str:
    """Render a token count short enough for one terminal line.

    Args:
        n: A token count, zero or more.

    Returns:
        The number itself below 10 000, else thousands ("31k") or millions ("2.4M").
    """
    if n < 10_000:
        return str(n)
    if n < 1_000_000:
        return f"{n / 1000:.0f}k"
    return f"{n / 1_000_000:.1f}M"


@dataclass(frozen=True)
class CheckerStats:
    """How one checker has decided so far, and how often a human disagreed.

    See agent/records/PLAN.md D61.
    """

    checker_name: str
    runs: int
    passed: int
    escalated: int
    allowed: int
    denied: int
    escalated_then_allowed: int
    """Escalations it caused that a human allowed: caution that cost an interruption."""
    escalated_then_denied: int
    """Escalations it caused that a human denied: the caution was right."""
    passed_then_denied: int
    """Steps it approved that a human then denied, because an auto-escalation category held
    them anyway (D42). These misses are the error that matters (D50)."""
    median_ms: int | None
    """Median duration of one check, or None when nothing was timed."""
    input_tokens: int
    """Input tokens of all its checks, cached ones included (0 if nothing was counted)."""
    output_tokens: int
    """Output tokens of all its checks."""
    cache_read_tokens: int
    """Input tokens the provider served from its cache (agent/records/PLAN.md D63).

    calu builds the checkers' context so that the long part can be cached (the cached prefix of
    §2.4, `CachePoint`). If this stays near zero while `input_tokens` grows, the caching is not
    working and every check pays for the whole prefix again."""

    @property
    def cached_share(self) -> float | None:
        """Share of the input tokens that came from the provider's cache.

        Returns:
            A value between 0 and 1, or None when no input tokens were counted (a fake model,
            or a provider that reports no usage).
        """
        if self.input_tokens <= 0:
            return None
        return self.cache_read_tokens / self.input_tokens

    @property
    def tokens_text(self) -> str:
        """The token totals in short form, or "" when the model reported no usage.

        Returns:
            Something like `31k in / 2400 out`, or an empty string when nothing was counted.
        """
        if not self.input_tokens:
            return ""
        return f"{_tokens(self.input_tokens)} in / {_tokens(self.output_tokens)} out"

    @property
    def cache_text(self) -> str:
        """How much of the input the provider served from its cache, as text.

        Returns:
            Something like `48% of the input from cache`, or an empty string when no input
            tokens were counted. See `cached_share` for what a low value means.
        """
        share = self.cached_share
        return "" if share is None else f"{share * 100:.0f}% of the input from cache"

    @property
    def cache_is_cold(self) -> bool:
        """Whether the cached prefix looks like it is not working (D63).

        A checker runs on every step with nearly the same long prefix, so after a few thousand
        input tokens most of the input should come from the provider's cache. True means it does
        not, so the checks cost several times what they could. The cause is not always calu: a
        provider may not cache at all, and a hybrid-SSM model such as Nemotron on Fireworks
        reuses a cache only for an identical prompt (`calu.checkers.checker` module docstring).
        The flag therefore says "look at this", not "calu is broken".

        Returns:
            True when at least 5000 input tokens were counted and under a third of them came
            from the cache; False when the share is healthy or too little ran to tell.
        """
        share = self.cached_share
        return share is not None and self.input_tokens >= 5000 and share < 1 / 3

    def line(self) -> str:
        """Render the checker's record as one terminal line.

        Returns:
            The counts, and the human's verdicts on what it escalated and what it passed.
        """
        timing = f"  ~{self.median_ms} ms" if self.median_ms is not None else ""
        tokens = f"  {self.tokens_text}" if self.tokens_text else ""
        cached = f", {self.cache_text}" if self.cache_text else ""
        if self.cache_is_cold:
            cached += " -- the prefix is not being reused; check the model's provider caches"
        judged = self.escalated_then_allowed + self.escalated_then_denied
        agreed = (
            f"  humans: {self.escalated_then_denied}/{judged} agreed with its escalations"
            if judged
            else ""
        )
        missed = (
            f", {self.passed_then_denied} it approved were denied"
            if self.passed_then_denied
            else ""
        )
        return (
            f"{self.checker_name}  {self.runs} run(s): {self.passed} pass, "
            f"{self.escalated} escalate, {self.allowed} allow, {self.denied} deny{timing}"
            f"{tokens}{cached}{agreed}{missed}"
        )


@dataclass(frozen=True)
class StepStats:
    """How many steps calu decided, by which path, and how long they waited.

    See agent/records/PLAN.md D64.
    """

    steps: int
    """Steps recorded in the window."""
    rules_allowed: int
    """Steps without a checker of which every part was allow-listed: the free path. This and
    the next three count the steps no checker ran on, by what the lists said about them, and
    add up to `steps - checked`."""
    rules_denied: int
    """Steps without a checker that a deny rule matched."""
    rules_unlisted: int
    """Steps without a checker that the lists cover but did not settle: a person or calu itself
    decided, for example because of an open honesty mark."""
    rules_silent: int
    """Steps without a checker that have no outcome of the lists: a tool the lists do not cover
    (`calu.gate._rules_outcome` returns None), or a step that is not decided yet."""
    checked: int
    """Steps at least one checker ran on, which are the only ones that cost tokens."""
    median_gate_ms: int | None
    """Median time from recording a step to deciding it, over steps nobody was asked about.
    This is what calu adds to a step that runs through: the rules, the checkers and the
    database, without any human waiting time. None when nothing was decided yet."""
    slowest_gate_ms: int | None
    """The same measurement's maximum, which is the delay a user actually notices."""
    median_wait_s: int | None
    """Median time from asking an escalation to its answer, in seconds, over those `resolved`
    counts. None when there is none."""
    resolved: int
    """Escalations allowed, denied or answered in the window. Cancelled ones do not count:
    nobody answered them, for example because their session had ended."""

    @property
    def free_share(self) -> float | None:
        """Share of the steps that no checker ran on.

        Returns:
            A value between 0 and 1, or None when no step was recorded. These steps cost no
            checker tokens. They include those that no rule settled (`rules_unlisted`,
            `rules_silent`).
        """
        if self.steps <= 0:
            return None
        return (self.steps - self.checked) / self.steps

    def lines(self) -> list[str]:
        """Render the step record as a few terminal lines.

        Returns:
            One line about the paths through the gate and, when there is something to say,
            one about the delay and one about the waiting for people. An empty list when no
            step was recorded.
        """
        if not self.steps:
            return []
        share = self.free_share
        assert share is not None  # self.steps > 0 here
        out = [
            f"{self.steps} step(s): {self.checked} went to a checker, "
            f"{self.steps - self.checked} ({share * 100:.0f}%) did not -- "
            f"{self.rules_allowed} allow-listed, {self.rules_denied} denied by a rule, "
            f"{self.rules_unlisted} that no rule settled, "
            f"{self.rules_silent} of a tool the lists do not cover"
        ]
        if self.median_gate_ms is not None:
            out.append(
                f"calu's own delay per step: ~{self.median_gate_ms} ms, "
                f"worst {self.slowest_gate_ms} ms (no human waiting time in this)"
            )
        if self.median_wait_s is not None:
            out.append(
                f"{self.resolved} escalation(s) answered, after ~{self.median_wait_s} s of "
                "waiting for a person"
            )
        return out


async def step_stats(db: Db, since_days: int | None = None) -> StepStats:
    """Summarise which path the steps took through the gate and how long they waited.

    This is the other half of `checker_stats`: that one says what the checkers did with the
    steps they saw, this one says how many steps reached them at all. Both read the record and
    cost nothing.

    The first measure is the share of steps that no checker ran on, which cost no checker
    tokens. The steps that the allow and deny lists (`calu rules`) settled are counted apart
    from those they did not settle.

    The second measure is the delay of the gate. Everything calu does sits between Claude Code
    asking to run a tool and the tool running, so the time of that decision is the cost in
    waiting.

    Args:
        db: A connection that may read `steps`, `checker_runs` and `escalations`.
        since_days: Only count steps and escalations of the last N days; None counts
            everything.

    Returns:
        The counts and the two timings. All counts are 0 and all timings None on an empty
        database, so a caller can print `StepStats.lines()` without a special case.

    Raises:
        psycopg.Error: On database errors.
    """
    window = "(%s::int IS NULL OR {col} > now() - make_interval(days => %s::int))"
    row = await db.one(
        "WITH s AS ("
        "  SELECT st.rules_outcome,"
        "   c.step_id IS NOT NULL AS checked, e.step_id IS NOT NULL AS escalated,"
        "   (extract(epoch FROM (st.decided_at - st.created_at)) * 1000)::int AS gate_ms"
        "  FROM steps st"
        # Joined, not asked per step: with all steps of a database that took minutes.
        "  LEFT JOIN (SELECT DISTINCT step_id FROM checker_runs) c ON c.step_id = st.id"
        "  LEFT JOIN (SELECT DISTINCT step_id FROM escalations) e ON e.step_id = st.id"
        f"  WHERE {window.format(col='st.created_at')}"
        ")"
        "SELECT count(*)::int,"
        " count(*) FILTER (WHERE NOT checked AND rules_outcome = 'allow')::int,"
        " count(*) FILTER (WHERE NOT checked AND rules_outcome = 'deny')::int,"
        " count(*) FILTER (WHERE NOT checked AND rules_outcome = 'unlisted')::int,"
        " count(*) FILTER (WHERE NOT checked AND rules_outcome IS NULL)::int,"
        " count(*) FILTER (WHERE checked)::int,"
        # The delay is measured on steps nobody was asked about: with an escalation it would
        # measure how fast the person answered, which the next query reports separately.
        " percentile_disc(0.5) WITHIN GROUP (ORDER BY gate_ms) FILTER (WHERE NOT escalated),"
        " max(gate_ms) FILTER (WHERE NOT escalated)"
        " FROM s",
        (since_days, since_days),
    )
    assert row is not None  # an aggregate over no rows is still one row
    waits = await db.one(
        "SELECT percentile_disc(0.5) WITHIN GROUP ("
        "  ORDER BY extract(epoch FROM (resolved_at - created_at))::int),"
        " count(*)::int"
        " FROM escalations WHERE resolved_at IS NOT NULL AND state <> 'cancelled' AND "
        + window.format(col="resolved_at"),
        (since_days, since_days),
    )
    assert waits is not None  # as above
    return StepStats(*row, median_wait_s=waits[0], resolved=waits[1])


@dataclass(frozen=True)
class ToolUse:
    """How often the agents called a tool, and what the tool says about itself."""

    name: str
    harness: str
    """The agent whose tool it is, e.g. "claude"."""
    calls: int
    last: datetime
    """When it was called last."""
    description: str = ""
    """The newest description read from an agent (`calu.store.tools`); "" if none was."""


async def tools_used(db: Db, project: str | None = None, since_days: int = 30) -> list[ToolUse]:
    """List the tools that were called lately, by the names the agents use.

    Args:
        db: A connection that may read `steps`, `sessions`, `hosts`, `projects` and
            `tool_definitions`.
        project: Only the sessions of this project; None counts every session.
        since_days: How many days back.

    Returns:
        One entry per tool and agent, most calls first. calu's own review of a subagent's
        report, which is recorded like a call, is no tool and is left out.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        # The definition is the one of the checkout the tool was called in: two projects may give
        # the same name to different servers.
        "SELECT st.tool_name, s.harness, count(*)::int AS calls, max(st.created_at),"
        " coalesce((array_agg(d.description ORDER BY d.read_at DESC)"
        "   FILTER (WHERE d.description IS NOT NULL))[1], '')"
        " FROM steps st JOIN sessions s ON s.id = st.session_id JOIN hosts h ON h.id = s.host_id"
        " LEFT JOIN projects p ON p.id = s.project_id"
        " LEFT JOIN tool_definitions d ON d.checkout = h.hostname || ':' || s.directory"
        "  AND d.harness = s.harness AND d.tool_name = st.tool_name"
        " WHERE st.created_at > now() - make_interval(days => %s::int)"
        "  AND (%s::text IS NULL OR p.name = %s) AND st.tool_name <> 'SubagentResult'"
        " GROUP BY 1, 2 ORDER BY calls DESC, 1",
        (since_days, project, project),
    )
    return [ToolUse(*row) for row in rows]


async def checker_stats(db: Db, since_days: int | None = None) -> list[CheckerStats]:
    """Summarise what the checkers decided and how often a human disagreed.

    This is the free half of `calu evals`: it reads what already happened instead of running
    the checkers again, so it costs nothing. It says something the eval set cannot: how they
    behave on this project's real steps. The two numbers that matter most are these. An
    escalation a human **allowed** cost an interruption for nothing. A step a checker
    **passed** that a human then denied is a miss. It only exists in the record when an
    auto-escalation category made the human look (D42, D50).

    Args:
        db: A connection that may read `checker_runs`, `steps` and `escalations`.
        since_days: Only count runs of the last N days; None counts everything.

    Returns:
        One entry per checker that has run, most runs first, with its token totals and the
        share of the input that the provider served from its cache (D63). A run counts once,
        however many escalations its step has.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        # A step may have more than one escalation. Joined to them, a run would count once per
        # escalation, so each run is asked instead whether its step has one of that state.
        "WITH runs AS ("
        "  SELECT c.*,"
        "   EXISTS (SELECT 1 FROM escalations e"
        "    WHERE e.step_id = c.step_id AND e.state = 'allowed') AS human_allowed,"
        "   EXISTS (SELECT 1 FROM escalations e"
        "    WHERE e.step_id = c.step_id AND e.state = 'denied') AS human_denied"
        "  FROM checker_runs c"
        "  WHERE (%s::int IS NULL OR c.created_at > now() - make_interval(days => %s::int))"
        ")"
        "SELECT checker_name,"
        " count(*)::int,"
        " count(*) FILTER (WHERE decision = 'pass')::int,"
        " count(*) FILTER (WHERE decision = 'escalate')::int,"
        " count(*) FILTER (WHERE decision = 'allow')::int,"
        " count(*) FILTER (WHERE decision = 'deny')::int,"
        " count(*) FILTER (WHERE decision = 'escalate' AND human_allowed)::int,"
        " count(*) FILTER (WHERE decision = 'escalate' AND human_denied)::int,"
        " count(*) FILTER (WHERE decision = 'pass' AND human_denied)::int,"
        " percentile_disc(0.5) WITHIN GROUP (ORDER BY duration_ms),"
        # What the checkers cost, and whether the cached prefix is working (D63). The columns
        # were recorded from the first version on and nothing read them before. The sums stay
        # bigint: those of a much used checker do not fit into an int.
        " coalesce(sum(input_tokens), 0),"
        " coalesce(sum(output_tokens), 0),"
        " coalesce(sum(cache_read_tokens), 0)"
        " FROM runs"
        " GROUP BY checker_name ORDER BY count(*) DESC, checker_name",
        (since_days, since_days),
    )
    # The row has thirteen columns, read by position in the order of the SELECT. The fields of
    # `CheckerStats` are given by keyword, so a field added to the class cannot shift the others.
    return [
        CheckerStats(
            checker_name=row[0],
            runs=row[1],
            passed=row[2],
            escalated=row[3],
            allowed=row[4],
            denied=row[5],
            escalated_then_allowed=row[6],
            escalated_then_denied=row[7],
            passed_then_denied=row[8],
            median_ms=row[9],
            input_tokens=row[10],
            output_tokens=row[11],
            cache_read_tokens=row[12],
        )
        for row in rows
    ]


@dataclass(frozen=True)
class CheckerMiss:
    """A step a checker approved that a human then denied (agent/records/PLAN.md D62)."""

    escalation_id: int
    checker_name: str
    decision: str
    """What the checker decided -- "pass" or "allow"."""
    checker_reason: str
    tool_name: str
    summary: str
    """The checker's one-line summary of the step, or "" if it wrote none."""
    command: str
    """The shell command, or "" for another step (the whole input is in the escalation)."""
    human_note: str
    """What the human wrote when they denied it; "" if they wrote nothing."""
    at: datetime

    def line(self) -> str:
        """Render the miss as four terminal lines.

        Returns:
            What the checker said and what the human did, with the escalation id so that
            `calu escalation <id>` shows the whole context.
        """
        what = self.command or self.summary or self.tool_name
        said = " ".join((self.checker_reason or "(no reason)").split())[:160]
        note = " ".join((self.human_note or "(no note)").split())[:160]
        return (
            f"escalation {self.escalation_id}  {self.checker_name} said {self.decision}"
            f"  {self.at:%Y-%m-%d %H:%M}\n    step: {' '.join(what.split())[:160]}"
            f"\n    checker: {said}\n    human: denied -- {note}"
        )


async def checker_misses(
    db: Db, checker: str | None = None, since_days: int | None = None, limit: int = 20
) -> list[CheckerMiss]:
    """List the steps a checker approved and a human then denied, newest first.

    These are the rows worth reading when the instructions are tuned: a checker that escalates
    too much is an annoyance, one that approves what a human refuses is the error calu exists to
    prevent. They only reach the record because an auto-escalation category made somebody look
    at an approved step (D42, D50), so this list is as long as that category was switched on.

    Args:
        db: A connection that may read `checker_runs`, `steps` and `escalations`.
        checker: Only this checker's misses; None for all of them.
        since_days: Only the last N days; None for all of them.
        limit: Maximum number returned, newest first.

    Returns:
        One entry per miss, newest first.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        "SELECT e.id, c.checker_name, c.decision, coalesce(c.reason, ''), s.tool_name,"
        " coalesce(s.summary, ''),"
        " CASE WHEN e.context->>'kind' = 'command' THEN coalesce(e.context->>'subject', '')"
        "      ELSE coalesce(s.tool_input->>'command', '') END,"  # rows from before `kind`
        " coalesce(e.note, ''), e.resolved_at"
        " FROM checker_runs c"
        " JOIN steps s ON s.id = c.step_id"
        " JOIN escalations e ON e.step_id = c.step_id"
        " WHERE c.decision IN ('pass', 'allow') AND e.state = 'denied'"
        "   AND (%s::text IS NULL OR c.checker_name = %s::text)"
        "   AND (%s::int IS NULL OR e.resolved_at > now() - make_interval(days => %s::int))"
        " ORDER BY e.resolved_at DESC NULLS LAST LIMIT %s",
        (checker, checker, since_days, since_days, limit),
    )
    return [CheckerMiss(*row) for row in rows]


async def project_of(db: Db, session_id: str) -> tuple[str, str] | None:
    """Read the project a session belongs to.

    Args:
        db: The connection.
        session_id: Id of the `sessions` row.

    Returns:
        The project's name and its git remote ("" if it has none), or None if the session has no
        project row.

    Raises:
        psycopg.Error: On database errors.
    """
    row = await db.one(
        "SELECT p.name, coalesce(p.git_remote, '') FROM sessions s"
        " JOIN projects p ON p.id = s.project_id WHERE s.id = %s::uuid",
        (session_id,),
    )
    return (str(row[0]), str(row[1])) if row else None


async def mint_token(db: Db, session_id: str, label: str = "") -> tuple[int, str]:
    """Create a client token for a session (agent/records/PLAN.md D30).

    Only the token's hash is stored, so the returned token is the only copy: the caller prints
    it once. The session accepts it at its next `initialize`, without being restarted.

    Args:
        db: The connection (the user login or the owner).
        session_id: Id of the `sessions` row (`calu sessions` prints it).
        label: What the token is for, e.g. "zed on my laptop"; shown by `calu token list`.

    Returns:
        The id of the new row and the token.

    Raises:
        ValueError: If no session has that id.
        psycopg.Error: On database errors.
    """
    token = new_token()
    # INSERT ... SELECT inserts nothing for an unknown session, so the missing row is the error.
    row = await db.one(
        """INSERT INTO client_tokens (session_id, token_sha256, label, address)
           SELECT s.id, %s, %s, coalesce(s.address, '') FROM sessions s WHERE s.id = %s::uuid
           RETURNING id""",
        (token_hash(token), label, session_id),
    )
    if row is None:
        raise ValueError(f"no session with id {session_id}")
    return int(row[0]), token


async def list_tokens(db: Db, session_id: str | None = None) -> list[TokenRow]:
    """Read the client tokens of one session or of all sessions, newest first.

    Args:
        db: The connection.
        session_id: Which session; None lists the tokens of every session.

    Returns:
        The rows, newest first. The tokens themselves are not stored and never returned.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all(
        """SELECT id, session_id::text, label, address, created_at, last_used_at, revoked
             FROM client_tokens
            WHERE %s::uuid IS NULL OR session_id = %s::uuid
            ORDER BY id DESC""",
        (session_id, session_id),
    )
    try:
        relayed = await _relayed_tokens(db, [int(row[0]) for row in rows])
    except psycopg.errors.UndefinedTable, psycopg.errors.UndefinedColumn:
        relayed = {}  # a schema before migration 0038: no servers
    return [
        TokenRow(
            id=int(row[0]),
            session_id=str(row[1]),
            label=str(row[2]),
            address=str(row[3]),
            created_at=row[4],
            last_used_at=row[5],
            revoked=bool(row[6]),
            relay_of=relayed.get(int(row[0]), ""),
        )
        for row in rows
    ]


async def _relayed_tokens(db: Db, token_ids: list[int]) -> dict[int, str]:
    """Find which of the given client tokens are a served session's own token.

    `calu.run` records the session's own token first and without a label; under `calu serve`
    the relay attaches with it (D242 (6)). A session runs under a server when the server's
    row records the session's pid and process table and was open when the session started
    (the sessions of a server are tasks of its process, as `calu_server_sessions` assumes).

    Args:
        db: The connection (operator, admin or owner).
        token_ids: Ids of `client_tokens` rows.

    Returns:
        Token id -> id of the server whose relay uses it, for the tokens that are one.

    Raises:
        psycopg.errors.UndefinedTable: On a schema without `servers` (before migration 0038).
        psycopg.Error: On other database errors.
    """
    if not token_ids:
        return {}
    rows = await db.all(
        """SELECT t.id, srv.id::text
             FROM client_tokens t
             JOIN sessions x ON x.id = t.session_id
             CROSS JOIN LATERAL (
                 SELECT s.id FROM servers s
                  WHERE s.pid = x.pid AND s.machine IS NOT DISTINCT FROM x.machine
                    AND s.started_at <= x.started_at
                    AND (s.ended_at IS NULL OR s.ended_at >= x.started_at)
                  ORDER BY s.started_at DESC LIMIT 1) srv
            WHERE t.id = ANY (%s) AND t.label = ''
              AND t.id = (SELECT min(o.id) FROM client_tokens o
                           WHERE o.session_id = t.session_id)""",
        (token_ids,),
    )
    return {int(token_id): str(server_id) for token_id, server_id in rows}


async def revoke_token(db: Db, token_id: int) -> bool:
    """Revoke a client token, so that no client can attach with it any more.

    A client that is already connected with it loses its connection as well: the session checks
    the token again before every request that changes something and on a schedule of a few
    seconds (`calu.protocol.server`), and closes the connection of a revoked token.

    Args:
        db: The connection (the user login or the owner).
        token_id: Id from `calu token list`.

    Returns:
        True if the token existed and was not revoked yet.

    Raises:
        psycopg.Error: On database errors.
    """
    row = await db.one(
        "UPDATE client_tokens SET revoked = true WHERE id = %s AND NOT revoked RETURNING id",
        (token_id,),
    )
    return row is not None
