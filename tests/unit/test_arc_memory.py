"""The in-memory ARC store.

It runs the scenarios every store must pass. It also tests what only this store has: the
callbacks that stand for PostgreSQL's notifications, and a clock a test can set.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest

from calu.arc.memory import MemoryArcStore
from calu.arc.store import ArcStore
from tests.unit.arc_store_cases import CASES

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.__name__)
async def test_the_memory_store_follows_the_rules_of_every_store(
    case: Callable[[ArcStore], Awaitable[None]],
) -> None:
    await case(MemoryArcStore())


async def test_callbacks_stand_for_the_two_notifications() -> None:
    store = MemoryArcStore()
    messages: list[tuple[int, int]] = []
    changes: list[str] = []
    store.on_message(lambda channel_id, message_id: messages.append((channel_id, message_id)))
    store.on_changed(lambda: changes.append("changed"))

    backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    assert len(messages) == 1 and len(changes) == 1  # the join event, the new member
    posted = await store.post(backend.id, "hello")
    assert messages[-1] == (backend.channel_id, posted.id)
    assert len(changes) == 1  # a line changes no membership
    await store.mark_read(backend.id, posted.id)
    assert len(changes) == 1  # nor does a moved cursor
    await store.set_wake("#dev", "backend", "off")
    assert len(changes) == 2


async def test_the_rate_and_pruning_go_by_the_stores_clock() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    store = MemoryArcStore(clock=lambda: now)
    backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    await store.join("#old", "backend", by="cli:kai", conversation="conv-a")
    await store.post(backend.id, "early")
    await store.archive("#old", by="cli:kai")

    now += timedelta(minutes=2)
    await store.post(backend.id, "late")
    assert await store.posted_within(backend.id, 60) == 1
    assert await store.posted_within(backend.id, 3600) == 2

    # Fifteen days later, with fourteen kept: everything written so far goes, and with it
    # the archived channel and its ended membership. The open channel and its member stay.
    now += timedelta(days=15)
    await store.post(backend.id, "today")
    assert await store.prune(14) == 4  # two joins and two lines
    assert [line.text for line in store.lines] == ["today"]
    assert [room.name for room in await store.channels(archived=True)] == ["#dev"]
    assert [m.channel for m in store.people] == ["#dev"]


async def test_pruning_tells_the_listeners_of_changes() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    store = MemoryArcStore(clock=lambda: now)
    await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    await store.part("#dev", "backend", by="cli:kai")
    changes: list[str] = []
    store.on_changed(lambda: changes.append("changed"))
    now += timedelta(days=15)
    await store.prune(14)
    assert store.people == [] and changes == ["changed"]
    await store.prune(14)  # the triggers of the tables also fire for a DELETE without rows
    assert changes == ["changed", "changed"]
