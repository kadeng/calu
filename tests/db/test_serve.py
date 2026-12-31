"""`calu serve` against the test database: requests, sessions as tasks, refusals (D208)."""

import dataclasses
import os
import signal
import socket
import sys
import tempfile
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import httpx
import psycopg
import pytest

from calu import herd, session_requests
from calu.credentials import CredentialStore
from calu.db import ConnectionSource, Db, connect
from calu.db.connection import OlderSchema
from calu.harness.adapters.fake.harness import FakeHarness
from calu.protocol.client import connect as connect_client
from calu.run import RunOptions, run_from
from calu.serve import ServeOptions, Server, os_user
from calu.session_requests import NoServer, SessionRequest
from calu.testing import fake_models
from calu.tokens import token_hash
from calu.web.app import create_app
from tests.db.test_attach_discovery import _read_until
from tests.db.test_run import SCRIPT, prepare

pytestmark = [pytest.mark.db, pytest.mark.anyio]

HOST = "serve-test-host"
USER = "serve-test-user"


@asynccontextmanager
async def serving(
    session_url: str, hostname: str = HOST, user: str = USER, **options
) -> AsyncGenerator[Server]:
    """Run a server with fake runners and fake checker models for the duration of the block.

    Args:
        session_url: The user login the server runs as (`calu_admin`, D265).
        hostname: The host whose requests the server answers.
        user: The OS user whose requests the server answers.
        **options: Fields of `ServeOptions`.

    Yields:
        The server, subscribed to new requests.

    Raises:
        RelayPortTaken: Inside the task group, if `options` names a `relay_port` that is
            taken. The relay port defaults to 0, so a test that names none never gets it.
    """
    options.setdefault("relay_port", 0)
    # The tests' directories are below the temporary directory (D243).
    options.setdefault("projects", Path(os.path.realpath(tempfile.gettempdir())))
    server = Server(
        ConnectionSource(session_url),
        set(),
        ServeOptions(**options),
        harness=FakeHarness.from_script(SCRIPT),
        checker_models=fake_models(),
        hostname=hostname,
        user=user,
    )
    async with anyio.create_task_group() as tg:
        tg.start_soon(server.run)
        with anyio.fail_after(20):
            await server.listening.wait()
        try:
            yield server
        finally:
            tg.cancel_scope.cancel()


@asynccontextmanager
async def owner_db(db_url: str) -> AsyncGenerator[Db]:
    """Open the owner's connection, which may file requests as an operator may.

    Args:
        db_url: The owner login.

    Yields:
        The wrapped connection.
    """
    conn = await connect(db_url)
    try:
        yield Db(conn)
    finally:
        await conn.close()


async def back_to_schema_22(db_url: str) -> None:
    """Give a migrated database the column names it had before migration 0023.

    Args:
        db_url: The owner login.
    """
    async with owner_db(db_url) as owner:
        for table in ("sessions", "session_requests"):
            await owner.execute(
                f"ALTER TABLE {table} RENAME COLUMN conversation_id TO claude_session_id"
            )
        await owner.execute("DELETE FROM schema_migrations WHERE version >= 23")


async def test_a_server_refuses_a_database_that_has_to_be_migrated_first(
    db_url: str, tmp_path: Path
):
    """It would otherwise run and start no session, with a database error at every look."""
    session_url = await prepare(db_url, tmp_path)
    await back_to_schema_22(db_url)
    server = Server(ConnectionSource(session_url), set(), ServeOptions(relay_port=0))
    with pytest.raises(OlderSchema, match="calu db migrate"), anyio.fail_after(20):
        await server.run()
    async with owner_db(db_url) as owner:
        assert await owner.all("SELECT id FROM servers") == [], "it recorded no server"


async def test_calu_run_refuses_a_database_that_has_to_be_migrated_first(
    db_url: str, tmp_path: Path
):
    """The session would otherwise run, and its conversation could never be resumed, because
    its id was not stored."""
    session_url = await prepare(db_url, tmp_path)
    await back_to_schema_22(db_url)
    with pytest.raises(OlderSchema, match="calu db migrate"):
        await run_from(
            ConnectionSource(session_url),
            set(),
            RunOptions(workspace=tmp_path),
            harness=FakeHarness.from_script(SCRIPT),
            checker_models=fake_models(),
        )
    async with owner_db(db_url) as owner:
        assert await owner.all("SELECT id FROM sessions") == []


async def test_a_server_starts_without_a_migration_that_only_adds_something(
    db_url: str, tmp_path: Path
):
    """Migration 0022 adds two indexes. A database without them is slower and works."""
    session_url = await prepare(db_url, tmp_path)
    async with owner_db(db_url) as owner:
        await owner.execute("DELETE FROM schema_migrations WHERE version = 22")
    async with serving(session_url) as server:
        assert server.server_id is not None


def request(directory: Path, **fields) -> SessionRequest:
    """Build a request for the test server's host and user.

    Args:
        directory: The project directory.
        **fields: Fields that differ from a new conversation.

    Returns:
        The request.
    """
    return SessionRequest(hostname=HOST, os_user=USER, directory=str(directory), **fields)


async def ask(db: Db, wanted: SessionRequest) -> SessionRequest:
    """File a request and wait for its outcome.

    Args:
        db: The requester's connection.
        wanted: The request.

    Returns:
        The finished request.
    """
    with anyio.fail_after(30):
        return await session_requests.wait_for(db, await session_requests.file(db, wanted))


async def _ignore(method: str, params: dict) -> None:
    """Drop an event.

    Args:
        method: The event's name.
        params: Its content.
    """


