"""Trusted commits and trusted file contents in the database, and `calu honesty trust ...`.

The tables `trusted_commits` and `trusted_files` hold what was certified as honest, each row
with the source of its trust (user > review > check). The tests of trust check five things.

- What a session proven by its key may do: add any source, and withdraw a file content that it
  or another session verified.
- What the user login without a session may do: add the source "user" only, remove and prune.
  Both run as `calu_admin` (agent/records/PLAN.md D265).
- That a stronger source replaces a weaker one and never the reverse.
- Which changes of trust are announced (`trust_changed`), and that each announcement names
  what changed and who changed it.
- What the store returns and what the command line prints, `calu honesty prune` and
  `--file` included.

The last two tests are about other rows that are kept per checkout: the open honesty items
(migration 0020) and the definitions of an agent's tools (migration 0021).
"""

import hashlib
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import anyio
import psycopg
import pytest

from calu import cli
from calu.credentials import CredentialStore
from calu.db import Db, connect
from calu.harness.api import ToolDefinition
from calu.honesty import Baseline, GitCommit, find_baseline
from calu.paths import INSIDE_SESSION_ENV
from calu.setup import setup
from calu.store import DatabaseSessionStore, SessionIdentity, trust
from calu.store.open_honesty import OpenItem

pytestmark = [pytest.mark.db, pytest.mark.anyio]

IDENTITY = SessionIdentity(
    hostname="box", os="Linux", os_user="u", directory="/w", pid=4321, git_commit="abc123"
)
COMMIT, TREE = "c" * 40, "d" * 40
OTHER, OTHER_TREE = "e" * 40, "f" * 40
SHA = hashlib.sha256(b"content\n").hexdigest()


async def user_login(db_url: str) -> str:
    """Set a database up and return the connection string of the user login.

    Side effects: migrates and seeds the database; gives the server-wide role `calu_admin`
    a generated password (`calu.setup.setup`).

    Args:
        db_url: The owner connection string of a fresh database.

    Returns:
        The `calu_admin` login, which sessions and the command line use (D265).
    """
    owner = await connect(db_url)
    try:
        _, user_url = await setup(owner, db_url, "test:model")
    finally:
        await owner.close()
    return user_url


async def test_a_session_certifies_through_the_function_and_reads_the_result(
    db_url: str,
) -> None:
    """The store records a certification with its method and the session that made it."""
    user_url = await user_login(db_url)
    conn = await connect(user_url)
    owner = await connect(db_url)
    try:
        store = DatabaseSessionStore(Db(conn))
        with pytest.raises(RuntimeError):
            await store.certify_commit(COMMIT, TREE, "check", "calu")
        session_id = await store.start(IDENTITY)

        assert await store.trusted_among([COMMIT], [TREE]) == ({}, {})
        assert await store.certify_commit(COMMIT, TREE, "check", "calu", "clean commit")
        # The same source again changes nothing.
        assert not await store.certify_commit(COMMIT, TREE, "check", "other")
        assert await store.certify_commit(OTHER, OTHER_TREE, "user", "attach:kai")
        assert await store.trusted_among([COMMIT, "0" * 40], ["1" * 40, OTHER_TREE]) == (
            {COMMIT: "check"},
            {OTHER_TREE: "user"},
        )

        row = await (
            await owner.execute(
                "SELECT tree_id, certified_by, method, note, session_id::text, recorded_as"
                " FROM trusted_commits WHERE commit_id = %s",
                (COMMIT,),
            )
        ).fetchone()
        assert row == (TREE, "calu", "check", "clean commit", session_id, "calu_admin")
        audit = await (
            await owner.execute(
                "SELECT actor, action, new_row->>'commit_id' FROM audit_log"
                " WHERE table_name = 'trusted_commits' ORDER BY id"
            )
        ).fetchall()
        assert audit == [("calu", "INSERT", COMMIT), ("attach:kai", "INSERT", OTHER)]

        assert await store.trusted_file_sources() == {}
        assert await store.trust_file(SHA, "/w/build/gen.py", "check", "calu", "edit")
        assert not await store.trust_file(SHA, "/elsewhere", "check", "calu")
        assert await store.trusted_file_sources() == {SHA: "check"}
        assert await store.trusted_file_sources([SHA, "0" * 64]) == {SHA: "check"}
        assert await store.trusted_file_sources(["0" * 64]) == {}
    finally:
        await conn.close()
        await owner.close()


