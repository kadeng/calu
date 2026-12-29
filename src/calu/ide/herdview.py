"""The herd for a client that has no database access of its own (`ide.herd.*`).

A phone that reaches a server only through SSH runs `calu ide` there and asks it what waits
for a person, which sessions there are and what a session's conversation was. The bridge
holds the database login; the client holds none and opens no port.

    client ── ide.herd.waiting / sessions / history ──► HerdView ──► calu.herd ──► database
           ── ide.herd.resolve {id, decision, note} ──►            (the bridge's user login)
           ── ide.herd.watch ──►  a task compares the open escalations every few seconds
           ◄─ ide.herd.changed {waiting, new} ── when they differ from what it told last

Every request uses the bridge's login (`calu.ide.access.Access`): a login that needs the
calu user password is the error `NEEDS_PASSWORD` until `ide.unlock` gave it.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import anyio
import anyio.abc

from calu import herd
from calu.acp.peer import RpcError
from calu.db.connection import Db
from calu.harness.api import Question
from calu.ide.access import INVALID_PARAMS, Access

log = logging.getLogger(__name__)

WATCH_S = 5.0
"""How often the watch compares the open escalations with what it told the client last."""

MAX_RENDERED = 20_000
"""The most characters of an escalation's rendered step that a list entry carries."""

MAX_TURNS = 200
"""The most turns `ide.herd.history` returns; the newest are kept."""

RECENT_ENDED = 20
"""How many ended sessions `ide.herd.sessions` adds to the running ones."""

DECISIONS = ("allow", "deny", "answer", "cancel")
"""The decisions `ide.herd.resolve` takes (`calu.herd.resolve`)."""

Notify = Callable[[str, dict[str, Any]], Awaitable[None]]
"""Sends a notification to the client: (method, params)."""


def escalation_json(row: herd.EscalationRow, questions: Sequence[Question] = ()) -> dict[str, Any]:
    """Render one open escalation for the client.

    Args:
        row: The escalation.
        questions: What the agent asks, if the escalation is a question of the agent.

    Returns:
        `{id, session_id, where, about, reason, rendered, created_at, unanswerable,
        questions}`: `where` is "host:directory"; `rendered` is the step as the decision card
        shows it, cut to `MAX_RENDERED` characters; `created_at` is ISO 8601; `unanswerable`
        says that the session is gone, so an answer reaches nobody; `questions` has the form of
        `EscalationRequest.questions`. An escalation with questions takes the decision
        "answer", and its `rendered` is a text for the checkers, not for a person.
    """
    return {
        "id": row.id,
        "session_id": row.session_id,
        "where": f"{row.hostname}:{row.directory}",
        "about": row.about,
        "reason": row.reason,
        "rendered": row.rendered[:MAX_RENDERED],
        "created_at": row.created_at.isoformat(),
        "unanswerable": row.unanswerable,
        "questions": [question.for_clients() for question in questions],
    }


def session_json(row: herd.SessionRow) -> dict[str, Any]:
    """Render one session for the client.

    Args:
        row: The session.

    Returns:
        `{id, name, agent, where, state, open_escalations, started_at, ended_at, stale,
        conversation_id}`; `agent` names the coding agent for people, the times are ISO 8601,
        `ended_at` and `conversation_id` null if there is none.
    """
    return {
        "id": row.id,
        "name": row.name,
        "agent": row.agent,
        "where": f"{row.hostname}:{row.directory}",
        "state": row.state,
        "open_escalations": row.open_escalations,
        "started_at": row.started_at.isoformat(),
        "ended_at": row.ended_at.isoformat() if row.ended_at else None,
        "stale": row.stale,
        "conversation_id": row.conversation_id,
    }


