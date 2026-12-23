"""The protocol client: connections that end early or never open, and the order of the events.

A session's answer above the client's frame limit made the client close the connection with
1009. The error said only "the connection closed before the response arrived", and the close
code the client kept (1006) hid the cause. The error now names it.
"""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from typing import Any

import anyio
import pytest
from websockets.asyncio.server import ServerConnection, serve
from websockets.http11 import Request, Response

from calu.ide.link import Endpoint, SessionLink
from calu.protocol import client as client_module

pytestmark = pytest.mark.anyio


async def test_an_answer_above_the_frame_limit_is_named_in_the_error(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(client_module, "MAX_FRAME_BYTES", 1000)

    async def answer_too_big(connection: ServerConnection) -> None:
        request = json.loads(await connection.recv())
        result = {"padding": "x" * 5000}
        await connection.send(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}))
        await connection.wait_closed()

    async def ignore(method: str, params: dict[str, Any]) -> None:
        """Take an event and do nothing with it."""

    async with serve(answer_too_big, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        with pytest.raises(ConnectionError) as raised:
            async with client_module.connect(f"ws://127.0.0.1:{port}", "token", "test", ignore):
                pass
    message = str(raised.value)
    assert message.startswith("the connection closed before the response arrived")
    assert "1009" in message and "message too big" in message


NO_SESSION = {
    "plain HTTP": b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok",
    "closes at once": b"",
    "another protocol": b"220 mail.example ESMTP\r\n",
    "redirects to a web page": b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:1/login\r\n\r\n",
    "redirects to itself": b"HTTP/1.1 302 Found\r\nLocation: /login\r\n\r\n",
}
"""What a listener that is no calu session sends before it closes the connection."""


@asynccontextmanager
async def not_a_session(answer: bytes, socket: Path | None = None) -> AsyncGenerator[str]:
    """Listen as a program that is no WebSocket server.

    Args:
        answer: What it sends to each connection before it closes it.
        socket: The Unix socket to listen on; None listens on a free TCP port.

    Yields:
        The address a client is given.
    """

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if answer:
            await reader.readuntil(b"\r\n\r\n")
        writer.write(answer)
        writer.close()

    if socket is None:
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        address = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    else:
        server = await asyncio.start_unix_server(handle, socket)
        address = f"unix:{socket}"
    async with server:
        yield address


@pytest.mark.parametrize("answer", NO_SESSION.values(), ids=NO_SESSION.keys())
@pytest.mark.parametrize("unix", [False, True], ids=["tcp", "unix"])
async def test_a_listener_that_is_no_session_is_a_connection_error(
    answer: bytes, unix: bool, tmp_path: Path
):
    """The callers catch `OSError`; the exceptions of websockets are none."""

    async def ignore(method: str, params: dict[str, Any]) -> None:
        """Take an event and do nothing with it."""

    async with not_a_session(answer, tmp_path / "s.sock" if unix else None) as address:
        with pytest.raises(ConnectionError, match="no calu session answered at") as raised:
            await client_module.snapshot(address, "", "test")
        assert address in str(raised.value)
        with pytest.raises(ConnectionError, match="no calu session answered at"):
            async with client_module.connect(address, "", "test", ignore):
                pass


@pytest.mark.parametrize("location", ["http://127.0.0.1:1/login", "ws://127.0.0.1:1/"])
async def test_a_socket_that_redirects_elsewhere_is_left_out_of_the_local_sessions(
    location: str, tmp_path: Path
):
    """websockets raises `InvalidURI` for the first and `ValueError` for the second."""
    socket = tmp_path / "s.sock"
    answer = f"HTTP/1.1 302 Found\r\nLocation: {location}\r\n\r\n".encode()
    async with not_a_session(answer, socket) as address:
        with pytest.raises(ConnectionError, match="no calu session answered at"):
            await client_module.snapshot(address, "", "test")
        assert await client_module.local_sessions([socket], "test") == []


@asynccontextmanager
async def scripted_session(
    replays: list[list[int]], live: list[list[int]], refuse: tuple[int, ...] = ()
) -> AsyncGenerator[str]:
    """Serve a session that sends live events directly after the answer to the subscription.

    Args:
        replays: For each subscription, the numbers of the events in its answer.
        live: For each subscription, the numbers of the events sent right after its answer.
            Every connection but the last is closed after them.
        refuse: The connection attempts, counted from 0, that get an HTTP error.

    Yields:
        The session's address.
    """
    attempts = 0
    served = 0

    def event(seq: int) -> dict[str, Any]:
        return {"method": "tool.use", "params": {"seq": seq}}

    def handshake(connection: ServerConnection, request: Request) -> Response | None:
        nonlocal attempts
        attempts += 1
        if attempts - 1 in refuse:
            return connection.respond(HTTPStatus.BAD_GATEWAY, "")
        return None

    async def handle(connection: ServerConnection) -> None:
        nonlocal served
        number, served = served, served + 1
        async for message in connection:
            request = json.loads(message)
            subscribing = request["method"] == "events.subscribe"
            result: dict[str, Any] = {}
            if subscribing:
                result = {"events": [event(n) for n in replays[number]], "complete": True}
            await connection.send(
                json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
            )
            if subscribing:
                for seq in live[number]:
                    await connection.send(json.dumps({"jsonrpc": "2.0", **event(seq)}))
            if number < len(replays) - 1 and request["method"] == "state.get":
                return

    async with serve(handle, "127.0.0.1", 0, process_request=handshake) as server:
        yield f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"


@pytest.mark.parametrize("pause_s", [None, 0.01], ids=["does not await", "awaits"])
async def test_live_events_after_the_subscription_come_after_the_replay(pause_s: float | None):
    got: list[int] = []
    done = anyio.Event()

    async def on_event(method: str, params: dict[str, Any]) -> None:
        if pause_s is not None:
            await anyio.sleep(pause_s)
        got.append(params["seq"])
        if params["seq"] == 5:
            done.set()

    async with (
        scripted_session([[1, 2, 3]], [[4, 5]]) as address,
        client_module.connect(address, "", "test", on_event) as client,
    ):
        assert got[:3] == [1, 2, 3], "the replay was delivered before the connection was yielded"
        with anyio.fail_after(5):
            await done.wait()
        assert got == [1, 2, 3, 4, 5]
        assert client.last_seq == 5


async def test_an_error_of_the_callback_during_the_replay_reaches_the_caller():
    async def on_event(method: str, params: dict[str, Any]) -> None:
        raise LookupError(f"event {params['seq']}")

    async with scripted_session([[1, 2]], [[3]]) as address:
        with pytest.raises(LookupError, match="event 1"):
            async with client_module.connect(address, "", "test", on_event):
                pass


async def test_the_editor_link_loses_no_event_when_it_connects_again():
    """The link drops an event whose number is not above the last one. The second connection
    is refused with an HTTP error, as a proxy does whose server restarts: the link tries again."""
    got: list[int] = []
    done = anyio.Event()

    async def notify(method: str, params: dict[str, Any]) -> None:
        if method == "session.event":
            got.append(params["params"]["seq"])
            if got[-1] == 7:
                done.set()

    async with scripted_session([[1, 2], [4, 5]], [[3], [6, 7]], refuse=(1,)) as address:
        link = SessionLink(Endpoint(address, ""), notify)
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(link.run)
            with anyio.fail_after(10):
                await link.started.wait()
                assert link.error is None
                link.release()
                await done.wait()
            link.stop()
    first = [event["params"]["seq"] for event in link.first["events"]]
    assert first + got == [1, 2, 3, 4, 5, 6, 7]
