"""The command line of ARC, `calu arc ACTION`.

The actions are list, who, tail, say, msg (a direct message to one member), info (what
`calu.arc.info` tells about a member; with --set, replace its information), join, part,
invite, kick, wake, topic, archive and prune. They use the database only, with the user
login. The person at the command line is a member of kind "user" under the OS user's name.
A person who writes to a channel is joined into it if needed
(`calu.arc.store.ensure_person`).

A channel is named with or without its "#": a shell takes `#calu-dev` for a comment, so
`calu arc say calu-dev "rebase before you go on"` is the usual form.

`calu.cli` registers the command with `add_arguments` and hands over to `report` (one
action, one text to print) or `follow` (`tail --follow`, which prints until interrupted).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

import anyio
import psycopg

from calu.arc import sessions
from calu.arc.info import info_text, member_info
from calu.arc.model import WAKES, ArcError, Member, Message, extra_json, nick_from, nick_name
from calu.arc.store import ArcStore, DatabaseArcStore, ensure_person
from calu.config import ArcConfig
from calu.controls import visible
from calu.db import Db
from calu.db.notify import ARC_MESSAGE, Dirty, Notifier
from calu.protocol.client import single_error
from calu.store.config import ConfigStore

ACTIONS = (
    "list",
    "who",
    "tail",
    "say",
    "msg",
    "info",
    "join",
    "part",
    "invite",
    "kick",
    "wake",
    "topic",
    "archive",
    "prune",
)

USAGE = {
    "list": "calu arc list",
    "who": "calu arc who CHANNEL",
    "tail": "calu arc tail CHANNEL [-n N] [--follow]",
    "say": "calu arc say CHANNEL TEXT",
    "msg": "calu arc msg CHANNEL NICK TEXT",
    "info": "calu arc info CHANNEL NICK [--set JSON]",
    "join": "calu arc join CHANNEL [--nick NICK]",
    "part": "calu arc part CHANNEL",
    "invite": "calu arc invite CHANNEL SESSION [--nick NICK] [--wake off|mention|all]",
    "kick": "calu arc kick CHANNEL NICK",
    "wake": "calu arc wake CHANNEL NICK off|mention|all",
    "topic": "calu arc topic CHANNEL [TEXT]",
    "archive": "calu arc archive CHANNEL",
    "prune": "calu arc prune [--days N]",
}
"""The usage line of each action, for an error about its arguments."""

OFF = "ARC is switched off (the setting arc.enabled)."

TAIL_LINES = 30
"""How many lines `tail` prints when `-n` is not given."""


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the arguments of `calu arc` to its parser.

    Args:
        parser: The parser of the `arc` command.
    """
    parser.add_argument(
        "action",
        nargs="?",
        choices=ACTIONS,
        help="without an action: the full-screen client on a terminal",
    )
    parser.add_argument(
        "words",
        nargs="*",
        metavar="ARG",
        help="the channel (with or without its #), then what the action needs: the text "
        "for say and topic, the session for invite, the nick for kick and wake",
    )
    parser.add_argument("--nick", help="join, invite: the member's nick in the channel")
    parser.add_argument(
        "--set",
        metavar="JSON",
        help="info: replace the member's information with this JSON object, "
        'e.g. \'{"task": "auth"}\'',
    )
    parser.add_argument(
        "--wake",
        choices=WAKES,
        help="invite: when the channel may start a turn in the idle session (default: mention)",
    )
    parser.add_argument(
        "-n", "--lines", type=int, default=TAIL_LINES, help="tail: how many lines (default: 30)"
    )
    parser.add_argument(
        "-f", "--follow", action="store_true", help="tail: go on printing new messages"
    )
    parser.add_argument(
        "--days", type=int, help="prune: keep this many days (default: the setting arc.keep_days)"
    )


def message_line(message: Message, channel: bool = False) -> str:
    """Render a message for a terminal: local time, optionally the channel, the line.

    Control characters and bidirectional controls are shown as signs (`calu.controls`). A
    text of an agent therefore cannot move the cursor or reorder what the terminal shows.

    Args:
        message: The message.
        channel: True to put the channel's name after the time.

    Returns:
        E.g. "10:02 <frontend> I have pushed to main", or "10:05 * backend-2 joined".
    """
    time = message.created_at.astimezone().strftime("%H:%M")
    where = f" {message.channel}" if channel else ""
    return visible(f"{time}{where} {message.line()}")


