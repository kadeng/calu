"""Which databases `migrate` refuses, without a database.

The connection is a stand-in that answers the queries of `schema_migrations` from a dictionary
and records every other statement. `tests/db/test_schema.py` migrates a real database.
"""

from typing import Any, cast

import psycopg
import pytest

from calu.db.connection import (
    EarlierSchema,
    NewerSchema,
    earlier_migrations,
    migrate,
    migrations,
    newer_migrations,
)

pytestmark = pytest.mark.anyio

SHIPPED = {migration.version: migration.name for migration in migrations()}
NEXT = max(SHIPPED) + 1


class Recorded:
    """A stand-in for a connection to a database with the given `schema_migrations` rows."""

    def __init__(self, rows: dict[int, str]) -> None:
        """Create the stand-in.

        Args:
            rows: The recorded names by version.
        """
        self.rows = rows
        self.answer: list[tuple[Any, ...]] = []
        self.changes: list[str] = []

    async def execute(self, statement: str) -> Recorded:
        """Answer a query of the recorded migrations, or record another statement.

        Args:
            statement: The SQL statement.

        Returns:
            This object, which is also the cursor.
        """
        if statement.startswith("SELECT to_regclass"):
            self.answer = [(True,)]
        elif statement.startswith("SELECT version, name"):
            self.answer = sorted(self.rows.items())
        elif statement.startswith("SELECT version FROM"):
            self.answer = [(version,) for version in self.rows]
        else:
            self.changes.append(statement)
        return self

    async def fetchone(self) -> tuple[Any, ...]:
        """Return the first row of the last answer."""
        return self.answer[0]

    async def fetchall(self) -> list[tuple[Any, ...]]:
        """Return the last answer."""
        return self.answer

    async def close(self) -> None:
        """Do nothing: there is no connection to close."""


@pytest.mark.parametrize(
    "rows",
    [
        {**SHIPPED, NEXT: "future.sql"},
        {**SHIPPED, NEXT: "future.sql", NEXT + 3: "later.sql"},
    ],
)
async def test_a_database_of_a_newer_calu_is_refused_without_advice_to_delete_it(
    rows: dict[int, str],
) -> None:
    """The refusal names `calu upgrade` and not `calu db reset`, and changes nothing."""
    database = Recorded(rows)
    conn = cast(psycopg.AsyncConnection, database)
    assert await earlier_migrations(conn) == []
    assert await newer_migrations(conn) == [rows[v] for v in sorted(rows) if v >= NEXT]
    with pytest.raises(NewerSchema, match="calu upgrade") as refused:
        await migrate(conn)
    assert "reset" not in str(refused.value)
    assert database.changes == []


@pytest.mark.parametrize(
    "rows",
    [
        {1: "0001_initial.sql"},
        {**SHIPPED, 2: "0002_turn_records.sql"},
        # The replaced migrations had more versions than the shipped ones.
        {**SHIPPED, 1: "0001_initial.sql", NEXT: "0044_last_of_the_old.sql"},
    ],
)
async def test_a_database_of_replaced_migrations_is_still_an_earlier_one(
    rows: dict[int, str],
) -> None:
    """A renamed version decides, also when versions above the shipped ones are recorded."""
    database = Recorded(rows)
    conn = cast(psycopg.AsyncConnection, database)
    renamed = [name for version, name in rows.items() if version in (1, 2)]
    assert await earlier_migrations(conn) == [n for n in renamed if n not in SHIPPED.values()]
    with pytest.raises(EarlierSchema, match="calu db reset"):
        await migrate(conn)
    assert database.changes == []
