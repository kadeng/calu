"""What the live view says when it cannot reach a session, and when the session ends the
connection. Nothing is started: the session and the browser are stand-ins."""

import dataclasses
import socket
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import anyio
import pytest

pytest.importorskip("starlette")

from starlette.websockets import WebSocket

import calu.web.app as web_app
from calu.protocol.client import ProtocolClient
from calu.protocol.messages import (
    CLOSE_FELL_BEHIND,
    CLOSE_SERVER_TOKEN_REVOKED,
    CLOSE_TOKEN_REVOKED,
    ENDED_WITH_SESSION,
)
from calu.web.app import _unreachable_message
from tests.unit.test_endpoint import row


def test_a_session_of_another_host_names_the_port_to_forward() -> None:
    elsewhere = row("/srv/p", host="buildbox", address="ws://127.0.0.1:41235")
    message = _unreachable_message(elsewhere, ConnectionRefusedError(111, "refused"))
    assert "runs on buildbox, not on this machine" in message
    assert "ssh -N -L 41235:127.0.0.1:41235 buildbox" in message
    assert "Escalations page" in message


def test_a_session_of_this_host_that_does_not_answer_keeps_both_explanations() -> None:
    here = row("/srv/p", host=socket.gethostname(), address="ws://127.0.0.1:41235")
    message = _unreachable_message(here, ConnectionRefusedError(111, "refused"))
    assert "the session's process is gone" in message
    gone = dataclasses.replace(here, silent_for_s=10_000)
    assert "nothing live to reach" in _unreachable_message(gone, OSError("x"))


async def closed_message(monkeypatch: pytest.MonkeyPatch, code: int | None, reason: str) -> str:
    """Run the live view's relay against a session that closes the connection at once.

    Args:
        monkeypatch: Replaces the connection to the session for the test.
        code: The close code of the session's side, or None for a connection that broke.
        reason: The close reason, "" for none.

    Returns:
        The text of the "closed" message the browser gets.
    """
    session = SimpleNamespace(closed=anyio.Event(), close_code=code, close_reason=reason)
    session.describe_close = lambda: ProtocolClient.describe_close(cast(ProtocolClient, session))
    session.closed.set()

    async def request(_method: str) -> dict[str, Any]:
        """Answer `state.get` with an empty snapshot."""
        return {}

    session.request = request

    @asynccontextmanager
    async def connect(*_args: object) -> AsyncGenerator[SimpleNamespace]:
        """Stand for `calu.protocol.client.connect`."""
        yield session

    sent: list[dict[str, Any]] = []

    async def send_json(message: dict[str, Any]) -> None:
        """Keep what the browser gets."""
        sent.append(message)

    monkeypatch.setattr(web_app, "connect", connect)
    browser = SimpleNamespace(send_json=send_json, receive_json=anyio.sleep_forever)
    with anyio.fail_after(5):
        await web_app._relay(
            cast(WebSocket, browser), row("/srv/p", address="ws://127.0.0.1:1"), "token"
        )
    assert [message["type"] for message in sent] == ["snapshot", "closed"]
    return str(sent[-1]["message"])


PROCESS_GONE = "its process ended or was restarted"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (CLOSE_TOKEN_REVOKED, "the client token was revoked"),
        (CLOSE_FELL_BEHIND, "fell too far behind; connect again"),
    ],
)
async def test_a_session_that_still_runs_is_not_called_ended(
    monkeypatch: pytest.MonkeyPatch, code: int, reason: str
) -> None:
    """A revoked token and a browser that read too slowly end the connection, not the
    session. The live view gives the session's reason and says that a reload connects again."""
    message = await closed_message(monkeypatch, code, reason)
    assert f"the session closed the connection: {reason}." in message
    assert "may still run" in message and "reload the page" in message
    assert PROCESS_GONE not in message


@pytest.mark.anyio
async def test_a_token_that_ended_with_its_session_does_not_say_that_it_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same close code as a revoked token has, for a session that has ended."""
    message = await closed_message(monkeypatch, CLOSE_TOKEN_REVOKED, ENDED_WITH_SESSION)
    assert ENDED_WITH_SESSION in message
    assert "may still run" not in message and PROCESS_GONE not in message


@pytest.mark.anyio
async def test_other_closes_of_the_live_view_keep_their_reasons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connection that broke means the process is gone; a relay names itself."""
    assert PROCESS_GONE in await closed_message(monkeypatch, None, "")
    relay = await closed_message(monkeypatch, CLOSE_SERVER_TOKEN_REVOKED, "revoked")
    assert "the relay of the `calu serve` closed the connection: revoked." in relay
    assert PROCESS_GONE not in relay