def member_line(member: Member, run: sessions.Run | None, you: str) -> str:
    """Render a member for the list `who` prints.

    Args:
        member: The member.
        run: The newest run of an agent's conversation, or None.
        you: The name of the person at the command line.

    Returns:
        The nick and what the member is; for an agent also what its session does, its
        project or directory, its host and its `wake`; for the person at the command line
        "(you)".
    """
    if member.kind == "user":
        mark = " (you)" if member.user_name == you else ""
        return f"{member.nick:<24} a person: {member.user_name}{mark}"
    if run is None:
        return f"{member.nick:<24} an agent, {sessions.NOT_RUNNING}; wake {member.wake}"
    where = run.project or run.directory
    return (
        f"{member.nick:<24} an agent, {run.state_text()}; {where} on {run.hostname}; "
        f"wake {member.wake}"
    )


async def _person_member(store: ArcStore, channel: str, user: str) -> Member | None:
    """Find the person's membership of a channel, to show the person's direct messages.

    Args:
        store: The store.
        channel: The channel's name.
        user: The person's name.

    Returns:
        The person's open member of the channel, or None if the person is not in it.

    Raises:
        ArcError: If `channel` is no channel name.
    """
    return next((m for m in await store.members(channel) if m.user_name == user), None)


async def _settings(db: Db) -> ArcConfig:
    """Read the `arc` settings that apply everywhere (no project's own).

    Args:
        db: The connection.

    Returns:
        The settings group.
    """
    return (await ConfigStore(db, Path.cwd(), None).load()).config.arc


def _words(args: argparse.Namespace, least: int, most: int | None) -> list[str]:
    """Take the action's positional arguments and check how many there are.

    Args:
        args: The parsed arguments (`action`, `words`).
        least: The fewest words the action takes.
        most: The most, or None for any number.

    Returns:
        The words.

    Raises:
        ArcError: If there are too few or too many; the message is the action's usage.
    """
    words = list(args.words)
    if len(words) < least or (most is not None and len(words) > most):
        raise ArcError(f"usage: {USAGE[args.action]}")
    return words


async def report(db: Db, args: argparse.Namespace, user: str) -> str:
    """Carry out one action of `calu arc` other than `tail --follow`.

    Side effects: the writing actions change ARC's tables as the user login. Joining,
    leaving, kicking and archiving are recorded as `cli:<user>`. A message and a topic
    carry the person's nick. `wake`, `info --set` and `prune` record no author.
    `say`, `msg`, `join` and `topic` may join the person into the channel. A join creates a
    channel that does not exist and opens an archived one again, so these four and `invite`
    do that too, also for a mistyped name. `info --set` replaces a member's information;
    `info` without it only reads.
    `archive` takes every open member out of the channel as well as archiving it.

    Args:
        db: The connection, with the user login.
        args: The parsed arguments (`add_arguments`).
        user: The name of the person at the command line (the OS user).

    Returns:
        The text to print.

    Raises:
        ArcError: If the arguments do not fit the action, or the store refuses it. Also if
            ARC is switched off and the action writes: say, msg, join, topic, invite or
            info --set. The other actions work then, info without --set among them.
        psycopg.Error: On database errors.
    """
    store: ArcStore = DatabaseArcStore(db)
    by = f"cli:{user}"
    action = args.action
    if action == "list":
        _words(args, 0, 0)
        lines = []
        for room in await store.channels():
            count = len(await store.members(room.name))
            topic = f"  {room.topic}" if room.topic else ""
            lines.append(visible(f"{room.name:<34} {count:>3} member(s){topic}"))
        return "\n".join(lines) or "no channel yet; `calu arc join NAME` opens one"
    if action == "prune":
        _words(args, 0, 0)
        days = args.days if args.days is not None else (await _settings(db)).keep_days
        if days < 1:
            raise ArcError("--days is at least 1")
        return f"removed {await store.prune(days)} message(s) older than {days} day(s)"
    if action == "who":
        (channel,) = _words(args, 1, 1)
        members = await store.members(channel)
        if not members:
            return f"nobody is in {channel}"
        runs = await sessions.newest(db, [m.conversation for m in members if m.conversation])
        return "\n".join(
            member_line(member, runs.get(member.conversation or ""), user) for member in members
        )
    if action == "tail":
        (channel,) = _words(args, 1, 1)
        mine = await _person_member(store, channel, user)
        messages = await store.tail(channel, args.lines, viewer=mine.id if mine else None)
        return "\n".join(message_line(message) for message in messages) or "no message yet"
    if action == "info" and args.set is None:
        channel, nick = _words(args, 2, 2)
        wanted = nick_name(nick)
        found = next((m for m in await store.members(channel) if m.nick == wanted), None)
        if found is None:
            raise ArcError(f"nobody in {channel} is called {wanted}")
        runs = await sessions.newest(db, [found.conversation] if found.conversation else [])
        return info_text(member_info(found, runs.get(found.conversation or "")))
    if action == "kick":
        channel, nick = _words(args, 2, 2)
        gone = await store.part(channel, nick, by=by, kicked_by=nick_from(user, "user"))
        return f"{gone.nick} is out of {gone.channel}"
    if action == "wake":
        channel, nick, wake = _words(args, 3, 3)
        if wake not in WAKES:
            raise ArcError(f"usage: {USAGE[action]}")
        changed = await store.set_wake(channel, nick, wake)
        return f"{changed.nick} in {changed.channel}: wake {changed.wake}"
    if action == "archive":
        (channel,) = _words(args, 1, 1)
        room = await store.archive(channel, by=by)
        return f"{room.name} is archived"
    if action == "part":
        (channel,) = _words(args, 1, 1)
        for member in await store.members(channel):
            if member.user_name == user:
                await store.part(channel, member.nick, by=by)
                return f"you left {member.channel}"
        raise ArcError(f"you are not in {channel}")
    settings = await _settings(db)
    if not settings.enabled:
        raise ArcError(OFF)
    if action == "say":
        channel, *text = _words(args, 2, None)
        me = await ensure_person(store, channel, user, by=by)
        message = await store.post(me.id, " ".join(text), max_chars=settings.max_chars)
        return message_line(message, channel=True)
    if action == "msg":
        channel, nick, *text = _words(args, 3, None)
        me = await ensure_person(store, channel, user, by=by)
        message = await store.post(
            me.id, " ".join(text), max_chars=settings.max_chars, to_nick=nick
        )
        return message_line(message, channel=True)
    if action == "info":
        channel, nick = _words(args, 2, 2)
        changed = await store.set_extra(channel, nick, extra_json(args.set))
        return f"the information of {changed.nick} in {changed.channel} is replaced"
    if action == "join":
        (channel,) = _words(args, 1, 1)
        if args.nick:
            me = await store.join(channel, nick_name(args.nick), by=by, user_name=user, wake="off")
        else:
            me = await ensure_person(store, channel, user, by=by)
        return f"you are in {me.channel} as {me.nick}"
    if action == "topic":
        channel, *text = _words(args, 1, None)
        me = await ensure_person(store, channel, user, by=by)
        room = await store.set_topic(channel, " ".join(text), nick=me.nick)
        return f"{room.name}: {room.topic}" if room.topic else f"{room.name}: no topic"
    channel, session = _words(args, 2, 2)
    run = await sessions.find(db, session)
    member = await store.join(
        channel,
        nick_name(args.nick) if args.nick else run.default_nick(),
        by=by,
        conversation=run.conversation,
        wake=args.wake or "mention",
        max_channels=settings.max_channels,
    )
    return (
        f"{member.nick} ({run.state_text()}, {run.project or run.directory}) is in "
        f"{member.channel}, wake {member.wake}"
    )


