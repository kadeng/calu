"""ARC on PostgreSQL: the store, the table's own limits, the notifications, the command line.

The scenarios of `tests/unit/arc_store_cases.py` run here on `DatabaseArcStore`, the same
ones the in-memory twin passes. The rest is what only the database has. Every test works in
a fresh test database (`db_url`). Tests that set it up with `setup` or `user_login` also give
the server-wide role `calu_admin` a new password. The test that uses `run` has its side effect.
"""

import json
from collections.abc import Awaitable, Callable

import anyio
import psycopg
import pytest

from calu.arc import cli as arc_cli
from calu.arc import sessions
from calu.arc.model import ArcError
from calu.arc.store import ArcStore, DatabaseArcStore
from calu.cli import build_parser
from calu.db import Db, connect, migrate
from calu.db.notify import ARC_CHANGED, ARC_MESSAGE, Notifier
from calu.setup import setup
from calu.store import DatabaseSessionStore, SessionIdentity
from tests.db.test_cli_reports import (
    prepared,  # ruff: ignore[unused-import] (a fixture, used by name)
    run,
)
from tests.db.test_trust import user_login
from tests.unit.arc_store_cases import CASES

pytestmark = [pytest.mark.db, pytest.mark.anyio]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.__name__)
async def test_the_database_store_follows_the_rules_of_every_store(
    db_url: str, case: Callable[[ArcStore], Awaitable[None]]
) -> None:
    conn = await connect(db_url)
    try:
        await migrate(conn)
        await case(DatabaseArcStore(Db(conn)))
    finally:
        await conn.close()


async def test_the_user_login_may_do_everything_the_store_does(db_url: str) -> None:
    """Sessions and the command line use the role `calu_admin`, not the owner.

    The test covers the store's main actions. It leaves out `set_extra`, direct messages and
    some of the reads.
    """
    conn = await connect(await user_login(db_url))
    try:
        store = DatabaseArcStore(Db(conn))
        backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
        await store.post(backend.id, "hello")
        await store.mark_read(backend.id, 99)
        await store.set_topic("#dev", "a topic", nick="kai")
        await store.rename("#dev", "backend", "api")
        await store.set_wake("#dev", "api", "all")
        await store.part("#dev", "api", by="cli:kai")
        await store.archive("#dev", by="cli:kai")
        assert await store.prune(14) == 0
        assert len(await store.tail("#dev")) == 5
    finally:
        await conn.close()


async def test_the_tables_enforce_the_forms_themselves(db_url: str) -> None:
    """A client that skips the module cannot store what the module refuses."""
    conn = await connect(db_url)
    try:
        await migrate(conn)
        store = DatabaseArcStore(Db(conn))
        backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
        message = (
            "INSERT INTO arc_messages (channel_id, member_id, nick, sender, kind, text)"
            " VALUES (%s, %s, 'backend', %s, %s, %s)"
        )
        member = (
            "INSERT INTO arc_members (channel_id, nick, kind, conversation, user_name,"
            " joined_by) VALUES (%s, %s, %s, %s, %s, 'test')"
        )
        room = backend.channel_id
        refused: list[tuple[str, tuple[object, ...]]] = [
            ("INSERT INTO arc_channels (name, created_by) VALUES (%s, 'test')", ("no-hash",)),
            ("INSERT INTO arc_channels (name, created_by) VALUES (%s, 'test')", ("#Upper",)),
            ("INSERT INTO arc_channels (name, created_by) VALUES (%s, 'test')", ("#dev",)),
            (message, (room, backend.id, "agent", "say", "x" * 1001)),
            (message, (room, backend.id, "agent", "say", "two\nlines")),
            (message, (room, backend.id, "agent", "shout", "hello")),
            (message, (room, backend.id, "robot", "say", "hello")),
            (member, (room, "backend", "agent", "conv-b", None)),  # the nick is taken
            (member, (room, "other", "agent", "conv-a", None)),  # the conversation is in it
            (member, (room, "Bad Nick", "agent", "conv-b", None)),
            (member, (room, "both", "agent", "conv-b", "kai")),  # an agent has no user name
            (member, (room, "neither", "user", None, None)),
        ]
        for statement, params in refused:
            with pytest.raises(psycopg.errors.IntegrityError):
                await conn.execute(statement.encode(), params)
        assert len(await store.tail("#dev")) == 1 and len(await store.members("#dev")) == 1
    finally:
        await conn.close()


