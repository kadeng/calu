"""ARC for an editor: the requests `ide.arc.*` of `calu ide`.

Design: 45923e43:agent/records/notes/arc-design.md, section 6.4.

The editor's ARC view has no database access of its own; the bridge holds the login
(`calu.ide.access.Access`) and answers for it:

    view ── ide.arc.snapshot {channel?} ──► ArcIde ──► ArcClient ──► database
         ── ide.arc.line {channel, line} ──►        (the bridge's user login)

Both go through `calu.arc.tui.client.ArcClient`, as the web tab and `calu arc` do, so that
a line takes effect the same way everywhere. The person is the OS user `calu ide` runs as, recorded
as `client:<user>`. The view asks for a snapshot every few seconds.
"""

from __future__ import annotations

import getpass
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from calu.acp.peer import RpcError
from calu.arc import sessions
from calu.arc.model import ArcError
from calu.arc.store import DatabaseArcStore
from calu.arc.tui.client import ArcClient
from calu.db.connection import Db
from calu.ide.access import INVALID_PARAMS, Access
from calu.store.config import ConfigStore

MAX_LINE_CHARS = 2000
"""The longest line `ide.arc.line` takes; a message is refused at `arc.max_chars` anyway."""


def person() -> str:
    """Name the person who uses the editor: the OS user `calu ide` runs as.

    Returns:
        The user name; "editor" if the system does not tell it.
    """
    try:
        return getpass.getuser() or "editor"
    except OSError, KeyError:
        return "editor"


async def _client(db: Db, channel: str | None) -> tuple[ArcClient, bool]:
    """Make the client of one request.

    Args:
        db: The bridge's connection.
        channel: The channel in view, with or without its "#"; None or "" for the first.

    Returns:
        A client for `person()`, recorded as `client:<user>`, with the global `arc`
        settings; and whether ARC is switched on.

    Raises:
        psycopg.Error: If the settings cannot be read.
        TimeoutError: If the database does not answer within the connection's timeout.
        pydantic.ValidationError: If the stored settings do not match `Config`.
    """
    config = (await ConfigStore(db, Path.cwd(), None).load()).config.arc
    client = ArcClient(
        DatabaseArcStore(db),
        person(),
        lambda: config,
        lambda text: sessions.find(db, text),
        lambda conversations: sessions.newest(db, conversations),
        origin="client",
    )
    if channel:
        client.channel = channel if channel.startswith("#") else "#" + channel
    return client, config.enabled


def _text(params: dict[str, Any], name: str, limit: int) -> str:
    """Read a text parameter.

    Args:
        params: The request's params.
        name: The parameter's name. A missing one is "", and so is any empty value (null,
            false, 0, an empty list or object).
        limit: The most characters it may have.

    Returns:
        The text.

    Raises:
        RpcError: `INVALID_PARAMS` if a value that is not empty is no string or is longer
            than `limit`.
    """
    value = params.get(name) or ""
    if not isinstance(value, str) or len(value) > limit:
        raise RpcError(
            INVALID_PARAMS, f"the parameter '{name}' must be a text of at most {limit} characters"
        )
    return value


class ArcIde:
    """Answers the `ide.arc.*` requests of one editor."""

    def __init__(self, access: Access) -> None:
        """Use the bridge's database login.

        Args:
            access: The login; a request that needs the calu user password is the error
                `NEEDS_PASSWORD` until `ide.unlock` gave it, or until the request brings it
                as `password`.
        """
        self._access = access
        self.handlers: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {
            "ide.arc.snapshot": self._snapshot,
            "ide.arc.line": self._line,
        }
        """The requests this object answers, by method name."""

    async def _snapshot(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.arc.snapshot`: what the view shows.

        Side effects: the channel in view counts as read for the person
        (`ArcClient.snapshot`).

        Args:
            params: `channel` (optional): the channel to show, else the first; `password`
                (optional).

        Returns:
            `Snapshot.as_json` of the snapshot: `{enabled, user, channel, topic, channels,
            messages, members}`.

        Raises:
            RpcError: `INVALID_PARAMS` for a channel that is no text or longer than 64
                characters; `NEEDS_PASSWORD` or `NO_DATABASE`.
            TimeoutError: If a query takes longer than the connection's timeout.
            pydantic.ValidationError: If the stored settings do not match `Config`.
        """
        channel = _text(params, "channel", 64)

        async def work(db: Db) -> dict[str, Any]:
            """Read the snapshot.

            Args:
                db: The connection.

            Returns:
                The snapshot as JSON.
            """
            client, enabled = await _client(db, channel or None)
            snapshot = await client.snapshot()
            return snapshot.as_json(client.user, enabled)

        return await self._access.change(work, params.get("password"))

    async def _line(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer `ide.arc.line`: carry out a line the person typed in the view.

        Side effects: as `ArcClient.run`: posts, joins, leaves, invites, kicks, archives,
        or changes a topic, a nick, a wake or a member's information. Joining, leaving,
        inviting, kicking and archiving are recorded as `client:<user>`. A message, a topic
        and a new nick appear in the channel under the person's nick. For a changed wake or
        changed information, nothing records who changed it.

        Args:
            params: `line`: the text; `channel`: the channel in view, "" for none;
                `password` (optional).

        Returns:
            `{ok: true, answer, channel}` with the channel in view after the line, or
            `{ok: false, message}` for a line ARC refused.

        Raises:
            RpcError: `INVALID_PARAMS` for a line or channel that is no text or too long;
                `NEEDS_PASSWORD` or `NO_DATABASE`.
            TimeoutError: If a query takes longer than the connection's timeout.
            pydantic.ValidationError: If the stored settings do not match `Config`.
        """
        line = _text(params, "line", MAX_LINE_CHARS)
        channel = _text(params, "channel", 64)

        async def work(db: Db) -> dict[str, Any]:
            """Carry out the line.

            Args:
                db: The connection.

            Returns:
                The answer.
            """
            client, _enabled = await _client(db, channel or None)
            try:
                answer = await client.run(line)
            except ArcError as exc:
                return {"ok": False, "message": str(exc)}
            return {"ok": True, "answer": answer, "channel": client.channel}

        return await self._access.change(work, params.get("password"))