class HerdView:
    """Answers the `ide.herd.*` requests of one client and runs its watch."""

    def __init__(
        self,
        access: Access,
        notify: Notify,
        tasks: anyio.abc.TaskGroup,
        watch_s: float | None = None,
    ) -> None:
        """Create the view; nothing is read before the first request.

        Args:
            access: The bridge's database login.
            notify: Sends `ide.herd.changed` to the client.
            tasks: The task group the watch runs in.
            watch_s: Seconds between two comparisons of the watch; None takes `WATCH_S` as
                it is when the view is created.
        """
        self._access = access
        self._notify = notify
        self._tasks = tasks
        self._watch_s = WATCH_S if watch_s is None else watch_s
        self._watch: anyio.CancelScope | None = None
        self.handlers: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {
            "ide.herd.waiting": self._waiting,
            "ide.herd.resolve": self._resolve,
            "ide.herd.sessions": self._sessions,
            "ide.herd.history": self._history,
            "ide.herd.watch": self._start_watch,
            "ide.herd.unwatch": self._stop_watch,
        }
        """The requests the view answers, for the bridge's method table."""

    async def close(self) -> None:
        """Stop the watch."""
        if self._watch is not None:
            self._watch.cancel()
            self._watch = None

    async def _waiting(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.herd.waiting`: the open escalations of every session, oldest first.

        Side effect: closes the open escalations of sessions that are gone first
        (`calu.herd.escalations`).

        Args:
            params: None used.

        Returns:
            `{escalations: [...]}` with `escalation_json` entries.

        Raises:
            RpcError: `NEEDS_PASSWORD` or `NO_DATABASE`.
        """

        async def work(db: Db) -> list[dict[str, Any]]:
            """Read the escalations and the questions among them.

            Args:
                db: The connection.

            Returns:
                The entries.
            """
            rows = await herd.escalations(db)
            asked = await herd.open_questions(db)
            return [escalation_json(row, asked.get(row.id, ())) for row in rows]

        return {"escalations": await self._access.read(work)}

    async def _resolve(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.herd.resolve`: decide an open escalation (`calu.herd.resolve`).

        Side effect: the waiting session is notified and goes on, or drops the step. The
        decision is recorded with the bridge's OS user and host as the one who decided.
        "cancel" is no decision: it is recorded without them, and the session is not
        notified but notices it with its next poll and drops the step.

        Args:
            params: `id` (the escalation), `decision` (one of `DECISIONS`), `note` (text for
                Claude and the record; the answer itself for "answer").

        Returns:
            `{resolved}`: false if the escalation was answered already or does not exist.

        Raises:
            RpcError: `INVALID_PARAMS` for a missing id, an unknown decision or a note that
                is no string; `NEEDS_PASSWORD` or `NO_DATABASE`.
        """
        escalation_id = params.get("id")
        if isinstance(escalation_id, bool) or not isinstance(escalation_id, int):
            raise RpcError(INVALID_PARAMS, "the parameter 'id' must be an escalation's number")
        decision = params.get("decision")
        if decision not in DECISIONS:
            raise RpcError(INVALID_PARAMS, f"'decision' must be one of {', '.join(DECISIONS)}")
        note = params.get("note") or ""
        if not isinstance(note, str):
            raise RpcError(INVALID_PARAMS, "the parameter 'note' must be a string")

        async def work(db: Db) -> bool:
            """Record the decision.

            Args:
                db: The connection.

            Returns:
                Whether the escalation was open.
            """
            return await herd.resolve(db, escalation_id, str(decision), note, herd.caller())

        return {"resolved": await self._access.change(work)}

    async def _sessions(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.herd.sessions`: the sessions of every host.

        Side effect: closes the open escalations of sessions that are gone first
        (`calu.herd.sessions`).

        Args:
            params: `all`: true adds the newest `RECENT_ENDED` ended sessions.

        Returns:
            `{sessions: [...]}` with `session_json` entries: the sessions that have not
            ended and, with `all`, the ended ones named above, newest start first.

        Raises:
            RpcError: `NEEDS_PASSWORD` or `NO_DATABASE`.
        """
        ended = RECENT_ENDED if params.get("all") else 0

        async def work(db: Db) -> list[herd.SessionRow]:
            """Read the sessions.

            Args:
                db: The connection.

            Returns:
                The running sessions and, if asked for, the newest ended ones.
            """
            return await herd.sessions(db, active_only=True, recent_ended=ended)

        rows = await self._access.read(work)
        return {"sessions": [session_json(row) for row in rows]}

    async def _history(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.herd.history`: the recorded turns of a session's conversation.

        A turn is the conversation as the checkers see it (`calu.herd.turns`): the user's
        messages, one line per step with its decision, and Claude's answer, narrated if
        narration was on.

        Args:
            params: `session_id` (the full id); `limit` (at most `MAX_TURNS`, default 50).

        Returns:
            `{turns: [{index, markdown, started_at}], total}`: the newest `limit` turns,
            oldest first, each as Markdown, and how many turns the conversation has.

        Raises:
            RpcError: `INVALID_PARAMS` if the id is no session id or the limit no positive
                number; `NEEDS_PASSWORD` or `NO_DATABASE`.
        """
        session_id = params.get("session_id")
        try:
            uuid.UUID(str(session_id))
        except ValueError:
            raise RpcError(INVALID_PARAMS, f"{session_id!r} is not a session id") from None
        limit = params.get("limit", 50)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise RpcError(INVALID_PARAMS, "the parameter 'limit' must be a positive number")
        limit = min(limit, MAX_TURNS)

        async def work(db: Db) -> dict[str, Any]:
            """Read the turns and their count.

            Args:
                db: The connection.

            Returns:
                The result of the request.
            """
            found = await herd.turns(db, str(session_id), limit)
            total = await herd.turn_count(db, str(session_id))
            return {
                "turns": [
                    {
                        "index": turn.index,
                        "markdown": turn.render(),
                        "started_at": turn.started_at.isoformat(),
                    }
                    for turn in found
                ],
                "total": total,
            }

        return await self._access.read(work)

    async def _start_watch(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.herd.watch`: tell the client when the open escalations change.

        Side effect: starts the watch task if none runs. From then on the client gets
        `ide.herd.changed` (see `_watching`).

        Args:
            params: None used.

        Returns:
            `{}`.
        """
        if self._watch is None:
            self._watch = anyio.CancelScope()
            self._tasks.start_soon(self._watching, self._watch)
        return {}

    async def _stop_watch(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.herd.unwatch`: stop the watch.

        Args:
            params: None used.

        Returns:
            `{}`.
        """
        await self.close()
        return {}

    async def _watching(self, scope: anyio.CancelScope) -> None:
        """Compare the open escalations every `watch_s` seconds until the watch is stopped.

        The first comparison tells the client what is open. Later ones tell it only a
        change. A round that cannot read the database (no login yet, the database away) is
        skipped and tried again.

        Side effects: each round reads the open escalations, which first closes those of
        sessions that are gone (`calu.herd.escalations`); sends `ide.herd.changed {waiting,
        new}`: `waiting` holds the open escalations as `escalation_json` with `rendered` set
        to "" and without questions (the client asks `ide.herd.waiting` for the steps), `new` the
        ids that were not open at the last message.

        Args:
            scope: Cancelling it ends the watch.
        """
        told: set[int] | None = None
        with scope:
            while True:
                try:
                    rows = await self._access.read(herd.escalations)
                except RpcError as problem:
                    log.debug("the watch of the open escalations skipped a round: %s", problem)
                else:
                    now = {row.id for row in rows}
                    if told is None or now != told:
                        entries = [escalation_json(row) | {"rendered": ""} for row in rows]
                        new = sorted(now - (told or set()))
                        await self._notify("ide.herd.changed", {"waiting": entries, "new": new})
                        told = now
                await anyio.sleep(self._watch_s)
