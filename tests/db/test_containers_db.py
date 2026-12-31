"""The table `containers` (migration 0008): the rows `calu container join` writes.

The design is section 5.2, step 7, of `45923e43:agent/records/notes/dev-containers-design.md`; the
parts without a database are in `tests/unit/test_containers.py`. Each test works in a fresh
test database (`db_url`) and prints nothing it reads. The rows are made up.
"""

import psycopg
import pytest

from calu import containers
from calu.db import Db, connect
from calu.setup import setup

pytestmark = [pytest.mark.db, pytest.mark.anyio]

FIRST = "a" * 64
"""A made-up Docker container id."""

SECOND = "b" * 64
"""The id of the same container after it was created again."""


async def prepared(db_url: str) -> tuple[psycopg.AsyncConnection, Db]:
    """Set up a database with every migration.

    Args:
        db_url: The test database.

    Returns:
        The owner's connection and its wrapper.
    """
    conn = await connect(db_url)
    await setup(conn, db_url, "test:model")
    return conn, Db(conn)


async def test_a_join_is_recorded_and_a_second_join_updates_the_row(db_url: str) -> None:
    """Step 7: one row per host and name; `join` again gives it the new id and time."""
    conn, db = await prepared(db_url)
    try:
        await containers.record(db, "host1", "mydev", FIRST)
        await containers.record(db, "host1", "other", FIRST)
        await containers.record(db, "host2", "mydev", FIRST)
        first = await containers.listed(db)
        assert [(row.host, row.name, row.id) for row in first] == [
            ("host1", "mydev", FIRST),
            ("host1", "other", FIRST),
            ("host2", "mydev", FIRST),
        ]
        await containers.record(db, "host1", "mydev", SECOND)
        again = await containers.listed(db)
        assert len(again) == 3
        assert again[0].id == SECOND and again[0].joined_at >= first[0].joined_at
        assert again[0].line().startswith(f"host1  mydev  {SECOND[:12]}  joined ")
    finally:
        await conn.close()


async def test_every_change_is_audited_and_the_user_role_may_change_the_table(
    db_url: str,
) -> None:
    """As 0007: audited like a setting; `calu_admin` (the user login) reads and writes."""
    conn, db = await prepared(db_url)
    try:
        await containers.record(db, "host1", "mydev", FIRST)
        await containers.record(db, "host1", "mydev", SECOND)
        actions = await db.all(
            "SELECT action FROM audit_log WHERE table_name = 'containers' ORDER BY id"
        )
        assert [action for (action,) in actions] == ["INSERT", "UPDATE"]
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert await db.scalar(
                "SELECT has_table_privilege('calu_admin', 'containers', %s)", (privilege,)
            )
    finally:
        await conn.close()


async def test_the_table_takes_only_a_docker_id_and_names(db_url: str) -> None:
    conn, db = await prepared(db_url)
    try:
        for host, name, ident in (
            ("host1", "mydev", "not-an-id"),
            ("", "mydev", FIRST),
            ("host1", "", FIRST),
        ):
            with pytest.raises(psycopg.errors.CheckViolation):
                await containers.record(db, host, name, ident)
    finally:
        await conn.close()
