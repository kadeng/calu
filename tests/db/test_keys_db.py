"""Checker keys in the database: the table `secrets`, its rows and their audit entries.

The design is section 14 of
`45923e43:agent/records/notes/dev-containers-design.md`; the parts without
a database are in `tests/unit/test_keys.py`. Every key here is made up. Each test works in a
fresh test database (`db_url`) and prints nothing it reads.
"""

import psycopg
import pytest
from psycopg.types.json import Jsonb

from calu import keys
from calu.db import Db, connect
from calu.setup import setup
from tests.conftest import TEST_KDF

pytestmark = [pytest.mark.db, pytest.mark.anyio]

FAKE = "sk-test-not-a-real-key-0002"
"""A made-up key."""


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


async def test_keys_are_stored_listed_and_removed_and_every_change_is_audited(
    db_url: str,
) -> None:
    """14.3: set, list, remove; the audit log records each change, never the key in plain text."""
    conn, db = await prepared(db_url)
    try:
        await keys.store(db, "ANTHROPIC_API_KEY", FAKE, "user-pw", "cli:test@host", TEST_KDF)
        await keys.store(db, "ANTHROPIC_API_KEY", FAKE + "x", "user-pw", "cli:other@h", TEST_KDF)
        await keys.store(db, "MISTRAL_API_KEY", "m-key", "user-pw", "cli:test@host", TEST_KDF)
        listed = await keys.listed(db)
        assert [(row.name, row.set_by) for row in listed] == [
            ("ANTHROPIC_API_KEY", "cli:other@h"),
            ("MISTRAL_API_KEY", "cli:test@host"),
        ]
        assert FAKE not in listed[0].line()
        found = keys.decrypt_rows(await keys.rows(db), "user-pw")
        assert found.values == {"ANTHROPIC_API_KEY": FAKE + "x", "MISTRAL_API_KEY": "m-key"}

        assert await keys.remove(db, "MISTRAL_API_KEY") is True
        assert await keys.remove(db, "MISTRAL_API_KEY") is False
        audit = await db.all(
            "SELECT action, coalesce(new_row, old_row)::text FROM audit_log"
            " WHERE table_name = 'secrets' ORDER BY id"
        )
        assert [action for action, _ in audit] == ["INSERT", "UPDATE", "INSERT", "DELETE"]
        assert not any(FAKE in text or "m-key" in text for _, text in audit)
        with pytest.raises(keys.KeysError):
            await keys.store(db, "ANTHROPIC_BASE_URL", "http://x", "user-pw", "t", TEST_KDF)
    finally:
        await conn.close()


async def test_the_table_takes_no_plain_entry_and_the_user_role_may_change_it(
    db_url: str,
) -> None:
    """14.2: a row in plain text, as a credential stored without a password, is refused."""
    conn, db = await prepared(db_url)
    try:
        with pytest.raises(psycopg.errors.CheckViolation):
            await db.execute(
                "INSERT INTO secrets (name, entry, set_by) VALUES (%s, %s, 't')",
                ("ANTHROPIC_API_KEY", Jsonb({"kdf": "none", "secret": "cGxhaW4="})),
            )
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert await db.scalar(
                "SELECT has_table_privilege('calu_admin', 'secrets', %s)", (privilege,)
            )
    finally:
        await conn.close()


async def test_a_new_password_encrypts_the_rows_again_in_the_database(db_url: str) -> None:
    """14.3: `calu setup --set-password`; the rows then decrypt with the new password only."""
    conn, db = await prepared(db_url)
    try:
        await keys.store(db, "GROQ_API_KEY", FAKE, "old-pw", "cli:test@host", TEST_KDF)
        done = await keys.reencrypt(db, "old-pw", "new-pw", TEST_KDF)
        assert done.done == ["GROQ_API_KEY"] and done.refused == []
        assert keys.decrypt_rows(await keys.rows(db), "new-pw").values == {"GROQ_API_KEY": FAKE}
        assert keys.decrypt_rows(await keys.rows(db), "old-pw").refused == ["GROQ_API_KEY"]
        listed = await keys.listed(db)
        assert listed[0].set_by == "cli:test@host", "the key itself did not change"
    finally:
        await conn.close()


async def test_a_process_reads_the_keys_with_its_own_connection(db_url: str) -> None:
    """14.1: `calu run` and `calu serve` decrypt the rows at their start (`keys.fetch`)."""
    conn, db = await prepared(db_url)
    try:
        await keys.store(db, "OPENAI_API_KEY", FAKE, "user-pw", "cli:test@host", TEST_KDF)
    finally:
        await conn.close()
    found = await keys.fetch(db_url, "user-pw")
    assert found.values == {"OPENAI_API_KEY": FAKE} and found.error == ""
    assert (await keys.fetch(db_url, "")).locked == ["OPENAI_API_KEY"]
