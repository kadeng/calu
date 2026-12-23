"""What every `calu.arc.store.ArcStore` must do, as scenarios that take a store.

`tests/unit/test_arc_memory.py` runs them on the in-memory twin and
`tests/db/test_arc_store.py` on PostgreSQL, so the two stores are held to the same rules.
A scenario only calls the store and asserts; it reads and prints nothing else.
"""

from collections.abc import Awaitable, Callable

import pytest

from calu.arc.model import ArcError
from calu.arc.store import ArcStore, copy_for_fork, ensure_person


async def join_creates_a_channel_and_gives_no_history(store: ArcStore) -> None:
    """The first join opens the channel; a later member reads nothing from before its join."""
    kai = await store.join("calu-dev", "kai", by="cli:kai", user_name="kai", wake="off")
    await store.post(kai.id, "anybody here?")
    backend = await store.join("#Calu-Dev", "backend", by="cli:kai", conversation="conv-a")
    assert backend.channel == "#calu-dev" and backend.kind == "agent" and backend.wake == "mention"
    assert [room.name for room in await store.channels()] == ["#calu-dev"]
    assert [m.nick for m in await store.members("calu-dev")] == ["kai", "backend"]
    assert await store.unread(backend, 20) == ([], 0)

    lines = [m.line() for m in await store.tail("calu-dev")]
    assert lines == ["* kai joined", "<kai> anybody here?", "* backend joined"]
    assert [m.sender for m in await store.tail("calu-dev")] == ["user", "user", "agent"]


async def a_member_reads_the_others_messages_once(store: ArcStore) -> None:
    """`unread` leaves out the member's own lines, and `mark_read` moves its cursor."""
    backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    frontend = await store.join("#dev", "frontend", by="cli:kai", conversation="conv-b")
    await store.post(backend.id, "I have pushed to main")
    await store.post(frontend.id, "pulling now")
    await store.post(backend.id, "is in a meeting", kind="me")

    messages, older = await store.unread(frontend, 20)
    assert older == 0
    assert [m.line() for m in messages] == [
        "<backend> I have pushed to main",
        "* backend is in a meeting",
    ]
    await store.mark_read(frontend.id, messages[-1].id)
    await store.mark_read(frontend.id, 1)  # a smaller id moves nothing back
    (again,) = [m for m in await store.members("#dev") if m.nick == "frontend"]
    assert again.read_through == messages[-1].id
    assert await store.unread(again, 20) == ([], 0)

    # The other member has frontend's join and one line to read. A small limit keeps the
    # newest and counts the rest.
    (first,) = [m for m in await store.members("#dev") if m.nick == "backend"]
    kept, older = await store.unread(first, 1)
    assert [m.line() for m in kept] == ["<frontend> pulling now"] and older == 1


async def names_nicks_and_texts_are_checked(store: ArcStore) -> None:
    """A bad name, a taken nick, a second membership and a bad text are refused."""
    backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    with pytest.raises(ArcError, match="no channel name"):
        await store.join("#has space", "x", by="cli:kai", conversation="conv-b")
    with pytest.raises(ArcError, match="no nick"):
        await store.join("#dev", "Bad Nick!", by="cli:kai", conversation="conv-b")
    with pytest.raises(ArcError, match="taken"):
        await store.join("#dev", "backend", by="cli:kai", conversation="conv-b")
    with pytest.raises(ArcError, match="already"):
        await store.join("#dev", "again", by="cli:kai", conversation="conv-a")
    with pytest.raises(ValueError, match="exactly one"):
        await store.join("#dev", "nobody", by="cli:kai")
    for text, why in (
        ("", "empty"),
        ("one\ntwo", "one line"),
        ("see ```code```", "no code"),
        ("x" * 401, "at most 400"),
        ("bell\x07", "control"),
    ):
        with pytest.raises(ArcError, match=why):
            await store.post(backend.id, text)
    assert len((await store.post(backend.id, "x" * 401, max_chars=1000)).text) == 401
    with pytest.raises(ArcError, match="at most 1000"):
        await store.post(backend.id, "x" * 1001, max_chars=5000)
    # Nothing of the refused attempts is in the channel.
    assert [m.nick for m in await store.members("#dev")] == ["backend"]
    assert len(await store.tail("#dev")) == 2


async def a_conversation_is_limited_to_some_channels(store: ArcStore) -> None:
    """`max_channels` bounds a conversation's memberships; a channel it left is free again."""
    await store.join("#one", "a", by="cli:kai", conversation="conv-a", max_channels=2)
    await store.join("#two", "a", by="cli:kai", conversation="conv-a", max_channels=2)
    with pytest.raises(ArcError, match="2 is the most"):
        await store.join("#three", "a", by="cli:kai", conversation="conv-a", max_channels=2)
    assert await store.channel("#three") is None  # the refused join created nothing
    await store.part("#one", "a", by="cli:kai")
    await store.join("#three", "a", by="cli:kai", conversation="conv-a", max_channels=2)
    assert [m.channel for m in await store.memberships("conv-a")] == ["#three", "#two"]


