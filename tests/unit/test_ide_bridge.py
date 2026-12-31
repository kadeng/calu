"""`calu ide` in-process against a served fake session: no stdio, no database, no `claude`.

Two kinds of test reach outside the process:

- Two tests request `ide.status`, which runs the real environment check: it starts a `bwrap`
  test, looks up tmux and screen, and reads the tester's Claude Code settings.
  `test_the_status_reports_the_tools_and_a_missing_database` replaces `claude --version`, and
  its docstring says what it prints.
  `test_the_workspaces_running_session_is_attached_beside_a_stopped_one` starts the real
  `claude --version`.
- The last process test starts the `calu ide` entry point as a child process on pipes, with
  calu's configuration and state directories moved into the test's temporary directory.
"""

import json
import os
import socket
import sys
import tempfile
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import pytest
from anyio.abc import SocketAttribute, SocketStream
from websockets.asyncio.server import ServerConnection, serve

from calu import __version__, doctor, logins, session_requests
from calu.bus import Bus
from calu.config import BEDROCK_EU_HAIKU
from calu.credentials import CredentialStore
from calu.db import place as db_place
from calu.db.target import Target
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.ide import bridge as ide_bridge
from calu.ide import presets as ide_presets
from calu.ide.access import Access
from calu.ide.database import SEVERAL_SESSIONS
from calu.ide.link import Endpoint
from calu.protocol.schema import protocol_schema
from calu.protocol.server import SessionServer
from calu.session import Session
from calu.store import MemorySessionStore
from calu.testing import fake_models
from calu.tokens import new_token, token_hash
from tests.unit.helpers import default_settings
from tests.unit.ide_helpers import Failed, bridged
from tests.unit.test_protocol_server import served

pytestmark = pytest.mark.anyio

ESCALATING = [[{"tool": "Bash", "input": {"command": "deploy # calu:escalate"}, "result": "ok"}]]


