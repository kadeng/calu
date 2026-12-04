"""The ARC tab of `calu web`: the chat channels of the agent relay chat in a browser.

The page (`/arc`, `/arc/<channel>` without its "#") is rendered by `calu.web.app`; its
script (`static/arc.js`) uses the two JSON endpoints of this module:

    GET  /api/arc?channel=<name>    `arc_json`: what the page shows (channels with unread
                                    counts, the topic, the messages, the members). The
                                    channel in view counts as read for the person.
    POST /api/arc/line              `arc_line`: a line the person typed, `{"channel",
                                    "line"}`, carried out as in the terminal client.

Both go through `calu.arc.tui.client.ArcClient`, so the browser and `calu arc` do the same
thing for the same line. The person is the OS user `calu web` runs as, recorded as
`web:<user>`. The page polls `arc_json` every few seconds, as the triage page polls the
escalations. A changing request needs the key of the browser's login (`LocalOnly` in
`calu.web.app`). All text goes to the page as JSON and the script shows it as text.
"""

from __future__ import annotations

import getpass
from pathlib import Path
from typing import Any, Protocol

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from calu.arc import sessions
from calu.arc.model import ArcError, Message
from calu.arc.store import DatabaseArcStore
from calu.arc.tui.client import ArcClient, Snapshot
from calu.config import ArcConfig
from calu.db import Db
from calu.store.config import ConfigStore

MAX_LINE_CHARS = 2000
"""The longest line the endpoint takes; a message is refused at `arc.max_chars` anyway."""


class HasDb(Protocol):
    """The part of the web app's shared state these handlers use."""

    db: Db


def person() -> str:
    """Name the person who uses the browser: the OS user `calu web` runs as.

    Returns:
        The user name; "web" if the system does not tell it.
    """
    try:
        return getpass.getuser() or "web"
    except OSError, KeyError:
        return "web"


async def _client(db: Db, channel: str | None) -> tuple[ArcClient, ArcConfig]:
    """Make the client of one request.

    Args:
        db: The web app's connection.
        channel: The channel in view, with or without its "#"; None or "" for the first.

    Returns:
        A client for `person()`, recorded as `web:<user>`, and the global `arc` settings it
        works with.

    Raises:
        psycopg.Error: If the settings cannot be read.
    """
    config: ArcConfig = (await ConfigStore(db, Path.cwd(), None).load()).config.arc
    client = ArcClient(
        DatabaseArcStore(db),
        person(),
        lambda: config,
        lambda text: sessions.find(db, text),
        lambda conversations: sessions.newest(db, conversations),
        origin="web",
    )
    if channel:
        client.channel = channel if channel.startswith("#") else "#" + channel
    return client, config


def _message(message: Message) -> dict[str, Any]:
    """Shape a message for the page.

    Args:
        message: The message.

    Returns:
        Its id, ISO time, nick, sender ("agent" or "user"), kind and text.
    """
    return {
        "id": message.id,
        "at": message.created_at.isoformat(),
        "nick": message.nick,
        "sender": message.sender,
        "kind": message.kind,
        "text": message.text,
    }


def snapshot_json(snapshot: Snapshot, user: str, enabled: bool) -> dict[str, Any]:
    """Shape a snapshot for the page.

    Args:
        snapshot: What `ArcClient.snapshot` read.
        user: The person at the browser.
        enabled: Whether ARC is switched on.

    Returns:
        `{"enabled", "user", "channel", "topic", "channels", "messages", "members"}`; the
        channel is None when there is none.
    """
    return {
        "enabled": enabled,
        "user": user,
        "channel": snapshot.channel,
        "topic": snapshot.topic,
        "channels": [
            {"name": r.name, "topic": r.topic, "members": r.members, "unread": r.unread}
            for r in snapshot.channels
        ],
        "messages": [_message(m) for m in snapshot.messages],
        "members": [
            {"nick": m.nick, "kind": m.kind, "state": m.state, "where": m.where, "wake": m.wake}
            for m in snapshot.members
        ],
    }


async def arc_json(request: Request, state: HasDb) -> Response:
    """Return what the ARC page shows, as JSON.

    Side effects: the channel in view counts as read for the person (`ArcClient.snapshot`).

    Args:
        request: The request; `?channel=<name>` chooses the channel, else the first.
        state: The web app's shared state.

    Returns:
        `snapshot_json` of the snapshot.

    Raises:
        psycopg.Error: On database errors (the app answers them with 503).
    """
    client, config = await _client(state.db, request.query_params.get("channel"))
    snapshot = await client.snapshot()
    return JSONResponse(snapshot_json(snapshot, client.user, config.enabled))


async def arc_line(request: Request, state: HasDb) -> Response:
    """Carry out a line the person typed on the ARC page.

    Side effects: as `ArcClient.run`: posts, joins, invites, kicks, sets a topic or a wake,
    archives, recorded as `web:<user>`.

    Args:
        request: The request; its JSON body is `{"channel": name or "", "line": text}`.
        state: The web app's shared state.

    Returns:
        `{"ok": true, "answer": text, "channel": the channel in view after the line}`, or
        `{"ok": false, "message": why}` with status 400 for a refused line or a body that is
        not of that shape.

    Raises:
        psycopg.Error: On database errors (the app answers them with 503).
    """
    try:
        body = await request.json()
    except ValueError:
        body = None
    if (
        not isinstance(body, dict)
        or not isinstance(body.get("line"), str)
        or not isinstance(body.get("channel", ""), str)
        or len(body["line"]) > MAX_LINE_CHARS
    ):
        return JSONResponse({"ok": False, "message": "a line and a channel, please"}, 400)
    try:
        client, _config = await _client(state.db, body.get("channel") or None)
        answer = await client.run(body["line"])
    except ArcError as exc:
        return JSONResponse({"ok": False, "message": str(exc)}, 400)
    return JSONResponse({"ok": True, "answer": answer, "channel": client.channel})