async def test_one_server_runs_sessions_in_two_directories(db_url: str, tmp_path: Path, capsys):
    session_url = await prepare(db_url, tmp_path)
    first, second = tmp_path / "one", tmp_path / "two"
    first.mkdir()
    second.mkdir()
    async with owner_db(db_url) as db, serving(session_url) as server:
        a = await ask(db, request(first, label="test"))
        b = await ask(db, request(second, prompt="have a look"))
        assert (a.state, b.state) == ("started", "started")
        assert a.session_id and b.session_id and a.session_id != b.session_id
        rows = {row.id: row for row in await herd.sessions(db, active_only=True)}
        assert rows[a.session_id].directory == str(first)
        assert rows[b.session_id].directory == str(second)
        assert rows[a.session_id].address != rows[b.session_id].address
        assert len(server.sessions) == 2

        # A client attaches the way `calu attach` does: it mints a token for the session.
        _, token = await herd.mint_token(db, a.session_id, "test")
        async with connect_client(rows[a.session_id].address, token, "test", _ignore) as client:
            snapshot = await client.request("state.get")
            assert snapshot["workspace"] == str(first)
            # `shutdown` ends this session, not the server and not the other session.
            await client.request("shutdown")
        with anyio.fail_after(20):
            while len(server.sessions) > 1:
                await anyio.sleep(0.05)
        assert list(server.sessions) == [b.id]
        # The session with the prompt did not end when its turn was over: it waits.
        still = {row.id: row for row in await herd.sessions(db, active_only=True)}
        assert b.session_id in still and a.session_id not in still
        # No new authentication: a third session from the same server.
        c = await ask(db, request(first))
        assert c.state == "started"
    # Stopping the server stopped the two sessions that were left.
    async with owner_db(db_url) as db:
        assert await db.all("SELECT state FROM sessions WHERE ended_at IS NULL") == []
    out = capsys.readouterr().out
    assert f"[one#{a.id}] [serve] started: session {a.session_id}" in out
    assert "--token=" not in out


async def test_without_a_server_the_request_is_withdrawn(db_url: str, tmp_path: Path):
    await prepare(db_url, tmp_path)
    async with owner_db(db_url) as db:
        filed = await session_requests.file(db, request(tmp_path))
        with pytest.raises(NoServer):
            await session_requests.wait_for(db, filed, claim_wait_s=0.3)
        again = await session_requests.read(db, filed)
        assert again is not None and again.state == "withdrawn"


async def test_requests_the_server_refuses_say_why(db_url: str, tmp_path: Path):
    session_url = await prepare(db_url, tmp_path)
    conversation = "11111111-2222-4333-8444-555555555555"
    # The limit counts running sessions; in one directory a start stops the session there
    # (`serve.one_session_per_directory`), so the two that fill the server run apart.
    first, second = tmp_path / "one", tmp_path / "two"
    first.mkdir()
    second.mkdir()
    async with owner_db(db_url) as db, serving(session_url, max_sessions=2) as server:
        missing = await ask(db, request(tmp_path / "nowhere"))
        assert missing.state == "failed" and "is not a directory" in missing.message
        bad = await ask(db, request(tmp_path, kind="fork", conversation_id="abc"))
        assert bad.state == "failed" and "no conversation id" in bad.message
        one = await ask(db, request(first, kind="resume", conversation_id=conversation))
        assert one.state == "started"
        twice = await ask(db, request(first, kind="resume", conversation_id=conversation))
        assert twice.state == "failed" and "already runs the conversation" in twice.message
        fork = await ask(db, request(second, kind="fork", conversation_id=conversation))
        assert fork.state == "started"
        full = await ask(db, request(tmp_path))
        assert full.state == "failed" and "its limit" in full.message
        assert sorted(server.sessions) == [one.id, fork.id]


async def test_only_recent_requests_for_this_host_and_user_are_claimed(db_url: str, tmp_path: Path):
    session_url = await prepare(db_url, tmp_path)
    async with owner_db(db_url) as db:
        other_host = await session_requests.file(
            db, SessionRequest(hostname="elsewhere", os_user=USER, directory=str(tmp_path))
        )
        other_user = await session_requests.file(
            db, SessionRequest(hostname=HOST, os_user="somebody", directory=str(tmp_path))
        )
        old = await session_requests.file(db, request(tmp_path))
        await db.execute(
            "UPDATE session_requests SET created_at = now() - interval '5 minutes' WHERE id = %s",
            (old,),
        )
        async with serving(session_url) as server:
            mine = await ask(db, request(tmp_path))
            assert mine.state == "started"
            assert list(server.sessions) == [mine.id]
        for left in (other_host, other_user, old):
            row = await session_requests.read(db, left)
            assert row is not None and row.state == "pending"


async def test_calu_start_as_a_process_gets_a_session_and_attaches(db_url: str, tmp_path: Path):
    """The test runs the command as a user does: no address, token or password, then `/shutdown`."""
    session_url = await prepare(db_url, tmp_path)
    workspace = tmp_path / "project"
    workspace.mkdir()
    config = tmp_path / "config"
    CredentialStore(config / "calu" / "credentials.json").save("user", session_url, None)
    environment = dict(os.environ) | {"PYTHONUNBUFFERED": "1", "XDG_CONFIG_HOME": str(config)}
    errors = tmp_path / "start-stderr.log"
    async with serving(session_url, hostname=socket.gethostname(), user=os_user()) as server:
        with errors.open("wb") as log:
            process = await anyio.open_process(
                [sys.executable, "-m", "calu", "start", "--plain", "-p", "have a look"],
                env=environment,
                cwd=str(workspace),
                stderr=log.fileno(),
            )
        seen: list[str] = []
        try:
            with anyio.fail_after(60):
                shown = await _read_until(process, "[attached]", seen, errors)
                assert "[session] " in shown
                assert str(workspace) in shown
                assert process.stdin is not None
                await process.stdin.send(b"/shutdown\n")
                await process.stdin.aclose()
                await process.wait()
            assert process.returncode == 0, errors.read_text(encoding="utf-8", errors="replace")
            with anyio.fail_after(20):
                while server.sessions:
                    await anyio.sleep(0.05)
        finally:
            if process.returncode is None:
                process.terminate()
                with anyio.move_on_after(10):
                    await process.wait()


