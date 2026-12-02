"""The event bus: sequence numbers, fan-out to several clients, replay and overflow."""

from typing import Any

import anyio
import anyio.lowlevel
import pytest

from calu import bus as bus_module
from calu.bus import Bus
from calu.protocol.messages import (
    AssistantDelta,
    AssistantText,
    AssistantThinking,
    Log,
    SessionState,
)

pytestmark = pytest.mark.anyio


def log(message: str) -> Log:
    """Return a `log` event with `message`."""
    return Log(message=message)


async def test_events_are_numbered_from_one_and_kept_for_replay():
    bus = Bus()
    assert bus.last_seq == 0
    await bus.publish(log("one"))
    state = SessionState(state="idle")
    await bus.publish(state)
    assert state.seq == 2 and bus.last_seq == 2
    events, complete = bus.replay(0)
    assert complete and [e.method for e in events] == ["log", "session.state"]
    assert events[0].params["seq"] == 1
    events, complete = bus.replay(1)
    assert complete and [e.params["state"] for e in events] == ["idle"]
    assert bus.replay(2) == ([], True)


async def test_a_complete_text_removes_its_fragments_from_the_replay_buffer():
    """The streamed fragments of a text leave the buffer when its complete text arrives, so
    they do not push older events out. A subscribed client still received them. Fragments of
    the other kind or of another message stay."""
    bus = Bus()
    client = bus.subscribe()
    await bus.publish(Log(level="info", message="older"))
    for part in ("Hel", "lo"):
        await bus.publish(AssistantDelta(message_id="m1", text=part))
    await bus.publish(AssistantDelta(message_id="m1", text="hm", thinking=True))
    await bus.publish(AssistantDelta(message_id="m2", text="other"))
    await bus.publish(AssistantText(text="Hello", message_id="m1"))
    events, complete = bus.replay(0)
    kept = [(e.method, e.params.get("text"), e.params.get("thinking")) for e in events]
    assert complete
    assert kept == [
        ("log", None, None),
        ("assistant.delta", "hm", True),
        ("assistant.delta", "other", False),
        ("assistant.text", "Hello", None),
    ]
    await bus.publish(AssistantThinking(text="hmm", message_id="m1"))
    assert [e.method for e in bus.replay(0)[0]].count("assistant.delta") == 1
    client.close()
    received = [event async for event in client.events()]
    assert [e.method for e in received].count("assistant.delta") == 4


async def test_every_client_sees_every_event_in_order():
    bus = Bus()
    first, second = bus.subscribe(), bus.subscribe()
    assert bus.clients == 2
    await bus.publish(log("a"))
    await bus.publish(log("b"))
    first.close()
    second.close()
    assert [e.seq for e in [m async for m in first.events()]] == [1, 2]
    assert [str(getattr(e, "message", "")) for e in [m async for m in second.events()]] == [
        "a",
        "b",
    ]
    assert bus.clients == 0


async def test_a_subscription_waits_for_the_next_event():
    bus = Bus()
    client = bus.subscribe()
    received: list[int] = []

    async def read() -> None:
        """Collect the sequence numbers the client receives."""
        async for event in client.events():
            received.append(event.seq)

    async with anyio.create_task_group() as tg:
        tg.start_soon(read)
        await anyio.sleep(0.05)
        assert received == []
        await bus.publish(log("now"))
        with anyio.fail_after(2):
            while not received:
                await anyio.sleep(0.01)
        client.close()
    assert received == [1]


