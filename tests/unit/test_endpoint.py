"""Finding the session a client means when it is given no address (agent/records/PLAN.md D105)."""

import asyncio
import dataclasses
import io
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from calu import cli, logins
from calu.cli import CliError, _pick_session
from calu.db import Db
from calu.herd import STALE_AFTER_S, SessionRow
from calu.protocol.client import RequestFailed


def row(
    directory: str,
    *,
    id: str = "11111111-1111-1111-1111-111111111111",
    host: str | None = None,
    address: str = "ws://127.0.0.1:8765",
    silent_for_s: float = 1.0,
    minute: int = 0,
) -> SessionRow:
    """Build a session row for the chooser.

    Args:
        directory: The project directory.
        id: The session id.
        host: The host name; None is this machine, which is the only one that counts.
        address: What the session published; "" means it serves no clients.
        silent_for_s: Seconds since the last heartbeat.
        minute: Minute of the start time, to order two sessions.

    Returns:
        The row.
    """
    when = datetime(2026, 11, 10, 12, minute, tzinfo=UTC)
    return SessionRow(
        id=id,
        hostname=host or socket.gethostname(),
        os_user="me",
        directory=directory,
        state="running",
        state_since=when,
        started_at=when,
        ended_at=None,
        claude_session_id=None,
        open_escalations=0,
        address=address,
        last_seen=when,
        silent_for_s=silent_for_s,
    )


def test_the_session_of_this_directory_is_chosen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    monkeypatch.chdir(project / "src")
    # A subdirectory of the project is still the project: that is where one works.
    chosen = _pick_session([row(str(project))], None)
    assert chosen.directory == str(project)


def test_sessions_that_cannot_be_reached_are_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three rows the database shows that a client here cannot connect to."""
    monkeypatch.chdir(tmp_path)
    elsewhere = row(str(tmp_path), host="another-host")
    silent = row(str(tmp_path), silent_for_s=STALE_AFTER_S + 1)
    clientless = row(str(tmp_path), address="")
    for unusable in (elsewhere, silent, clientless):
        # The one error after which a dormant session may be resumed instead (D280).
        with pytest.raises(cli.NoRunningSession) as raised:
            _pick_session([unusable], None)
        assert "no running session of" in str(raised.value)
        # The message has to say what to do instead, in both directions.
        assert "calu sessions" in str(raised.value) and "CALU_TOKEN" in str(raised.value)
        assert "`calu start`" in str(raised.value), "the way to get one from a running server"
    assert _pick_session([elsewhere, silent, clientless, row(str(tmp_path))], None).address


def test_the_nearest_project_directory_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session of a subproject is meant before the session of the tree above it."""
    inner = tmp_path / "outer" / "inner"
    inner.mkdir(parents=True)
    monkeypatch.chdir(inner)
    outer_row = row(str(tmp_path / "outer"), id="aaaaaaaa-0000-0000-0000-000000000000")
    inner_row = row(str(inner), id="bbbbbbbb-0000-0000-0000-000000000000")
    assert _pick_session([outer_row, inner_row], None).id == inner_row.id
    assert _pick_session([inner_row, outer_row], None).id == inner_row.id


def test_two_sessions_of_one_directory_have_to_be_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    first = row(str(tmp_path), id="aaaaaaaa-0000-0000-0000-000000000000", minute=1)
    second = row(str(tmp_path), id="bbbbbbbb-0000-0000-0000-000000000000", minute=2)
    with pytest.raises(CliError) as raised:
        _pick_session([first, second], None)
    # With two running sessions the user chooses. calu does not resume a third.
    assert not isinstance(raised.value, cli.NoRunningSession)
    message = str(raised.value)
    assert "2 sessions" in message
    assert first.id in message and second.id in message, "a choice needs the ids to choose from"
    assert "--session" in message
    # ... and something to tell them apart by: the state, the start and a name if it has one.
    named = dataclasses.replace(second, name="payment refactoring", state="escalated")
    with pytest.raises(CliError) as raised:
        _pick_session([first, named], None)
    assert f'{second.id}  escalated, started 2026-11-10 12:02:00, "payment refactoring"' in str(
        raised.value
    )
    assert f"{first.id}  running, started 2026-11-10 12:01:00\n" in str(raised.value)

    # The beginning of an id is enough, and an ambiguous or unknown one is an error.
    assert _pick_session([first, second], "bbbb").id == second.id
    with pytest.raises(cli.NoRunningSession) as unknown:
        _pick_session([first, second], "cccc")
    assert "no session on this host whose id starts with" in str(unknown.value)


def accepting(tokens: list[str], good: str | None = None):
    """Return a stand-in for `probe` that records the tokens and accepts `good` (None: any)."""

    async def probe(address: str, token: str, client: str, timeout_s: float = 3.0) -> dict:
        tokens.append(token)
        if good is not None and token != good:
            raise RequestFailed({"code": -32001, "message": "invalid client token"})
        return {}

    return probe


