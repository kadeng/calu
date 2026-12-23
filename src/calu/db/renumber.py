"""Repair turn numbers that repeat within one conversation (PLAN D312).

Before 2026-12-01 a resume numbered its first turn 1 again when every earlier turn had been
folded into the chat summary. Such a conversation holds several turns with one number, spread
over its `sessions` rows (one row per run). What keys a turn by its number then goes wrong:
the replay shows old turns in place of new ones, the checkers adopt an old chat summary, and
a fork before turn N is ambiguous.

`plan` finds those conversations and works out new numbers; `apply` writes them in one
transaction. The new numbers keep the order in which the turns ran:

    what                                   new number
    a turn of a conversation that          1, 2, ... in the order of the conversation's runs,
      repeats numbers                      and within a run in the order of its numbers
    a turn of a fork of a renumbered       a copy of the origin's turn: the origin turn's new
      conversation                         number; the fork's own turns: from the fork point on
    steps.turn, comments.turn              the new number of the turn they belong to
    chat_summaries.covered_turns           the new number of the turn it named: the turn with
                                           that number that existed when the summary was last
                                           written, in the nearest run
    sessions.forked_before_turn            the new number of the turn the fork dropped

Nothing else is changed, and no session of such a conversation may run while the repair is
applied (`apply` refuses).
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import psycopg

from calu.db import Db

LIVE_WITHIN = timedelta(minutes=3)
"""A session that has not ended and was seen this recently counts as running."""


class RepairRefused(Exception):
    """The repair cannot be applied now; the message says why."""


@dataclass(frozen=True)
class _Run:
    """One `sessions` row of a conversation."""

    session_id: str
    started_at: datetime
    forked_from: str | None
    forked_before_turn: int | None


@dataclass(frozen=True)
class _Turn:
    """One `turns` row."""

    session_id: str
    number: int
    prompt_uuid: str
    created_at: datetime


@dataclass
class ConversationRepair:
    """What the repair changes in one conversation."""

    claude_session_id: str
    origin: str | None
    """The conversation this one was forked from, if it is a fork."""
    runs: int
    turns: int
    repeated: int
    """How many numbers occur more than once among the conversation's turns."""
    numbers: dict[tuple[str, int], int] = field(default_factory=dict)
    """(session row, old number) -> new number, for every turn whose number changes."""
    summaries: list[tuple[str, int, int]] = field(default_factory=list)
    """(session row, old covered turn, new covered turn) of each summary that changes."""
    fork_point: tuple[str, int, int] | None = None
    """(the fork's first row, old dropped turn, new dropped turn) if that changes."""
    unresolved: list[str] = field(default_factory=list)
    """What the repair leaves as it is because it cannot place it."""
    steps: int = 0
    """How many `steps` rows get a new turn number."""
    comments: int = 0
    """How many `comments` rows get a new turn number."""
    candidates: list[tuple[int, datetime, _Turn, int]] = field(default_factory=list, repr=False)
    """Turns a chat summary of the conversation may name (`place_covered`). Each entry:

    - the rank of the turn's conversation: 0 for this one, 1 for its origin, and so on;
    - when the turn's run started;
    - the turn;
    - its new number.
    """

    def lines(self) -> list[str]:
        """Describe the repair of this conversation for a person.

        Returns:
            A heading line and one indented line per kind of change.
        """
        kind = f"fork of {self.origin}" if self.origin else "conversation"
        found = [
            f"{kind} {self.claude_session_id}: {self.runs} run(s), {self.turns} turn(s), "
            f"{self.repeated} number(s) repeated"
        ]
        if self.numbers:
            moved = sorted(self.numbers.values())
            found.append(
                f"  turns renumbered: {len(self.numbers)} (new numbers {moved[0]} to {moved[-1]})"
            )
        found.append(f"  steps renumbered: {self.steps}; comments: {self.comments}")
        for session_id, old, new in self.summaries:
            found.append(f"  chat summary of run {session_id[:8]}: covers turn {old} -> {new}")
        if self.fork_point is not None:
            _session_id, old, new = self.fork_point
            found.append(f"  fork point: before turn {old} -> before turn {new}")
        found += [f"  left as it is: {item}" for item in self.unresolved]
        return found


@dataclass
class RepairPlan:
    """The repairs `plan` found, for `apply` and for a report."""

    conversations: list[ConversationRepair] = field(default_factory=list)

    def report(self, applied: bool) -> str:
        """Describe the plan for a person.

        Args:
            applied: True after `apply` wrote it; False for a dry run.

        Returns:
            Several lines: what was or would be changed, conversation by conversation, and
            for a dry run how to apply it. One line if nothing repeats.
        """
        if not self.conversations:
            return "no conversation repeats a turn number: nothing to repair"
        lines = [line for item in self.conversations for line in item.lines()]
        if applied:
            lines.append(f"repaired {len(self.conversations)} conversation(s)")
        else:
            lines.append(
                f"{len(self.conversations)} conversation(s) to repair. Nothing was changed. "
                "Stop the sessions of these conversations, then run the command again with "
                "--apply."
            )
        return "\n".join(lines)


