"""What a person's client of ARC does, without Textual.

Design: 45923e43:agent/records/notes/arc-design.md, 6.2.

`ArcClient` is the person's side. The terminal client (`calu arc`), the web tab
(`calu.web.arc`) and the editor's view (`calu.ide.arcview`) use it.
It reads a snapshot of the channels for the screen (`snapshot`) and
carries out a line the person typed (`run`). It works on any
`calu.arc.store.ArcStore`, so its tests use the in-memory store. The conversations behind
agent members are looked up through two injected functions, because they live in the
table `sessions` of the database (`calu.arc.sessions`).

    line typed                        effect
    text without a slash, /me text    posts to the channel in view (*)
    /msg nick text                    a direct message to one member of the channel in view (*)
    /info nick                        what `calu.arc.info` tells about that member
    /info set [nick] {json}           replaces the information of the person, or of that member
    /join #channel [as nick]          the person joins; the channel comes into view
    /part [#channel]                  the person leaves
    /topic [text]                     sets or clears the topic of the channel in view (*)
    /nick nick                        renames the person's member of the channel in view
    /invite session [as nick] [wake]  joins a conversation into the channel in view
    /kick nick, /wake nick value      takes a member out; changes a member's wake
    /archive [#channel]               archives a channel
    /who, /list, /help                answers only

    (*) A person who is no member of the channel joins it first.

A person is a member under the OS user's name, with `wake` "off": a person's own client
starts no turn.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from calu.arc.commands import (
    CLIENT_HELP,
    Archive,
    Help,
    Info,
    Invite,
    Join,
    Kick,
    ListChannels,
    Part,
    Rename,
    Say,
    SetInfo,
    SetWake,
    Topic,
    Who,
    parse_client,
)
from calu.arc.info import info_text, member_info
from calu.arc.model import ArcError, Channel, Member, Message, nick_name
from calu.arc.sessions import Run
from calu.arc.store import ArcStore, ensure_person
from calu.config import ArcConfig

FindRun = Callable[[str], Awaitable[Run]]
"""Finds the conversation a person means by an id, the start of one, or a name
(`calu.arc.sessions.find`)."""

NewestRuns = Callable[[Sequence[str]], Awaitable[dict[str, Run]]]
"""Reads the newest run of each of some conversations (`calu.arc.sessions.newest`)."""

SCROLLBACK = 300
"""How many of the newest messages of the channel in view the snapshot holds."""


@dataclass(frozen=True)
class ChannelRow:
    """A channel in the list of the screen."""

    name: str
    topic: str
    members: int
    unread: int
    """Messages after the person's last look. 0 where the person is no member, and for the
    channel in view, which `ArcClient.snapshot` marks as read."""


@dataclass(frozen=True)
class MemberRow:
    """A member in the list of the screen."""

    nick: str
    kind: str
    """"agent" or "user"."""
    state: str
    """For an agent what its session does ("idle", "running", "not running", ...); for the
    person at this client "you"; for another person the person's name."""
    where: str
    """For an agent its project or directory and host, or "" if no run of its conversation is
    known; "" for a person."""
    wake: str


@dataclass
class Snapshot:
    """What the screen shows, read at one moment."""

    channels: list[ChannelRow] = field(default_factory=list)
    channel: str | None = None
    """The channel in view; None when there is none."""
    topic: str = ""
    messages: list[Message] = field(default_factory=list)
    members: list[MemberRow] = field(default_factory=list)

    def as_json(self, user: str, enabled: bool) -> dict[str, Any]:
        """Shape the snapshot for a client that gets JSON (the web tab, an editor's view).

        Args:
            user: The person at the client.
            enabled: Whether ARC is switched on.

        Returns:
            `{"enabled", "user", "channel", "topic", "channels", "messages", "members"}`;
            the channel is None when there is none. A message is `{"id", "at" (ISO time),
            "nick", "sender", "kind", "text", "to"}`; "to" is the recipient's nick of a
            direct message (kind "msg") and "" otherwise.
        """
        return {
            "enabled": enabled,
            "user": user,
            "channel": self.channel,
            "topic": self.topic,
            "channels": [
                {"name": r.name, "topic": r.topic, "members": r.members, "unread": r.unread}
                for r in self.channels
            ],
            "messages": [
                {
                    "id": m.id,
                    "at": m.created_at.isoformat(),
                    "nick": m.nick,
                    "sender": m.sender,
                    "kind": m.kind,
                    "text": m.text,
                    "to": m.to_nick,
                }
                for m in self.messages
            ],
            "members": [
                {"nick": m.nick, "kind": m.kind, "state": m.state, "where": m.where, "wake": m.wake}
                for m in self.members
            ],
        }