def test_a_token_needs_an_address_and_an_address_is_tried_without_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A token alone is a mistake worth naming; an address alone is tried without a token,
    which a session started with `--insecure` accepts from this machine (D227)."""
    parser = cli.build_parser()
    store = None  # not reached
    monkeypatch.delenv("CALU_TOKEN", raising=False)
    monkeypatch.setattr(cli, "probe", accepting([]))

    only_address = parser.parse_args(["attach", "ws://127.0.0.1:8765"])
    endpoint = cli._endpoint_of(only_address, store, "calu attach")  # type: ignore[arg-type]
    assert (endpoint.address, endpoint.token, endpoint.token_id) == (
        "ws://127.0.0.1:8765",
        "",
        None,
    )
    refused = cli._attach_failure(
        endpoint, RequestFailed({"code": -32001, "message": "invalid client token"})
    )
    assert "CALU_TOKEN=<token> calu attach" in refused and "--insecure" in refused
    assert "--token=" not in refused, "D279: no token on a command line"
    assert "calu token mint" in refused and "CALU_TOKEN" in refused

    only_token = parser.parse_args(["attach", "--token", "x"])
    with pytest.raises(CliError) as no_address:
        cli._endpoint_of(only_token, store, "calu attach")  # type: ignore[arg-type]
    assert "address" in str(no_address.value)

    both = parser.parse_args(["attach", "ws://127.0.0.1:8765", "--token=x"])
    endpoint = cli._endpoint_of(both, store, "calu attach")  # type: ignore[arg-type]
    assert (endpoint.address, endpoint.token, endpoint.token_id) == (
        "ws://127.0.0.1:8765",
        "x",
        None,
    ), "an address given on the command line mints nothing and needs no database"


def test_a_session_id_where_the_address_goes_is_refused_with_the_right_option() -> None:
    """`calu attach <session id>` once ended in a traceback of the WebSocket library (test
    plan AB3). It is refused with a message that names `--session`."""
    parser = cli.build_parser()
    given = parser.parse_args(["attach", "14dcb7eb-4186-423c-8593-ec6fb5a9b281"])
    with pytest.raises(CliError) as refused:
        cli._endpoint_of(given, None, "calu attach")  # type: ignore[arg-type]
    assert "is not an address" in str(refused.value)
    assert "--session 14dcb7eb-4186-423c-8593-ec6fb5a9b281" in str(refused.value)


def test_a_given_address_takes_the_token_from_the_environment_or_asks_for_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The remote way: a token need not stand on the command line. A refused token is asked
    for again on a terminal, and a blank answer gives up."""
    tokens: list[str] = []
    monkeypatch.setattr(cli, "probe", accepting(tokens, good="right"))
    monkeypatch.setenv("CALU_TOKEN", "right")
    assert cli._reach(cli.Endpoint("ws://127.0.0.1:1", "")).token == "right"
    monkeypatch.delenv("CALU_TOKEN")

    answers = iter(["wrong", "right"])
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(answers))
    tokens.clear()
    assert cli._reach(cli.Endpoint("ws://127.0.0.1:1", "stale")).token == "right"
    assert tokens == ["stale", "wrong", "right"]
    assert "the session refused that token" in capsys.readouterr().err

    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "")
    with pytest.raises(CliError, match="no client token given"):
        cli._reach(cli.Endpoint("ws://127.0.0.1:1", ""))

    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    with pytest.raises(CliError, match="refused the token") as refused:
        cli._reach(cli.Endpoint("ws://127.0.0.1:1", "stale"))
    assert "calu token mint" in str(refused.value)


def test_a_refused_server_token_is_said_once_without_the_protocols_error_code() -> None:
    # The relay's own sentence already named `calu token mint --server`, and the message
    # quoted it with "(code -32001)" before saying the same again.
    relay = (
        "invalid server token (`calu token mint --server` on the server's machine prints one; "
        "a token ends with its server)"
    )
    message = cli._attach_failure(
        cli.Endpoint("ws://127.0.0.1:8826", "t"),
        RequestFailed({"code": -32001, "message": relay}),
    )
    assert "code -32001" not in message
    assert message.count("calu token mint --server") == 1
    assert message.startswith("cannot attach to ws://127.0.0.1:8826: the relay refused the")
    session = cli._attach_failure(
        cli.Endpoint("ws://127.0.0.1:8765", "t"),
        RequestFailed({"code": -32001, "message": "invalid client token"}),
    )
    assert "code -32001" not in session and "calu token mint <session id>" in session