async def follow(
    db: Db,
    listening: psycopg.AsyncConnection,
    channel: str,
    lines: int,
    out: Callable[[str], None] = print,
    user: str = "",
) -> None:
    """Print a channel's newest messages, then every new one, until cancelled.

    A notification is a hint: after each one, and once when `LISTEN` is in force, the
    channel's messages after the last one read are fetched from the store. One fetch gives
    at most the newest 500; older ones of a larger burst are skipped without a word. A
    direct message is printed only if the person sent or received it as the member the
    person was when the command started; a later join is not noticed.

    Args:
        db: The connection for reading, with the user login.
        listening: A second connection in autocommit mode, used for `LISTEN` only.
        channel: The channel's name.
        lines: How many of the newest messages to print first; 0 or less prints none.
        out: Called with each line to print.
        user: The person who reads; "" shows no direct message.

    Raises:
        ArcError: If `channel` is no channel name.
        psycopg.Error: On database errors, also when the listening connection breaks.
        OSError: If the network fails below psycopg.
    """
    store = DatabaseArcStore(db)
    mine = await _person_member(store, channel, user) if user else None
    viewer = mine.id if mine else None
    # The newest message is read even when none is asked for: the loop starts after it.
    newest = await store.tail(channel, max(lines, 1), viewer=viewer)
    last = newest[-1].id if newest else 0
    for message in newest if lines > 0 else []:
        out(message_line(message))
    dirty = Dirty()
    notifier = Notifier(listening)
    notifier.on(ARC_MESSAGE, lambda _payload: dirty.set())
    notifier.on_listening(dirty.hint)
    try:
        async with anyio.create_task_group() as tg:
            tg.start_soon(notifier.run)
            while True:
                await dirty.wait()
                for message in await store.tail(channel, 500, after=last, viewer=viewer):
                    out(message_line(message))
                    last = message.id
    except BaseExceptionGroup as group:
        # The task group wraps every error in a group; the caller handles the error itself.
        error = single_error(group)
        raise error from None