async def test_messages_and_membership_changes_are_announced(db_url: str) -> None:
    """`arc_message` carries the channel and the id; a moved read cursor announces nothing."""
    conn = await connect(db_url)
    listening = await connect(db_url)
    messages: list[dict[str, object]] = []
    changes: list[dict[str, object]] = []
    try:
        await migrate(conn)
        store = DatabaseArcStore(Db(conn))
        notifier = Notifier(listening)
        notifier.on(ARC_MESSAGE, lambda payload: messages.append(dict(payload)))
        notifier.on(ARC_CHANGED, lambda payload: changes.append(dict(payload)))

        async def until(condition: Callable[[], bool]) -> None:
            """Wait at most five seconds until `condition` holds."""
            with anyio.fail_after(5):
                while not condition():
                    await anyio.sleep(0.02)

        async with anyio.create_task_group() as tg:
            tg.start_soon(notifier.run)
            await until(lambda: notifier.listening)

            backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
            await until(lambda: len(messages) == 1 and len(changes) >= 2)
            assert messages[0] == {"channel_id": backend.channel_id, "id": backend.read_through}
            assert {change["table"] for change in changes} == {"arc_channels", "arc_members"}

            del changes[:]
            posted = await store.post(backend.id, "hello")
            await store.mark_read(backend.id, posted.id)
            await store.set_wake("#dev", "backend", "off")
            await until(lambda: len(messages) == 2 and len(changes) >= 1)
            assert messages[1] == {"channel_id": backend.channel_id, "id": posted.id}
            # The post and the moved cursor announced no change: only the new `wake` did.
            assert changes == [{"table": "arc_members"}]
            tg.cancel_scope.cancel()
    finally:
        await conn.close()
        await listening.close()


async def test_prune_removes_what_is_older_than_the_days_kept(db_url: str) -> None:
    conn = await connect(db_url)
    try:
        await migrate(conn)
        store = DatabaseArcStore(Db(conn))
        backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
        await store.join("#old", "backend", by="cli:kai", conversation="conv-a")
        await store.join("#dev", "gone", by="cli:kai", conversation="conv-b")
        await store.post(backend.id, "early")
        await store.part("#dev", "gone", by="cli:kai")
        await store.archive("#old", by="cli:kai")
        await conn.execute("UPDATE arc_messages SET created_at = created_at - interval '15 days'")
        await conn.execute("UPDATE arc_members SET left_at = left_at - interval '15 days'")
        await conn.execute("UPDATE arc_channels SET archived_at = archived_at - interval '15 days'")
        await store.post(backend.id, "today")

        assert await store.prune(14) == 5  # three joins, one line, one part
        assert [m.text for m in await store.tail("#dev")] == ["today"]
        assert [room.name for room in await store.channels(archived=True)] == ["#dev"]
        cur = await conn.execute("SELECT nick FROM arc_members")
        assert await cur.fetchall() == [("backend",)]
        assert await store.prune(14) == 0
    finally:
        await conn.close()


async def test_follow_prints_the_newest_lines_and_then_each_new_one(db_url: str) -> None:
    conn = await connect(db_url)
    listening = await connect(db_url)
    printed: list[str] = []
    try:
        await migrate(conn)
        db = Db(conn)
        store = DatabaseArcStore(db)
        backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
        await store.post(backend.id, "one")
        await store.post(backend.id, "two")
        async with anyio.create_task_group() as tg:
            tg.start_soon(arc_cli.follow, db, listening, "dev", 1, printed.append)
            with anyio.fail_after(5):
                while len(printed) < 1:
                    await anyio.sleep(0.02)
            with pytest.raises(ArcError, match="control"):
                await store.post(backend.id, "three \x1b[2J")
            other = await store.join("#other", "backend", by="cli:kai", conversation="conv-a")
            await store.post(other.id, "elsewhere")
            await store.post(backend.id, "four")
            with anyio.fail_after(5):
                while len(printed) < 2:
                    await anyio.sleep(0.02)
            await anyio.sleep(0.2)  # time for a line that must not come
            tg.cancel_scope.cancel()
        # Only this channel's lines, each once, in order. The store refused "three".
        assert [line.split(" ", 1)[1] for line in printed] == ["<backend> two", "<backend> four"]
    finally:
        await conn.close()
        await listening.close()