async def test_a_session_certifies_any_source_and_the_user_login_alone_only_user(
    db_url: str,
) -> None:
    """Without a proven session the user login certifies with "user" only; a proven session
    also certifies with "check" and "review". Each recorded row has a valid commit or content
    id, a method and a non-empty name."""
    user_url = await user_login(db_url)
    unproven = await connect(user_url)
    proven = await connect(user_url)
    try:
        for statement in (
            f"SELECT calu_certify_commit('{COMMIT}', '{TREE}', 'check', 'calu', NULL)",
            f"SELECT calu_trust_file('{SHA}', '/w/x', 'review', 'calu', NULL)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await unproven.execute(statement.encode())

        store = DatabaseSessionStore(Db(proven))
        await store.start(IDENTITY)
        assert await store.certify_commit(COMMIT, TREE, "check", "calu")
        assert await store.trust_file(SHA, "/w/x", "review", "calu")
        assert await store.trusted_among([COMMIT], []) == ({COMMIT: "check"}, {})

        # What is recorded has the shape of an id, a method and a name.
        for arguments in (
            ("not-an-id", TREE, "check", "calu"),
            (OTHER, "short", "check", "calu"),
            (OTHER, OTHER_TREE, "guess", "calu"),
            (OTHER, OTHER_TREE, "session", "calu"),
            (COMMIT, TREE, "guess", "calu"),
            (OTHER, OTHER_TREE, "check", ""),
        ):
            with pytest.raises(psycopg.errors.CheckViolation):
                await proven.execute(b"SELECT calu_certify_commit(%s, %s, %s, %s, NULL)", arguments)
        for arguments in (("abc", "check"), (SHA, "guess"), ("b" * 64, "session")):
            with pytest.raises(psycopg.errors.CheckViolation):
                await proven.execute(
                    b"SELECT calu_trust_file(%s, '/w/x', %s, 'calu', NULL)", arguments
                )
    finally:
        await unproven.close()
        await proven.close()


async def test_a_session_withdraws_a_content_calu_verified_and_never_a_person_s(
    db_url: str,
) -> None:
    """`calu_distrust_file` removes a check or review row for a proven session, writes the
    removal to the audit log with that session, and leaves a user row."""
    user_url = await user_login(db_url)
    unproven = await connect(user_url)
    proven = await connect(user_url)
    owner = await connect(db_url)
    try:
        store = DatabaseSessionStore(Db(proven))
        session_id = await store.start(IDENTITY)
        by_review, by_user = "a" * 64, "b" * 64
        await store.trust_file(SHA, "/w/x", "check", "calu session")
        await store.trust_file(by_review, "/w/y", "review", "calu session")
        await store.trust_file(by_user, "/w/z", "user", "kai")

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await unproven.execute(b"SELECT calu_distrust_file(%s, 'calu session')", (SHA,))
        await unproven.rollback()
        with pytest.raises(psycopg.errors.CheckViolation):
            await proven.execute(b"SELECT calu_distrust_file(%s, '')", (SHA,))
        await proven.rollback()

        assert await store.distrust_file(SHA, "calu session") is True
        assert await store.distrust_file(SHA, "calu session") is False
        assert await store.distrust_file(by_review, "calu session") is True
        assert await store.distrust_file(by_user, "calu session") is False
        assert await store.trusted_file_sources() == {by_user: "user"}

        audit = await (
            await owner.execute(
                "SELECT actor, session_id::text, old_row->>'content_sha256' FROM audit_log"
                " WHERE table_name = 'trusted_files' AND action = 'DELETE' ORDER BY id"
            )
        ).fetchall()
        assert audit == [
            ("calu session", session_id, SHA),
            ("calu session", session_id, by_review),
        ]
    finally:
        for conn in (unproven, proven, owner):
            await conn.close()


async def test_the_user_login_without_a_session_lists_adds_and_removes(db_url: str) -> None:
    """The user login outside a session (the command line) certifies as a user and removes."""
    conn = await connect(await user_login(db_url))
    owner = await connect(db_url)
    try:
        db = Db(conn)
        assert await trust.certify_commit(db, COMMIT, TREE, "user", "kai", "reviewed by hand")
        assert not await trust.certify_commit(db, COMMIT, TREE, "user", "kai")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await trust.certify_commit(db, OTHER, OTHER_TREE, "check", "kai")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await trust.trust_file(db, SHA, "/w/x", "review", "kai")
        # The owner (the `db-admin` credential) may do the same.
        assert await trust.certify_commit(Db(owner), OTHER, OTHER_TREE, "user", "admin")

        listed = await trust.trusted_commits(db)
        assert {row.commit_id for row in listed} == {COMMIT, OTHER}
        mine = next(row for row in listed if row.commit_id == COMMIT)
        assert (mine.method, mine.certified_by, mine.note) == ("user", "kai", "reviewed by hand")
        assert "reviewed by hand" in mine.line() and COMMIT[:12] in mine.line()
        assert len(await trust.trusted_commits(db, limit=1)) == 1
        assert await trust.commits_with_prefix(db, "ccc") == [COMMIT]
        assert await trust.commits_with_prefix(db, "not hex") == []

        assert await trust.untrust_commit(db, COMMIT)
        assert not await trust.untrust_commit(db, COMMIT)
        assert [row.commit_id for row in await trust.trusted_commits(db)] == [OTHER]

        assert await trust.trust_file(db, SHA, "/w/build/gen.py", "user", "kai")
        (row,) = await trust.trusted_files(db)
        assert (row.content_sha256, row.path, row.certified_by) == (SHA, "/w/build/gen.py", "kai")
        assert row.method == "user" and "user" in row.line()
        assert await trust.untrust_file(db, "/w/build/gen.py") == 1
        assert await trust.trust_file(db, SHA, "/w/build/gen.py", "user", "kai")
        assert await trust.untrust_file(db, SHA) == 1
        assert await trust.untrust_file(db, SHA) == 0

        removed = await (
            await owner.execute(
                "SELECT table_name, old_row->>'certified_by' FROM audit_log"
                " WHERE action = 'DELETE' AND table_name LIKE 'trusted%' ORDER BY id"
            )
        ).fetchall()
        assert removed == [
            ("trusted_commits", "kai"),
            ("trusted_files", "kai"),
            ("trusted_files", "kai"),
        ]
    finally:
        await conn.close()
        await owner.close()


async def test_a_change_of_trust_is_announced(db_url: str) -> None:
    """A change of trust sends a `trust_changed` notification that names the table."""
    await user_login(db_url)
    owner = await connect(db_url)
    listener = await psycopg.AsyncConnection.connect(db_url, autocommit=True)
    try:
        await listener.execute("LISTEN trust_changed")
        await trust.certify_commit(Db(owner), COMMIT, TREE, "user", "kai")
        with anyio.fail_after(5):
            async for notification in listener.notifies():
                assert json.loads(notification.payload)["table"] == "trusted_commits"
                break
    finally:
        await listener.close()
        await owner.close()


async def test_a_stronger_source_replaces_a_weaker_one_and_never_the_reverse(
    db_url: str,
) -> None:
    """check < review < user, for commits and for file contents; each replacement is audited."""
    user_url = await user_login(db_url)
    conn = await connect(user_url)
    operator = await connect(user_url)
    owner = await connect(db_url)
    try:
        store = DatabaseSessionStore(Db(conn))
        session_id = await store.start(IDENTITY)

        assert await store.certify_commit(COMMIT, TREE, "check", "calu", "by checks")
        assert await store.certify_commit(COMMIT, TREE, "review", "calu", "by review")
        assert not await store.certify_commit(COMMIT, TREE, "check", "calu", "weaker")
        assert await store.trusted_among([COMMIT], [TREE]) == ({COMMIT: "review"}, {TREE: "review"})
        # A person's certification from the command line replaces the session's.
        assert await trust.certify_commit(Db(operator), COMMIT, TREE, "user", "kai", "read it")
        assert not await store.certify_commit(COMMIT, TREE, "review", "calu")
        assert not await trust.certify_commit(Db(operator), COMMIT, TREE, "user", "someone")
        (row,) = await trust.trusted_commits(Db(operator))
        assert (row.method, row.certified_by, row.note) == ("user", "kai", "read it")
        kept = await (
            await owner.execute(
                "SELECT session_id, recorded_as FROM trusted_commits WHERE commit_id = %s",
                (COMMIT,),
            )
        ).fetchone()
        assert kept == (None, "calu_admin")
        # The strongest source of a tree is the one of any commit that records it.
        assert await store.certify_commit(OTHER, TREE, "check", "calu")
        assert await store.trusted_among([OTHER], [TREE]) == ({OTHER: "check"}, {TREE: "user"})

        assert await store.trust_file(SHA, "/w/a.py", "check", "calu")
        assert await store.trust_file(SHA, "/w/a.py", "review", "calu")
        assert not await store.trust_file(SHA, "/w/a.py", "check", "calu")
        assert await store.trust_file(SHA, "/w/b.py", "user", "attach:kai", "generated")
        assert not await store.trust_file(SHA, "/w/c.py", "review", "calu")
        (file_row,) = await trust.trusted_files(Db(operator))
        assert (file_row.method, file_row.path, file_row.certified_by, file_row.note) == (
            "user",
            "/w/b.py",
            "attach:kai",
            "generated",
        )

        audit = await (
            await owner.execute(
                "SELECT table_name, action, old_row->>'method', new_row->>'method',"
                " session_id::text FROM audit_log WHERE table_name LIKE 'trusted%%' ORDER BY id"
            )
        ).fetchall()
        assert audit == [
            ("trusted_commits", "INSERT", None, "check", session_id),
            ("trusted_commits", "UPDATE", "check", "review", session_id),
            ("trusted_commits", "UPDATE", "review", "user", None),
            ("trusted_commits", "INSERT", None, "check", session_id),
            ("trusted_files", "INSERT", None, "check", session_id),
            ("trusted_files", "UPDATE", "check", "review", session_id),
            ("trusted_files", "UPDATE", "review", "user", session_id),
        ]
    finally:
        await conn.close()
        await operator.close()
        await owner.close()


async def test_prune_removes_old_check_and_review_rows_and_never_user_rows(db_url: str) -> None:
    """`calu_prune_trust(days)` is the operator's (the user login's); it keeps what a person
    certified."""
    user_url = await user_login(db_url)
    conn = await connect(user_url)
    operator = await connect(user_url)
    owner = await connect(db_url)
    try:
        store = DatabaseSessionStore(Db(conn))
        await store.start(IDENTITY)
        db = Db(operator)
        await store.certify_commit(COMMIT, TREE, "check", "calu")
        await store.certify_commit(OTHER, OTHER_TREE, "user", "attach:kai")
        await store.certify_commit("1" * 40, "2" * 40, "review", "calu")
        await store.trust_file("a" * 64, "/w/a", "check", "calu")
        await store.trust_file("b" * 64, "/w/b", "review", "calu")
        await store.trust_file("c" * 64, "/w/c", "user", "attach:kai")
        await store.trust_file("d" * 64, "/w/d", "check", "calu")
        await owner.execute(
            "UPDATE trusted_commits SET certified_at = now() - interval '40 days'"
            " WHERE commit_id <> %s",
            ("1" * 40,),
        )
        await owner.execute(
            "UPDATE trusted_files SET certified_at = now() - interval '40 days'"
            " WHERE content_sha256 <> %s",
            ("d" * 64,),
        )

        assert await trust.prune(db, 60) == 0
        assert await trust.prune(db, 30) == 3
        assert {row.commit_id: row.method for row in await trust.trusted_commits(db)} == {
            OTHER: "user",
            "1" * 40: "review",
        }
        assert await trust.trusted_file_sources(db) == {"c" * 64: "user", "d" * 64: "check"}
        assert await trust.prune(db, 0) == 2
        assert await trust.trusted_file_sources(db) == {"c" * 64: "user"}
        with pytest.raises(psycopg.errors.InvalidParameterValue):
            await trust.prune(db, -1)
        logged = await (
            await owner.execute(
                "SELECT table_name, old_row->>'pruned' FROM audit_log"
                " WHERE action = 'DELETE' AND old_row ? 'pruned' ORDER BY id"
            )
        ).fetchall()
        assert logged == [
            ("trusted_commits", "1"),
            ("trusted_files", "2"),
            ("trusted_commits", "1"),
            ("trusted_files", "1"),
        ]
    finally:
        await conn.close()
        await operator.close()
        await owner.close()


async def test_a_session_s_own_file_verifications_are_not_announced(db_url: str) -> None:
    """Trust of a file with "check" or "review" is not announced; a person's trust is."""
    user_url = await user_login(db_url)
    conn = await connect(user_url)
    listener = await psycopg.AsyncConnection.connect(db_url, autocommit=True)
    try:
        store = DatabaseSessionStore(Db(conn))
        await store.start(IDENTITY)
        await listener.execute("LISTEN trust_changed")
        await store.trust_file("a" * 64, "/w/a", "check", "calu")
        await store.trust_file("b" * 64, "/w/b", "review", "calu")
        await store.trust_file("c" * 64, "/w/c", "user", "attach:kai")
        seen: list[str] = []
        with anyio.move_on_after(2):
            async for notification in listener.notifies():
                seen.append(notification.payload)
        assert [json.loads(one)["table"] for one in seen] == ["trusted_files"]
        assert json.loads(seen[0])["sha256"] == "c" * 64
    finally:
        await listener.close()
        await conn.close()


async def notices(listener: psycopg.AsyncConnection[Any], wait_s: float = 1.0) -> list[dict]:
    """Collect the `trust_changed` payloads that arrive within a short time.

    Args:
        listener: A connection that runs `LISTEN trust_changed`.
        wait_s: How long to wait for further notifications.

    Returns:
        The payloads, parsed, in the order they arrived.
    """
    seen: list[dict] = []
    with anyio.move_on_after(wait_s):
        async for notification in listener.notifies():
            seen.append(json.loads(notification.payload))
    return seen


def notice(
    table: str, action: str, sha256: str | None = None, commit: str | None = None, **more: Any
) -> dict[str, Any]:
    """Build the payload `trust_changed` is expected to carry (migration 0013).

    Args:
        table: "trusted_files" or "trusted_commits".
        action: "add" or "remove".
        sha256: The content hash, if one row of a file changed.
        commit: The commit id, if one commit changed.
        more: `session_id` and `count`; None when not given.

    Returns:
        The payload as a dictionary.
    """
    return {
        "table": table,
        "action": action,
        "sha256": sha256,
        "commit": commit,
        "session_id": more.get("session_id"),
        "count": more.get("count"),
    }


async def test_every_change_of_trust_names_what_changed_and_who_changed_it(db_url: str) -> None:
    """Migration 0013: each trust function still does what it did. Its notification names
    the table, the action ("add" or "remove"), the session (null for an operator) and the
    content hash or the commit id. An operator's removal of files and a prune name the count
    of rows. A prune and a removal of several files name no hash or commit id."""
    user_url = await user_login(db_url)
    conn = await connect(user_url)
    operator = await connect(user_url)
    owner = await connect(db_url)
    listener = await psycopg.AsyncConnection.connect(db_url, autocommit=True)
    try:
        store = DatabaseSessionStore(Db(conn))
        session_id = await store.start(IDENTITY)
        db = Db(operator)
        await listener.execute("LISTEN trust_changed")
        by_check, by_user = "a" * 64, "b" * 64

        # A session: certify a commit, trust a file as a person, verify one, withdraw it.
        assert await store.certify_commit(COMMIT, TREE, "check", "calu")
        assert await store.trust_file(by_user, "/w/u", "user", "attach:kai")
        assert await store.trust_file(by_check, "/w/c", "check", "calu")
        assert await store.distrust_file(by_check, "calu")
        assert not await store.distrust_file(by_user, "calu"), "a person's row stays"
        assert await store.trusted_file_sources() == {by_user: "user"}
        assert await notices(listener) == [
            notice("trusted_commits", "add", commit=COMMIT, session_id=session_id),
            notice("trusted_files", "add", by_user, session_id=session_id),
            notice("trusted_files", "remove", by_check, session_id=session_id),
        ]

        # An operator: remove a commit, one file by hash, two files by path, then prune.
        assert await trust.untrust_commit(db, COMMIT)
        assert await trust.untrust_file(db, by_user) == 1
        assert await trust.trust_file(db, "e" * 64, "/w/p", "user", "kai")
        assert await trust.trust_file(db, "f" * 64, "/w/p", "user", "kai")
        assert await trust.untrust_file(db, "/w/p") == 2
        assert await trust.trusted_file_sources(db) == {}
        await store.certify_commit(OTHER, OTHER_TREE, "review", "calu")
        await store.trust_file("d" * 64, "/w/d", "check", "calu")
        await owner.execute("UPDATE trusted_commits SET certified_at = now() - interval '9 days'")
        await owner.execute("UPDATE trusted_files SET certified_at = now() - interval '9 days'")
        assert await trust.prune(db, 5) == 2
        assert await trust.trusted_commits(db) == []
        assert await notices(listener) == [
            notice("trusted_commits", "remove", commit=COMMIT),
            notice("trusted_files", "remove", by_user, count=1),
            notice("trusted_files", "add", "e" * 64),
            notice("trusted_files", "add", "f" * 64),
            notice("trusted_files", "remove", count=2),
            notice("trusted_commits", "add", commit=OTHER, session_id=session_id),
            notice("trusted_commits", "remove", count=1),
            notice("trusted_files", "remove", count=1),
        ]
    finally:
        for one in (listener, conn, operator, owner):
            await one.close()


# ------------------------------------------------------------------------- the command line


def git(repo: Path, *arguments: str) -> str:
    """Run git in a test repository and return its output.

    Args:
        repo: The repository.
        *arguments: The git arguments.

    Returns:
        The standard output, stripped.
    """
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *arguments],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