@pytest.mark.slow
async def test_a_session_survives_a_restart_of_the_server_and_comes_back_on_attach(
    db_url: str, tmp_path: Path
):
    """D280: the server stops, its session is dormant; `calu attach` there resumes it."""
    session_url = await prepare(db_url, tmp_path)
    workspace = tmp_path / "project"
    workspace.mkdir()
    config = tmp_path / "config"
    CredentialStore(config / "calu" / "credentials.json").save("user", session_url, None)
    environment = dict(os.environ) | {"PYTHONUNBUFFERED": "1", "XDG_CONFIG_HOME": str(config)}
    here, user = socket.gethostname(), os_user()
    wanted = SessionRequest(hostname=here, os_user=user, directory=str(workspace))
    async with owner_db(db_url) as db:
        async with serving(session_url, hostname=here, user=user):
            first = await ask(db, dataclasses.replace(wanted, prompt="have a look"))
            assert first.state == "started" and first.session_id
        # The server is gone, and so is its session's process; the conversation is not.
        (before,) = [row for row in await herd.sessions(db, False) if row.id == first.session_id]
        assert before.ended_at is not None and before.conversation_id
        assert [row.id for row in await herd.sessions(db, True)] == []

        errors = tmp_path / "attach-stderr.log"
        async with serving(session_url, hostname=here, user=user) as server:
            with errors.open("wb") as log:
                process = await anyio.open_process(
                    [sys.executable, "-m", "calu", "attach", "--plain"],
                    env=environment,
                    cwd=str(workspace),
                    stderr=log.fileno(),
                )
            seen: list[str] = []
            try:
                with anyio.fail_after(60):
                    await _read_until(process, "[attached]", seen, errors)
                    assert process.stdin is not None
                    await process.stdin.send(b"/shutdown\n")
                    await process.stdin.aclose()
                    await process.wait()
                said = errors.read_text(encoding="utf-8", errors="replace")
                assert process.returncode == 0, said
                assert f"resuming the dormant session {first.session_id}" in said
                with anyio.fail_after(20):
                    while server.sessions:
                        await anyio.sleep(0.05)
            finally:
                if process.returncode is None:
                    process.terminate()
                    with anyio.move_on_after(10):
                        await process.wait()
        rows = [
            row
            for row in await herd.sessions(db, False)
            if row.conversation_id == before.conversation_id
        ]
        # The same conversation in a new run of it: Claude Code continues the transcript, and
        # the new session reads the turns of the earlier one (D65).
        assert len(rows) == 2 and rows[0].id != first.session_id
        assert rows[0].directory == str(workspace)
        turns = await db.all(
            "SELECT number FROM turns WHERE session_id = %s::uuid", (first.session_id,)
        )
        assert turns, "the first run's turn is kept as the conversation's history"


@pytest.mark.slow
async def test_calu_start_without_a_server_says_what_to_do(db_url: str, tmp_path: Path):
    """With no `calu serve` running, `calu start --no-attach` fails, names the missing
    server and withdraws its request.

    The test runs calu's command line as a subprocess against the test database, with a
    credentials file below `tmp_path`, and reads the `session_requests` row it left.
    """
    user_url = await prepare(db_url, tmp_path)
    config = tmp_path / "config"
    CredentialStore(config / "calu" / "credentials.json").save("user", user_url, None)
    environment = dict(os.environ) | {"XDG_CONFIG_HOME": str(config)}
    done = await anyio.run_process(
        [sys.executable, "-m", "calu", "start", "--no-attach"],
        env=environment,
        cwd=str(tmp_path),
        check=False,
    )
    assert done.returncode != 0
    assert "no `calu serve` answered" in done.stderr.decode()
    async with owner_db(db_url) as db:
        assert await db.all("SELECT state FROM session_requests") == [("withdrawn",)]


async def test_an_idle_session_without_a_client_ends_after_the_idle_time(
    db_url: str, tmp_path: Path, capsys
):
    session_url = await prepare(db_url, tmp_path)
    async with owner_db(db_url) as db, serving(session_url, idle_timeout_s=0.4) as server:
        done = await ask(db, request(tmp_path))
        assert done.state == "started"
        session_id = done.session_id or ""
        rows = {row.id: row for row in await herd.sessions(db, active_only=True)}
        _, token = await herd.mint_token(db, session_id, "test")
        # An attached client keeps the session, however long it is idle.
        async with connect_client(rows[session_id].address, token, "test", _ignore):
            await anyio.sleep(1.0)
            assert list(server.sessions) == [done.id]
        with anyio.fail_after(20):
            while server.sessions:
                await anyio.sleep(0.05)
    assert "with no client attached: ending it" in capsys.readouterr().out