def test_an_address_nobody_answers_at_names_the_tunnel() -> None:
    message = cli._attach_failure(
        cli.Endpoint("ws://127.0.0.1:18765", "t"), ConnectionRefusedError(111, "refused")
    )
    assert "nothing listens at the address" in message
    assert "ssh -L <port>:127.0.0.1:<the session's port> <host>" in message


def test_a_session_behind_a_symbolic_link_is_still_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both sides are resolved paths, so a link on the way to the project hides nothing.

    `calu run` resolves the workspace before it writes the row and `Path.cwd()` is resolved,
    which is what makes the plain string comparison of the two sound. The test enters the
    project through a link to show that the invariant holds in the only case where it could break.
    """
    project = tmp_path / "project"
    project.mkdir()
    link = tmp_path / "link"
    link.symlink_to(project)
    monkeypatch.chdir(link)
    assert _pick_session([row(str(project.resolve()))], None).directory == str(project.resolve())


def test_the_acp_adapter_never_reads_a_password_from_the_editor_s_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An editor's protocol line must not be taken for a password.

    `calu acp` speaks ACP on its standard input, and `read_password` reads a line from standard
    input whenever it is not a terminal. Asking there for the password of an encrypted
    credential would swallow the editor's `initialize` request. The request would be taken as
    the password, and the call would fail with "wrong password" with the stream already broken.
    The adapter refuses instead. The test checks that the request line is still unread in stdin
    afterwards.
    """
    from calu.credentials import CredentialStore

    store = CredentialStore(tmp_path / "credentials.json")
    store.save(logins.USER, "postgresql://calu_admin:pw@localhost/calu", "a password")
    monkeypatch.chdir(tmp_path)
    first_request = '{"jsonrpc":"2.0","id":1,"method":"initialize"}\n'
    stdin = io.StringIO(first_request)
    monkeypatch.setattr("sys.stdin", stdin)

    assert cli.main(["acp"], store_factory=lambda: store) == 1
    printed = capsys.readouterr()
    assert printed.out == "", "stdout carries the protocol and nothing else"
    before, after = logins.no_terminal("\0").split("\0")
    assert before in printed.err and after in printed.err
    assert "CALU_TOKEN" in printed.err, "the way without a database is named"
    assert stdin.read() == first_request, "the editor's request was read as a password"


def test_the_session_list_and_a_minted_token_say_where_a_client_connects() -> None:
    """A user on another machine needs the session's port for the tunnel: `calu sessions`
    shows it, and `calu token mint` prints the two commands."""
    listening = row("/srv/project", host="buildbox", address="ws://127.0.0.1:41235")
    assert "  clients ws://127.0.0.1:41235" in listening.line()
    ended = dataclasses.replace(listening, ended_at=listening.started_at)
    assert "clients" not in ended.line() and cli._attach_recipe(ended) == ""
    recipe = cli._attach_recipe(listening)
    assert "    ssh -N -L 41235:127.0.0.1:41235 buildbox\n" in recipe
    assert recipe.endswith("    CALU_TOKEN=<the token above> calu attach ws://127.0.0.1:41235")
    socket_row = dataclasses.replace(listening, address="unix:/run/user/1000/calu/s.sock")
    assert "ssh -N -L 8765:/run/user/1000/calu/s.sock buildbox" in cli._attach_recipe(socket_row)


def test_a_token_can_come_from_a_file_instead_of_the_command_line(tmp_path: Path) -> None:
    """D279: `--token` stands in the process list, which every user of the machine reads."""
    parser = cli.build_parser()
    kept = tmp_path / "token"
    kept.write_text("secret-token\n")
    args = parser.parse_args(["attach", "ws://127.0.0.1:8765", "--token-file", str(kept)])
    cli._token_from_file(args)
    assert args.token == "secret-token"
    both = parser.parse_args(
        ["attach", "ws://127.0.0.1:8765", "--token=x", "--token-file", str(kept)]
    )
    with pytest.raises(CliError, match="not both"):
        cli._token_from_file(both)
    (tmp_path / "empty").write_text("\n")
    for missing in (tmp_path / "empty", tmp_path / "none"):
        args = parser.parse_args(["acp", "ws://127.0.0.1:8765", "--token-file", str(missing)])
        with pytest.raises(CliError, match="token-file"):
            cli._token_from_file(args)


NO_DB = cast("Db", object())
"""Stands in for the connection: the lookup and the request that would use it are replaced."""
DORMANT_ID = "dddddddd-0000-0000-0000-000000000000"
CLAUDE_ID = "cccccccc-1111-1111-1111-111111111111"