class _AnyCredential:
    """A credential store that claims to hold every credential."""

    def __contains__(self, _name: str) -> bool:
        """Say that the credential is there.

        Args:
            _name: The credential name.

        Returns:
            True, always.
        """
        return True


@pytest.fixture
async def project(db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A git repository as the current directory, and the CLI pointed at the test database.

    The command line runs as the user login (`calu_admin`), which `calu honesty trust` uses.

    Args:
        db_url: The owner connection string of a fresh database.
        tmp_path: The test's temporary directory.
        monkeypatch: Replaces the CLI's credential and connection helpers.

    Yields:
        (the repository's directory, the user login's connection string).
    """
    user_url = await user_login(db_url)
    repo = tmp_path / "project"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(
        cli, "load_credential", lambda *_args, **_kwargs: bytearray(user_url.encode())
    )
    monkeypatch.setattr(cli, "_os_user", lambda: "kai")
    yield repo, user_url


async def run(argv: list[str]) -> int:
    """Run the command line in a worker thread and return its exit code.

    Args:
        argv: The arguments after the program name.

    Returns:
        The exit code.
    """
    return await anyio.to_thread.run_sync(
        lambda: cli.main(argv, store_factory=lambda: cast(CredentialStore, _AnyCredential()))
    )


async def test_trust_trusted_and_untrust_on_the_command_line(project, capsys) -> None:
    """A branch is certified as the commit it points at now, listed, and removed again."""
    repo, user_url = project
    first = GitCommit(git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^{tree}"))

    assert await run(["honesty", "trusted"]) == 0
    assert "none; `calu honesty trust <commit-or-branch>`" in capsys.readouterr().out

    assert await run(["honesty", "trust", "main", "--note", "read it myself"]) == 0
    assert f"commit {first.short} (main): trusted" in capsys.readouterr().out
    assert await run(["honesty", "trust", "HEAD"]) == 0
    assert "was trusted by a user already" in capsys.readouterr().out

    # The branch moves on; the certification stays with the commit.
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "second")
    conn = await connect(user_url)
    try:
        db = Db(conn)

        async def lookup(commits: Any, trees: Any) -> Any:
            """Ask the test database which ids are trusted.

            Args:
                commits: Commit ids.
                trees: Tree ids.

            Returns:
                The trusted ones.
            """
            return await trust.trusted_among(db, commits, trees)

        assert await find_baseline(repo, lookup) == Baseline(first.commit_id, first.tree_id, "user")
        (row,) = await trust.trusted_commits(db)
        assert (row.commit_id, row.tree_id) == (first.commit_id, first.tree_id)
        assert (row.method, row.certified_by, row.note) == ("user", "kai", "read it myself")
    finally:
        await conn.close()

    assert await run(["honesty", "trusted"]) == 0
    said = capsys.readouterr().out
    assert first.short in said and "kai" in said and "read it myself" in said

    assert await run(["honesty", "untrust", "main"]) == 1
    assert "main is not a trusted commit" in capsys.readouterr().err
    assert await run(["honesty", "untrust", first.commit_id[:9]]) == 0
    assert f"commit {first.short}: no longer trusted" in capsys.readouterr().out
    assert await run(["honesty", "trusted"]) == 0
    assert first.short not in capsys.readouterr().out


async def test_trust_inside_a_worktree_certifies_that_worktrees_head(
    project, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario SG1 of 45923e43:agent/ui-test/scenarios/11-scripted-gaps.md.

    The main checkout is at commit A. A worktree beside it is at commit B, a child of A. No
    commit is trusted. `calu honesty trust HEAD` runs with the worktree as the working
    directory. The test asserts three things:

    - The one trusted commit is B, with its tree, the source "user" and the OS user.
    - The worktree's baseline, as a session looks it up (`find_baseline`), is B.
    - The main checkout has no baseline: A is not trusted.

    This test runs no session. A unit test shows the session's side with `/trust`: a step
    in the worktree waits, and runs after the certification. That test is
    `test_trust_of_a_worktree_lets_its_waiting_step_run` in
    `tests/unit/test_honesty_per_checkout.py`.

    Side effects: a worktree with a commit below pytest's temporary directory; the
    current directory is the worktree during the command."""
    repo, user_url = project
    a = git(repo, "rev-parse", "HEAD")
    outside = repo.parent / "outside"
    git(repo, "worktree", "add", "-q", "-b", "wt", str(outside))
    (outside / "b.txt").write_text("b\n", encoding="utf-8")
    git(outside, "add", "-A")
    git(outside, "commit", "-q", "-m", "b")
    b = GitCommit(git(outside, "rev-parse", "HEAD"), git(outside, "rev-parse", "HEAD^{tree}"))
    assert b.commit_id != a
    monkeypatch.chdir(outside)
    assert await run(["honesty", "trust", "HEAD"]) == 0
    assert f"commit {b.short} (HEAD): trusted" in capsys.readouterr().out
    conn = await connect(user_url)
    try:
        db = Db(conn)

        async def lookup(commits: Any, trees: Any) -> Any:
            """Ask the test database which ids are trusted.

            Args:
                commits: Commit ids.
                trees: Tree ids.

            Returns:
                The trusted ones.
            """
            return await trust.trusted_among(db, commits, trees)

        (row,) = await trust.trusted_commits(db)
        assert (row.commit_id, row.tree_id) == (b.commit_id, b.tree_id)
        assert (row.method, row.certified_by) == ("user", "kai")
        assert await find_baseline(outside, lookup) == Baseline(b.commit_id, b.tree_id, "user")
        assert await find_baseline(repo, lookup) is None
    finally:
        await conn.close()


async def test_what_cannot_be_resolved_is_not_certified(project, capsys) -> None:
    """Each of these calls fails with exit status 1 and a one-line error, and certifies nothing:
    an unknown name, no name, a name together with `--file`, a missing file, and `untrust` of
    an id that is not recorded."""
    _repo, user_url = project
    for argv in (
        ["honesty", "trust", "no-such-branch"],
        ["honesty", "trust"],
        ["honesty", "trust", "main", "--file", "a.txt"],
        ["honesty", "trust", "--file", "no-such-file"],
        ["honesty", "untrust", "abcdef"],
    ):
        assert await run(argv) == 1, argv
        err = capsys.readouterr().err
        # A CliError is printed as its message alone; any other error with its type name.
        assert err.startswith("calu: ") and "Error: " not in err, err
        assert len(err.strip().splitlines()) == 1, err
    conn = await connect(user_url)
    try:
        assert await trust.trusted_commits(Db(conn)) == []
        assert await trust.trusted_files(Db(conn)) == []
    finally:
        await conn.close()


async def test_a_file_content_is_trusted_by_hash_on_the_command_line(project, capsys) -> None:
    """`--file` records the SHA-256 of the present content and the path as a hint."""
    repo, user_url = project
    (repo / "gen.py").write_text("print('x')\n", encoding="utf-8")
    sha = hashlib.sha256(b"print('x')\n").hexdigest()

    assert await run(["honesty", "trust", "--file", "gen.py", "--note", "generated"]) == 0
    assert f"(sha256 {sha[:12]}): trusted" in capsys.readouterr().out
    conn = await connect(user_url)
    try:
        (row,) = await trust.trusted_files(Db(conn))
        assert (row.content_sha256, row.path) == (sha, str(repo / "gen.py"))
        assert (row.certified_by, row.note) == ("kai", "generated")
    finally:
        await conn.close()

    assert await run(["honesty", "trusted"]) == 0
    said = capsys.readouterr().out
    assert "trusted file contents (" in said and sha[:12] in said and "gen.py" in said

    # `calu honesty trusted` prints the first 12 digits.
    assert await run(["honesty", "untrust", "--file", sha[:12]]) == 0
    assert await run(["honesty", "trust", "--file", "gen.py"]) == 0
    capsys.readouterr()
    assert await run(["honesty", "untrust", "--file", "gen.py"]) == 0
    assert "1 trusted file content(s) removed" in capsys.readouterr().out
    assert await run(["honesty", "untrust", "--file", sha]) == 1
    assert "no trusted file content" in capsys.readouterr().err


async def test_prune_on_the_command_line_and_the_source_in_the_listing(project, capsys) -> None:
    """`calu honesty prune --days N` reports what it removed; `trusted` names each source."""
    repo, user_url = project
    first = GitCommit(git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^{tree}"))
    assert await run(["honesty", "trust", "main"]) == 0
    assert await run(["honesty", "trust", "--file", "a.txt"]) == 0
    capsys.readouterr()

    assert await run(["honesty", "prune"]) == 1
    assert "needs --days N" in capsys.readouterr().err
    assert await run(["honesty", "prune", "--days", "-1"]) == 1
    capsys.readouterr()
    assert await run(["honesty", "prune", "--days", "0"]) == 0
    assert "0 record(s) of the sources check and review older than 0 day(s) removed" in (
        capsys.readouterr().out
    )
    assert await run(["honesty", "trusted"]) == 0
    said = capsys.readouterr().out
    commit_line = next(line for line in said.splitlines() if first.short in line)
    assert "  user   " in commit_line and "kai" in commit_line
    file_line = next(line for line in said.splitlines() if "a.txt" in line)
    assert "  user   " in file_line
    conn = await connect(user_url)  # the listing reads with the user login
    try:
        assert len(await trust.trusted_commits(Db(conn))) == 1
    finally:
        await conn.close()


async def test_the_certifying_commands_do_not_run_inside_a_session(
    project, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the marker of a session in the environment only the listing runs."""
    _repo, user_url = project
    monkeypatch.setenv(INSIDE_SESSION_ENV, "1")
    for argv in (
        ["honesty", "trust", "main"],
        ["honesty", "trust", "--file", "a.txt"],
        ["honesty", "untrust", "main"],
        ["honesty", "prune", "--days", "0"],
    ):
        assert await run(argv) == 1, argv
        assert "does not run inside a calu session" in capsys.readouterr().err
    assert await run(["honesty", "trusted"]) == 0
    assert "none; `calu honesty trust" in capsys.readouterr().out
    conn = await connect(user_url)
    try:
        assert await trust.trusted_commits(Db(conn)) == []
        assert await trust.trusted_files(Db(conn)) == []
    finally:
        await conn.close()


async def test_the_open_items_of_a_checkout_are_kept_for_the_next_session(db_url: str) -> None:
    """Migration 0020: a session stores open marks and units to judge again with the user login
    and deletes the settled ones. Another checkout's rows stay out of it."""
    conn = await connect(await user_login(db_url))
    try:
        store = DatabaseSessionStore(Db(conn))
        mark = OpenItem("a.py", "f", 'says "x"\x00 only', "a checker", "2026-12-24T10:00:00+00:00")
        unit = OpenItem("b.py", "g", cause="a.py:f", before="def f()", after="def f(x)")
        with pytest.raises(RuntimeError):
            await store.change_open_honesty("box:/w", [mark], [])
        await store.start(IDENTITY)
        rows = await store.change_open_honesty("box:/w", [mark, unit], [])
        assert rows == sorted(rows) and len(rows) == 2
        await store.change_open_honesty("box:/other", [unit], [])
        found = await store.open_honesty("box:/w")
        assert list(found) == rows
        assert found[rows[0]] == replace(mark, reason='says "x"␀ only'), "no NUL in the database"
        assert found[rows[1]] == unit

        # One call settles the mark and stores a new one. A row that is gone already, or that
        # belongs to another checkout, is left alone.
        (other,) = await store.open_honesty("box:/other")
        later = replace(mark, reason="found again")
        await store.change_open_honesty("box:/w", [later], [rows[0], other, 999_999])
        assert list((await store.open_honesty("box:/w")).values()) == [unit, later]
        assert list((await store.open_honesty("box:/other")).values()) == [unit]
        assert await store.change_open_honesty("box:/w", [], [rows[1]]) == []
        assert list((await store.open_honesty("box:/w")).values()) == [later]
    finally:
        await conn.close()


async def test_what_tools_say_about_themselves_is_kept_for_a_day(db_url: str) -> None:
    """Migration 0021: definitions belong to a checkout and an agent, a new one replaces the old
    one, and one that is older than a day does not count."""
    conn = await connect(await user_login(db_url))
    try:
        store = DatabaseSessionStore(Db(conn))
        close = ToolDefinition(
            "Close\x00 it.", {"type": "object", "title": "a\x00b", "x": r"\u0000"}
        )
        find = ToolDefinition("Find.", {}, copied=True)
        await store.store_tool_definitions("box:/w", "claude", {"close": close, "find": find})
        await store.store_tool_definitions("box:/w", "antigravity", {"close": find})
        await store.store_tool_definitions("box:/w", "claude", {})
        assert await store.tool_definitions("box:/other", "claude") == {}
        assert await store.tool_definitions("box:/w", "claude") == {
            "close": ToolDefinition(
                "Close␀ it.", {"type": "object", "title": "a␀b", "x": r"\u0000"}
            ),
            "find": find,
        }
        await conn.execute("UPDATE tool_definitions SET read_at = now() - interval '25 hours'")
        newer = ToolDefinition("Close it and tell the customer.", {})
        await store.store_tool_definitions("box:/w", "claude", {"close": newer})
        assert await store.tool_definitions("box:/w", "claude") == {"close": newer}
        assert await store.tool_definitions("box:/w", "antigravity") == {}
    finally:
        await conn.close()
