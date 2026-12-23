"""`calu arc tail --follow` on the in-memory store."""

from collections.abc import Callable, Mapping
from typing import Any, cast

import anyio
import psycopg
import pytest

from calu.arc import cli
from calu.arc.memory import MemoryArcStore
from calu.db import Db

pytestmark = pytest.mark.anyio


class FakeNotifier:
    """Reports `LISTEN` as in force at once, then each message of the store it was given."""

    def __init__(self, conn: MemoryArcStore) -> None:
        """Take the store in the place of the listening connection."""
        self.store = conn
        self.listening: Callable[[], None] = lambda: None

    def on(self, channel: str, handler: Callable[[Mapping[str, Any]], None]) -> None:
        """Call `handler` for each new message."""
        self.store.on_message(lambda _channel, _message: handler({}))

    def on_listening(self, callback: Callable[[], None]) -> None:
        """Keep the callback for `run`."""
        self.listening = callback

    async def run(self) -> None:
        """Say that the subscription is in force."""
        self.listening()


@pytest.mark.parametrize(("lines", "shown"), [(0, []), (-1, []), (1, ["two"]), (2, ["one", "two"])])
async def test_follow_prints_the_asked_number_of_old_lines_and_every_new_one(
    monkeypatch: pytest.MonkeyPatch, lines: int, shown: list[str]
) -> None:
    store = MemoryArcStore()
    monkeypatch.setattr(cli, "DatabaseArcStore", lambda _db: store)
    monkeypatch.setattr(cli, "Notifier", FakeNotifier)
    kai = await store.join("#dev", "kai", by="cli:kai", user_name="kai", wake="off")
    await store.post(kai.id, "one")
    await store.post(kai.id, "two")

    printed: list[str] = []
    connection = cast(psycopg.AsyncConnection, store)
    async with anyio.create_task_group() as tg:
        tg.start_soon(cli.follow, cast(Db, None), connection, "#dev", lines, printed.append)
        await anyio.wait_all_tasks_blocked()
        assert [line.rsplit(" ", 1)[1] for line in printed] == shown
        await store.post(kai.id, "three")
        await anyio.wait_all_tasks_blocked()
        assert [line.rsplit(" ", 1)[1] for line in printed] == [*shown, "three"]
        tg.cancel_scope.cancel()


async def test_follow_on_an_empty_channel_prints_the_first_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = MemoryArcStore()
    monkeypatch.setattr(cli, "DatabaseArcStore", lambda _db: store)
    monkeypatch.setattr(cli, "Notifier", FakeNotifier)
    printed: list[str] = []
    connection = cast(psycopg.AsyncConnection, store)
    async with anyio.create_task_group() as tg:
        tg.start_soon(cli.follow, cast(Db, None), connection, "#dev", 0, printed.append)
        await anyio.wait_all_tasks_blocked()
        assert printed == []
        await store.join("#dev", "kai", by="cli:kai", user_name="kai", wake="off")
        await anyio.wait_all_tasks_blocked()
        assert len(printed) == 1 and "kai joined" in printed[0]
        tg.cancel_scope.cancel()
