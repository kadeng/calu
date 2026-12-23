"""ARC's channels, members and messages in calu's database (migration 0010).

Every participant of ARC reads and writes through `ArcStore`: the sessions' links, the
command line and the clients. `DatabaseArcStore` is the store on PostgreSQL;
`calu.arc.memory.MemoryArcStore` is its twin without a database, for unit tests.

A write that adds a message locks the channel's row first. The messages of one channel are
therefore committed in the order of their ids, and a reader that remembers the last id it
saw (`Member.read_through`) misses none.

PostgreSQL announces each new message as `arc_message` and each change of channels and
memberships as `arc_changed` (`calu.db.notify`). Both are hints: a listener reads the rows.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

import psycopg
from psycopg.types.json import Jsonb

from calu.arc.model import (
    DEFAULT_WAKE,
    MAX_CHARS_DEFAULT,
    ArcError,
    Channel,
    Member,
    MemberKind,
    Message,
    MessageKind,
    Wake,
    channel_name,
    free_nick,
    message_text,
    nick_from,
    nick_name,
    topic_text,
)
from calu.db import Db

JOINED = "joined"
"""The text of a join event; a note may follow it, e.g. "joined (a fork of backend)"."""

LEFT = "left"
"""The text of a part event when the member was taken out without a kick."""


def kicked_text(by: str) -> str:
    """Give the text of the part event of a kicked member.

    Args:
        by: The nick of the person who kicked.

    Returns:
        "was kicked by <by>".
    """
    return f"was kicked by {by}"


def topic_event(topic: str) -> str:
    """Give the text of the event that records a new topic.

    Args:
        topic: The new topic, "" if it was cleared.

    Returns:
        "set the topic: <topic>", or "cleared the topic".
    """
    return f"set the topic: {topic}" if topic else "cleared the topic"


def renamed_text(new: str) -> str:
    """Give the text of the event that records a member's new nick.

    Args:
        new: The new nick.

    Returns:
        "is now known as <new>".
    """
    return f"is now known as {new}"


class ArcStore(Protocol):
    """What ARC stores and reads: channels, memberships and messages.

    A channel is named with or without its "#" (`calu.arc.model.channel_name`). A `by`
    argument names who did it, for the record: `cli:<user>`, `client:<name>`, `web:<user>`
    or `fork:<conversation>`. Every method that the database cannot serve raises its error
    (`psycopg.Error` for `DatabaseArcStore`).
    """

    async def channels(self, archived: bool = False) -> list[Channel]:
        """List the channels by name.

        Args:
            archived: True to include the archived channels.

        Returns:
            The channels, ordered by name.
        """
        ...

    async def channel(self, name: str) -> Channel | None:
        """Read one channel.

        Args:
            name: The channel's name.

        Returns:
            The channel, archived or not; None if there is none of that name.

        Raises:
            ArcError: If `name` is no channel name.
        """
        ...

    async def members(self, channel: str) -> list[Member]:
        """List the members of a channel that have not left, in the order they joined.

        Args:
            channel: The channel's name.

        Returns:
            The members; empty for a channel that does not exist.

        Raises:
            ArcError: If `channel` is no channel name.
        """
        ...

    async def memberships(self, conversation: str, ended: bool = False) -> list[Member]:
        """List the channels a conversation is in.

        Args:
            conversation: Claude's session id.
            ended: True to include the memberships that have ended (`Member.left_at`). A
                conversation that left a channel and joined it again has one per join.

        Returns:
            The conversation's open memberships, with `ended` also the ended ones, ordered
            by channel name, and within a channel in the order they began.
        """
        ...

    async def person_memberships(self, user_name: str) -> list[Member]:
        """List the channels a person is in.

        Args:
            user_name: The person's name.

        Returns:
            The person's open memberships, ordered by channel name.
        """
        ...

    async def join(
        self,
        channel: str,
        nick: str,
        *,
        by: str,
        conversation: str | None = None,
        user_name: str | None = None,
        wake: Wake = DEFAULT_WAKE,
        max_channels: int | None = None,
        note: str = "",
    ) -> Member:
        """Join a conversation or a person into a channel.

        A channel that does not exist is created; an archived one is opened again. The
        channel records a `join` event. The new member has read everything up to that
        event: a member gets no history at its join.

        Args:
            channel: The channel's name.
            nick: The member's nick in the channel.
            by: Who joins it in.
            conversation: Claude's session id, for an agent.
            user_name: The person's name, for a person. Exactly one of the two is given.
            wake: When the channel may start a turn in the member's idle session.
            max_channels: For an agent: the most channels its conversation may be in, or
                None for no limit.
            note: Added to the event's text in parentheses, e.g. "a fork of backend".

        Returns:
            The new member.

        Raises:
            ArcError: If the name or the nick is not valid, the nick is taken, the
                conversation or the person is in the channel already, or the conversation
                is in `max_channels` channels.
            ValueError: If not exactly one of `conversation` and `user_name` is given.
        """
        ...

    async def part(
        self, channel: str, nick: str, *, by: str, kicked_by: str | None = None
    ) -> Member:
        """Take a member out of a channel. The channel records a `part` event.

        Args:
            channel: The channel's name.
            nick: The member's nick.
            by: Who takes it out.
            kicked_by: The nick of the person who kicked the member, for the event's text;
                None when the member simply leaves.

        Returns:
            The member as it was, with the time it left.

        Raises:
            ArcError: If the channel does not exist or has no member of that nick.
        """
        ...

    async def rename(self, channel: str, nick: str, new: str) -> Member:
        """Give a member another nick. The channel records a `nick` event under the old one.

        Args:
            channel: The channel's name.
            nick: The member's nick now.
            new: The new nick.

        Returns:
            The member with its new nick.

        Raises:
            ArcError: If the channel does not exist, has no member of that nick, or `new`
                is not valid or is taken.
        """
        ...

    async def set_wake(self, channel: str, nick: str, wake: Wake) -> Member:
        """Change when a channel may start a turn in a member's idle session.

        Args:
            channel: The channel's name.
            nick: The member's nick.
            wake: The new value.

        Returns:
            The member with the new value.

        Raises:
            ArcError: If the channel does not exist or has no member of that nick.
        """
        ...

    async def set_extra(self, channel: str, nick: str, extra: dict[str, Any]) -> Member:
        """Replace the information attached to a member (`/info set`).

        Args:
            channel: The channel's name.
            nick: The member's nick.
            extra: A JSON object (`calu.arc.model.extra_json` checked it).

        Returns:
            The member with the new information.

        Raises:
            ArcError: If the channel does not exist or has no member of that nick.
        """
        ...

    async def set_topic(self, channel: str, topic: str, *, nick: str) -> Channel:
        """Set or clear a channel's topic. The channel records a `topic` event.

        Only people set topics, so the event's sender is a person.

        Args:
            channel: The channel's name.
            topic: The new topic; "" clears it.
            nick: The nick of the person who sets it; it need not be a member.

        Returns:
            The channel with the new topic.

        Raises:
            ArcError: If the channel does not exist or is archived, or the topic or the
                nick is not valid.
        """
        ...

    async def post(
        self,
        member_id: int,
        text: str,
        kind: MessageKind = "say",
        max_chars: int = MAX_CHARS_DEFAULT,
        to_nick: str | None = None,
    ) -> Message:
        """Store a line a member wrote.

        Args:
            member_id: The member's id.
            text: The line (`calu.arc.model.message_text`).
            kind: "say", or "me" for a line in the third person; ignored with `to_nick`.
            max_chars: The longest line allowed.
            to_nick: The nick of the recipient of a direct message (kind "msg"), a member of
                the same channel other than the sender; None for a line to the channel.

        Returns:
            The stored message.

        Raises:
            ArcError: If the text is refused, the member has left or its channel is
                archived, or the recipient is no other member of the channel.
        """
        ...

    async def unread(self, member: Member, limit: int) -> tuple[list[Message], int]:
        """Read what a member has not been given yet: the messages after its `read_through`.

        The member's own messages are left out, and so are direct messages to other
        members. Nothing is marked as read (`mark_read`).

        Args:
            member: The member.
            limit: The most messages to return.

        Returns:
            The newest `limit` unread messages, oldest first, and how many older unread
            ones were left out.
        """
        ...

    async def mark_read(self, member_id: int, through: int) -> None:
        """Record that a member was given every message up to an id.

        Args:
            member_id: The member's id.
            through: The id of the last delivered message. A smaller value than the stored
                one changes nothing.
        """
        ...

    async def tail(
        self, channel: str, limit: int = 50, after: int = 0, viewer: int | None = None
    ) -> list[Message]:
        """Read the newest messages of a channel.

        Args:
            channel: The channel's name.
            limit: The most messages to return.
            after: Only messages with a larger id.
            viewer: The member who reads. A direct message is included only if the viewer
                sent or received it; None leaves every direct message out.

        Returns:
            The newest `limit` of them, oldest first; empty for a channel that does not
            exist.

        Raises:
            ArcError: If `channel` is no channel name.
        """
        ...

    async def posted_within(self, member_id: int, seconds: float) -> int:
        """Count the lines a member posted lately, for the rate limit.

        Args:
            member_id: The member's id.
            seconds: How far back to count.

        Returns:
            The number of its `say`, `me` and `msg` messages of the last `seconds` seconds.
        """
        ...

    async def archive(self, channel: str, *, by: str) -> Channel:
        """Archive a channel: every member leaves, and the channel is no longer listed.

        Its messages stay until they are pruned. A later join opens it again.

        Args:
            channel: The channel's name.
            by: Who archives it.

        Returns:
            The archived channel.

        Raises:
            ArcError: If the channel does not exist or is archived already.
        """
        ...

    async def prune(self, keep_days: int) -> int:
        """Remove what is older than the time messages are kept.

        Removes the messages older than `keep_days` days, the memberships that ended
        before then, and the channels that were archived before then and hold no message.

        Args:
            keep_days: How many days messages are kept.

        Returns:
            The number of messages removed.
        """
        ...


async def copy_for_fork(
    store: ArcStore, origin: str, conversation: str
) -> list[tuple[Member, Member]]:
    """Join a forked conversation into every channel of the conversation it forks from.

    The fork gets the same `wake`. Two members cannot share a nick, so its nick is the
    origin's with "-2", "-3", ... (`calu.arc.model.free_nick`). The join event says "(a fork
    of <nick>)". The origin stays a member. A channel the fork is in already is left alone,
    so a second call adds nothing.

    Args:
        store: The store.
        origin: Claude's session id of the conversation that was forked.
        conversation: Claude's session id of the fork.

    Returns:
        A pair (the origin's member, the fork's new member) per channel joined.
    """
    joined: list[tuple[Member, Member]] = []
    for member in await store.memberships(origin):
        present = await store.members(member.channel)
        if any(other.conversation == conversation for other in present):
            continue
        nick = free_nick(member.nick, {other.nick for other in present})
        new = await store.join(
            member.channel,
            nick,
            by=f"fork:{origin}",
            conversation=conversation,
            wake=member.wake,
            note=f"a fork of {member.nick}",
        )
        joined.append((member, new))
    return joined


async def ensure_person(store: ArcStore, channel: str, user_name: str, *, by: str) -> Member:
    """Return a person's membership of a channel, joining the person in if there is none.

    A person who writes to a channel is a member of it, as on IRC. The nick of a new
    membership is made from the person's name (`calu.arc.model.nick_from`), with a number
    if another member has it. Joining the person in opens an archived channel again, so a
    write to an archived channel reopens it.

    Args:
        store: The store.
        channel: The channel's name.
        user_name: The person's name.
        by: Who joins the person in, if that is needed.

    Returns:
        The person's open membership of the channel.

    Raises:
        ArcError: If `channel` is no channel name.
    """
    present = await store.members(channel)
    for member in present:
        if member.user_name == user_name:
            return member
    nick = free_nick(nick_from(user_name, "user"), {member.nick for member in present})
    return await store.join(channel, nick, by=by, user_name=user_name, wake="off")


_CHANNEL = (
    "SELECT c.id, c.name, c.topic, c.created_at, c.created_by, c.archived_at FROM arc_channels c"
)
_MEMBER = (
    "SELECT m.id, m.channel_id, c.name, m.nick, m.kind, m.conversation, m.user_name, m.wake,"
    " m.read_through, m.joined_at, m.joined_by, m.left_at, m.extra"
    " FROM arc_members m JOIN arc_channels c ON c.id = m.channel_id"
)
_MESSAGE = (
    "SELECT g.id, g.channel_id, c.name, g.member_id, g.nick, g.sender, g.kind, g.text,"
    " g.created_at, g.to_member_id, coalesce(r.nick, '')"
    " FROM arc_messages g JOIN arc_channels c ON c.id = g.channel_id"
    " LEFT JOIN arc_members r ON r.id = g.to_member_id"
)

_VISIBLE = " AND (g.to_member_id IS NULL OR g.member_id = %s OR g.to_member_id = %s)"
"""The condition that keeps a direct message only for its sender and recipient; its two
parameters are the viewer's member id."""