@pytest.fixture(autouse=True)
def own_runtime_directory(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Point the token-free sockets at an empty directory with a short path.

    The bridge looks for sessions in `$XDG_RUNTIME_DIR/calu/sessions`; a test must neither
    find nor contact the sessions of whoever runs the tests. The path is short because a
    Unix socket's path is limited to about 100 characters.
    """
    with tempfile.TemporaryDirectory(prefix="calu-ide-") as directory:
        monkeypatch.setenv("XDG_RUNTIME_DIR", directory)
        yield Path(directory)


@pytest.fixture(autouse=True)
def no_place_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep this machine's place file (`/var/lib/calu/database.json`) out of every test.

    The bridge's logins (`calu.ide.access`) and `calu doctor`'s findings read it. With it in
    place, a test of a machine without a calu login would depend on whether root's calu is set
    up here.
    """

    def no_file(path: Path | None = None, owner: int = 0) -> Target:
        raise db_place.PlaceError("no place file in this test")

    monkeypatch.setattr(db_place, "read", no_file)


async def test_initialize_says_who_the_bridge_is(tmp_path: Path, store: CredentialStore):
    async with bridged(tmp_path, store) as editor:
        answer = await editor.request(
            "ide.initialize", {"client": "test", "client_version": "0.0.1"}
        )
        assert answer == {
            "bridge_version": __version__,
            "protocol_version": 2,
            "workspace": str(tmp_path.resolve()),
            "hostname": socket.gethostname(),
            "capabilities": [
                "cwd",
                "ping",
                "paths",
                "fs",
                "fs.watch",
                "question",
                "herd",
                "arc",
                "start.directory",
                "git",
                "codalu",
            ],
        }
        with pytest.raises(Failed) as unknown:
            await editor.request("ide.nothing")
        assert unknown.value.code == -32601


async def test_a_session_request_without_an_attached_session_is_refused(
    tmp_path: Path, store: CredentialStore
):
    async with bridged(tmp_path, store) as editor:
        with pytest.raises(Failed) as refused:
            await editor.call("state.get")
        assert refused.value.code == -32015
        assert await editor.request("ide.detach") == {}


async def test_attach_relays_requests_and_forwards_events_in_order(
    tmp_path: Path, store: CredentialStore
):
    async with served(tmp_path, [[{"text": "first"}, {"text": "second"}]]) as run:
        async with bridged(tmp_path, store) as editor:
            attached = await editor.request(
                "ide.attach", {"address": run.address, "token": run.token}
            )
            assert attached["attached"] is True and attached["complete"] is True
            assert attached["initialize"]["workspace"] == str(tmp_path)
            assert attached["snapshot"]["state"] == "stopped"
            assert attached["events"] == []
            assert (await editor.call("state.get"))["workspace"] == str(tmp_path)

            await editor.call("session.start")
            await editor.call("chat.send", {"text": "please work"})
            await editor.wait_event("turn.result")
            texts = [event["text"] for event in await editor.wait_event("assistant.text", 2)]
            assert texts == ["first", "second"]
            assert [e["text"] for e in await editor.wait_event("user.input")] == ["please work"]
            # Every event once, in the session's order, and none before the attach's answer.
            seqs = [event["params"]["seq"] for event in editor.events()]
            assert seqs == sorted(set(seqs)) and seqs[0] >= 1
            kinds = ["method" in message for message in editor.wire]
            assert kinds.index(True) > 0, "a notification was written before the first answer"
            first_note = next(m for m in editor.wire if "method" in m)
            assert (first_note["method"], first_note["params"]["state"]) == ("ide.link", "attached")

            # The session's own errors pass through with their code.
            with pytest.raises(Failed) as refused:
                await editor.call("escalation.context", {"escalation_id": "999999"})
            assert refused.value.code not in (-32015, -32603)

            assert await editor.request("ide.detach") == {}
            seen = len(editor.notifications)
            with pytest.raises(Failed) as detached:
                await editor.call("state.get")
            assert detached.value.code == -32015
            await anyio.sleep(0.1)
            assert len(editor.notifications) == seen


async def test_an_attach_after_events_returns_them_and_continues_after_seq(
    tmp_path: Path, store: CredentialStore
):
    async with served(tmp_path, [[{"text": "an answer"}]]) as run:
        async with bridged(tmp_path, store) as editor:
            await editor.request("ide.attach", {"address": run.address, "token": run.token})
            await editor.call("session.start")
            await editor.call("chat.send", {"text": "hello"})
            await editor.wait_event("turn.result")
            # The turn's last events (the state after it) follow its result: let them arrive.
            await anyio.sleep(0.3)
            seen = [event["params"]["seq"] for event in editor.events()]
            await editor.request("ide.detach")

            again = await editor.request("ide.attach", {"address": run.address, "token": run.token})
            replayed = [event["params"]["seq"] for event in again["events"]]
            assert replayed == sorted(replayed) and replayed[: len(seen)] == seen
            assert "assistant.text" in [event["method"] for event in again["events"]]
            assert again["snapshot"]["state"] != "stopped"
            last = replayed[-1]

            later = await editor.request(
                "ide.attach", {"address": run.address, "token": run.token, "after_seq": last}
            )
            assert later["events"] == []


async def test_an_escalation_is_decided_through_the_bridge(tmp_path: Path, store: CredentialStore):
    async with served(tmp_path, ESCALATING) as run:
        async with bridged(tmp_path, store) as editor:
            await editor.request("ide.attach", {"address": run.address, "token": run.token})
            await editor.call("session.start")
            await editor.call("chat.send", {"text": "ship it"})
            asked = (await editor.wait_event("escalation.request"))[0]
            snapshot = await editor.call("state.get")
            assert [e["escalation_id"] for e in snapshot["escalations"]] == [asked["escalation_id"]]
            await editor.call(
                "escalation.decide",
                {"escalation_id": asked["escalation_id"], "decision": "allow", "note": "go"},
            )
            await editor.wait_event("turn.result")
            assert (await editor.wait_event("escalation.resolved"))[0]["decision"] == "allow"
            assert [p["content"] for p in await editor.wait_event("tool.result")] == ["ok"]


async def test_a_second_attach_detaches_from_the_first_session(
    tmp_path: Path, store: CredentialStore
):
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    async with served(one, [[{"text": "from one"}]]) as first:
        async with served(two, [[{"text": "from two"}]]) as second:
            async with bridged(tmp_path, store) as editor:
                await editor.request("ide.attach", {"address": first.address, "token": first.token})
                await editor.request(
                    "ide.attach", {"address": second.address, "token": second.token}
                )
                assert (await editor.call("state.get"))["workspace"] == str(two)
                await editor.call("session.start")
                await editor.call("chat.send", {"text": "hello"})
                await editor.wait_event("turn.result")
                assert [e["text"] for e in await editor.wait_event("assistant.text")] == [
                    "from two"
                ]


async def test_a_refused_token_and_an_unreachable_address_are_errors(
    tmp_path: Path, store: CredentialStore
):
    async with served(tmp_path) as run:
        async with bridged(tmp_path, store) as editor:
            with pytest.raises(Failed) as refused:
                await editor.request("ide.attach", {"address": run.address, "token": "wrong"})
            assert refused.value.code == -32001
            with pytest.raises(Failed) as unreachable:
                await editor.request("ide.attach", {"address": "ws://127.0.0.1:9"})
            assert unreachable.value.code == -32011
            assert "cannot attach" in unreachable.value.message
            with pytest.raises(Failed) as still:
                await editor.call("state.get")
            assert still.value.code == -32015


async def test_a_session_that_ends_is_reported_as_lost(tmp_path: Path, store: CredentialStore):
    async with bridged(tmp_path, store, reconnect_wait_s=0.5) as editor:
        async with served(tmp_path) as run:
            await editor.request("ide.attach", {"address": run.address, "token": run.token})
            await editor.wait_link("attached")
        await editor.wait_link("lost")
        assert editor.links() == ["attached", "reconnecting", *editor.links()[2:]]
        assert set(editor.links()[1:-1]) == {"reconnecting"} and editor.links()[-1] == "lost"
        # The message is the reason alone, in words (the client says "lost" itself).
        lost = [
            p for name, p in editor.notifications if name == "ide.link" and p["state"] == "lost"
        ]
        assert lost[-1]["message"] == (
            "nothing answers at the session's address: the session or its calu server stopped"
        )
        # The cause says the same for a program: nothing answers (not a revoked token).
        assert lost[-1]["cause"] == "unreachable"
        others = [
            p for name, p in editor.notifications if name == "ide.link" and p["state"] != "lost"
        ]
        assert others and all("cause" not in p for p in others)
        with pytest.raises(Failed) as gone:
            await editor.call("state.get")
        assert gone.value.code == -32015
        # After the loss the editor attaches again; here nothing listens any more.
        with pytest.raises(Failed) as again:
            await editor.request("ide.attach", {"address": run.address, "token": run.token})
        assert again.value.code == -32011


@asynccontextmanager
async def served_on_socket(workspace: Path, path: Path) -> AsyncGenerator[Session]:
    """Run a fake session that lets local clients in without a token, on a Unix socket.

    Args:
        workspace: The session's project directory.
        path: The socket's path.

    Yields:
        The session.
    """
    bus = Bus()
    session = Session(
        workspace,
        default_settings(workspace),
        MemorySessionStore(),
        lambda: FakeRunner(FakeScript(turns=[]), workspace),
        bus.publish,
        checker_models=fake_models(),
        snapshot_root=workspace.parent / f"{workspace.name}-snapshots",
    )
    async with anyio.create_task_group() as tasks:
        server = SessionServer(session, bus, token_hash(new_token()), tasks, insecure=True)
        tasks.start_soon(server.listen, "127.0.0.1", 0, path)
        with anyio.fail_after(10):
            await server.ready.wait()
        try:
            yield session
        finally:
            await session.stop()
            tasks.cancel_scope.cancel()


async def test_the_session_of_the_workspace_is_found_through_its_token_free_socket(
    tmp_path: Path, store: CredentialStore, own_runtime_directory: Path
):
    sockets = own_runtime_directory / "calu" / "sessions"
    project, other = tmp_path / "project", tmp_path / "other"
    (project / "src").mkdir(parents=True)
    other.mkdir()
    async with served_on_socket(project, sockets / "aaaa1111.sock"):
        async with served_on_socket(other, sockets / "bbbb2222.sock"):
            # From a subdirectory of the project: the project's session, without a token.
            async with bridged(project / "src", store) as editor:
                attached = await editor.request("ide.attach", {"session": None})
                assert attached["snapshot"]["workspace"] == str(project)
                assert attached["session_id"] == "aaaa1111"
                # By the beginning of an id: the other one.
                named = await editor.request("ide.attach", {"session": "bbbb"})
                assert named["snapshot"]["workspace"] == str(other)
            # A workspace without a session, and no database credential to ask further.
            async with bridged(tmp_path, store) as editor:
                with pytest.raises(Failed) as nothing:
                    await editor.request("ide.attach", {})
                assert nothing.value.code == -32017
                assert "calu setup" in nothing.value.message


async def test_the_workspaces_running_session_is_attached_beside_a_stopped_one(
    tmp_path: Path, store: CredentialStore, own_runtime_directory: Path
):
    """`calu serve` keeps a session that another one replaced in its directory; its socket
    answers, and the editor was told that several sessions match.

    Side effects: the two `ide.status` requests run the real environment check. It starts
    `claude --version` and a `bwrap` test, and reads the tester's Claude Code settings.
    """
    sockets = own_runtime_directory / "calu" / "sessions"
    async with (
        served_on_socket(tmp_path, sockets / "aaaa1111.sock") as replaced,
        served_on_socket(tmp_path, sockets / "bbbb2222.sock") as running,
        anyio.create_task_group() as tasks,
        bridged(tmp_path, store) as editor,
    ):
        await replaced.start(tasks)
        await replaced.stop()
        await running.start(tasks)
        attached = await editor.request("ide.attach", {"session": None})
        assert attached["snapshot"]["state"] == "idle"
        assert attached["snapshot"]["conversation_id"] == running.session_id
        status = await editor.request("ide.status")
        assert status["server"]["sessions_running"] == 1
        await running.stop()
        # None runs: both are offered.
        with pytest.raises(Failed) as several:
            await editor.request("ide.attach", {"session": None})
        assert several.value.code == SEVERAL_SESSIONS
        assert (await editor.request("ide.status"))["server"]["sessions_running"] == 0


async def test_the_presets_need_no_database_and_hold_no_large_mistral_model(
    tmp_path: Path, store: CredentialStore
):
    async with bridged(tmp_path, store) as editor:
        answer = await editor.request("ide.models.presets")
    assert answer["roles"] == [] and answer["claude"] is None
    assert answer["problem"] == logins.no_login()
    by_id = {preset["id"]: preset for preset in answer["presets"]}
    assert list(by_id) == [
        "default",
        "anthropic-haiku",
        "anthropic-sonnet",
        "bedrock-haiku",
        "bedrock-sonnet",
        "bedrock-eu-haiku",
        "mistral-small",
        "mistral-flash",
        "openai-luna",
        "openai-sol",
        "subq-savant",
    ]
    # Each note names the variable of the key and the key files of both kinds of installation.
    for name, variable in {
        "mistral-flash": "MISTRAL_API_KEY",
        "openai-sol": "OPENAI_API_KEY",
        "subq-savant": "SUBQ_API_KEY",
    }.items():
        note = by_id[name]["note"]
        assert variable in note and "/etc/calu/.env" in note and "~/.config/calu/.env" in note
    assert by_id["default"]["model"] == ""
    assert by_id["anthropic-haiku"]["model"] == "anthropic:claude-haiku-5-5"
    assert by_id["bedrock-eu-haiku"]["model"] == BEDROCK_EU_HAIKU
    assert "small" in by_id["mistral-small"]["model"]
    assert by_id["subq-savant"]["model"] == "subq:subq-savant-latest"
    for preset in answer["presets"]:
        assert set(preset) == {"id", "label", "group", "model", "note"}
        assert preset["label"] and preset["group"] and preset["note"]
        assert "medium" not in preset["model"] and "large" not in preset["model"]
    assert ide_presets.model_of("default") == ""
    assert ide_presets.model_of("mistral-small") == by_id["mistral-small"]["model"]
    assert ide_presets.model_of("openai:gpt-x") == "openai:gpt-x"


async def test_the_status_reports_the_tools_and_a_missing_database(
    tmp_path: Path, store: CredentialStore, monkeypatch: pytest.MonkeyPatch
):
    """`ide.status` lists the tools and says the database is missing.

    Side effects: the environment check is real except `claude --version`: it starts
    a `bwrap` test, looks up tmux and screen, and reads the tester's
    Claude Code settings and which provider-key variables are set; a failed assertion prints
    those findings (paths, the permission mode, provider names; never a key's value).
    """
    monkeypatch.setattr(doctor, "claude_version", lambda: (True, "2.1.0 (test)"))
    async with bridged(tmp_path, store) as editor:
        status = await editor.request("ide.status")
    findings = {finding["name"]: finding for finding in status["findings"]}
    assert {"claude", "git", "tmux", "screen"} <= set(findings)
    assert findings["claude"] == {
        "name": "claude",
        "ok": True,
        "level": "ok",
        "message": "2.1.0 (test)",
        "advice": "",
    }
    for name in ("tmux", "screen"):
        assert findings[name]["level"] in ("ok", "note")
    for finding in status["findings"]:
        assert set(finding) == {"name", "ok", "level", "message", "advice"}
        assert finding["level"] in ("ok", "missing", "note")
    assert status["database"]["reachable"] is False
    assert status["database"]["problem"] == logins.no_login()
    assert status["server"] == {"sessions_running": 0, "servers_running": None}
    assert status["locked"] is False and status["unlocked"] == []


async def test_an_unlock_without_a_login_says_there_is_none(tmp_path: Path, store: CredentialStore):
    """D265: nothing to open is no wrong password; the answer names `calu setup`."""
    async with bridged(tmp_path, store) as editor:
        with pytest.raises(Failed) as nothing:
            await editor.request("ide.unlock", {"password": "anything"})
        assert nothing.value.code == -32017 and nothing.value.message == logins.no_login()
        with pytest.raises(Failed) as missing:
            await editor.request("ide.unlock", {"password": None})
        assert missing.value.code == -32602


async def test_a_protected_user_login_is_asked_for_and_unlocked_once(
    tmp_path: Path, store: CredentialStore
):
    """D265: a request without the password asks for the user password (`data.needs` is
    "user"); a wrong one is refused with `calu.logins.refused`; the right one is held. Nothing
    connects: the unlock opens the store entry only."""
    store.save(logins.USER, "postgresql://calu_admin:gen@127.0.0.1:1/calu", "pw")
    async with bridged(tmp_path, store) as editor:
        with pytest.raises(Failed) as asked:
            await editor.request("ide.sessions", {})
        assert asked.value.code == -32010
        assert asked.value.data == {"needs": logins.USER, "unlocked": []}
        with pytest.raises(Failed) as wrong:
            await editor.request("ide.unlock", {"password": "not it"})
        assert wrong.value.code == -32010 and wrong.value.message == logins.refused(False)
        answer = await editor.request("ide.unlock", {"password": "pw"})
        assert answer == {"unlocked": [logins.USER], "reading": True, "changing": True}


async def test_the_bridge_ends_when_asked_or_when_the_editor_closes_its_end(
    tmp_path: Path, store: CredentialStore
):
    with anyio.fail_after(10):
        async with bridged(tmp_path, store) as editor:
            assert await editor.request("ide.shutdown") == {}
            # The block ends without closing the editor's end first: `serve` returned.
            editor.close = lambda: None  # type: ignore[method-assign]
    with anyio.fail_after(10):
        async with bridged(tmp_path, store) as editor:
            await editor.request("ide.initialize")
            # No shutdown: the block's end closes the editor's end, and `serve` has to return.


def test_the_protocol_schema_describes_the_side_question_and_the_usage():
    document = protocol_schema()
    assert document["results"]["side.ask"] == {"$ref": "#/$defs/SideAskResult"}
    assert document["results"]["usage.get"] == {"$ref": "#/$defs/UsageResult"}
    assert "ContextUsage" in document["$defs"]


async def test_calu_ide_as_a_process_keeps_stdout_for_the_protocol(
    tmp_path: Path, own_runtime_directory: Path
):
    """The entry point on real pipes: only protocol lines on stdout, an end on `ide.shutdown`.

    The process gets its own configuration and state directories, so it reads no credential
    store and writes no log of whoever runs the tests.
    """
    environment = {
        **os.environ,
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "XDG_RUNTIME_DIR": str(own_runtime_directory),
    }
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "ide.initialize", "params": {"client": "test"}},
        {"jsonrpc": "2.0", "id": 2, "method": "session.call", "params": {"method": "state.get"}},
        {"jsonrpc": "2.0", "id": 3, "method": "ide.shutdown", "params": {}},
    ]
    with anyio.fail_after(60):
        async with await anyio.open_process(
            [sys.executable, "-m", "calu", "ide"], cwd=tmp_path, env=environment
        ) as process:
            assert process.stdin is not None and process.stdout is not None
            for request in requests:
                await process.stdin.send((json.dumps(request) + "\n").encode())
            # stdin stays open: the process has to end because it was asked to.
            written = b""
            async for chunk in process.stdout:
                written += chunk
            assert await process.wait() == 0
    answers = [json.loads(line) for line in written.decode().splitlines()]
    assert [answer["id"] for answer in answers] == [1, 2, 3]
    assert answers[0]["result"]["workspace"] == str(tmp_path.resolve())
    assert answers[1]["error"]["code"] == -32015
    assert answers[2]["result"] == {}
    assert (tmp_path / "state" / "calu" / "log" / "ide.log").exists()