def dormant_lookup(monkeypatch: pytest.MonkeyPatch, found: SessionRow | None) -> list[tuple]:
    """Replace the database lookup and the server request of `_wake_dormant`.

    Args:
        monkeypatch: The test's patcher.
        found: What the lookup of the newest session returns.

    Returns:
        A list that collects `("lookup", user, directories, hint)` and `("request", request)`.
    """
    calls: list[tuple] = []

    async def lookup(db, hostname, os_user, directories, hint=None):
        assert hostname == socket.gethostname()
        calls.append(("lookup", os_user, directories, hint))
        return found

    async def served(db, wanted, no_server):
        calls.append(("request", wanted))
        assert "calu serve" in no_server and f"calu run --resume {CLAUDE_ID}" in no_server
        return "eeeeeeee-0000-0000-0000-000000000000"

    monkeypatch.setattr(cli.herd, "dormant_session", lookup)
    monkeypatch.setattr(cli, "_served_session", served)
    monkeypatch.setattr(cli, "serve_os_user", lambda: "me")
    monkeypatch.setattr(cli.os, "geteuid", lambda: 1000)
    return calls


def test_a_dormant_session_of_this_directory_is_resumed_through_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D280: nothing runs here, so the newest session of the directory is asked back."""
    inner = tmp_path / "project" / "src"
    inner.mkdir(parents=True)
    monkeypatch.chdir(inner)
    ended = dataclasses.replace(
        row(str(tmp_path / "project"), id=DORMANT_ID, address=""),
        claude_session_id=CLAUDE_ID,
        ended_at=datetime(2026, 11, 10, 13, 0, tzinfo=UTC),
        state="stopped",
    )
    calls = dormant_lookup(monkeypatch, ended)
    missing = cli.NoRunningSession("no running session")

    resumed = asyncio.run(cli._wake_dormant(NO_DB, None, missing, "calu attach"))

    assert resumed == "eeeeeeee-0000-0000-0000-000000000000"
    (_, user, directories, hint), (_, wanted) = calls
    # The directory and every one above it, nearest first: a session of the project is found
    # from a subdirectory of it, as a running one is.
    assert user == "me" and hint is None
    assert directories[:2] == [str(inner), str(inner.parent)] and directories[-1] == "/"
    assert (wanted.kind, wanted.claude_session_id) == ("resume", CLAUDE_ID)
    assert wanted.directory == str(tmp_path / "project"), "the session's directory, not here"
    assert (wanted.hostname, wanted.os_user) == (socket.gethostname(), "me")
    assert DORMANT_ID in capsys.readouterr().err, "the user is told what is being resumed"


def test_a_named_dormant_session_is_looked_up_by_its_id_in_any_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    gone = dataclasses.replace(
        row("/srv/other", id=DORMANT_ID, silent_for_s=STALE_AFTER_S + 1),
        claude_session_id=CLAUDE_ID,
    )
    calls = dormant_lookup(monkeypatch, gone)
    asyncio.run(cli._wake_dormant(NO_DB, "dddd", cli.NoRunningSession("x"), "calu attach"))
    assert calls[0] == ("lookup", "me", None, "dddd")
    assert calls[1][1].directory == "/srv/other", "a stale row's process is gone: resumed"


def test_nothing_is_resumed_without_a_dormant_session_or_for_a_running_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    missing = cli.NoRunningSession("no running session of here")
    calls = dormant_lookup(monkeypatch, None)
    with pytest.raises(cli.NoRunningSession) as raised:
        asyncio.run(cli._wake_dormant(NO_DB, None, missing, "calu attach"))
    assert raised.value is missing, "the message of the lookup of running sessions stays"

    # The newest session still runs, without clients (`calu run --batch`): a second process
    # on the same conversation would write the same transcript.
    busy = dataclasses.replace(
        row(str(tmp_path), id=DORMANT_ID, address=""), claude_session_id=CLAUDE_ID
    )
    calls = dormant_lookup(monkeypatch, busy)
    with pytest.raises(CliError, match="serves no clients") as raised:
        asyncio.run(cli._wake_dormant(NO_DB, None, missing, "calu attach"))
    assert not isinstance(raised.value, cli.NoRunningSession)
    assert [call[0] for call in calls] == ["lookup"], "no request was filed"

    # Root's sessions are `calu run` processes; no `calu serve` of root resumes them.
    calls = dormant_lookup(monkeypatch, busy)
    monkeypatch.setattr(cli.os, "geteuid", lambda: 0)
    with pytest.raises(cli.NoRunningSession):
        asyncio.run(cli._wake_dormant(NO_DB, None, missing, "calu attach"))
    assert calls == []


def test_run_continue_excludes_resume_and_fork(tmp_path: Path) -> None:
    parser = cli.build_parser()
    for extra in (["--resume", CLAUDE_ID], ["--fork", CLAUDE_ID]):
        args = parser.parse_args(["run", str(tmp_path), "--continue", *extra])
        with pytest.raises(CliError, match="--continue"):
            cli.cmd_run(args, None)  # type: ignore[arg-type]  # refused before the store is used
