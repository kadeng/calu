"""`DatabaseArcStore` against a scripted connection: what it reads while it waits for a lock.

The store on PostgreSQL is tested in `tests/db/test_arc_store.py`.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from calu.arc.model import ArcError
from calu.arc.store import DatabaseArcStore
from calu.db import Db

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)


class Rows:
    """The result of one statement."""

    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self.row = row

    async def fetchone(self) -> tuple[Any, ...] | None:
        """Return the row."""
        return self.row


class Connection:
    """One channel with one member, whom another transaction changes before it gives up the lock."""

    def __init__(self, nick: str, left_at: datetime | None) -> None:
        """Set what the other transaction leaves behind."""
        self.after = (nick, left_at)
        self.member: tuple[str, datetime | None] = ("backend", None)
        self.inserted: list[tuple[Any, ...]] = []

    @asynccontextmanager
    async def exclusive(self) -> AsyncGenerator[Connection]:
        """Stand for `Db.exclusive`."""
        yield self

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[None]:
        """Stand for the connection's transaction."""
        yield

    async def execute(self, statement: bytes, params: tuple[Any, ...]) -> Rows:
        """Answer from the state; the lock is granted once the other transaction committed."""
        if b"FOR UPDATE" in statement:
            self.member = self.after
            return Rows((1, "#dev", "", NOW, "cli:kai", None))
        if statement.startswith(b"INSERT INTO arc_messages"):
            self.inserted.append(params)
            return Rows((9, NOW))
        nick, left_at = self.member
        return Rows(
            (5, 1, "#dev", nick, "agent", "conv-a", None, "off", 0, NOW, "cli:kai", left_at, {})
        )


async def test_a_line_of_a_member_who_left_while_it_waited_is_refused() -> None:
    conn = Connection("backend", NOW)
    with pytest.raises(ArcError, match="has left"):
        await DatabaseArcStore(cast(Db, conn)).post(5, "hello")
    assert conn.inserted == []


async def test_a_line_that_waited_for_a_rename_has_the_new_nick() -> None:
    conn = Connection("api", None)
    posted = await DatabaseArcStore(cast(Db, conn)).post(5, "hello")
    assert posted.nick == "api" and conn.inserted[0][2] == "api"
