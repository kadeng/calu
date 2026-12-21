"""Database migration tests for `sessions.harness` and `session_requests.harness` (S2 / T8).

Checks that migration 0015 adds both columns with the expected defaults, that
`DatabaseSessionStore` persists the harness name from `SessionIdentity`, and that
`session_requests` round-trips it.
"""

from pathlib import Path

import pytest

from calu.db import Db, connect
from calu.session_requests import SessionRequest, file, read
from calu.setup import setup
from calu.store.session import DatabaseSessionStore, SessionIdentity

pytestmark = [pytest.mark.db, pytest.mark.anyio]


async def test_sessions_and_requests_store_harness_column(db_url: str, tmp_path: Path) -> None:
    """Migration 0015 defaults `sessions.harness` to `'claude'` and persists explicit values."""
    owner = await connect(db_url)
    try:
        _, user_url = await setup(owner, db_url, "test:model")
    finally:
        await owner.close()

    conn = await connect(user_url)
    try:
        db = Db(conn)
        # Default harness on sessions
        store_default = DatabaseSessionStore(db)
        sid_default = await store_default.start(
            SessionIdentity(
                hostname="host-a",
                os_user="tester",
                directory=str(tmp_path),
                pid=1001,
            )
        )
        val_default = await db.scalar(
            "SELECT harness FROM sessions WHERE id = %s::uuid", (sid_default,)
        )
        assert val_default == "claude"

        # Non-default harness persisted explicitly
        store_custom = DatabaseSessionStore(db)
        sid_custom = await store_custom.start(
            SessionIdentity(
                hostname="host-a",
                os_user="tester",
                directory=str(tmp_path),
                pid=1002,
                harness="fake",
            )
        )
        val_custom = await db.scalar(
            "SELECT harness FROM sessions WHERE id = %s::uuid", (sid_custom,)
        )
        assert val_custom == "fake"

        # session_requests round-trips harness (None and explicit)
        req_default_id = await file(
            db,
            SessionRequest(hostname="host-a", os_user="tester", directory=str(tmp_path)),
        )
        req_default = await read(db, req_default_id)
        assert req_default is not None and req_default.harness is None

        req_explicit_id = await file(
            db,
            SessionRequest(
                hostname="host-a",
                os_user="tester",
                directory=str(tmp_path),
                harness="claude",
            ),
        )
        req_explicit = await read(db, req_explicit_id)
        assert req_explicit is not None and req_explicit.harness == "claude"
    finally:
        await conn.close()
