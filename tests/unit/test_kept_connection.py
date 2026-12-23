"""A database connection kept between requests (`calu.db.kept`), without a database.

The connection is a stand-in whose statements never finish, and `alive` is replaced, so the
tests decide which connection counts as dead. `tests/db/test_ide_bridge_db.py` has the
same rules against a real server.
"""

import contextlib
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, cast

import anyio
import psycopg
import pytest
from psycopg import pq

from calu.db import kept as kept_module
from calu.db.connection import Db
from calu.db.kept import KeptConnection

pytestmark = pytest.mark.anyio


class Stand:
    """A stand-in for an open connection: its state, `close`, and statements that hang."""

    def __init__(self) -> None:
        """Create an open, idle stand-in."""
        self.closed = False
        self.dead = False
        self.pgconn = SimpleNamespace(transaction_status=pq.TransactionStatus.IDLE)

    async def execute(self, _statement: bytes, _params: object) -> None:
        """Start a statement that never finishes; it stays active when the wait for it ends."""
        self.pgconn.transaction_status = pq.TransactionStatus.ACTIVE
        await anyio.sleep_forever()

    async def close(self) -> None:
        """Mark the stand-in closed."""
        self.closed = True


class Opener:
    """Opens stand-ins and remembers them."""

    def __init__(self) -> None:
        """Create the opener with nothing opened."""
        self.made: list[Stand] = []

    async def __call__(self) -> psycopg.AsyncConnection:
        """Open one more stand-in.

        Returns:
            The stand-in, typed as a connection.
        """
        self.made.append(Stand())
        return cast(psycopg.AsyncConnection, self.made[-1])


@pytest.fixture(autouse=True)
def alive_by_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let `alive` say what the stand-in's flags say, instead of looking at a socket."""

    def alive(conn: Any) -> bool:
        """Tell whether a stand-in is open and not marked dead.

        Args:
            conn: A stand-in.

        Returns:
            False for a closed or dead one.
        """
        return not conn.closed and not conn.dead

    monkeypatch.setattr(kept_module, "alive", alive)


async def same(db: Db) -> Db:
    """Return the wrapped connection it was called with, so a test can compare them.

    Args:
        db: The wrapper `use` made.

    Returns:
        `db`.
    """
    return db


async def test_the_connection_of_the_last_request_is_used_again() -> None:
    """Two requests for the same key open one connection, and it stays open."""
    kept, opener = KeptConnection(), Opener()
    await kept.use(("db", "role"), opener, same)
    await kept.use(("db", "role"), opener, same)
    assert kept.opened == 1 and len(opener.made) == 1
    assert not opener.made[0].closed


async def test_another_login_a_dead_connection_and_fresh_each_open_a_new_one() -> None:
    """The kept connection is closed and replaced by a new one for each of three requests: one
    for another key, one that finds the connection dead, and one with `fresh`."""
    kept, opener = KeptConnection(), Opener()
    await kept.use("a", opener, same)
    await kept.use("b", opener, same)
    assert opener.made[0].closed and kept.opened == 2
    opener.made[1].dead = True
    await kept.use("b", opener, same)
    assert opener.made[1].closed and kept.opened == 3
    await kept.use("b", opener, same, fresh=True)
    assert opener.made[2].closed and kept.opened == 4
    assert not opener.made[3].closed


async def test_a_connection_error_drops_the_connection_and_is_passed_on() -> None:
    """When the work fails with a connection error, the error reaches the caller once and the
    connection is closed. The next request opens a new one. Any other error keeps the
    connection."""
    kept, opener = KeptConnection(), Opener()

    async def broken(_db: Db) -> None:
        """Fail as a statement on a lost connection does."""
        raise psycopg.OperationalError("the connection is closed")

    async def refused(_db: Db) -> None:
        """Fail as a refused value does."""
        raise ValueError("no such setting")

    with pytest.raises(psycopg.OperationalError):
        await kept.use("a", opener, broken)
    assert opener.made[0].closed
    with pytest.raises(ValueError, match="no such setting"):
        await kept.use("a", opener, refused)
    assert kept.opened == 2 and not opener.made[1].closed
    await kept.use("a", opener, same)
    assert kept.opened == 2


async def test_drop_closes_the_connection_and_the_next_request_opens_one() -> None:
    """`drop` closes what is kept; it does nothing without a connection."""
    kept, opener = KeptConnection(), Opener()
    await kept.drop()
    await kept.use("a", opener, same)
    await kept.drop()
    assert opener.made[0].closed
    await kept.use("a", opener, same)
    assert kept.opened == 2


async def convert(db: Db) -> None:
    """Report a statement that timed out as another error, as `ide.start` does."""
    try:
        await db.execute("SELECT pg_sleep(60)")
    except TimeoutError as error:
        raise LookupError("the server refused") from error


async def swallow(db: Db) -> None:
    """Go on without the answer of a statement that timed out."""
    with contextlib.suppress(TimeoutError):
        await db.execute("SELECT pg_sleep(60)")


async def pass_on(db: Db) -> None:
    """Let the `TimeoutError` of the statement out."""
    await db.execute("SELECT pg_sleep(60)")


@pytest.mark.parametrize(
    ("work", "error"), [(pass_on, TimeoutError), (convert, LookupError), (swallow, None)]
)
async def test_a_statement_that_timed_out_does_not_leave_its_connection_to_the_next_request(
    work: Callable[[Db], Awaitable[None]], error: type[Exception] | None
) -> None:
    """The statement may still run on the connection, whatever the work made of its
    `TimeoutError`. The connection is closed, the work's own outcome reaches the caller, and
    the next request with the same key gets a new connection."""
    kept, opener = KeptConnection(), Opener()

    async def quickly(db: Db) -> None:
        """Run `work` with a time limit per statement that the test can wait for."""
        db.timeout = 0.01
        await work(db)

    await kept.use("a", opener, same)
    with pytest.raises(error) if error else contextlib.nullcontext():
        await kept.use("a", opener, quickly)
    assert kept.opened == 1 and opener.made[0].closed
    await kept.use("a", opener, same)
    assert kept.opened == 2 and not opener.made[1].closed


async def test_a_cancelled_request_closes_a_connection_it_leaves_in_a_transaction() -> None:
    """A request that is cancelled between two statements of a transaction leaves it open."""
    kept, opener = KeptConnection(), Opener()

    async def halfway(_db: Db) -> None:
        """Open a transaction and wait until the request is cancelled."""
        opener.made[0].pgconn.transaction_status = pq.TransactionStatus.INTRANS
        await anyio.sleep_forever()

    with anyio.move_on_after(0.01):
        await kept.use("a", opener, halfway)
    assert opener.made[0].closed
    await kept.use("a", opener, same)
    assert kept.opened == 2


async def test_a_timeout_of_the_work_itself_keeps_an_idle_connection() -> None:
    """A `TimeoutError` with no statement in flight, such as the end of a wait for an answer
    that the work polls for, says nothing about the connection."""
    kept, opener = KeptConnection(), Opener()

    async def waited(_db: Db) -> None:
        """Give up waiting, between two statements."""
        raise TimeoutError("no answer within 60 s")

    with pytest.raises(TimeoutError, match="no answer"):
        await kept.use("a", opener, waited)
    await kept.use("a", opener, same)
    assert kept.opened == 1 and not opener.made[0].closed