async def test_a_client_that_falls_behind_is_cut_off(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(bus_module, "CLIENT_QUEUE", 3)
    bus = Bus()
    client = bus.subscribe()
    for i in range(5):
        await bus.publish(log(str(i)))
    assert client.overflowed
    assert [e async for e in client.events()] == []
    # It receives nothing any more, so it must not count as an attached client either:
    # `calu run` keeps an otherwise finished run alive for as long as one is attached.
    assert bus.clients == 0
    assert bus.no_clients.is_set()
    assert bus.last_seq == 5  # publishing never fails because of a slow client


async def test_replay_reports_a_gap_in_the_buffer():
    bus = Bus(capacity=3)
    for i in range(5):
        await bus.publish(log(str(i)))
    events, complete = bus.replay(2)
    assert complete and [e.params["seq"] for e in events] == [3, 4, 5]
    events, complete = bus.replay(0)
    assert not complete and [e.params["seq"] for e in events] == [3, 4, 5]
    assert not bus.replay(1)[1]


async def test_the_bus_reports_when_the_last_client_detaches():
    bus = Bus()
    assert bus.no_clients.is_set()
    first, second = bus.subscribe(), bus.subscribe()
    assert not bus.no_clients.is_set()
    first.close()
    assert not bus.no_clients.is_set()  # one client is still attached
    second.close()
    assert bus.no_clients.is_set()


async def test_a_waiter_is_woken_even_when_a_client_joined_while_it_waited():
    """`calu run` awaits the event object it captured, which a later subscribe must not orphan.

    It ends a finished run when the last client detaches (`run._wait_for_clients`), and it awaits
    `bus.no_clients` -- the object as it was when the wait began. A second client joining after
    that must not leave the waiter behind, or the session process never exits.
    """
    bus = Bus()
    first = bus.subscribe()
    waiting = bus.no_clients  # captured, as the caller does
    woken = anyio.Event()

    async def wait() -> None:
        """Wait for the last client to leave, then report it."""
        await waiting.wait()
        woken.set()

    with anyio.fail_after(2):
        async with anyio.create_task_group() as tg:
            tg.start_soon(wait)
            await anyio.sleep(0.05)
            second = bus.subscribe()  # joins while the waiter waits
            first.close()
            assert not woken.is_set(), "one client is still attached"
            second.close()
            with anyio.fail_after(1):
                await woken.wait()


async def test_a_sequence_number_beyond_the_stream_is_not_called_complete():
    """A client of an earlier process asks with a number this one has never reached.

    Sequence numbers count from 1 per calu process, so a client that reached 500 before a
    restart asks for everything after 500 and the new process has nothing after it. Answering
    "complete, no events" would leave the client believing it is up to date while it has seen
    none of the new session.
    """
    bus = Bus()
    for i in range(3):
        await bus.publish(log(str(i)))

    # Up to date: nothing to send, and nothing missing.
    assert bus.replay(3) == ([], True)
    # Beyond the stream: the position cannot come from this process.
    events, complete = bus.replay(500)
    assert events == []
    assert not complete, "the client has seen nothing of this session and must resubscribe"


async def test_publish_waits_for_its_watchers_and_survives_their_errors():
    """The protocol server acts on a state the session reports before the session goes on."""
    bus = Bus()
    seen: list[int] = []

    async def failing(event: Any) -> None:
        raise LookupError("a watcher's own problem")

    async def recording(event: Any) -> None:
        await anyio.lowlevel.checkpoint()
        seen.append(event.seq)

    bus.watch(failing)
    bus.watch(recording)
    await bus.publish(Log(level="info", message="one"))
    assert seen == [1]


async def test_the_replay_buffer_keeps_the_images_of_the_newest_events_only(
    monkeypatch: pytest.MonkeyPatch,
):
    import base64

    from calu.protocol.messages import ChatImage, UserInput

    monkeypatch.setattr(bus_module, "REPLAY_IMAGE_EVENTS", 2)
    bus = Bus()
    client = bus.subscribe()
    image = ChatImage(media_type="image/png", data=base64.b64encode(b"png").decode())
    for i in range(4):
        await bus.publish(UserInput(text=f"message {i}", images=[image]))
        await bus.publish(log("no image"))
    events, _ = bus.replay(0)
    kept = [e.params for e in events if e.method == "user.input"]
    assert [p["text"] for p in kept] == [f"message {i}" for i in range(4)], "no event is lost"
    assert [len(p["images"]) for p in kept] == [0, 0, 1, 1]
    # A connected client got every event with its images.
    client.close()
    live = [e for e in [m async for m in client.events()] if isinstance(e, UserInput)]
    assert [len(e.images) for e in live] == [1, 1, 1, 1]


def _size(params: dict[str, Any], bus: Bus) -> int:
    """Return what one kept event counts against a replay's room: its JSON and a separator."""
    events, _ = bus.replay(0)
    record = next(e for e in events if e.params == params)
    return len(record.model_dump_json().encode()) + 1


async def test_a_replay_that_would_not_fit_in_one_message_keeps_the_newest_events():
    """A long session's replay once outgrew the client's frame limit and every attach failed."""
    bus = Bus()
    for i in range(10):
        await bus.publish(log(f"event {i:02}"))
    every, complete = bus.replay(0)
    assert len(every) == 10 and complete
    one = _size(every[-1].params, bus)
    events, complete = bus.replay(0, max_bytes=3 * one)
    assert [e.params["message"] for e in events] == ["event 07", "event 08", "event 09"]
    assert not complete, "a cut replay tells the client to load its view elsewhere"
    # A client that has already seen most of it gets the rest, complete ("event 07" is seq 8).
    events, complete = bus.replay(8, max_bytes=3 * one)
    assert [e.params["message"] for e in events] == ["event 08", "event 09"] and complete


async def test_the_default_room_keeps_a_replay_below_the_frame_limit():
    from calu.protocol.messages import MAX_FRAME_BYTES

    assert bus_module.REPLAY_MAX_BYTES < MAX_FRAME_BYTES


async def test_an_event_that_fits_only_without_its_images_is_replayed_without_them():
    import base64

    from calu.protocol.messages import ChatImage, UserInput

    bus = Bus()
    image = ChatImage(media_type="image/png", data=base64.b64encode(b"p" * 3000).decode())
    await bus.publish(log("before"))
    await bus.publish(UserInput(text="look", images=[image]))
    with_image, _ = bus.replay(0)
    events, complete = bus.replay(0, max_bytes=2000)
    assert [e.method for e in events] == ["log", "user.input"] and complete
    assert events[1].params["text"] == "look" and events[1].params["images"] == []
    # The kept record still has its image for a replay with room for it.
    assert bus.replay(0)[0][1].params["images"] == with_image[1].params["images"] != []
