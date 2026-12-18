"""The table `codalu_shadow` (migration 0014): what a session stores and what the CLI reads.

Each test works in a fresh test database (`db_url`). The rows are made up; the comparison
that makes real ones is tested in `tests/unit/test_codalu_shadow.py`.
"""

from typing import Any

import psycopg
import pytest

from calu.codalu.lookups import Gap, Impact, Site
from calu.codalu.shadow import ShadowRow, compare, from_stored, summary, to_explain
from calu.db import Db, connect
from calu.setup import setup
from calu.store import DatabaseSessionStore
from tests.db.test_cli_reports import prepared, run
from tests.db.test_session_store import IDENTITY

__all__ = ["prepared"]
"""The fixture of the CLI report tests, used here by name: a database the command line is
pointed at, with one session."""

pytestmark = [pytest.mark.db, pytest.mark.anyio]

READ = (
    "SELECT checkout, path, qualname, outcome, problem, target, search_ms, codalu_ms, details"
    " FROM codalu_shadow ORDER BY id"
)
"""The columns `calu codalu shadow` reads, oldest row first."""


def compared() -> ShadowRow:
    """Build a row in which each side found a unit the other did not.

    Returns:
        A row "compared" for `Store.save`: both found `keep`, only the search found `warm`
        (ruled out by codalu) and `missed`, only codalu found `far`; with one coverage gap.
    """
    impact = Impact(
        target="app.store.Store.save",
        sites=(
            Site("a.py", 7, "keep", "reaches", "call", "app.store.Store.save"),
            Site("a.py", 27, "warm", "ruled_out", "call", "different member"),
            Site("b.py", 6, "far", "unknown", "call", "unresolved member on ?"),
        ),
        gaps=(Gap(None, "ambiguous binding"),),
        pending_matches=1,
        unknown_causes={"unresolved member on ?": 1},
    )
    found = [("a.py", "keep"), ("a.py", "warm"), ("a.py", "missed")]
    return compare("/work", "s.py", "Store.save", found, True, 41.5, impact, 7.25)


async def started(db_url: str) -> tuple[DatabaseSessionStore, psycopg.AsyncConnection, str]:
    """Set up a database and start a session on a connection of the user login.

    Args:
        db_url: The test database.

    Returns:
        The store, its connection and the session's id.
    """
    owner = await connect(db_url)
    try:
        _, session_url = await setup(owner, db_url, "test:model")
    finally:
        await owner.close()
    conn = await connect(session_url)
    store = DatabaseSessionStore(Db(conn))
    return store, conn, await store.start(IDENTITY)


async def test_a_stored_row_reads_back_as_it_was_written(db_url: str) -> None:
    """Three rows, one of each outcome, come back equal from the columns the CLI reads. The
    column `to_explain` counts the units only the search found, and each row belongs to
    the session that wrote it."""
    store, conn, session_id = await started(db_url)
    rows = [
        compared(),
        ShadowRow("/work", "k.kt", "main", "no answer"),
        ShadowRow("/work", "s.py", "Store.size", "failed", "CodaluLost: the process ended"),
    ]
    try:
        for row in rows:
            await store.add_codalu_shadow(row)
        stored = await Db(conn).all(READ)
        assert [from_stored(*columns) for columns in stored] == rows
        counted = await Db(conn).all(
            "SELECT session_id::text, to_explain FROM codalu_shadow ORDER BY id"
        )
        assert counted == [(session_id, 2), (session_id, 0), (session_id, 0)]
    finally:
        await conn.close()


async def test_the_report_is_made_from_the_stored_rows(db_url: str) -> None:
    """The summary and the list of units to explain of rows read from the table are those
    of the rows that were written."""
    store, conn, _session_id = await started(db_url)
    try:
        await store.add_codalu_shadow(compared())
        rows = [from_stored(*columns) for columns in await Db(conn).all(READ)]
    finally:
        await conn.close()
    assert summary(rows)[1] == (
        "Units to explain (found by the search, not sent to review by codalu): 2 in 1 row(s): "
        "1 without a site, 0 dismissed by the sweep, 1 ruled out by codalu, "
        "0 that define the name"
    )
    assert to_explain(rows) == [
        "s.py:Store.save  (/work)",
        "    no site: a.py:missed",
        "    ruled out: a.py:warm",
    ]


async def test_the_command_prints_the_summary_and_the_units_to_explain(
    prepared: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """`calu codalu shadow --explain` prints the summary of the stored rows, an empty line
    and the units to explain. Without `--explain` it prints the summary alone. With
    `--limit 1` only the newest row is read."""
    db, session_id, _escalation = prepared
    store = DatabaseSessionStore(db)
    store.session_id = session_id
    await store.add_codalu_shadow(compared())
    await store.add_codalu_shadow(ShadowRow("/work", "k.kt", "main", "no answer"))
    assert await run(["codalu", "shadow", "--explain"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "2 lookup(s) of a changed unit: 1 compared, 1 without an answer of codalu, 0 failed",
        "Units to explain (found by the search, not sent to review by codalu): 2 in 1 row(s): "
        "1 without a site, 0 dismissed by the sweep, 1 ruled out by codalu, "
        "0 that define the name",
        "Units only codalu found: 1 in 1 row(s)",
        "Units to review per changed unit: search 3.0 mean, 3.0 median; codalu 2.0 mean, "
        "2.0 median, of which 1.0 mean rest on unknown sites alone",
        "Median time: search 41.5 ms, codalu 7.2 ms",
        "Unknown sites by cause: 1 x unresolved member on ?",
        "Rows with a coverage gap: 1; with a pending protocol match: 1",
        "",
        "s.py:Store.save  (/work)",
        "    no site: a.py:missed",
        "    ruled out: a.py:warm",
    ]
    assert await run(["codalu", "shadow"]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 7
    assert await run(["codalu", "shadow", "--limit", "1"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "1 lookup(s) of a changed unit: 0 compared, 1 without an answer of codalu, 0 failed"
    ]


async def test_an_outcome_outside_the_three_is_refused(db_url: str) -> None:
    """The table accepts the outcomes "compared", "no answer" and "failed" only."""
    store, conn, _session_id = await started(db_url)
    try:
        with pytest.raises(psycopg.errors.CheckViolation):
            await store.add_codalu_shadow(ShadowRow("/work", "a.py", "f", "skipped"))  # type: ignore[arg-type]
    finally:
        await conn.close()


async def test_the_rows_of_a_session_go_with_it(db_url: str) -> None:
    """Deleting a session's row, as `calu db` cleanups do, removes its shadow rows."""
    store, conn, session_id = await started(db_url)
    try:
        await store.add_codalu_shadow(compared())
        await store.end("stopped")
        owner = await connect(db_url)
        try:
            await owner.execute("DELETE FROM sessions WHERE id = %s", (session_id,))
            await owner.commit()
        finally:
            await owner.close()
        assert await Db(conn).all(READ) == []
    finally:
        await conn.close()