class ArcClient:
    """The person's side of ARC, for the terminal client, the web tab and the editor's view."""

    def __init__(
        self,
        store: ArcStore,
        user: str,
        settings: Callable[[], ArcConfig],
        find_run: FindRun,
        newest_runs: NewestRuns,
        origin: str = "cli",
    ) -> None:
        """Use a store as a person.

        Args:
            store: The store.
            user: The person's name (the OS user).
            settings: Gives the `arc` settings in force.
            find_run: Finds the conversation a person names in `/invite`.
            newest_runs: Reads the newest runs of the agent members, for their state.
            origin: The kind of client, for the record of what it changes: "cli" for the
                terminal, "web" for `calu web`, "client" for an editor through `calu ide`.
        """
        self.store = store
        self.user = user
        self.origin = origin
        self._settings = settings
        self._find_run = find_run
        self._newest_runs = newest_runs
        self.channel: str | None = None
        """The channel in view; `snapshot` picks the first one when it is None or gone."""

    @property
    def by(self) -> str:
        """Name this client for the record of what it changes.

        Returns:
            "<origin>:<user>", e.g. "cli:kai" or "web:kai".
        """
        return f"{self.origin}:{self.user}"

    async def _mine(self) -> dict[str, Member]:
        """Read the person's memberships.

        Returns:
            Channel name -> the person's open membership.
        """
        return {m.channel: m for m in await self.store.person_memberships(self.user)}

    async def snapshot(self) -> Snapshot:
        """Read what the screen shows, and count the channel in view as read.

        Side effects: may change `channel` (to the first channel when the one in view is
        gone); moves the person's read cursor of the channel in view to its newest message.

        Returns:
            The channels with their unread counts, and for the channel in view its topic,
            its newest `SCROLLBACK` messages and its members. A direct message is among
            the messages only if the person sent or received it. An unread count leaves
            out the person's own messages and other members' direct messages.
        """
        rooms = await self.store.channels()
        mine = await self._mine()
        if self.channel not in {room.name for room in rooms}:
            self.channel = rooms[0].name if rooms else None
        rows: list[ChannelRow] = []
        for room in rooms:
            member = mine.get(room.name)
            unread = 0
            if member is not None and room.name != self.channel:
                _, unread = await self.store.unread(member, 0)
            count = len(await self.store.members(room.name))
            rows.append(ChannelRow(room.name, room.topic, count, unread))
        snapshot = Snapshot(channels=rows, channel=self.channel)
        if self.channel is None:
            return snapshot
        room = next(r for r in rooms if r.name == self.channel)
        snapshot.topic = room.topic
        member = mine.get(room.name)
        # A direct message is shown only where the person sent or received it.
        snapshot.messages = await self.store.tail(
            room.name, SCROLLBACK, viewer=member.id if member else None
        )
        snapshot.members = await self._member_rows(room)
        if member is not None and snapshot.messages:
            await self.store.mark_read(member.id, snapshot.messages[-1].id)
        return snapshot

    async def _member_rows(self, room: Channel) -> list[MemberRow]:
        """Describe the members of a channel.

        Args:
            room: The channel.

        Returns:
            One row per member, in the order they joined.
        """
        members = await self.store.members(room.name)
        runs = await self._newest_runs([m.conversation for m in members if m.conversation])
        rows: list[MemberRow] = []
        for member in members:
            if member.kind == "user":
                state = "you" if member.user_name == self.user else str(member.user_name)
                rows.append(MemberRow(member.nick, "user", state, "", member.wake))
                continue
            run = runs.get(member.conversation or "")
            if run is None:
                rows.append(MemberRow(member.nick, "agent", "not running", "", member.wake))
                continue
            where = f"{run.project or run.directory} on {run.hostname}"
            rows.append(MemberRow(member.nick, "agent", run.state_text(), where, member.wake))
        return rows

    def _in_view(self, channel: str | None) -> str:
        """Give the channel a command is for.

        Args:
            channel: The channel the command named, or None.

        Returns:
            That channel, else the channel in view.

        Raises:
            ArcError: If neither is there.
        """
        target = channel or self.channel
        if target is None:
            raise ArcError("no channel in view: /join #channel opens one")
        return target

    async def run(self, line: str) -> str:
        """Carry out a line the person typed (the module's table).

        Side effects: as the command; `/join` brings the channel into view. A join, an
        invite or a write to an archived channel reopens that channel. A person whom a post,
        a direct message or a topic joined in stays a member if the line is refused after that.

        Args:
            line: The line.

        Returns:
            What to tell the person; "" for a line that posted a message, which the
            channel shows itself.

        Raises:
            ArcError: If the line is refused; the message says why. While ARC is switched
                off, every line that writes is refused: a post, a direct message, a join,
                an invite, a nick, a topic, a wake or information. Leaving, kicking,
                archiving and the answers, `/info` among them, still work.
        """
        command = parse_client(line)
        settings = self._settings()
        writes = not isinstance(command, (Help, Who, Info, ListChannels, Part, Kick, Archive))
        if writes and not settings.enabled:
            raise ArcError("ARC is switched off (the setting arc.enabled)")
        match command:
            case Help():
                return CLIENT_HELP
            case ListChannels():
                rooms = await self.store.channels()
                return "channels: " + (", ".join(r.name for r in rooms) or "none")
            case Who(channel=channel):
                target = self._in_view(channel)
                names = ", ".join(
                    f"{m.nick} ({m.what()})" for m in await self.store.members(target)
                )
                return f"{target}: {names or 'nobody'}"
            case Say(text=text, me=me, to=to):
                target = self._in_view(None)
                member = await ensure_person(self.store, target, self.user, by=self.by)
                await self.store.post(
                    member.id,
                    text,
                    kind="me" if me else "say",
                    max_chars=settings.max_chars,
                    to_nick=to,
                )
                return ""
            case Info(nick=nick):
                target = self._in_view(None)
                wanted = nick_name(nick)
                members = await self.store.members(target)
                found = next((m for m in members if m.nick == wanted), None)
                if found is None:
                    raise ArcError(f"nobody in {target} is called {wanted}")
                runs = await self._newest_runs([found.conversation] if found.conversation else [])
                return info_text(member_info(found, runs.get(found.conversation or "")))
            case SetInfo(extra=extra, nick=nick):
                target = self._in_view(None)
                if nick is None:
                    me = (await self._mine()).get(target)
                    if me is None:
                        raise ArcError(f"you are not in {target}")
                    nick = me.nick
                changed = await self.store.set_extra(target, nick, extra)
                return f"the information of {changed.nick} is replaced"
            case Join(channel=channel, nick=nick):
                mine = await self._mine()
                if channel not in mine:
                    if nick:
                        await self.store.join(
                            channel, nick, by=self.by, user_name=self.user, wake="off"
                        )
                    else:
                        await ensure_person(self.store, channel, self.user, by=self.by)
                self.channel = channel
                return f"you are in {channel}"
            case Part(channel=channel):
                target = self._in_view(channel)
                member = (await self._mine()).get(target)
                if member is None:
                    raise ArcError(f"you are not in {target}")
                await self.store.part(target, member.nick, by=self.by)
                return f"you left {target}"
            case Topic(text=text):
                target = self._in_view(None)
                member = await ensure_person(self.store, target, self.user, by=self.by)
                room = await self.store.set_topic(target, text, nick=member.nick)
                return f"topic: {room.topic}" if room.topic else "the topic is cleared"
            case Rename(nick=nick):
                target = self._in_view(None)
                member = (await self._mine()).get(target)
                if member is None:
                    raise ArcError(f"you are not in {target}")
                await self.store.rename(target, member.nick, nick)
                return f"you are {nick} in {target}"
            case Invite(session=session, nick=nick, wake=wake):
                target = self._in_view(None)
                found = await self._find_run(session)
                member = await self.store.join(
                    target,
                    nick or found.default_nick(),
                    by=self.by,
                    conversation=found.conversation,
                    wake=wake or "mention",
                    max_channels=settings.max_channels,
                )
                return f"{member.nick} ({found.state_text()}) is in {target}, wake {member.wake}"
            case Kick(nick=nick):
                target = self._in_view(None)
                me = (await self._mine()).get(target)
                await self.store.part(
                    target, nick, by=self.by, kicked_by=me.nick if me else self.user
                )
                return f"{nick} is out of {target}"
            case SetWake(nick=nick, wake=wake):
                target = self._in_view(None)
                changed = await self.store.set_wake(target, nick or "", wake)
                return f"{changed.nick}: wake {changed.wake}"
            case Archive(channel=channel):
                target = self._in_view(channel)
                await self.store.archive(target, by=self.by)
                return f"{target} is archived"
        # Every shape of `parse_client` has its case above; a shape added later is refused.
        raise ArcError(CLIENT_HELP)  # pragma: no cover
