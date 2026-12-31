"""The relay between a browser and a session (`calu.web.app._relay`), with both sides played."""

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, cast

import anyio
import pytest

pytest.importorskip("starlette", reason="the web interface's packages are missing: uv sync")

from calu import herd
from calu.web import app as web_app

pytestmark = pytest.mark.anyio


async def test_a_new_event_does_not_overtake_the_events_held_for_the_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two events arrive before the snapshot, a third while the first of them is being sent."""
    received: list[str] = []
    third_sent = anyio.Event()
    deliver: list[Callable[[str, dict[str, Any]], Awaitable[None]]] = []

    class Session:
        """A session that replays two events before it answers `state.get`."""

        closed = anyio.Event()

        async def request(self, method: str) -> dict[str, Any]:
            assert method == "state.get"
            await deliver[0]("first", {})
            await deliver[0]("second", {})
            return {}

    @asynccontextmanager
    async def connect(*args: Any) -> AsyncGenerator[Session]:
        deliver.append(args[3])
        yield Session()

    async with anyio.create_task_group() as tasks:

        async def third() -> None:
            await deliver[0]("third", {})
            third_sent.set()

        class Browser:
            """A slow browser: the first event takes long enough for the third to arrive."""

            async def send_json(self, message: dict[str, Any]) -> None:
                name = message.get("method", message["type"])
                if name == "first":
                    tasks.start_soon(third)
                    await anyio.wait_all_tasks_blocked()
                received.append(name)

        async def commands(*_args: Any) -> bool:
            await third_sent.wait()
            return False

        monkeypatch.setattr(web_app, "connect", connect)
        monkeypatch.setattr(web_app, "_commands", commands)
        with anyio.fail_after(10):
            await web_app._relay(
                cast(Any, Browser()), cast(herd.SessionRow, None), "token", "ws://played"
            )
    assert received == ["snapshot", "first", "second", "third"]
