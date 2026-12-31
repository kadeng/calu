"""One database connection kept open between the requests of a long-lived client.

Opening a connection is slow on purpose: calu's logins are stored with 300,000 SCRAM rounds
(agent/records/PLAN.md D279), so that guessing a password at the database's port is slow.
Measured on 2026-12-03, a login took about a second and a statement on an open connection took
a millisecond. A client that opens a connection for every request pays that second each time.

`KeptConnection` holds the last connection and gives it to the next request:

    use(key, open, work)
      a connection is kept, for the same key, and alive  ─► work(Db(kept))
      otherwise                                          ─► close the kept one, open(), keep it,
                                                            work(Db(new))
      work raised a connection error                     ─► the connection is dropped; the
                                                            error is passed on, not retried
      work ended and the connection is not idle          ─► the connection is dropped; the
                                                            result or error is passed on

One request uses the connection at a time; the others wait. A statement that was lost with
its connection is not sent again, because the caller cannot know whether it ran. A statement
that timed out can still run on the connection, also when `work` handled the `TimeoutError`
itself, so the state of the connection decides and not the error.

The connection stays open until a request finds it dead or for another login, until
`drop`, or until the process ends. An editor bridge (`calu.ide.access`) holds one until the
bridge closes; each chat pane of `calu web` has such a bridge.
"""

import logging
from collections.abc import Awaitable, Callable

import anyio
import psycopg
from psycopg import pq

from calu.db.connection import Db, alive

log = logging.getLogger(__name__)

CLOSE_S = 5.0
"""How long closing a connection may take before it is abandoned."""


class KeptConnection:
    """Keeps one open database connection for reuse (see the module docstring)."""

    def __init__(self) -> None:
        """Create the holder; no connection is open yet."""
        self._conn: psycopg.AsyncConnection | None = None
        self._key: object = None
        self._lock = anyio.Lock()
        self.opened = 0
        """How many connections `use` opened so far (for tests and the log)."""

    async def use[T](
        self,
        key: object,
        open_connection: Callable[[], Awaitable[psycopg.AsyncConnection]],
        work: Callable[[Db], Awaitable[T]],
        fresh: bool = False,
    ) -> T:
        """Run `work` on the kept connection, or on a new one that is kept afterwards.

        Side effects: may close the kept connection and open another (`open_connection`);
        drops the connection when `work` fails with a connection error, and when the
        connection is not idle after `work` returned, failed or was cancelled.

        Args:
            key: What the connection is for: the kept one is reused only for an equal key
                (the database and the role of the login).
            open_connection: Opens a new connection for this key.
            work: Called with the connection, wrapped as a `Db`. If it leaves a statement or
                a transaction open, the connection is not used again.
            fresh: True to open a new connection even if one is kept for the key: a caller
                that has to prove a password to the database again.

        Returns:
            What `work` returned.

        Raises:
            psycopg.OperationalError: What `work` raised when the connection failed; the
                connection is dropped first.
            psycopg.InterfaceError: The same, for a connection that was closed under it.
            Exception: Whatever else `open_connection` or `work` raise, unchanged. When
                `work` raises it, an idle connection stays kept; when `open_connection`
                raises it, no connection is kept.
        """
        async with self._lock:
            conn = self._conn
            if conn is None or fresh or self._key != key or not alive(conn):
                await self._close()
                conn = await open_connection()
                self.opened += 1
                self._conn, self._key = conn, key
            try:
                return await work(Db(conn))
            except psycopg.OperationalError, psycopg.InterfaceError:
                # The connection may be broken: the next request opens a new one.
                await self._close()
                raise
            finally:
                if conn.pgconn.transaction_status != pq.TransactionStatus.IDLE:
                    await self._close()

    async def drop(self) -> None:
        """Close the kept connection, if there is one. Never raises.

        Waits for a request that is using it.
        """
        async with self._lock:
            await self._close()

    async def _close(self) -> None:
        """Close and forget the kept connection, bounded by `CLOSE_S`. Never raises."""
        conn, self._conn, self._key = self._conn, None, None
        if conn is None:
            return
        with anyio.CancelScope(shield=True), anyio.move_on_after(CLOSE_S):
            try:
                await conn.close()
            except Exception:
                log.debug("closing a kept database connection failed", exc_info=True)