async def _load(
    conn: psycopg.AsyncConnection,
) -> tuple[dict[str, list[_Run]], dict[str, list[_Turn]]]:
    """Read the session rows and turns of every conversation.

    Args:
        conn: A connection of the user login.

    Returns:
        (Claude session id -> its rows, oldest first; session row id -> its turns, in the
        order of their numbers). Rows without a Claude session id are left out.

    Raises:
        psycopg.Error: On database errors.
    """
    runs: dict[str, list[_Run]] = defaultdict(list)
    cur = await conn.execute(
        b"SELECT id::text, claude_session_id, started_at, forked_from, forked_before_turn"
        b" FROM sessions WHERE claude_session_id IS NOT NULL ORDER BY started_at, id"
    )
    for row in await cur.fetchall():
        runs[str(row[1])].append(_Run(str(row[0]), row[2], row[3], row[4]))
    turns: dict[str, list[_Turn]] = defaultdict(list)
    cur = await conn.execute(
        b"SELECT t.session_id::text, t.number, coalesce(t.prompt_uuid, ''), t.created_at"
        b" FROM turns t JOIN sessions s ON s.id = t.session_id"
        b" WHERE s.claude_session_id IS NOT NULL ORDER BY t.session_id, t.number"
    )
    for row in await cur.fetchall():
        turns[str(row[0])].append(_Turn(str(row[0]), row[1], row[2], row[3]))
    return runs, turns


def _origin(rows: list[_Run]) -> tuple[_Run, str] | None:
    """Find the row that made a conversation a fork.

    Args:
        rows: The conversation's rows, oldest first.

    Returns:
        (that row, the Claude session id it was forked from), or None for no fork.
    """
    for row in rows:
        if row.forked_from:
            return row, row.forked_from
    return None


def _ordered(rows: list[_Run], turns: dict[str, list[_Turn]]) -> list[_Turn]:
    """List a conversation's turns in the order they ran.

    Args:
        rows: The conversation's rows, oldest first.
        turns: The turns of every row.

    Returns:
        The turns run by run, each run's in the order of its numbers.
    """
    return [turn for row in rows for turn in turns.get(row.session_id, [])]