async def part_kick_rename_wake_and_topic(store: ArcStore) -> None:
    """The managing actions change the membership and leave their events in the channel."""
    await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    await store.join("#dev", "frontend", by="cli:kai", conversation="conv-b")

    renamed = await store.rename("#dev", "backend", "api")
    assert renamed.nick == "api" and renamed.conversation == "conv-a"
    with pytest.raises(ArcError, match="taken"):
        await store.rename("#dev", "api", "frontend")
    with pytest.raises(ArcError, match="nobody"):
        await store.rename("#dev", "backend", "other")

    assert (await store.set_wake("#dev", "api", "all")).wake == "all"
    with pytest.raises(ArcError, match="there is no channel"):
        await store.set_wake("#nowhere", "api", "off")

    room = await store.set_topic("#dev", "  release 0.2 this week ", nick="kai")
    assert room.topic == "release 0.2 this week"
    assert (await store.set_topic("#dev", "", nick="kai")).topic == ""
    with pytest.raises(ArcError, match="at most 300"):
        await store.set_topic("#dev", "t" * 301, nick="kai")

    gone = await store.part("#dev", "frontend", by="cli:kai", kicked_by="kai")
    assert gone.left_at is not None
    with pytest.raises(ArcError, match="nobody"):
        await store.part("#dev", "frontend", by="cli:kai")
    with pytest.raises(ArcError, match="left"):
        await store.post(gone.id, "still here")
    assert [m.nick for m in await store.members("#dev")] == ["api"]
    assert await store.memberships("conv-b") == []

    assert [m.line() for m in await store.tail("#dev")] == [
        "* backend joined",
        "* frontend joined",
        "* backend is now known as api",
        "* kai set the topic: release 0.2 this week",
        "* kai cleared the topic",
        "* frontend was kicked by kai",
    ]
    assert [m.kind for m in await store.tail("#dev", after=0)][2:] == [
        "nick",
        "topic",
        "topic",
        "part",
    ]
    assert [m.line() for m in await store.tail("#dev", limit=1)] == ["* frontend was kicked by kai"]


async def a_fork_joins_the_channels_of_its_origin(store: ArcStore) -> None:
    """A fork gets every channel of its origin under a numbered nick and the same `wake`."""
    await store.join("#dev", "backend", by="cli:kai", conversation="conv-a", wake="all")
    await store.join("#ops", "backend", by="cli:kai", conversation="conv-a", wake="off")
    await store.join("#dev", "backend-2", by="cli:kai", conversation="conv-x")

    pairs = await copy_for_fork(store, "conv-a", "conv-fork")
    assert [(old.channel, old.nick, new.nick, new.wake) for old, new in pairs] == [
        ("#dev", "backend", "backend-3", "all"),
        ("#ops", "backend", "backend-2", "off"),
    ]
    assert all(new.joined_by == "fork:conv-a" for _, new in pairs)
    assert (await store.tail("#ops"))[-1].line() == "* backend-2 joined (a fork of backend)"
    assert [m.channel for m in await store.memberships("conv-a")] == ["#dev", "#ops"]
    assert await copy_for_fork(store, "conv-a", "conv-fork") == []  # a second call adds nothing


async def a_person_who_writes_is_a_member(store: ArcStore) -> None:
    """`ensure_person` joins a person in once, under a nick made from the name."""
    await store.join("#dev", "kai", by="cli:kai", conversation="conv-a")
    me = await ensure_person(store, "#dev", "Kai", by="cli:Kai")
    assert (me.nick, me.kind, me.wake, me.user_name) == ("kai-2", "user", "off", "Kai")
    assert (await ensure_person(store, "#dev", "Kai", by="cli:Kai")).id == me.id
    assert [m.channel for m in await store.person_memberships("Kai")] == ["#dev"]
    assert await store.person_memberships("somebody-else") == []


async def archive_ends_the_memberships_and_a_join_reopens(store: ArcStore) -> None:
    """An archived channel is not listed and takes no message; the next join opens it."""
    backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    room = await store.archive("#dev", by="cli:kai")
    assert room.archived_at is not None
    assert await store.channels() == []
    assert [r.name for r in await store.channels(archived=True)] == ["#dev"]
    assert await store.members("#dev") == [] and await store.memberships("conv-a") == []
    with pytest.raises(ArcError):
        await store.post(backend.id, "hello?")
    with pytest.raises(ArcError, match="archived already"):
        await store.archive("#dev", by="cli:kai")
    with pytest.raises(ArcError, match="archived"):
        await store.set_topic("#dev", "new", nick="kai")
    with pytest.raises(ArcError, match="there is no channel"):
        await store.archive("#never", by="cli:kai")

    await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    (open_again,) = await store.channels()
    assert open_again.name == "#dev" and open_again.archived_at is None


