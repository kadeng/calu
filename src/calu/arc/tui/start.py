"""Start the full-screen client of ARC on calu's database (`calu arc` without an action).

The client gets two connections with the user login. One reads and writes
(`calu.arc.store.DatabaseArcStore`). The other only listens for `arc_message` and
`arc_changed`. After each notification the app reads its snapshot again.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import anyio
import psycopg

from calu.arc import sessions
from calu.arc.store import DatabaseArcStore
from calu.arc.tui.app import ArcApp
from calu.arc.tui.client import ArcClient
from calu.config import ArcConfig
from calu.db import Db
from calu.db.notify import ARC_CHANGED, ARC_MESSAGE, Dirty, Notifier
from calu.protocol.client import single_error


async def run_app(
    db: Db,
    listening: psycopg.AsyncConnection,
    user: str,
    settings: Callable[[], Awaitable[ArcConfig]],
) -> None:
    """Run the full-screen client until the person quits it.

    Side effects: takes over the terminal; reads and writes ARC's tables as the person
    `user`; listens on `listening`. The caller closes both connections.

    Args:
        db: The connection for reading and writing, with the user login.
        listening: A second connection in autocommit mode, used for `LISTEN` only.
        user: The person's name (the OS user).
        settings: Reads the `arc` settings in force; called once at the start.

    Raises:
        psycopg.Error: If `LISTEN` fails or the listening connection breaks while the app
            runs: the notifier has no source to reconnect with, so the app ends then.
        OSError: If the network fails below psycopg while the app runs; the app ends then
            too.
    """
    config = await settings()
    client = ArcClient(
        DatabaseArcStore(db),
        user,
        lambda: config,
        lambda text: sessions.find(db, text),
        lambda conversations: sessions.newest(db, conversations),
    )
    dirty = Dirty()
    notifier = Notifier(listening)
    notifier.on(ARC_MESSAGE, lambda _payload: dirty.set())
    notifier.on(ARC_CHANGED, lambda _payload: dirty.set())
    notifier.on_listening(dirty.hint)

    async def changed() -> None:
        """Return after the next notification."""
        await dirty.wait()

    app = ArcApp(client, changed)
    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(notifier.run)
            await app.run_async()
            tg.cancel_scope.cancel()
    except BaseExceptionGroup as group:
        # The task group wraps every error in a group; the caller handles the error itself.
        error = single_error(group)
        raise error from None