@pytest.mark.parametrize("outcome", ["refused", "no answer"])
async def test_a_token_that_cannot_be_revoked_is_reported_to_the_editor(
    tmp_path: Path, store: CredentialStore, monkeypatch: pytest.MonkeyPatch, outcome: str
):
    """A refused revocation and one without an answer both end in an `ide.log` warning."""
    from calu.acp.peer import RpcError
    from calu.ide import bridge as bridge_module
    from calu.ide.link import Endpoint

    monkeypatch.setattr(bridge_module, "DRAIN_S", 0.01)
    told: list[tuple[str, dict]] = []

    async def read(work, password=None):
        if outcome == "refused":
            raise RpcError(-32000, "the database refused")
        await anyio.sleep(10)

    async def notify(method: str, params: dict) -> None:
        told.append((method, params))

    async with anyio.create_task_group() as tasks:
        bridge = bridge_module.Bridge(tmp_path, store, tasks)
        monkeypatch.setattr(bridge.access, "read", read)
        bridge.notify = notify  # type: ignore[method-assign]
        await bridge._revoke(Endpoint("ws://127.0.0.1:1", "t", token_id=7))
        await bridge._revoke(Endpoint("ws://127.0.0.1:1", "t"))  # nothing minted: no call
        tasks.cancel_scope.cancel()
    assert len(told) == 1
    method, params = told[0]
    assert method == "ide.log" and params["level"] == "warning"
    assert "token 7 could not be revoked" in params["message"]
    assert ("refused" if outcome == "refused" else "no answer within") in params["message"]