@pytest.mark.parametrize("ending", [signal.SIGTERM, signal.SIGHUP])
async def test_calu_serve_as_a_process_answers_and_stops_in_order(
    db_url: str, tmp_path: Path, ending: signal.Signals
):
    """The command itself: the password on stdin, a refused request, a signal.

    A closed terminal (SIGHUP) once ended the server without stopping its sessions.

    Starts `calu serve` with a credential store, its log file and its runtime directory in
    `tmp_path`; no Claude Code is started,
    because the one request names a directory that does not exist. On a failure the assertion
    message shows what the child wrote to stderr.
    """
    session_url = await prepare(db_url, tmp_path)
    config = tmp_path / "config"
    CredentialStore(config / "calu" / "credentials.json").save(
        "user", session_url, bytearray(b"a long enough password")
    )
    environment = dict(os.environ) | {
        "PYTHONUNBUFFERED": "1",
        "XDG_CONFIG_HOME": str(config),
        "XDG_STATE_HOME": str(tmp_path / "state"),  # the log file, not the tester's
        "XDG_RUNTIME_DIR": str(tmp_path / "run"),
    }
    (tmp_path / "run").mkdir(mode=0o700)
    errors = tmp_path / "serve-stderr.log"
    with errors.open("wb") as log:
        process = await anyio.open_process(
            [sys.executable, "-m", "calu", "serve", "--no-web"],
            env=environment,
            stderr=log.fileno(),
            cwd=str(tmp_path),  # the projects directory (D243)
        )
    seen: list[str] = []
    try:
        assert process.stdin is not None
        await process.stdin.send(b"a long enough password\n")
        with anyio.fail_after(60):
            await _read_until(process, "[serve] answering session requests", seen, errors)
            async with owner_db(db_url) as db:
                wanted = SessionRequest(
                    hostname=socket.gethostname(),
                    os_user=os_user(),
                    directory=str(tmp_path / "nowhere"),
                )
                done = await session_requests.wait_for(db, await session_requests.file(db, wanted))
            assert done.state == "failed" and "is not a directory" in done.message
            process.send_signal(ending)
            await process.wait()
        text = errors.read_text(encoding="utf-8", errors="replace")
        assert "Traceback" not in text and "ended with an error" not in text, text
        assert process.returncode == 0, text
    finally:
        if process.returncode is None:
            process.kill()
            with anyio.move_on_after(10):
                await process.wait()