@pytest.mark.parametrize("broken", ["listening", "reading"])
async def test_follow_raises_the_database_error_itself_when_a_connection_breaks(
    db_url: str, broken: str
) -> None:
    """`calu.cli.main` reports a `psycopg.Error` as one line. In an exception group, as the
    task group raises it, the error would end the command with a traceback.

    The test ends one of its own two connections from a third one, on the server."""
    reading, listening, other = [await connect(db_url) for _ in range(3)]
    printed: list[str] = []
    try:
        await migrate(other)
        store = DatabaseArcStore(Db(other))
        backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
        ended = listening if broken == "listening" else reading
        pid = ended.info.backend_pid

        async def end_it() -> None:
            """End the connection once `follow` prints, then post a line that makes it read."""
            while not printed:
                await anyio.sleep(0.02)
            await other.execute("SELECT pg_terminate_backend(%s)", (pid,))
            await store.post(backend.id, "one")

        with anyio.fail_after(10):
            async with anyio.create_task_group() as tg:
                tg.start_soon(end_it)
                with pytest.raises(psycopg.Error):
                    await arc_cli.follow(Db(reading), listening, "dev", 1, printed.append)
    finally:
        for conn in (reading, listening, other):
            await conn.close()


@pytest.mark.usefixtures("prepared")
async def test_calu_arc_runs_through_the_real_command_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`calu arc ...` from `calu.cli.main` to the database and back to the terminal.

    The fixture `prepared` of `tests/db/test_cli_reports.py` points the command line at the
    test database, so no password is asked. The test prints nothing itself. It reads what
    the commands printed: channel text that it wrote.
    """
    assert await run(["arc", "join", "calu-dev", "--nick", "op"]) == 0
    assert await run(["arc", "say", "calu-dev", "rebase", "before", "you", "go", "on"]) == 0
    assert await run(["arc", "tail", "calu-dev", "-n", "1"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "you are in #calu-dev as op"
    assert out[1].endswith(" #calu-dev <op> rebase before you go on")
    assert out[2].endswith(" <op> rebase before you go on")

    # A refused action ends with an error line and a non-zero code, not a traceback.
    assert await run(["arc", "kick", "calu-dev", "nobody"]) != 0
    assert "nobody in #calu-dev is called nobody" in capsys.readouterr().err
    assert await run(["arc", "tail", "calu-dev", "extra", "--follow"]) != 0
    assert "usage: calu arc tail" in capsys.readouterr().err


async def test_the_command_line_from_join_to_archive(db_url: str) -> None:
    """The actions of `calu arc` from join to archive, parsed by the real parser and carried out
    on the database. `msg` and `info` are tested in
    `test_the_command_line_sends_direct_messages_and_tells_about_members`."""
    owner = await connect(db_url)
    try:
        await setup(owner, db_url, "test:model")
        db = Db(owner)
        parser = build_parser()

        async def arc(*words: str) -> str:
            """Run `calu arc <words>` as the person "kai" and return what it prints."""
            return await arc_cli.report(db, parser.parse_args(["arc", *words]), "kai")

        # Two conversations with a `sessions` row each: one named, one stopped.
        first = DatabaseSessionStore(db)
        row = await first.start(
            SessionIdentity(hostname="box", os_user="u", directory="/w/calu", pid=7, os="Linux")
        )
        await first.set_conversation("aaaa1111-0000-4000-8000-000000000001")
        await db.execute("UPDATE sessions SET name = 'Backend work' WHERE id = %s", (row,))
        await first.set_state("idle")
        second = DatabaseSessionStore(Db(owner))
        await second.start(
            SessionIdentity(hostname="box", os_user="u", directory="/w/web", pid=8, os="Linux")
        )
        await second.set_conversation("bbbb2222-0000-4000-8000-000000000002")
        await second.end("stopped")

        assert "no channel yet" in await arc("list")
        assert await arc("join", "calu-dev") == "you are in #calu-dev as kai"
        assert await arc("invite", "calu-dev", "backend work") == (
            "backend-work (idle, /w/calu) is in #calu-dev, wake mention"
        )
        assert await arc("invite", "#calu-dev", "bbbb", "--nick", "Frontend", "--wake", "all") == (
            "frontend (not running, /w/web) is in #calu-dev, wake all"
        )
        with pytest.raises(ArcError, match="no session matches"):
            await arc("invite", "calu-dev", "zzzz")
        with pytest.raises(ArcError, match="already"):
            await arc("invite", "calu-dev", "aaaa1111")

        said = await arc("say", "calu-dev", "both", "of", "you:", "rebase")
        assert said.endswith(" #calu-dev <kai> both of you: rebase")
        assert (
            (await arc("tail", "calu-dev", "-n", "2")).splitlines()[0].endswith("* frontend joined")
        )
        who = (await arc("who", "calu-dev")).splitlines()
        assert who[0].split() == ["kai", "a", "person:", "kai", "(you)"]
        assert who[1].endswith("an agent, idle; /w/calu on box; wake mention")
        assert who[2].endswith("an agent, not running; /w/web on box; wake all")

        assert await arc("wake", "calu-dev", "frontend", "off") == "frontend in #calu-dev: wake off"
        assert await arc("topic", "calu-dev", "release", "0.2") == "#calu-dev: release 0.2"
        assert (await arc("list")).split() == ["#calu-dev", "3", "member(s)", "release", "0.2"]
        assert await arc("kick", "calu-dev", "frontend") == "frontend is out of #calu-dev"
        assert (await arc("tail", "calu-dev", "-n", "1")).endswith("* frontend was kicked by kai")
        assert await arc("part", "calu-dev") == "you left #calu-dev"
        with pytest.raises(ArcError, match="you are not in"):
            await arc("part", "calu-dev")
        for words in (
            ("who",),
            ("say", "calu-dev"),
            ("wake", "calu-dev", "x", "loud"),
            ("list", "x"),
        ):
            with pytest.raises(ArcError, match="usage: calu arc"):
                await arc(*words)

        # Switched off: nobody posts or joins; reading and taking members out still work.
        await owner.execute(
            "INSERT INTO config (scope, scope_id, key, value) VALUES ('global', '', 'settings', %s)"
            " ON CONFLICT (scope, scope_id, key) DO UPDATE SET value = excluded.value",
            (json.dumps({"arc": {"enabled": False, "keep_days": 3}}),),
        )
        for words in (
            ("say", "calu-dev", "hi"),
            ("join", "calu-dev"),
            ("invite", "calu-dev", "bbbb"),
        ):
            with pytest.raises(ArcError, match="switched off"):
                await arc(*words)
        assert "backend-work" in await arc("who", "calu-dev")
        assert await arc("prune") == "removed 0 message(s) older than 3 day(s)"
        assert await arc("archive", "calu-dev") == "#calu-dev is archived"
        assert "no channel yet" in await arc("list")

        run = await sessions.find(db, "AAAA1111".lower())
        assert run.name == "Backend work" and run.default_nick() == "backend-work"
    finally:
        await owner.close()


async def test_the_terminal_clients_actions_on_the_database(db_url: str) -> None:
    """`ArcClient` as `run_app` builds it: the database store and the `sessions` lookups.

    The app itself needs a terminal and is tested by Textual's pilot on the memory store
    (`tests/unit/test_arc_tui.py`); this test covers what it does on PostgreSQL.
    """
    from calu.arc.tui.client import ArcClient
    from calu.config import ArcConfig

    owner = await connect(db_url)
    try:
        await setup(owner, db_url, "test:model")
        db = Db(owner)
        row = DatabaseSessionStore(db)
        await row.start(
            SessionIdentity(hostname="box", os_user="u", directory="/w/calu", pid=7, os="Linux")
        )
        await row.set_conversation("aaaa1111-0000-4000-8000-000000000001")
        await row.set_state("running")
        client = ArcClient(
            DatabaseArcStore(db),
            "kai",
            ArcConfig,
            lambda text: sessions.find(db, text),
            lambda conversations: sessions.newest(db, conversations),
        )
        assert await client.run("/join #dev") == "you are in #dev"
        assert await client.run("/invite aaaa1111") == "calu (running) is in #dev, wake mention"
        assert await client.run("hello agents") == ""
        view = await client.snapshot()
        assert [(m.nick, m.state, m.where) for m in view.members] == [
            ("kai", "you", ""),
            ("calu", "running", "/w/calu on box"),
        ]
        assert view.messages[-1].line() == "<kai> hello agents"
        (me,) = await DatabaseArcStore(db).person_memberships("kai")
        assert me.read_through == view.messages[-1].id
    finally:
        await owner.close()


async def test_the_command_line_sends_direct_messages_and_tells_about_members(
    db_url: str,
) -> None:
    """`calu arc msg` and `calu arc info [--set]`, with a session's run on the database."""
    owner = await connect(db_url)
    try:
        await setup(owner, db_url, "test:model")
        db = Db(owner)
        parser = build_parser()
        row = DatabaseSessionStore(db)
        session_id = await row.start(
            SessionIdentity(hostname="box", os_user="u", directory="/w/calu", pid=7, os="Linux")
        )
        await row.set_conversation("aaaa1111-0000-4000-8000-000000000001", "claude-haiku-5-5")
        await row.set_state("idle")

        async def arc(user: str, *words: str) -> str:
            """Run `calu arc <words>` as the person `user` and return what it prints."""
            return await arc_cli.report(db, parser.parse_args(["arc", *words]), user)

        await arc("kai", "join", "dev")
        await arc("kai", "invite", "dev", "aaaa1111", "--nick", "backend")
        await arc("lea", "join", "dev")
        said = await arc("kai", "msg", "dev", "backend", "rebase", "first")
        assert said.endswith(" #dev <kai → backend> rebase first")
        # The sender sees it in the tail; another person does not.
        assert (await arc("kai", "tail", "dev")).endswith("<kai → backend> rebase first")
        assert "rebase first" not in await arc("lea", "tail", "dev")

        assert await arc("kai", "info", "dev", "backend", "--set", '{"task": "auth"}') == (
            "the information of backend in #dev is replaced"
        )
        info = (await arc("kai", "info", "dev", "backend")).splitlines()
        assert info[:4] == ["nick: backend", "channel: #dev", "authority: agent", "status: idle"]
        assert "model: claude-haiku-5-5" in info and "folder: /w/calu" in info
        assert f"session-id: {session_id}" in info and 'extra: {"task": "auth"}' in info
        with pytest.raises(ArcError, match="no JSON"):
            await arc("kai", "info", "dev", "backend", "--set", "task=auth")
    finally:
        await owner.close()