def plan_from(
    runs: dict[str, list[_Run]], turns: dict[str, list[_Turn]]
) -> list[ConversationRepair]:
    """Work out the new numbers (see the module docstring), without a database.

    A conversation is repaired when one of its turn numbers occurs more than once, and every
    fork of a repaired conversation is repaired with it, origins before their forks.

    Args:
        runs: Claude session id -> its rows, oldest first.
        turns: Session row id -> its turns, in the order of their numbers.

    Returns:
        One repair per chosen conversation, origins before their forks. A conversation whose
        turns keep their numbers is included too; `plan` drops it if its summaries and its
        fork point keep theirs too. Steps and comments are not counted yet, and the summaries
        not placed: `plan` does both.
    """
    origin_of = {cid: found[1] for cid, rows in runs.items() if (found := _origin(rows))}
    repeated: dict[str, int] = {}
    for cid, rows in runs.items():
        counts: dict[int, int] = defaultdict(int)
        for turn in _ordered(rows, turns):
            counts[turn.number] += 1
        repeated[cid] = sum(1 for count in counts.values() if count > 1)

    chosen: set[str] = {cid for cid, count in repeated.items() if count}
    grew = True
    while grew:
        grew = False
        for cid, origin in origin_of.items():
            if origin in chosen and cid not in chosen:
                chosen.add(cid)
                grew = True

    # New number of every turn of every chosen conversation; identity for the others.
    new: dict[tuple[str, int], int] = {}
    done: set[str] = set()
    repairs: list[ConversationRepair] = []

    def number_of(turn: _Turn) -> int:
        """Return a turn's new number, its old one if its conversation is not repaired.

        Args:
            turn: The turn.

        Returns:
            The number.
        """
        return new.get((turn.session_id, turn.number), turn.number)

    def lineage(cid: str) -> list[str]:
        """List a conversation and its origins, nearest first, as far as they are known.

        Args:
            cid: The conversation.

        Returns:
            The Claude session ids.
        """
        line, seen = [cid], {cid}
        while (origin := origin_of.get(line[-1])) and origin in runs and origin not in seen:
            line.append(origin)
            seen.add(origin)
        return line

    def visit(cid: str) -> None:
        """Renumber one chosen conversation after its origin.

        Args:
            cid: The conversation.
        """
        if cid in done:
            return
        done.add(cid)
        origin = origin_of.get(cid)
        if origin in chosen:
            visit(origin)
        rows = runs[cid]
        ordered = _ordered(rows, turns)
        repair = ConversationRepair(cid, origin, len(rows), len(ordered), repeated[cid])
        fork = _origin(rows)
        own = ordered
        first = 1
        if fork is not None and origin in runs:
            fork_row = fork[0]
            before = [
                t for t in _ordered(runs[origin], turns) if t.created_at < fork_row.started_at
            ]
            by_prompt = {t.prompt_uuid: t for t in before if t.prompt_uuid}
            dropped = None
            if fork_row.forked_before_turn is not None:
                same = [t for t in before if t.number == fork_row.forked_before_turn]
                dropped = same[-1] if same else None
            copies: dict[tuple[str, int], int] = {}
            for turn in ordered:
                if turn.session_id == fork_row.session_id and turn.prompt_uuid in by_prompt:
                    copies[turn.session_id, turn.number] = number_of(by_prompt[turn.prompt_uuid])
            if dropped is not None:
                first = number_of(dropped)
            elif fork_row.forked_before_turn is None:
                first = max((number_of(t) for t in before), default=0) + 1
            else:
                first = max(copies.values(), default=0) + 1
                repair.unresolved.append(
                    f"the turn {fork_row.forked_before_turn} the fork dropped was not found; "
                    f"its own turns start at {first}"
                )
            if fork_row.forked_before_turn is not None and first != fork_row.forked_before_turn:
                repair.fork_point = (fork_row.session_id, fork_row.forked_before_turn, first)
            for key, value in copies.items():
                if value < first:
                    new[key] = value
            own = [t for t in ordered if (t.session_id, t.number) not in new]
        for offset, turn in enumerate(own):
            new[turn.session_id, turn.number] = first + offset
        repair.numbers = {
            (t.session_id, t.number): new[t.session_id, t.number]
            for t in ordered
            if new[t.session_id, t.number] != t.number
        }
        repairs.append(repair)

    for cid in runs:
        if cid in chosen:
            visit(cid)

    for repair in repairs:
        repair.candidates = [
            (rank, row.started_at, turn, number_of(turn))
            for rank, cid in enumerate(lineage(repair.claude_session_id))
            for row in runs.get(cid, [])
            for turn in turns.get(row.session_id, [])
        ]
    return repairs


def place_covered(
    repair: ConversationRepair, session_started: datetime, covered: int, written: datetime
) -> int | None:
    """Find the new number of the turn a chat summary covers up to.

    The summary names a turn by the number its session saw when the summary was last
    written. The candidates are the turns with that number that existed then, in runs that
    had started by the time the summary's session started. Of these, the turn of the nearest
    conversation is taken, and within it the turn of the newest run.

    Args:
        repair: The conversation's repair, as `plan_from` prepared it.
        session_started: When the summary's session row started.
        covered: The number the summary names.
        written: When the summary was last written (`chat_summaries.updated_at`).

    Returns:
        The new number; `covered` itself if it is 0 or less (no turn); None if no turn fits.
    """
    if covered <= 0:
        return covered
    fitting = [
        (rank, -run_started.timestamp(), -turn.created_at.timestamp(), number)
        for rank, run_started, turn, number in repair.candidates
        if turn.number == covered and turn.created_at <= written and run_started <= session_started
    ]
    return min(fitting)[3] if fitting else None


async def plan(db: Db) -> RepairPlan:
    """Find the conversations that repeat turn numbers and work out their repair.

    Reads only.

    Args:
        db: A connection of the user login.

    Returns:
        The repairs that change something, with the steps and comments counted and the chat
        summaries placed.

    Raises:
        psycopg.Error: On database errors.
    """
    async with db.exclusive() as conn:
        runs, turns = await _load(conn)
        repairs = plan_from(runs, turns)
        for repair in repairs:
            rows = [row.session_id for row in runs[repair.claude_session_id]]
            started = {row.session_id: row.started_at for row in runs[repair.claude_session_id]}
            cur = await conn.execute(
                b"SELECT session_id::text, covered_turns, updated_at FROM chat_summaries"
                b" WHERE session_id = ANY(%s::uuid[])",
                (rows,),
            )
            for session_id, covered, written in await cur.fetchall():
                placed = place_covered(repair, started[str(session_id)], covered, written)
                if placed is None:
                    repair.unresolved.append(
                        f"the chat summary of run {str(session_id)[:8]} names turn {covered}, "
                        "which was not found"
                    )
                elif placed != covered:
                    repair.summaries.append((str(session_id), covered, placed))
            if repair.numbers:
                keys = _arrays(repair.numbers)
                repair.steps = await _count(conn, b"steps", keys)
                repair.comments = await _count(conn, b"comments", keys)
    return RepairPlan([repair for repair in repairs if _changes(repair)])