@pytest.mark.parametrize("attached", [True, False])
async def test_an_editor_that_disconnects_leaves_no_minted_token_and_no_connection(
    tmp_path: Path, store: CredentialStore, monkeypatch: pytest.MonkeyPatch, attached: bool
):
    """The end of the bridge revokes the minted token, then closes the database connection.

    With `attached` False the editor leaves while the bridge still connects to the session: a
    listener on a loopback port accepts the connection and never answers. The database is
    replaced by functions that record the calls.
    """
    calls: list[str] = []
    reached = anyio.Event()

    async def read(_access: Access, work: Any, *_args: Any) -> Any:
        return await work(None)

    async def close(_access: Access) -> None:
        calls.append("close")

    async def revoke(_db: Any, token_id: int) -> None:
        calls.append(f"revoke {token_id}")

    async def silent(stream: SocketStream) -> None:
        async with stream:
            reached.set()
            await anyio.sleep_forever()

    monkeypatch.setattr(Access, "read", read)
    monkeypatch.setattr(Access, "close", close)
    monkeypatch.setattr(ide_bridge.herd, "revoke_token", revoke)
    listener = await anyio.create_tcp_listener(local_host="127.0.0.1")
    async with listener, served(tmp_path) as run, anyio.create_task_group() as tasks:
        tasks.start_soon(listener.serve, silent)
        port = listener.extra(SocketAttribute.local_port)
        address = run.address if attached else f"ws://127.0.0.1:{port}"

        async def find(*_args: Any) -> Endpoint:
            return Endpoint(address, run.token, token_id=7)

        monkeypatch.setattr(ide_bridge.Bridge, "_find", find)
        with anyio.fail_after(20):
            async with bridged(tmp_path, store) as editor:
                if attached:
                    await editor.request("ide.attach")
                else:
                    tasks.start_soon(editor.request, "ide.attach")
                    await reached.wait()
        tasks.cancel_scope.cancel()
    assert calls == ["revoke 7", "close"]