def _channel(row: Sequence[Any]) -> Channel:
    """Build a channel from a row of `_CHANNEL`.

    Args:
        row: The row.

    Returns:
        The channel.
    """
    return Channel(
        id=row[0],
        name=row[1],
        topic=row[2],
        created_at=row[3],
        created_by=row[4],
        archived_at=row[5],
    )


def _member(row: Sequence[Any]) -> Member:
    """Build a member from a row of `_MEMBER`.

    Args:
        row: The row.

    Returns:
        The member.
    """
    return Member(
        id=row[0],
        channel_id=row[1],
        channel=row[2],
        nick=row[3],
        kind=row[4],
        conversation=row[5],
        user_name=row[6],
        wake=row[7],
        read_through=row[8],
        joined_at=row[9],
        joined_by=row[10],
        left_at=row[11],
        extra=dict(row[12] or {}),
    )


def _message(row: Sequence[Any]) -> Message:
    """Build a message from a row of `_MESSAGE`.

    Args:
        row: The row.

    Returns:
        The message.
    """
    return Message(
        id=row[0],
        channel_id=row[1],
        channel=row[2],
        member_id=row[3],
        nick=row[4],
        sender=row[5],
        kind=row[6],
        text=row[7],
        created_at=row[8],
        to_member_id=row[9],
        to_nick=row[10],
    )