@pytest.mark.parametrize("change", ["part", "rename"])
async def test_a_line_that_waits_for_the_channel_sees_the_members_change(
    db_url: str, change: str
) -> None:
    """A part or rename that holds the channel's lock is what a waiting `post` goes by."""
    holding = await connect(db_url)
    posting = await connect(db_url)
    outcome: list[str] = []
    try:
        await migrate(holding)
        store = DatabaseArcStore(Db(holding))
        backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")

        async def post() -> None:
            """Post on the second connection and note the nick, or the refusal."""
            try:
                posted = await DatabaseArcStore(Db(posting)).post(backend.id, "hello")
                outcome.append(posted.nick)
            except ArcError as exc:
                outcome.append(str(exc))

        async with anyio.create_task_group() as tasks:
            async with holding.transaction():
                if change == "part":
                    await store.part("#dev", "backend", by="cli:kai")
                else:
                    await store.rename("#dev", "backend", "api")
                tasks.start_soon(post)
                with anyio.fail_after(10):
                    blocked = False
                    while not blocked:
                        await anyio.sleep(0.02)
                        cur = await holding.execute(
                            b"SELECT cardinality(pg_blocking_pids(%s)) > 0",
                            (posting.info.backend_pid,),
                        )
                        row = await cur.fetchone()
                        blocked = row is not None and row[0]
        assert outcome == (["this member has left the channel"] if change == "part" else ["api"])
    finally:
        await posting.close()
        await holding.close()


async def test_an_older_run_of_a_conversation_leads_to_its_newest_run(db_url: str) -> None:
    owner = await connect(db_url)
    try:
        await setup(owner, db_url, "test:model")
        db = Db(owner)
        ids: list[str] = []
        for directory, name in (("/w/old", "Old name"), ("/w/new", "New name")):
            row = DatabaseSessionStore(db)
            ids.append(
                await row.start(
                    SessionIdentity(
                        hostname="box", os_user="u", directory=directory, pid=7, os="Linux"
                    )
                )
            )
            await row.set_conversation("aaaa1111-0000-4000-8000-000000000001")
            await db.execute("UPDATE sessions SET name = %s WHERE id = %s::uuid", (name, ids[-1]))
        await db.execute(
            "UPDATE sessions SET ended_at = now(), started_at = now() - interval '1 hour'"
            " WHERE id = %s::uuid",
            (ids[0],),
        )
        for text in (ids[0], "old NAME", ids[1], "new name", "aaaa1111"):
            run = await sessions.find(db, text)
            assert (run.session_id, run.directory, run.live) == (ids[1], "/w/new", True)
        with pytest.raises(ArcError, match="no session matches"):
            await sessions.find(db, "no such name")
    finally:
        await owner.close()