def test_a_bridge_of_root_for_a_user_works_for_that_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The chat pane of `calu web --sudo` uses the user's sessions and requests, not root's.

    Such a web interface runs as root for one user; its pane could not resume a session
    because the bridge took itself for root.
    """
    from calu import asuser
    from calu.ide import bridge as ide_bridge
    from calu.launch import RunAs

    monkeypatch.setattr(asuser, "_active", RunAs(uid=1000, gid=1000, home="/home/kai", user="kai"))
    assert ide_bridge._os_user() == "kai"
    monkeypatch.setattr(asuser, "_active", RunAs(uid=1234, gid=1234, home="/home/x"))
    assert ide_bridge._os_user() == "1234"
    monkeypatch.setattr(asuser, "_active", None)
    monkeypatch.setattr(ide_bridge.getpass, "getuser", lambda: "runner")
    assert ide_bridge._os_user() == "runner"


@pytest.mark.parametrize(
    ("state", "ends_as"),
    [("pending", "withdrawn"), ("claimed", "failed"), ("started", "started")],
)
async def test_a_cancelled_start_is_also_taken_back_from_a_server_that_claimed_it(
    tmp_path: Path,
    store: CredentialStore,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    ends_as: str,
):
    """A cancel withdraws a pending request and marks a claimed one failed, which makes
    `calu serve` stop the session. An outcome the server wrote first is left as it is."""
    row = {"state": "pending"}
    waiting = anyio.Event()

    async def read(_access: Access, work: Any, *_args: Any) -> Any:
        return await work(None)

    async def file(_db: Any, _wanted: Any) -> int:
        return 7

    async def wait_for(_db: Any, _request_id: int, *_waits: Any) -> None:
        row["state"] = state
        waiting.set()
        await anyio.sleep_forever()

    async def withdraw(_db: Any, request_id: int) -> bool:
        assert request_id == 7
        if row["state"] != "pending":
            return False
        row["state"] = "withdrawn"
        return True

    async def finish(
        _db: Any, request_id: int, outcome: str, session_id: str | None = None, message: str = ""
    ) -> bool:
        assert (request_id, session_id) == (7, None) and message
        if row["state"] != "claimed":
            return False
        row["state"] = outcome
        return True

    monkeypatch.setattr(Access, "read", read)
    for stand_in in (file, wait_for, withdraw, finish):
        monkeypatch.setattr(session_requests, stand_in.__name__, stand_in)
    async with bridged(tmp_path, store) as editor:

        async def start() -> None:
            with pytest.raises(Failed) as taken_back:
                await editor.request("ide.start", {"kind": "new", "prompt": "work"})
            assert taken_back.value.code == -32018

        with anyio.fail_after(10):
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(start)
                await waiting.wait()
                assert await editor.request("ide.start.cancel") == {"cancelled": 1}
    assert row["state"] == ends_as


@pytest.mark.parametrize("kind", ["resume", "fork"])
async def test_a_client_that_uses_the_old_name_of_the_conversation_starts_nothing(
    tmp_path: Path, store: CredentialStore, monkeypatch: pytest.MonkeyPatch, kind: str
):
    """Clients of protocol version 1 name the conversation `claude_session_id`. The request is
    refused with the advice to update. A new, empty session would look like a lost conversation."""

    async def file(_db: Any, _wanted: Any) -> int:
        raise AssertionError("a session was asked for")

    monkeypatch.setattr(session_requests, "file", file)
    async with bridged(tmp_path, store) as editor:
        with pytest.raises(Failed, match="update it") as refused:
            await editor.request("ide.start", {"kind": kind, "claude_session_id": "conv-1"})
        assert refused.value.code == -32602


async def not_a_session(stream: SocketStream) -> None:
    """Answer a connection as a service that speaks no HTTP."""
    async with stream:
        await stream.receive()
        await stream.send(b"220 mail.example ESMTP\r\n")


async def closes_at_once(stream: SocketStream) -> None:
    """Close an accepted connection, as a forwarded port without a target does."""
    await stream.aclose()


@pytest.mark.parametrize("handler", [not_a_session, closes_at_once])
async def test_an_address_without_a_websocket_is_an_error_and_the_bridge_goes_on(
    tmp_path: Path, store: CredentialStore, handler: Callable[[SocketStream], Awaitable[None]]
):
    listener = await anyio.create_tcp_listener(local_host="127.0.0.1")
    port = listener.extra(SocketAttribute.local_port)
    async with listener, anyio.create_task_group() as tg:
        tg.start_soon(listener.serve, handler)
        async with served(tmp_path) as run, bridged(tmp_path, store) as editor:
            for address in (f"ws://127.0.0.1:{port}", f"http://127.0.0.1:{port}"):
                with pytest.raises(Failed) as failed:
                    await editor.request("ide.attach", {"address": address})
                assert failed.value.code == -32011
            await editor.request("ide.attach", {"address": run.address, "token": run.token})
            assert (await editor.call("state.get"))["workspace"] == str(tmp_path)
        tg.cancel_scope.cancel()


@pytest.mark.parametrize(
    "address",
    ["ws://127.0.0.1:99999", "ws://127.0.0.1:87a65", "ws://my..host:8765", "ws://[::1", "no"],
)
async def test_a_malformed_address_is_an_error_and_the_bridge_goes_on(
    tmp_path: Path, store: CredentialStore, address: str
):
    async with served(tmp_path) as run, bridged(tmp_path, store) as editor:
        with pytest.raises(Failed) as failed:
            await editor.request("ide.attach", {"address": address, "token": "any"})
        assert failed.value.code == -32011
        await editor.request("ide.attach", {"address": run.address, "token": run.token})
        assert (await editor.call("state.get"))["workspace"] == str(tmp_path)


def echo(message: str | bytes) -> str | bytes:
    """Send every message back."""
    return message


def null_result(message: str | bytes) -> str | bytes:
    """Answer every request with the result null."""
    return json.dumps({"jsonrpc": "2.0", "id": json.loads(message)["id"], "result": None})


def binary(_message: str | bytes) -> str | bytes:
    """Answer with bytes that are not UTF-8."""
    return b"\xff\xfe\x00"


def foreign_id(_message: str | bytes) -> str | bytes:
    """Answer with an id that calu never gives."""
    return json.dumps({"jsonrpc": "2.0", "id": "one", "result": {}})


Answer = Callable[[str | bytes], str | bytes]


@asynccontextmanager
async def foreign_websocket(answer: Answer, port: int = 0) -> AsyncGenerator[str]:
    """Run a WebSocket service on 127.0.0.1 that is no calu session.

    Args:
        answer: Its reply to each message.
        port: The port; 0 for a free one.

    Yields:
        Its address.
    """

    async def handle(connection: ServerConnection) -> None:
        async for message in connection:
            await connection.send(answer(message))

    async with serve(handle, "127.0.0.1", port) as server:
        yield f"ws://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"


@pytest.mark.parametrize("answer", [echo, null_result, binary, foreign_id])
async def test_a_websocket_service_that_is_no_session_is_an_error_and_the_bridge_goes_on(
    tmp_path: Path, store: CredentialStore, answer: Answer
):
    async with (
        foreign_websocket(answer) as address,
        served(tmp_path) as run,
        bridged(tmp_path, store) as editor,
    ):
        with pytest.raises(Failed) as failed:
            await editor.request("ide.attach", {"address": address, "token": "any"})
        assert failed.value.code == -32011
        assert "no calu session" in failed.value.message
        await editor.request("ide.attach", {"address": run.address, "token": run.token})
        assert (await editor.call("state.get"))["workspace"] == str(tmp_path)


async def test_a_reconnect_to_a_foreign_websocket_service_ends_as_lost(
    tmp_path: Path, store: CredentialStore
):
    async with bridged(tmp_path, store, reconnect_wait_s=0.5) as editor:
        async with served(tmp_path) as run:
            await editor.request("ide.attach", {"address": run.address, "token": run.token})
            await editor.wait_link("attached")
            port = int(run.address.rsplit(":", 1)[1])
        async with foreign_websocket(null_result, port):
            await editor.wait_link("lost")
        lost = [p for _, p in editor.notifications if p.get("state") == "lost"]
        assert [p["cause"] for p in lost] == ["unreachable"]
        assert "no calu session" in lost[0]["message"]


async def test_a_reconnect_to_an_address_without_a_websocket_ends_as_lost(
    tmp_path: Path, store: CredentialStore
):
    """The session ends, and another service answers at its address."""
    async with bridged(tmp_path, store, reconnect_wait_s=0.5) as editor:
        async with served(tmp_path) as run:
            await editor.request("ide.attach", {"address": run.address, "token": run.token})
            await editor.wait_link("attached")
            port = int(run.address.rsplit(":", 1)[1])
        listener = await anyio.create_tcp_listener(
            local_host="127.0.0.1", local_port=port, reuse_port=False
        )
        async with listener, anyio.create_task_group() as tg:
            tg.start_soon(listener.serve, not_a_session)
            await editor.wait_link("lost")
            tg.cancel_scope.cancel()
        lost = [p for name, p in editor.notifications if p.get("state") == "lost"]
        assert [p["cause"] for p in lost] == ["unreachable"]
        assert lost[0]["message"].startswith("connecting failed: ")