async def _locked_channel(conn: psycopg.AsyncConnection, name: str) -> Channel:
    """Read a channel inside a transaction and lock its row until the transaction ends.

    Args:
        conn: The connection, inside a transaction.
        name: The channel's name in its stored form.

    Returns:
        The channel.

    Raises:
        ArcError: If there is no channel of that name.
    """
    cur = await conn.execute((_CHANNEL + " WHERE c.name = %s FOR UPDATE").encode(), (name,))
    row = await cur.fetchone()
    if row is None:
        raise ArcError(f"there is no channel {name}")
    return _channel(row)


async def _open_member(conn: psycopg.AsyncConnection, channel: Channel, nick: str) -> Member:
    """Read the member of a channel that has a nick and has not left.

    Args:
        conn: The connection.
        channel: The channel.
        nick: The nick in its stored form.

    Returns:
        The member.

    Raises:
        ArcError: If no member of the channel has that nick.
    """
    cur = await conn.execute(
        (_MEMBER + " WHERE m.channel_id = %s AND m.nick = %s AND m.left_at IS NULL").encode(),
        (channel.id, nick),
    )
    row = await cur.fetchone()
    if row is None:
        raise ArcError(f"nobody in {channel.name} is called {nick}")
    return _member(row)


async def _present_member(conn: psycopg.AsyncConnection, member_id: int) -> Member:
    """Read a member by its id.

    Args:
        conn: The connection.
        member_id: The member's id.

    Returns:
        The member.

    Raises:
        ArcError: If there is no such member, or it has left its channel.
    """
    cur = await conn.execute((_MEMBER + " WHERE m.id = %s").encode(), (member_id,))
    row = await cur.fetchone()
    if row is None or row[11] is not None:
        raise ArcError("this member has left the channel")
    return _member(row)


