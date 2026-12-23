"""An `ArcStore` without a database, for unit tests (`calu.arc.store`).

It keeps the channels, members and messages in lists and follows the rules of
`DatabaseArcStore` and of migrations 0010 and 0011: the same checks, the same events, the
same errors. One difference: a stored direct message keeps the nick its recipient had when
it was posted (`Message.to_nick`), while the database gives the present one. What
PostgreSQL announces with `arc_message` and `arc_changed` it tells the callbacks registered
with `on_message` and `on_changed`, so two sessions in one process can chat through one
store. Time comes from `clock`, which a test may replace.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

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
    message_text,
    nick_name,
    topic_text,
)
from calu.arc.store import JOINED, LEFT, kicked_text, renamed_text, topic_event


def _now() -> datetime:
    """Read the system clock.

    Returns:
        The time now, in UTC.
    """
    return datetime.now(UTC)


@dataclass
class MemoryArcStore:
    """In-memory implementation of `calu.arc.store.ArcStore`.

    `rooms`, `people` and `lines` hold every channel, membership (ended ones too) and
    message, in the order they were added.
    """

    clock: Callable[[], datetime] = _now
    """Gives the time of a new row and the "now" of `posted_within` and `prune`."""
    rooms: list[Channel] = field(default_factory=list)
    people: list[Member] = field(default_factory=list)
    lines: list[Message] = field(default_factory=list)
    _message_listeners: list[Callable[[int, int], None]] = field(default_factory=list)
    _changed_listeners: list[Callable[[], None]] = field(default_factory=list)
    _ids: int = 0

    def on_message(self, callback: Callable[[int, int], None]) -> None:
        """Register a callback for each new message, as `arc_message` announces it.

        Args:
            callback: Called with the channel's id and the message's id after the message
                is stored; it must return at once.
        """
        self._message_listeners.append(callback)

    def on_changed(self, callback: Callable[[], None]) -> None:
        """Register a callback for each change of channels or memberships (`arc_changed`).

        Args:
            callback: Called without arguments after the change; it must return at once.
        """
        self._changed_listeners.append(callback)

    def _next_id(self) -> int:
        """Take the next id; one counter serves all three kinds of row.

        Returns:
            An id larger than every id given out before.
        """
        self._ids += 1
        return self._ids

    def _changed(self) -> None:
        """Tell the `on_changed` callbacks."""
        for callback in self._changed_listeners:
            callback()

    def _room(self, name: str) -> Channel:
        """Find a channel by its stored name.

        Args:
            name: The name in its stored form.

        Returns:
            The channel.

        Raises:
            ArcError: If there is no channel of that name.
        """
        for room in self.rooms:
            if room.name == name:
                return room
        raise ArcError(f"there is no channel {name}")

    def _open(self, room: Channel) -> list[Member]:
        """List the members of a channel that have not left.

        Args:
            room: The channel.

        Returns:
            The members in the order they joined.
        """
        return [m for m in self.people if m.channel_id == room.id and m.left_at is None]

    def _open_member(self, room: Channel, nick: str) -> Member:
        """Find the open member of a channel that has a nick.

        Args:
            room: The channel.
            nick: The nick in its stored form.

        Returns:
            The member.

        Raises:
            ArcError: If no member of the channel has that nick.
        """
        for member in self._open(room):
            if member.nick == nick:
                return member
        raise ArcError(f"nobody in {room.name} is called {nick}")

    def _replace_member(self, member: Member, **changes: object) -> Member:
        """Store a changed copy of a member in the place of the old one.

        Args:
            member: The member as stored.
            **changes: The fields to change.

        Returns:
            The new member.
        """
        new = replace(member, **changes)  # type: ignore[arg-type]
        self.people[self.people.index(member)] = new
        return new

    def _replace_room(self, room: Channel, **changes: object) -> Channel:
        """Store a changed copy of a channel in the place of the old one.

        Args:
            room: The channel as stored.
            **changes: The fields to change.

        Returns:
            The new channel.
        """
        new = replace(room, **changes)  # type: ignore[arg-type]
        self.rooms[self.rooms.index(room)] = new
        return new

    def _add(
        self,
        room: Channel,
        member_id: int | None,
        nick: str,
        sender: MemberKind,
        kind: MessageKind,
        text: str,
        to: Member | None = None,
    ) -> Message:
        """Store a message and tell the `on_message` callbacks.

        Args:
            room: The channel.
            member_id: The member that posted it, or None.
            nick: The nick the message is shown under.
            sender: What posted it.
            kind: The message's kind; the caller gives "msg" together with `to`.
            text: The text, checked.
            to: The recipient of a direct message, or None.

        Returns:
            The stored message.
        """
        message = Message(
            id=self._next_id(),
            channel_id=room.id,
            channel=room.name,
            member_id=member_id,
            nick=nick,
            sender=sender,
            kind=kind,
            text=text,
            created_at=self.clock(),
            to_member_id=to.id if to else None,
            to_nick=to.nick if to else "",
        )
        self.lines.append(message)
        for callback in self._message_listeners:
            callback(room.id, message.id)
        return message

    async def channels(self, archived: bool = False) -> list[Channel]:
        """List the channels by name (`ArcStore.channels`).

        Args:
            archived: True to include the archived channels.

        Returns:
            The channels, ordered by name.
        """
        rooms = [room for room in self.rooms if archived or room.archived_at is None]
        return sorted(rooms, key=lambda room: room.name)

    async def channel(self, name: str) -> Channel | None:
        """Read one channel (`ArcStore.channel`).

        Args:
            name: The channel's name.

        Returns:
            The channel, or None.

        Raises:
            ArcError: If `name` is no channel name.
        """
        stored = channel_name(name)
        return next((room for room in self.rooms if room.name == stored), None)

    async def members(self, channel: str) -> list[Member]:
        """List the members of a channel that have not left (`ArcStore.members`).

        Args:
            channel: The channel's name.

        Returns:
            The members in the order they joined.

        Raises:
            ArcError: If `channel` is no channel name.
        """
        room = await self.channel(channel)
        return self._open(room) if room else []

    async def memberships(self, conversation: str, ended: bool = False) -> list[Member]:
        """List the channels a conversation is in (`ArcStore.memberships`).

        Args:
            conversation: Claude's session id.
            ended: True to include the memberships that have ended.

        Returns:
            The conversation's open memberships, with `ended` also the ended ones, ordered
            by channel name, then by their begin.
        """
        mine = [
            m
            for m in self.people
            if m.conversation == conversation and (ended or m.left_at is None)
        ]
        return sorted(mine, key=lambda member: (member.channel, member.id))

    async def person_memberships(self, user_name: str) -> list[Member]:
        """List the channels a person is in (`ArcStore.person_memberships`).

        Args:
            user_name: The person's name.

        Returns:
            The person's open memberships, ordered by channel name.
        """
        mine = [m for m in self.people if m.user_name == user_name and m.left_at is None]
        return sorted(mine, key=lambda member: member.channel)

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

        An archived channel is opened again by the join.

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
        """
        if (conversation is None) == (user_name is None):
            raise ValueError("a member is a conversation or a person: give exactly one")
        name, nick = channel_name(channel), nick_name(nick)
        kind: MemberKind = "agent" if conversation is not None else "user"
        if conversation is not None and max_channels is not None:
            count = len(await self.memberships(conversation))
            if count >= max_channels:
                raise ArcError(
                    f"the conversation is in {count} channels already, and "
                    f"{max_channels} is the most (arc.max_channels)"
                )
        room = await self.channel(name)
        for other in self._open(room) if room else []:
            if conversation is not None and other.conversation == conversation:
                raise ArcError(f"the conversation is in {name} already, as {other.nick}")
            if user_name is not None and other.user_name == user_name:
                raise ArcError(f"{user_name} is in {name} already, as {other.nick}")
            if other.nick == nick:
                raise ArcError(f"the nick {nick} is taken in {name}")
        if room is None:
            room = Channel(
                id=self._next_id(), name=name, topic="", created_at=self.clock(), created_by=by
            )
            self.rooms.append(room)
        elif room.archived_at is not None:
            room = self._replace_room(room, archived_at=None)
        member_id = self._next_id()
        event = self._add(
            room, member_id, nick, kind, "join", f"{JOINED} ({note})" if note else JOINED
        )
        member = Member(
            id=member_id,
            channel_id=room.id,
            channel=name,
            nick=nick,
            kind=kind,
            conversation=conversation,
            user_name=user_name,
            wake=wake,
            read_through=event.id,
            joined_at=self.clock(),
            joined_by=by,
        )
        self.people.append(member)
        self._changed()
        return member

    async def part(
        self, channel: str, nick: str, *, by: str, kicked_by: str | None = None
    ) -> Member:
        """Take a member out of a channel (`ArcStore.part`).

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
        room = self._room(channel_name(channel))
        member = self._open_member(room, nick_name(nick))
        gone = self._replace_member(member, left_at=self.clock())
        text = kicked_text(kicked_by) if kicked_by else LEFT
        self._add(room, member.id, member.nick, member.kind, "part", text)
        self._changed()
        return gone

    async def rename(self, channel: str, nick: str, new: str) -> Member:
        """Give a member another nick (`ArcStore.rename`).

        Args:
            channel: The channel's name.
            nick: The member's nick now.
            new: The new nick.

        Returns:
            The member with its new nick.

        Raises:
            ArcError: As `ArcStore.rename`.
        """
        room = self._room(channel_name(channel))
        new = nick_name(new)
        member = self._open_member(room, nick_name(nick))
        if any(other.nick == new for other in self._open(room)):
            raise ArcError(f"the nick {new} is taken in {room.name}")
        renamed = self._replace_member(member, nick=new)
        self._add(room, member.id, member.nick, member.kind, "nick", renamed_text(new))
        self._changed()
        return renamed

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
        room = self._room(channel_name(channel))
        changed = self._replace_member(self._open_member(room, nick_name(nick)), wake=wake)
        self._changed()
        return changed

    async def set_extra(self, channel: str, nick: str, extra: dict[str, Any]) -> Member:
        """Replace the information attached to a member (`ArcStore.set_extra`).

        Args:
            channel: The channel's name.
            nick: The member's nick.
            extra: A JSON object the caller checked (`calu.arc.model.extra_json`).

        Returns:
            The member with the new information.

        Raises:
            ArcError: If the channel does not exist or has no member of that nick.
        """
        room = self._room(channel_name(channel))
        changed = self._replace_member(self._open_member(room, nick_name(nick)), extra=dict(extra))
        self._changed()
        return changed

    async def set_topic(self, channel: str, topic: str, *, nick: str) -> Channel:
        """Set or clear a channel's topic (`ArcStore.set_topic`).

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
        room = self._room(name)
        if room.archived_at is not None:
            raise ArcError(f"{name} is archived")
        room = self._replace_room(room, topic=topic)
        self._add(room, None, nick, "user", "topic", topic_event(topic))
        self._changed()
        return room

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
        member = next((m for m in self.people if m.id == member_id), None)
        if member is None or member.left_at is not None:
            raise ArcError("this member has left the channel")
        room = self._room(member.channel)
        if room.archived_at is not None:
            raise ArcError(f"{room.name} is archived")
        to = None
        if to_nick is not None:
            to = self._open_member(room, nick_name(to_nick))
            if to.id == member.id:
                raise ArcError("a direct message goes to another member, not to yourself")
            kind = "msg"
        return self._add(room, member.id, member.nick, member.kind, kind, line, to)

    async def unread(self, member: Member, limit: int) -> tuple[list[Message], int]:
        """Read the messages after a member's `read_through` (`ArcStore.unread`).

        Messages the member posted itself are left out. Direct messages are included only
        when the member sent or received them.

        Args:
            member: The member.
            limit: The most messages to return.

        Returns:
            The newest `limit` unread messages, oldest first, and how many older unread
            ones were left out.
        """
        new = [
            line
            for line in self.lines
            if line.channel_id == member.channel_id
            and line.id > member.read_through
            and line.member_id != member.id
            and line.to_member_id in (None, member.id)
        ]
        kept = new[-limit:] if limit > 0 else []
        return kept, len(new) - len(kept)

    async def mark_read(self, member_id: int, through: int) -> None:
        """Record that a member was given every message up to an id (`ArcStore.mark_read`).

        Args:
            member_id: The member's id.
            through: The id of the last delivered message.
        """
        for member in self.people:
            if member.id == member_id and member.read_through < through:
                self._replace_member(member, read_through=through)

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
        name = channel_name(channel)
        found = [
            line
            for line in self.lines
            if line.channel == name
            and line.id > after
            and (
                line.to_member_id is None
                or (viewer is not None and viewer in (line.member_id, line.to_member_id))
            )
        ]
        return found[-limit:] if limit > 0 else []

    async def posted_within(self, member_id: int, seconds: float) -> int:
        """Count the lines a member posted lately (`ArcStore.posted_within`).

        Args:
            member_id: The member's id.
            seconds: How far back to count.

        Returns:
            The number of its `say`, `me` and `msg` messages of the last `seconds` seconds.
        """
        since = self.clock() - timedelta(seconds=seconds)
        return sum(
            1
            for line in self.lines
            if line.member_id == member_id
            and line.kind in ("say", "me", "msg")
            and line.created_at > since
        )

    async def archive(self, channel: str, *, by: str) -> Channel:
        """Archive a channel (`ArcStore.archive`) and take every open member out of it.

        Args:
            channel: The channel's name.
            by: Who archives it.

        Returns:
            The archived channel.

        Raises:
            ArcError: If the channel does not exist or is archived already.
        """
        room = self._room(channel_name(channel))
        if room.archived_at is not None:
            raise ArcError(f"{room.name} is archived already")
        now = self.clock()
        for member in self._open(room):
            self._replace_member(member, left_at=now)
        room = self._replace_room(room, archived_at=now)
        self._changed()
        return room

    async def prune(self, keep_days: int) -> int:
        """Remove the messages older than `keep_days` (`ArcStore.prune`).

        Also removes the memberships that ended before the cutoff, the archived channels
        that ended before it and have no message left, and the memberships of the channels
        that are removed. Tells the `on_changed` callbacks, also when nothing was removed, as
        the triggers of the database's tables do.

        Args:
            keep_days: How many days messages are kept.

        Returns:
            The number of messages removed.
        """
        cutoff = self.clock() - timedelta(days=keep_days)
        before = len(self.lines)
        self.lines = [line for line in self.lines if line.created_at >= cutoff]
        self.people = [m for m in self.people if m.left_at is None or m.left_at >= cutoff]
        used = {line.channel_id for line in self.lines}
        self.rooms = [
            room
            for room in self.rooms
            if room.archived_at is None or room.archived_at >= cutoff or room.id in used
        ]
        kept = {room.id for room in self.rooms}
        self.people = [m for m in self.people if m.channel_id in kept]
        self._changed()
        return before - len(self.lines)