async def test_the_web_interface_asks_the_server_for_a_session(
    db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The buttons of the session page: they write the row `calu start` writes.

    Runs the web application in this process against the test database, with a server that
    uses fake runners. The server prints one "[serve] started: session ..." line per started
    session to stdout.
    """
    session_url = await prepare(db_url, tmp_path)
    async with owner_db(db_url) as db:
        web = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(db, git_url_template="")),
            base_url="http://127.0.0.1",
        )
        host, user = socket.gethostname(), os_user()
        async with web, serving(session_url, host, user) as server:
            # A session's row names the real host and user, so the server answers for those.
            first = await ask(
                db, SessionRequest(hostname=host, os_user=user, directory=str(tmp_path))
            )
            page = await web.get(f"/sessions/{first.session_id}")
            assert "New session in this directory" in page.text
            assert "Fork this conversation" in page.text

            new = await web.post(f"/sessions/{first.session_id}/request", data={"kind": "new"})
            assert new.status_code == 303, new.text
            started = new.headers["location"].split("/sessions/")[1].removesuffix("/live")
            assert started != first.session_id
            rows = {row.id: row for row in await herd.sessions(db, active_only=False)}
            assert rows[started].directory == str(tmp_path)
            assert rows[started].ended_at is None
            # One session per directory: the new one stopped the first. The server still
            # hosts the first, so that a client can start it again.
            assert rows[first.session_id or ""].ended_at is not None
            assert len(server.sessions) == 2

            fork = await web.post(
                f"/sessions/{first.session_id}/request",
                data={"kind": "fork", "prompt": "go on"},
            )
            assert fork.status_code == 303, fork.text
            (filed,) = await db.all(
                "SELECT kind, conversation_id, prompt, label FROM session_requests"
                " ORDER BY id DESC LIMIT 1"
            )
            conversation = rows[first.session_id or ""].conversation_id
            assert filed == ("fork", conversation, "go on", "calu web")

            # The fork says where it comes from, on its live view and its history page, and
            # the conversation it left names it.
            forked = fork.headers["location"].split("/sessions/")[1].removesuffix("/live")
            origin = await herd.fork_origin(db, forked)
            assert origin is not None and origin.conversation_id == conversation
            assert origin.before_turn is None and origin.session_id == first.session_id
            live = await web.get(f"/sessions/{forked}/live")
            assert "This session is a <strong>fork</strong>" in live.text
            assert "the whole conversation" in live.text
            assert "<strong>fork</strong>" in (await web.get(f"/sessions/{forked}")).text
            left = await web.get(f"/sessions/{first.session_id}")
            assert "Forks of this conversation" in left.text and forked in left.text
            assert await herd.fork_origin(db, started) is None, "a new session is no fork"

            bad = await web.post(f"/sessions/{first.session_id}/request", data={"kind": "x"})
            assert bad.status_code == 400
        # The server is gone: the page says so instead of waiting for ever.
        monkeypatch.setattr(session_requests, "CLAIM_WAIT_S", 0.3)
        web = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(db, git_url_template="")),
            base_url="http://127.0.0.1",
        )
        async with web:
            nobody = await web.post(f"/sessions/{first.session_id}/request", data={"kind": "new"})
        assert nobody.status_code == 503 and "calu serve" in nobody.text


async def test_an_insecure_server_lets_local_clients_into_its_sessions_without_a_token(
    db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """D227: `calu serve --insecure` gives every session it starts what `calu run --insecure`
    gives one: a loopback client needs no token, and the session listens on a socket of its
    user where `calu attach` finds it without the database. Without the flag, both are off."""
    import tempfile

    from calu import cli, localsocket
    from calu.protocol.client import RequestFailed, probe

    session_url = await prepare(db_url, tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    with tempfile.TemporaryDirectory(prefix="calu-sv-") as short:  # socket paths are short
        sockets = Path(short) / "calu" / "sessions"
        monkeypatch.setattr(localsocket, "user_root", lambda *args, **kwargs: sockets)
        async with owner_db(db_url) as db, serving(session_url, insecure=True):
            done = await ask(db, request(project))
            assert done.state == "started" and done.session_id
            row = await herd.session(db, done.session_id)
            assert row is not None
            answer = await probe(row.address, "", "test")
            assert answer["workspace"] == str(project)
            path = localsocket.path_of(done.session_id, sockets)
            assert path.is_socket() and path.stat().st_mode & 0o777 == 0o600
            monkeypatch.chdir(project)
            found = await anyio.to_thread.run_sync(cli._local_socket_endpoint, None)
            assert found is not None and found.address == f"unix:{path}"
        async with owner_db(db_url) as db, serving(session_url):
            done = await ask(db, request(project))
            assert done.state == "started" and done.session_id
            row = await herd.session(db, done.session_id)
            assert row is not None
            with pytest.raises(RequestFailed):
                await probe(row.address, "", "test")
            assert not localsocket.path_of(done.session_id, sockets).exists()


async def test_the_relay_reaches_every_session_with_one_server_token(db_url: str, tmp_path: Path):
    """D242: one port and one token per server; `relay.start`; the token ends with the server."""
    from calu import servers
    from calu.protocol.client import RelayTarget, RequestFailed, relay_call

    session_url = await prepare(db_url, tmp_path)
    first, second = tmp_path / "one", tmp_path / "two"
    first.mkdir()
    second.mkdir()
    async with owner_db(db_url) as db:
        async with serving(session_url) as server:
            assert server.relay is not None and server.server_id is not None
            [row] = await servers.running(db, HOST, USER)
            assert row.id == server.server_id and row.relay_address == server.relay.address
            token_id, token = await servers.mint(db, server.server_id, "laptop")
            relay = RelayTarget(server.relay.address, token)
            a = await ask(db, request(first))
            assert a.session_id is not None
            hello, listed = await relay_call(relay.address, token, "relay.sessions")
            assert hello["relay"]["server_id"] == server.server_id
            assert [s["calu_session_id"] for s in listed["sessions"]] == [a.session_id]
            # `calu token list` names the session's own token as the relay's; a minted one
            # keeps its label.
            await herd.mint_token(db, a.session_id, "zed")
            own, *minted = sorted(await herd.list_tokens(db, a.session_id), key=lambda t: t.id)
            assert own.relay_of == server.server_id
            assert own.line().endswith(f"relay of server {server.server_id}")
            assert [(t.label, t.relay_of) for t in minted] == [("zed", "")]
            # D244: the names and state times come from the database, for the token's holder.
            assert await herd.rename_session(db, a.session_id, "payment refactoring")
            since = await db.one(
                "SELECT state_since FROM sessions WHERE id = %s::uuid", (a.session_id,)
            )
            _, listed = await relay_call(relay.address, token, "relay.sessions")
            [entry] = listed["sessions"]
            assert entry["name"] == "payment refactoring"
            assert since is not None and entry["state_since"] is not None
            from datetime import datetime

            assert datetime.fromisoformat(entry["state_since"]) == since[0]

            # A second session, asked for through the relay with the server token.
            _, started = await relay_call(
                relay.address, token, "relay.start", {"directory": str(second)}, 60
            )
            b_id = started["calu_session_id"]
            filed = await db.all(
                "SELECT requested_by, label, hostname, os_user, directory FROM session_requests"
                " WHERE session_id = %s::uuid",
                (b_id,),
            )
            assert filed == [("relay", "relay: laptop", HOST, USER, str(second))]
            with pytest.raises(RequestFailed, match="is not a directory"):
                await relay_call(
                    relay.address, token, "relay.start", {"directory": str(tmp_path / "no")}, 60
                )

            # Both sessions through the one port; the session sees the relay's client.
            for session_id, directory in ((a.session_id, first), (b_id, second)):
                address = relay.session_address(session_id)
                async with connect_client(address, token, "laptop", _ignore) as client:
                    snapshot = await client.request("state.get")
                    assert snapshot["workspace"] == str(directory)
            used = await db.one("SELECT last_used_at FROM server_tokens WHERE id = %s", (token_id,))
            assert used is not None and used[0] is not None

            # After a suspend of the machine the server's last heartbeat is old. A client that
            # asks before the next one is not refused: the server runs.
            await db.execute(
                "UPDATE servers SET last_seen = now() - interval '2 minutes' WHERE id = %s",
                (server.server_id,),
            )
            await relay_call(relay.address, token, "relay.sessions")

            # A revoked token is refused at once.
            assert await servers.revoke(db, token_id)
            with pytest.raises(RequestFailed):
                await relay_call(relay.address, token, "relay.sessions")
            _, second_token = await servers.mint(db, server.server_id)
            server_id = server.server_id
        # The server ended: its row is closed and its tokens are revoked.
        ended = await db.one("SELECT ended_at IS NOT NULL FROM servers WHERE id = %s", (server_id,))
        assert ended == (True,)
        assert await db.all(
            "SELECT revoked FROM server_tokens WHERE server_id = %s", (server_id,)
        ) == [(True,), (True,)]
        assert second_token
        with pytest.raises(ValueError):
            await servers.mint(db, server_id)


async def test_a_request_through_the_relay_needs_a_valid_server_token(db_url: str, tmp_path: Path):
    """`calu_relay_session_request` refuses a token the server does not have, also for the
    user login that the server itself runs as (D242, D265)."""
    from calu import servers

    session_url = await prepare(db_url, tmp_path)
    conn = await connect(session_url)
    try:
        db = Db(conn)
        server_id = await servers.record_start(db, HOST, USER, "ws://127.0.0.1:1")
        await conn.commit()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await servers.file_request(db, server_id, "0" * 64, request(tmp_path))
        await conn.rollback()
        assert await servers.token_label(db, server_id, "0" * 64) is None
        assert await servers.record_end(db, server_id)
    finally:
        await conn.close()


async def test_calu_token_mint_server_names_the_forward_and_lists_and_revokes(
    db_url: str, tmp_path: Path
):
    import argparse

    from calu import cli

    session_url = await prepare(db_url, tmp_path)
    here, me = socket.gethostname(), os_user()
    async with owner_db(db_url) as db, serving(session_url, hostname=here, user=me) as server:
        assert server.relay is not None
        port = server.relay.address.rsplit(":", 1)[-1]
        args = argparse.Namespace(action="mint", session=None, label="laptop", server=True)
        report = await cli._server_token(db, args)
        assert f"ssh -N -L {port}:127.0.0.1:{port} {here}" in report
        assert f"CALU_TOKEN=<the token above> calu attach ws://127.0.0.1:{port}" in report
        assert f"projects directory {server.projects}" in report
        listed = await cli._server_token(db, argparse.Namespace(action="list", server=True))
        assert "valid" in listed and "laptop" in listed and server.relay.address in listed
        token_id = listed.split()[0]
        revoked = argparse.Namespace(action="revoke", session=token_id, server=True)
        assert "revoked" in await cli._server_token(db, revoked)
        with pytest.raises(cli.CliError, match="unknown or already revoked"):
            await cli._server_token(db, revoked)
        assert server.server_id is not None
        by_id = argparse.Namespace(
            action="mint", session=server.server_id[:8], label="", server=True
        )
        assert "server token" in await cli._server_token(db, by_id)
    async with owner_db(db_url) as db:
        args = argparse.Namespace(action="mint", session=None, label="", server=True)
        with pytest.raises(cli.CliError, match="no `calu serve` runs"):
            await cli._server_token(db, args)


async def test_the_web_live_view_falls_back_to_the_servers_relay(db_url: str, tmp_path: Path):
    """`calu web` elsewhere: the session's own port is not forwarded, the relay port is."""
    import json

    from websockets.asyncio.client import connect as ws_connect

    from tests.browser.conftest import serve as serve_web

    session_url = await prepare(db_url, tmp_path)
    here, me = socket.gethostname(), os_user()
    async with owner_db(db_url) as db, serving(session_url, hostname=here, user=me):
        started = await ask(db, SessionRequest(hostname=here, os_user=me, directory=str(tmp_path)))
        assert started.session_id is not None
        # Stands for a port that this machine does not reach.
        await db.execute(
            "UPDATE sessions SET address = 'ws://127.0.0.1:9' WHERE id = %s::uuid",
            (started.session_id,),
        )
        async with serve_web(create_app(db)) as base:
            url = base.replace("http://", "ws://") + f"/ws/sessions/{started.session_id}"
            async with ws_connect(url) as browser:
                with anyio.fail_after(20):
                    first = json.loads(await browser.recv())
                assert first["type"] == "snapshot", first
                assert first["snapshot"]["workspace"] == str(tmp_path)
        labels = await db.all("SELECT label FROM server_tokens")
        assert labels == [("calu web (live view)",)]


async def test_a_server_starts_sessions_only_in_its_projects_directory(db_url: str, tmp_path: Path):
    """D243: a request of `calu start` and one through the relay, inside and outside."""
    from calu import servers
    from calu.protocol.client import RequestFailed, relay_call

    session_url = await prepare(db_url, tmp_path)
    projects = (tmp_path / "projects").resolve()
    (projects / "app").mkdir(parents=True)
    (projects / ".hidden").mkdir()
    (projects / "escape").symlink_to(tmp_path)
    (tmp_path / "other").mkdir()
    async with owner_db(db_url) as db, serving(session_url, projects=projects) as server:
        [row] = await servers.running(db, HOST, USER)
        assert row.projects_directory == str(projects)
        assert f"projects {projects}" in row.line()
        inside = await ask(db, request(projects / "app"))
        assert inside.state == "started"
        for directory, why in (
            (tmp_path / "other", f"is not in {projects}, the projects directory"),
            (projects / "escape", "is not in"),
            (projects / ".hidden", "hidden directory .hidden"),
        ):
            done = await ask(db, request(directory))
            assert done.state == "failed" and why in done.message, done.message
        assert "calu serve --projects" in (await ask(db, request(tmp_path / "other"))).message

        assert server.relay is not None and server.server_id is not None
        _, token = await servers.mint(db, server.server_id, "laptop")
        hello, _ = await relay_call(server.relay.address, token, "relay.sessions")
        assert hello["relay"]["projects_directory"] == str(projects)
        before = await db.all("SELECT id FROM session_requests")
        with pytest.raises(RequestFailed, match="the projects directory this `calu serve`"):
            await relay_call(
                server.relay.address, token, "relay.start", {"directory": str(tmp_path / "other")}
            )
        # Refused before a request row is written.
        assert await db.all("SELECT id FROM session_requests") == before


async def test_requests_go_to_the_server_that_serves_their_directory(db_url: str, tmp_path: Path):
    """D243: which of two servers of one user claims a request."""
    from calu import servers

    session_url = await prepare(db_url, tmp_path)
    wide, narrow = str(tmp_path / "all"), str(tmp_path / "all" / "narrow")
    conn = await connect(session_url)
    try:
        db = Db(conn)
        a = await servers.record_start(db, HOST, USER, "ws://127.0.0.1:1", wide)
        b = await servers.record_start(db, HOST, USER, "ws://127.0.0.1:2", narrow)
        await servers.record_start(db, HOST, "somebody", "", "/elsewhere")
        await conn.commit()
        async with owner_db(db_url) as owner:
            _, token = await servers.mint(owner, b, "laptop")
            # An operator's request in the narrow directory, which both serve; one in the
            # wide one only; one outside both; one of another user.
            both = await session_requests.file(owner, request(Path(narrow) / "x"))
            only_a = await session_requests.file(owner, request(Path(wide) / "y"))
            neither = await session_requests.file(owner, request(tmp_path / "z"))
            await session_requests.file(
                owner,
                SessionRequest(hostname=HOST, os_user="other", directory=str(Path(wide) / "y")),
            )
        # B's relay files a request that the wide server A also covers.
        relayed = await servers.file_request(db, b, token_hash(token), request(Path(narrow) / "r"))
        claimed_by_b = []
        while (got := await session_requests.claim_served(db, b, 1)) is not None:
            claimed_by_b.append(got.id)
        # B: the request inside both, the one outside every server, and its relay's request;
        # not the one in A's directory only.
        assert claimed_by_b == [both, neither, relayed]
        got = await session_requests.claim_served(db, a, 1)
        assert got is not None and got.id == only_a
        assert await session_requests.claim_served(db, a, 1) is None
        # An ended server claims nothing.
        assert await servers.record_end(db, a)
        assert await session_requests.claim_served(db, a, 1) is None
        await conn.commit()
    finally:
        await conn.close()


async def _dead_pid() -> int:
    """Return the pid of a process that has just ended (it is not reused within a test).

    Returns:
        The pid.
    """
    process = await anyio.open_process([sys.executable, "-c", "pass"])
    await process.wait()
    return process.pid


async def test_a_dead_servers_directory_goes_to_another_server_once_it_is_stale_or_gone(
    db_url: str, tmp_path: Path
):
    """D244: server A died without ending its row; B takes its requests."""
    from calu import servers

    session_url = await prepare(db_url, tmp_path)
    in_a, in_b = str(tmp_path / "a"), str(tmp_path / "b")
    conn = await connect(session_url)
    try:
        db = Db(conn)
        a = await servers.record_start(db, HOST, USER, "ws://127.0.0.1:1", in_a)
        b = await servers.record_start(db, HOST, USER, "ws://127.0.0.1:2", in_b)
        await conn.commit()
        async with owner_db(db_url) as owner:
            _, token = await servers.mint(owner, a, "laptop")
            sha = token_hash(token)
            first = await session_requests.file(owner, request(Path(in_a) / "x"))
            # A is running: B leaves the request in A's directory alone.
            assert await session_requests.claim_served(db, b, 1) is None
            assert await servers.token_label(db, a, sha) == "laptop"

            # A stops beating (its process died, the row stayed open): stale after a minute.
            await owner.execute(
                "UPDATE servers SET last_seen = now() - interval '61 seconds' WHERE id = %s",
                (a,),
            )
            assert [row.id for row in await servers.running(owner, HOST, USER)] == [b]
            stale = await servers.server(owner, a)
            assert stale is not None and stale.stale and "SILENT" in stale.line()
            # `calu token list` shows its token as refused, not as valid.
            [listed] = [t for t in await servers.tokens(owner) if t.server_id == a]
            assert listed.state == "server silent for 1 min" and "valid" not in listed.line()
            # Its token stops working, for attaching and for filing requests.
            assert await servers.token_label(db, a, sha) is None
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await servers.file_request(db, a, sha, request(Path(in_a) / "y"))
            await conn.rollback()
            with pytest.raises(ValueError, match="no running server"):
                await servers.mint(owner, a)
            got = await session_requests.claim_served(db, b, 1)
            assert got is not None and got.id == first

            # A server that beats again counts again (a database outage, not a death).
            assert await servers.beat(db, a)
            assert await servers.token_label(db, a, sha) == "laptop"

            # Now A's process is gone: B ends A's row at once, without waiting a minute.
            await owner.execute("UPDATE servers SET pid = %s WHERE id = %s", (await _dead_pid(), a))
            second = await session_requests.file(owner, request(Path(in_a) / "z"))
            assert await session_requests.claim_served(db, b, 1) is None
            assert [row.id for row in await servers.running(owner, HOST, USER)] == [b]
            gone = await servers.server(owner, a)
            assert gone is not None and gone.gone and "GONE" in gone.line()
            [listed] = [t for t in await servers.tokens(owner) if t.server_id == a]
            assert listed.state == "server gone"
            assert await servers.end_gone_peers(db, b) == [a]
            got = await session_requests.claim_served(db, b, 1)
            assert got is not None and got.id == second
            assert await servers.token_label(db, a, sha) is None
            assert await owner.all(
                "SELECT revoked FROM server_tokens WHERE server_id = %s", (a,)
            ) == [(True,)]
            assert not await servers.beat(db, a), "an ended row stays ended"
            [listed] = [t for t in await servers.tokens(owner) if t.server_id == a]
            assert listed.state == "revoked"

            # A row of another process table is not ended by B: B cannot see its process.
            c = await servers.record_start(db, HOST, USER, "", str(tmp_path / "c"))
            await owner.execute(
                "UPDATE servers SET pid = %s, machine = 'm|other-boot|pid:[1]' WHERE id = %s",
                (await _dead_pid(), c),
            )
            assert await servers.end_gone_peers(db, b) == []
            ended = await db.one("SELECT calu_server_gone(%s::uuid, %s::uuid)", (b, c))
            assert ended == (False,)
        await conn.commit()
    finally:
        await conn.close()


async def test_a_running_server_takes_the_requests_of_a_dead_one_at_once(
    db_url: str, tmp_path: Path
):
    """D244: the request is started by server B, not left for a server that died."""
    from calu import servers

    session_url = await prepare(db_url, tmp_path)
    dead = tmp_path / "dead"
    (dead / "project").mkdir(parents=True)
    conn = await connect(session_url)
    try:
        db = Db(conn)
        a = await servers.record_start(db, HOST, USER, "", str(dead))
        await conn.commit()
    finally:
        await conn.close()
    async with owner_db(db_url) as owner:
        await owner.execute("UPDATE servers SET pid = %s WHERE id = %s", (await _dead_pid(), a))
        async with serving(session_url) as server:
            done = await ask(owner, request(dead / "project"))
            assert done.state == "started", done.message
            assert done.session_id is not None
            assert server.server_id is not None
        row = await owner.one("SELECT ended_at IS NOT NULL FROM servers WHERE id = %s", (a,))
        assert row == (True,)


async def test_a_server_beats_and_records_itself_again_after_its_row_was_ended(
    db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """D244: the heartbeat keeps the row fresh; an ended row is replaced by a new one."""
    from calu import herd as herd_module
    from calu import servers

    monkeypatch.setattr(herd_module, "HEARTBEAT_S", 0.2)
    session_url = await prepare(db_url, tmp_path)
    async with owner_db(db_url) as owner, serving(session_url) as server:
        first = server.server_id
        assert first is not None
        await owner.execute(
            "UPDATE servers SET last_seen = now() - interval '50 seconds' WHERE id = %s", (first,)
        )
        with anyio.fail_after(10):
            while True:
                row = await servers.server(owner, first)
                if row is not None and row.silent_for_s < 5:
                    break
                await anyio.sleep(0.1)
        await owner.execute("SELECT calu_server_ended(%s::uuid)", (first,))
        with anyio.fail_after(10):
            while server.server_id == first:
                await anyio.sleep(0.1)
        assert server.relay is not None and server.relay.server.server_id == server.server_id
        [row] = await servers.running(owner, HOST, USER)
        assert row.id == server.server_id


async def test_one_server_hosts_sessions_of_all_supported_harnesses(
    db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One server starts claude, antigravity, and pydantic_ai sessions per request.

    The server runs in the test's process. The harness registry is patched: each name gives the
    scripted fake agent under that name, so no real coding agent starts.

    Tests direct `session_requests.file`, `relay_start` (migration 0016), refusal of unknown
    harness names and of harnesses that are not enabled, and distinct `sessions.harness` rows
    written in PostgreSQL.
    """
    from calu import admin, servers
    from calu.harness import registry as harness_registry
    from calu.protocol.messages import RelayStartParams

    def _named_fake(harness_name: str) -> FakeHarness:
        base = FakeHarness.from_script(SCRIPT)
        base.name = harness_name
        base.agent_name = harness_name
        base.product_name = harness_name
        base.settings = harness_registry.get(harness_name).settings
        return base

    by_name = {name: _named_fake(name) for name in harness_registry.known()}
    seen: list[str] = []

    def _fake_get(name: str):
        seen.append(name)
        if name not in by_name:
            raise harness_registry.UnknownHarness(name)
        return by_name[name]

    monkeypatch.setattr(harness_registry, "get", _fake_get)

    session_url = await prepare(db_url, tmp_path)
    ws_claude = tmp_path / "ws_claude"
    ws_agy = tmp_path / "ws_agy"
    ws_pai = tmp_path / "ws_pai"
    for d in (ws_claude, ws_agy, ws_pai):
        d.mkdir()

    # Production Server has harness=None so every session chooses its own harness.
    server = Server(
        ConnectionSource(session_url),
        set(),
        ServeOptions(
            relay_port=0,
            projects=Path(os.path.realpath(tempfile.gettempdir())),
        ),
        harness=None,
        checker_models=fake_models(),
        hostname=HOST,
        user=USER,
    )
    async with owner_db(db_url) as owner, anyio.create_task_group() as tg:
        tg.start_soon(server.run)
        with anyio.fail_after(20):
            await server.listening.wait()
        try:
            # 1. Start a 'claude' session via session_requests.file.
            done_claude = await ask(
                owner,
                SessionRequest(
                    hostname=HOST, os_user=USER, directory=str(ws_claude), harness="claude"
                ),
            )
            assert done_claude.state == "started", done_claude.message
            assert done_claude.session_id is not None

            # 2. Start a 'pydantic_ai' session on the SAME server via session_requests.file.
            # The server refuses it until it is enabled, and reads the setting at each start.
            wanted_pai = SessionRequest(
                hostname=HOST, os_user=USER, directory=str(ws_pai), harness="pydantic_ai"
            )
            off = await ask(owner, wanted_pai)
            assert off.state == "failed"
            assert "`calu config set pydantic_ai.enabled true`" in off.message
            await admin.set_setting(owner, "pydantic_ai.enabled", True)
            await admin.set_setting(owner, "antigravity.enabled", True)
            done_pai = await ask(owner, wanted_pai)
            assert done_pai.state == "started", done_pai.message
            assert done_pai.session_id is not None

            # 3. Start an 'antigravity' session on the SAME server via relay_start (migration 0016).
            assert server.server_id is not None
            _, token = await servers.mint(owner, server.server_id, "multi-harness")
            sha = token_hash(token)
            agy_session_id = await server.relay_start(
                sha,
                "multi-harness",
                RelayStartParams(directory=str(ws_agy), harness="antigravity"),
            )

            # 4. Unknown harness is refused cleanly without starting a session.
            bad = await ask(
                owner,
                SessionRequest(
                    hostname=HOST, os_user=USER, directory=str(ws_claude), harness="nonexistent"
                ),
            )
            assert bad.state == "failed"
            assert "unknown coding harness" in bad.message

            # Verify PostgreSQL recorded each session's distinct harness.
            rows = await owner.all(
                "SELECT id::text, harness FROM sessions WHERE id::text = ANY(%s)",
                ([done_claude.session_id, done_pai.session_id, agy_session_id],),
            )
            recorded = dict(rows)
            assert recorded == {
                done_claude.session_id: "claude",
                done_pai.session_id: "pydantic_ai",
                agy_session_id: "antigravity",
            }
            assert {"claude", "antigravity", "pydantic_ai"} <= set(seen)
        finally:
            tg.cancel_scope.cancel()