async def _insert_message(
    conn: psycopg.AsyncConnection,
    channel: Channel,
    member_id: int | None,
    nick: str,
    sender: MemberKind,
    kind: MessageKind,
    text: str,
    to: Member | None = None,
) -> Message:
    """Insert a message into a channel whose row the transaction has locked.

    Side effect: PostgreSQL announces the row as `arc_message` when the transaction commits.

    Args:
        conn: The connection, inside a transaction that locked the channel's row.
        channel: The channel.
        member_id: The member that posted it, or None.
        nick: The nick the message is shown under.
        sender: What posted it.
        kind: The message's kind; "msg" together with `to`, which the table's check
            constraint requires.
        text: The text, checked.
        to: The recipient of a direct message, or None.

    Returns:
        The stored message.

    Raises:
        RuntimeError: If the database returned no row for the insert.
    """
    cur = await conn.execute(
        b"INSERT INTO arc_messages (channel_id, member_id, nick, sender, kind, text, to_member_id)"
        b" VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id, created_at",
        (channel.id, member_id, nick, sender, kind, text, to.id if to else None),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the arc_messages row was not created")
    return Message(
        id=row[0],
        channel_id=channel.id,
        channel=channel.name,
        member_id=member_id,
        nick=nick,
        sender=sender,
        kind=kind,
        text=text,
        created_at=row[1],
        to_member_id=to.id if to else None,
        to_nick=to.nick if to else "",
    )


class DatabaseArcStore:
    """`ArcStore` on calu's PostgreSQL database, with the user login (`calu_admin`)."""

    def __init__(self, db: Db) -> None:
        """Use a connection.

        Args:
            db: The connection; the store does not close it.
        """
        self._db = db

    async def channels(self, archived: bool = False) -> list[Channel]:
        """List the channels by name (`ArcStore.channels`).

        Args:
            archived: True to include the archived channels.

        Returns:
            The channels, ordered by name.
        """
        where = "" if archived else " WHERE c.archived_at IS NULL"
        return [_channel(row) for row in await self._db.all(_CHANNEL + where + " ORDER BY c.name")]

    async def channel(self, name: str) -> Channel | None:
        """Read one channel (`ArcStore.channel`).

        Args:
            name: The channel's name.

        Returns:
            The channel, or None.

        Raises:
            ArcError: If `name` is no channel name.
        """
        row = await self._db.one(_CHANNEL + " WHERE c.name = %s", (channel_name(name),))
        return _channel(row) if row else None

    async def members(self, channel: str) -> list[Member]:
        """List the members of a channel that have not left (`ArcStore.members`).

        Args:
            channel: The channel's name.

        Returns:
            The members in the order they joined.

        Raises:
            ArcError: If `channel` is no channel name.
        """
        rows = await self._db.all(
            _MEMBER + " WHERE c.name = %s AND m.left_at IS NULL ORDER BY m.id",
            (channel_name(channel),),
        )
        return [_member(row) for row in rows]

    async def memberships(self, conversation: str, ended: bool = False) -> list[Member]:
        """List the channels a conversation is in (`ArcStore.memberships`).

        Args:
            conversation: Claude's session id.
            ended: True to include the memberships that have ended.

        Returns:
            The conversation's open memberships, with `ended` also the ended ones, ordered
            by channel name, then by their begin.
        """
        still_open = "" if ended else " AND m.left_at IS NULL"
        rows = await self._db.all(
            _MEMBER + " WHERE m.conversation = %s" + still_open + " ORDER BY c.name, m.id",
            (conversation,),
        )
        return [_member(row) for row in rows]

    async def person_memberships(self, user_name: str) -> list[Member]:
        """List the channels a person is in (`ArcStore.person_memberships`).

        Args:
            user_name: The person's name.

        Returns:
            The person's open memberships, ordered by channel name.
        """
        rows = await self._db.all(
            _MEMBER + " WHERE m.user_name = %s AND m.left_at IS NULL ORDER BY c.name",
            (user_name,),
        )
        return [_member(row) for row in rows]

    async def join(
        self,
        channel: str,
        nick: str,
        *,
        by: str,
        conversation: str | None = None,
        user_name: str | None = None,
        wake: Wake = DEFAULT_WAKE,
        max_channels: int | None = None,
        note: str = "",
    ) -> Member:
        """Join a conversation or a person into a channel (`ArcStore.join`).

        Side effects: in one transaction, creates or reopens the channel, inserts the
        member and the `join` event.

        Args:
            channel: The channel's name.
            nick: The member's nick.
            by: Who joins it in.
            conversation: Claude's session id, for an agent.
            user_name: The person's name, for a person.
            wake: When the channel may start a turn in the member's idle session.
            max_channels: The most channels the conversation may be in, or None.
            note: Added to the event's text in parentheses.

        Returns:
            The new member.

        Raises:
            ArcError: As `ArcStore.join`.
            ValueError: If not exactly one of `conversation` and `user_name` is given.
            RuntimeError: If the database returned no row for an insert.
        """
        if (conversation is None) == (user_name is None):
            raise ValueError("a member is a conversation or a person: give exactly one")
        name, nick = channel_name(channel), nick_name(nick)
        kind: MemberKind = "agent" if conversation is not None else "user"
        async with self._db.exclusive() as conn, conn.transaction():
            if conversation is not None and max_channels is not None:
                cur = await conn.execute(
                    b"SELECT count(*) FROM arc_members WHERE conversation = %s AND left_at IS NULL",
                    (conversation,),
                )
                count = await cur.fetchone()
                if count is not None and count[0] >= max_channels:
                    raise ArcError(
                        f"the conversation is in {count[0]} channels already, and "
                        f"{max_channels} is the most (arc.max_channels)"
                    )
            # The upsert locks the channel's row, as `_locked_channel` does for the others.
            await conn.execute(
                b"INSERT INTO arc_channels (name, created_by) VALUES (%s, %s)"
                b" ON CONFLICT (name) DO UPDATE SET archived_at = NULL, archived_by = NULL",
                (name, by),
            )
            room = await _locked_channel(conn, name)
            cur = await conn.execute(
                (_MEMBER + " WHERE m.channel_id = %s AND m.left_at IS NULL").encode(), (room.id,)
            )
            for other in [_member(row) for row in await cur.fetchall()]:
                if conversation is not None and other.conversation == conversation:
                    raise ArcError(f"the conversation is in {name} already, as {other.nick}")
                if user_name is not None and other.user_name == user_name:
                    raise ArcError(f"{user_name} is in {name} already, as {other.nick}")
                if other.nick == nick:
                    raise ArcError(f"the nick {nick} is taken in {name}")
            cur = await conn.execute(
                b"INSERT INTO arc_members"
                b" (channel_id, nick, kind, conversation, user_name, wake, joined_by)"
                b" VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id, joined_at",
                (room.id, nick, kind, conversation, user_name, wake, by),
            )
            row = await cur.fetchone()
            if row is None:
                raise RuntimeError("the arc_members row was not created")
            text = f"{JOINED} ({note})" if note else JOINED
            event = await _insert_message(conn, room, row[0], nick, kind, "join", text)
            await conn.execute(
                b"UPDATE arc_members SET read_through = %s WHERE id = %s", (event.id, row[0])
            )
            return Member(
                id=row[0],
                channel_id=room.id,
                channel=name,
                nick=nick,
                kind=kind,
                conversation=conversation,
                user_name=user_name,
                wake=wake,
                read_through=event.id,
                joined_at=row[1],
                joined_by=by,
            )

    async def part(
        self, channel: str, nick: str, *, by: str, kicked_by: str | None = None
    ) -> Member:
        """Take a member out of a channel (`ArcStore.part`).

        Side effects: in one transaction, ends the membership and inserts the `part` event.

        Args:
            channel: The channel's name.
            nick: The member's nick.
            by: Who takes it out.
            kicked_by: The nick of the person who kicked the member, or None.

        Returns:
            The member as it was, with the time it left.

        Raises:
            ArcError: If the channel does not exist or has no member of that nick.
        """
        name, nick = channel_name(channel), nick_name(nick)
        async with self._db.exclusive() as conn, conn.transaction():
            room = await _locked_channel(conn, name)
            member = await _open_member(conn, room, nick)
            await conn.execute(
                b"UPDATE arc_members SET left_at = now(), left_by = %s WHERE id = %s",
                (by, member.id),
            )
            text = kicked_text(kicked_by) if kicked_by else LEFT
            await _insert_message(conn, room, member.id, nick, member.kind, "part", text)
            cur = await conn.execute((_MEMBER + " WHERE m.id = %s").encode(), (member.id,))
            row = await cur.fetchone()
            return _member(row) if row else member

    async def rename(self, channel: str, nick: str, new: str) -> Member:
        """Give a member another nick (`ArcStore.rename`).

        Side effects: in one transaction, changes the nick and inserts the `nick` event.

        Args:
            channel: The channel's name.
            nick: The member's nick now.
            new: The new nick.

        Returns:
            The member with its new nick.

        Raises:
            ArcError: As `ArcStore.rename`.
        """
        name, nick, new = channel_name(channel), nick_name(nick), nick_name(new)
        async with self._db.exclusive() as conn, conn.transaction():
            room = await _locked_channel(conn, name)
            member = await _open_member(conn, room, nick)
            cur = await conn.execute(
                b"SELECT 1 FROM arc_members"
                b" WHERE channel_id = %s AND nick = %s AND left_at IS NULL",
                (room.id, new),
            )
            if await cur.fetchone() is not None:
                raise ArcError(f"the nick {new} is taken in {name}")
            await conn.execute(b"UPDATE arc_members SET nick = %s WHERE id = %s", (new, member.id))
            await _insert_message(
                conn, room, member.id, nick, member.kind, "nick", renamed_text(new)
            )
            return await _open_member(conn, room, new)

    async def set_wake(self, channel: str, nick: str, wake: Wake) -> Member:
        """Change a member's `wake` (`ArcStore.set_wake`).

        Args:
            channel: The channel's name.
            nick: The member's nick.
            wake: The new value.

        Returns:
            The member with the new value.

        Raises:
            ArcError: If the channel does not exist or has no member of that nick.
        """
        name, nick = channel_name(channel), nick_name(nick)
        async with self._db.exclusive() as conn, conn.transaction():
            room = await _locked_channel(conn, name)
            member = await _open_member(conn, room, nick)
            await conn.execute(b"UPDATE arc_members SET wake = %s WHERE id = %s", (wake, member.id))
            return await _open_member(conn, room, nick)

    async def set_extra(self, channel: str, nick: str, extra: dict[str, Any]) -> Member:
        """Replace the information attached to a member (`ArcStore.set_extra`).

        Args:
            channel: The channel's name.
            nick: The member's nick.
            extra: A JSON object the caller checked (`calu.arc.model.extra_json`); the
                table's check constraint refuses one that is no object or too long.

        Returns:
            The member with the new information.

        Raises:
            ArcError: If the channel does not exist or has no member of that nick.
        """
        name, nick = channel_name(channel), nick_name(nick)
        async with self._db.exclusive() as conn, conn.transaction():
            room = await _locked_channel(conn, name)
            member = await _open_member(conn, room, nick)
            await conn.execute(
                b"UPDATE arc_members SET extra = %s WHERE id = %s", (Jsonb(extra), member.id)
            )
            return await _open_member(conn, room, nick)

    async def set_topic(self, channel: str, topic: str, *, nick: str) -> Channel:
        """Set or clear a channel's topic (`ArcStore.set_topic`).

        Side effects: in one transaction, changes the topic and inserts the `topic` event.

        Args:
            channel: The channel's name.
            topic: The new topic; "" clears it.
            nick: The nick of the person who sets it.

        Returns:
            The channel with the new topic.

        Raises:
            ArcError: As `ArcStore.set_topic`.
        """
        name, nick, topic = channel_name(channel), nick_name(nick), topic_text(topic)
        async with self._db.exclusive() as conn, conn.transaction():
            room = await _locked_channel(conn, name)
            if room.archived_at is not None:
                raise ArcError(f"{name} is archived")
            await conn.execute(
                b"UPDATE arc_channels SET topic = %s WHERE id = %s", (topic, room.id)
            )
            await _insert_message(conn, room, None, nick, "user", "topic", topic_event(topic))
            return await _locked_channel(conn, name)

    async def post(
        self,
        member_id: int,
        text: str,
        kind: MessageKind = "say",
        max_chars: int = MAX_CHARS_DEFAULT,
        to_nick: str | None = None,
    ) -> Message:
        """Store a line a member wrote (`ArcStore.post`).

        Args:
            member_id: The member's id.
            text: The line.
            kind: "say" or "me"; ignored with `to_nick`.
            max_chars: The longest line allowed.
            to_nick: The recipient's nick for a direct message, or None.

        Returns:
            The stored message.

        Raises:
            ArcError: As `ArcStore.post`.
        """
        line = message_text(text, max_chars)
        async with self._db.exclusive() as conn, conn.transaction():
            member = await _present_member(conn, member_id)
            room = await _locked_channel(conn, member.channel)
            # The member may have left or been renamed while this waited for the lock.
            member = await _present_member(conn, member_id)
            if room.archived_at is not None:
                raise ArcError(f"{room.name} is archived")
            to = None
            if to_nick is not None:
                to = await _open_member(conn, room, nick_name(to_nick))
                if to.id == member.id:
                    raise ArcError("a direct message goes to another member, not to yourself")
                kind = "msg"
            return await _insert_message(
                conn, room, member.id, member.nick, member.kind, kind, line, to
            )

    async def unread(self, member: Member, limit: int) -> tuple[list[Message], int]:
        """Read the messages after a member's `read_through` (`ArcStore.unread`).

        Args:
            member: The member.
            limit: The most messages to return.

        Returns:
            The newest `limit` unread messages, oldest first, and how many older unread
            ones were left out.
        """
        where = (
            " WHERE g.channel_id = %s AND g.id > %s AND g.member_id IS DISTINCT FROM %s" + _VISIBLE
        )
        params = (member.channel_id, member.read_through, member.id, member.id, member.id)
        rows = await self._db.all(
            _MESSAGE + where + " ORDER BY g.id DESC LIMIT %s", (*params, max(limit, 0))
        )
        total = await self._db.scalar("SELECT count(*) FROM arc_messages g" + where, params)
        return [_message(row) for row in reversed(rows)], max(total - len(rows), 0)

    async def mark_read(self, member_id: int, through: int) -> None:
        """Record that a member was given every message up to an id (`ArcStore.mark_read`).

        Args:
            member_id: The member's id.
            through: The id of the last delivered message.
        """
        await self._db.execute(
            "UPDATE arc_members SET read_through = %s WHERE id = %s AND read_through < %s",
            (through, member_id, through),
        )

    async def tail(
        self, channel: str, limit: int = 50, after: int = 0, viewer: int | None = None
    ) -> list[Message]:
        """Read the newest messages of a channel (`ArcStore.tail`).

        Args:
            channel: The channel's name.
            limit: The most messages to return.
            after: Only messages with a larger id.
            viewer: The member who reads; direct messages only of the viewer. None: none.

        Returns:
            The newest `limit` of them, oldest first.

        Raises:
            ArcError: If `channel` is no channel name.
        """
        # A member id is never 0, so a viewer of None sees no direct message.
        seen = viewer if viewer is not None else 0
        rows = await self._db.all(
            _MESSAGE
            + " WHERE c.name = %s AND g.id > %s"
            + _VISIBLE
            + " ORDER BY g.id DESC LIMIT %s",
            (channel_name(channel), after, seen, seen, max(limit, 0)),
        )
        return [_message(row) for row in reversed(rows)]

    async def posted_within(self, member_id: int, seconds: float) -> int:
        """Count the lines a member posted lately (`ArcStore.posted_within`).

        Args:
            member_id: The member's id.
            seconds: How far back to count.

        Returns:
            The number of its `say`, `me` and `msg` messages of the last `seconds` seconds.
        """
        return await self._db.scalar(
            "SELECT count(*) FROM arc_messages WHERE member_id = %s"
            " AND kind IN ('say', 'me', 'msg')"
            " AND created_at > now() - make_interval(secs => %s)",
            (member_id, seconds),
        )

    async def archive(self, channel: str, *, by: str) -> Channel:
        """Archive a channel (`ArcStore.archive`).

        Side effects: in one transaction, ends every open membership and marks the channel.

        Args:
            channel: The channel's name.
            by: Who archives it.

        Returns:
            The archived channel.

        Raises:
            ArcError: If the channel does not exist or is archived already.
        """
        name = channel_name(channel)
        async with self._db.exclusive() as conn, conn.transaction():
            room = await _locked_channel(conn, name)
            if room.archived_at is not None:
                raise ArcError(f"{name} is archived already")
            await conn.execute(
                b"UPDATE arc_members SET left_at = now(), left_by = %s"
                b" WHERE channel_id = %s AND left_at IS NULL",
                (by, room.id),
            )
            await conn.execute(
                b"UPDATE arc_channels SET archived_at = now(), archived_by = %s WHERE id = %s",
                (by, room.id),
            )
            return await _locked_channel(conn, name)

    async def prune(self, keep_days: int) -> int:
        """Remove what is older than the time messages are kept (`ArcStore.prune`).

        Args:
            keep_days: How many days messages are kept.

        Returns:
            The number of messages removed.
        """
        async with self._db.exclusive() as conn, conn.transaction():
            cur = await conn.execute(
                b"DELETE FROM arc_messages WHERE created_at < now() - make_interval(days => %s)",
                (keep_days,),
            )
            removed = cur.rowcount
            await conn.execute(
                b"DELETE FROM arc_members WHERE left_at < now() - make_interval(days => %s)",
                (keep_days,),
            )
            await conn.execute(
                b"DELETE FROM arc_channels c"
                b" WHERE c.archived_at < now() - make_interval(days => %s)"
                b" AND NOT EXISTS (SELECT 1 FROM arc_messages g WHERE g.channel_id = c.id)",
                (keep_days,),
            )
            return removed