async def the_rate_counts_a_members_own_lines(store: ArcStore) -> None:
    """`posted_within` counts `say`, `me` and `msg` of one member, not events, not the others'."""
    backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    frontend = await store.join("#dev", "frontend", by="cli:kai", conversation="conv-b")
    await store.post(backend.id, "one")
    await store.post(backend.id, "waves", kind="me")
    await store.post(backend.id, "just for you", to_nick="frontend")
    await store.post(frontend.id, "two")
    assert await store.posted_within(backend.id, 60) == 3
    assert await store.posted_within(frontend.id, 60) == 1
    assert await store.posted_within(backend.id, 0) == 0


async def a_direct_message_reaches_its_recipient_only(store: ArcStore) -> None:
    """A `msg` is unread for its recipient only, and `tail` shows it to its two members."""
    backend = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    frontend = await store.join("#dev", "frontend", by="cli:kai", conversation="conv-b")
    other = await store.join("#dev", "other", by="cli:kai", conversation="conv-c")
    sent = await store.post(backend.id, "rebase first", to_nick="@Frontend")
    assert (sent.kind, sent.to_member_id, sent.to_nick) == ("msg", frontend.id, "frontend")
    assert sent.line() == "<backend → frontend> rebase first"

    # frontend also has other's join to read; the direct message is among its unread.
    (got,) = [m for m in (await store.unread(frontend, 20))[0] if m.kind == "msg"]
    assert got.id == sent.id and got.to_nick == "frontend"
    assert sent.id not in [m.id for m in (await store.unread(other, 20))[0]]

    assert sent.id in [m.id for m in await store.tail("#dev", viewer=backend.id)]
    assert sent.id in [m.id for m in await store.tail("#dev", viewer=frontend.id)]
    assert sent.id not in [m.id for m in await store.tail("#dev", viewer=other.id)]
    assert sent.id not in [m.id for m in await store.tail("#dev")]

    with pytest.raises(ArcError, match="not to yourself"):
        await store.post(backend.id, "hello me", to_nick="backend")
    with pytest.raises(ArcError, match="nobody"):
        await store.post(backend.id, "hello?", to_nick="nobody")


async def a_member_carries_the_information_attached_to_it(store: ArcStore) -> None:
    """`set_extra` replaces a member's object; `members` and `memberships` return it."""
    await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    changed = await store.set_extra("#dev", "backend", {"task": "auth refactor", "pr": 12})
    assert changed.extra == {"task": "auth refactor", "pr": 12}
    (member,) = await store.memberships("conv-a")
    assert member.extra == {"task": "auth refactor", "pr": 12}
    assert (await store.set_extra("#dev", "backend", {})).extra == {}
    with pytest.raises(ArcError, match="nobody"):
        await store.set_extra("#dev", "nobody", {"a": 1})


async def ended_memberships_are_listed_only_when_asked_for(store: ArcStore) -> None:
    """`memberships(ended=True)` adds the memberships that a part or an archive ended."""
    first = await store.join("#dev", "backend", by="cli:kai", conversation="conv-a")
    await store.join("#dev", "frontend", by="cli:kai", conversation="conv-b")
    await store.part("#dev", "backend", by="cli:kai")
    second = await store.join("#dev", "api", by="cli:kai", conversation="conv-a")
    closed = await store.join("#closed", "backend", by="cli:kai", conversation="conv-a")
    await store.archive("#closed", by="cli:kai")

    assert [m.id for m in await store.memberships("conv-a")] == [second.id]
    ever = await store.memberships("conv-a", ended=True)
    assert [m.id for m in ever] == [closed.id, first.id, second.id]
    assert [m.left_at is None for m in ever] == [False, False, True]
    assert await store.memberships("conv-x", ended=True) == []


CASES: tuple[Callable[[ArcStore], Awaitable[None]], ...] = (
    join_creates_a_channel_and_gives_no_history,
    a_member_reads_the_others_messages_once,
    names_nicks_and_texts_are_checked,
    a_conversation_is_limited_to_some_channels,
    part_kick_rename_wake_and_topic,
    a_fork_joins_the_channels_of_its_origin,
    a_person_who_writes_is_a_member,
    archive_ends_the_memberships_and_a_join_reopens,
    the_rate_counts_a_members_own_lines,
    a_direct_message_reaches_its_recipient_only,
    a_member_carries_the_information_attached_to_it,
    ended_memberships_are_listed_only_when_asked_for,
)
"""Every scenario. Each one takes an empty store."""
