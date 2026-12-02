"""What the protocol client says when a connection ends before a response arrived.

A session's answer above the client's frame limit made the client close the connection with
1009; the error said only "the connection closed before the response arrived", and the close
code the client kept (1006) hid the cause. The error now names it.
"""

import json
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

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