def _changes(repair: ConversationRepair) -> bool:
    """Tell whether a repair changes anything.

    Args:
        repair: The repair.

    Returns:
        True if a turn, a summary or the fork point gets a new number.
    """
    return bool(repair.numbers or repair.summaries or repair.fork_point)


def _arrays(numbers: dict[tuple[str, int], int]) -> tuple[list[str], list[int], list[int]]:
    """Turn a renumbering into three parallel lists for `unnest`.

    Args:
        numbers: (session row, old number) -> new number.

    Returns:
        The session rows, the old numbers and the new numbers.
    """
    keys = list(numbers)
    return [key[0] for key in keys], [key[1] for key in keys], [numbers[key] for key in keys]


async def _count(
    conn: psycopg.AsyncConnection, table: bytes, keys: tuple[list[str], list[int], list[int]]
) -> int:
    """Count the rows of `steps` or `comments` whose turn gets a new number.

    Args:
        conn: The connection.
        table: b"steps" or b"comments".
        keys: The renumbering as parallel lists (`_arrays`).

    Returns:
        The number of rows.

    Raises:
        psycopg.Error: On database errors.
    """
    cur = await conn.execute(
        b"SELECT count(*) FROM " + table + b" x"
        b" JOIN unnest(%s::uuid[], %s::int[], %s::int[]) AS m(session_id, old, new)"
        b" ON x.session_id = m.session_id AND x.turn = m.old",
        keys,
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def apply(db: Db, found: RepairPlan) -> None:
    """Write a repair, in one transaction.

    Order: every renumbered turn first gets the negative of its new number, then the sign is
    turned, so that no two turns of one session row share a number in between. Then the
    steps, the comments, the chat summaries and the fork points.

    Side effects: changes `turns`, `steps`, `comments`, `chat_summaries` and `sessions`; locks
    `turns` against other writers while it runs.

    Args:
        db: A connection of the user login.
        found: What `plan` returned.

    Raises:
        RepairRefused: If a session of one of the conversations runs (it has not ended and
            was seen within `LIVE_WITHIN`). Nothing is changed then.
        psycopg.Error: On database errors; the transaction is rolled back.
    """
    if not found.conversations:
        return
    ids = [item.claude_session_id for item in found.conversations]
    async with db.exclusive() as conn, conn.transaction():
        await conn.execute(b"LOCK TABLE turns IN SHARE ROW EXCLUSIVE MODE")
        cur = await conn.execute(
            b"SELECT claude_session_id FROM sessions WHERE claude_session_id = ANY(%s)"
            b" AND ended_at IS NULL AND last_seen > now() - %s",
            (ids, LIVE_WITHIN),
        )
        running = sorted({str(row[0]) for row in await cur.fetchall()})
        if running:
            raise RepairRefused(
                "a session of these conversations runs: "
                + ", ".join(running)
                + ". Stop it (or calu serve) and run the command again."
            )
        for item in found.conversations:
            await _write(conn, item)


async def _write(conn: psycopg.AsyncConnection, item: ConversationRepair) -> None:
    """Write the repair of one conversation, inside `apply`'s transaction.

    Args:
        conn: The connection, in a transaction.
        item: The conversation's repair.

    Raises:
        psycopg.Error: On database errors.
    """
    if item.numbers:
        keys: Any = _arrays(item.numbers)
        await conn.execute(
            b"UPDATE turns t SET number = -m.new"
            b" FROM unnest(%s::uuid[], %s::int[], %s::int[]) AS m(session_id, old, new)"
            b" WHERE t.session_id = m.session_id AND t.number = m.old",
            keys,
        )
        await conn.execute(
            b"UPDATE turns SET number = -number WHERE session_id = ANY(%s::uuid[]) AND number < 0",
            (sorted(set(keys[0])),),
        )
        for table in (b"steps", b"comments"):
            await conn.execute(
                b"UPDATE " + table + b" x SET turn = m.new"
                b" FROM unnest(%s::uuid[], %s::int[], %s::int[]) AS m(session_id, old, new)"
                b" WHERE x.session_id = m.session_id AND x.turn = m.old",
                keys,
            )
    for session_id, _old, new in item.summaries:
        await conn.execute(
            b"UPDATE chat_summaries SET covered_turns = %s WHERE session_id = %s::uuid",
            (new, session_id),
        )
    if item.fork_point is not None:
        session_id, _old, new = item.fork_point
        await conn.execute(
            b"UPDATE sessions SET forked_before_turn = %s WHERE id = %s::uuid", (new, session_id)
        )
