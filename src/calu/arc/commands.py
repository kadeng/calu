"""ARC's command lines, parsed (45923e43:agent/records/notes/arc-design.md, sections 5.2, 6.1, 6.2).

Three grammars, all without I/O:

    who                         writes                       parsed by
    the main agent, in its      /arc #channel text           arc_lines, parse_arc(agent=True)
    answer                      /arc msg #channel nick text
                                /arc who #channel
                                /arc history #channel [N]
                                /arc info #channel nick
                                /arc info set #channel {json}
                                /arc list
    a person, in a session's    the agent's seven, and       parse_arc(agent=False)
    chat                        /arc join #channel [as nick] [wake off|mention|all]
                                /arc part #channel
                                /arc wake #channel off|mention|all
                                /arc nick #channel nick
    a person, in an ARC         /join /part /topic /who /list /nick /me /msg /info
    client                      /invite /kick /wake /archive /help, and text without a
                                slash                        parse_client

`/arc info set` replaces the information of the session's own member, whether the agent or a
person in the session's chat writes it. In a client `/info set` with no nick replaces the
person's own, and `/info set nick {json}` another member's, which people may do.

A parser returns one of the command shapes below, or raises `ArcError` with a sentence for
whoever wrote the line. Whether the command is allowed and what it does is decided where it
is carried out. In a client a missing channel means the channel in view (`channel` None).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from calu.arc.model import WAKES, ArcError, Wake, channel_name, extra_json, nick_name

PREFIX = "/arc"
"""What a line of an agent or of a person in a session's chat starts with."""

AGENT_USAGE = (
    'write "/arc #channel your message", "/arc msg #channel nick message" (to one member), '
    '"/arc who #channel", "/arc history #channel [N]" (the newest N messages, at most 100), '
    '"/arc info #channel nick", "/arc info set #channel {json}" (your own information) or '
    '"/arc list". Joining, leaving and the other channel commands are a person\'s'
)

PERSON_USAGE = (
    "/arc join #channel [as nick] [wake off|mention|all] | /arc part #channel | "
    "/arc wake #channel off|mention|all | /arc nick #channel nick | /arc who #channel | "
    "/arc history #channel [N] | "
    "/arc info #channel nick | /arc info set #channel {json} | /arc msg #channel nick text | "
    "/arc list | /arc #channel text"
)

CLIENT_HELP = (
    "/join #channel [as nick] | /part | /topic text | /who | /list | /nick nick | /me text | "
    "/msg nick text | /info nick | /info set [nick] {json} | "
    "/invite session [as nick] [wake off|mention|all] | /kick nick | "
    "/wake nick off|mention|all | /archive | text without a slash posts to the channel"
)

DEFAULT_HISTORY = 20
"""How many messages `/arc history #channel` shows when no number is given."""

MAX_HISTORY = 100
"""The most messages one `/arc history` shows."""

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
"""A line that may open or close a fenced block: its marker, and the rest of the line."""

_PEOPLE_ONLY = frozenset({"join", "part", "wake", "nick", "invite", "kick", "topic", "archive"})


@dataclass(frozen=True)
class Say:
    """Post a line to a channel; `me` for a line in the third person (`/me`).

    With `to` the line is a direct message to that member of the channel (`/msg`).
    """

    channel: str | None
    text: str
    me: bool = False
    to: str | None = None


@dataclass(frozen=True)
class Info:
    """Show what `calu.arc.info.member_info` tells about a member of a channel."""

    channel: str | None
    nick: str


@dataclass(frozen=True)
class SetInfo:
    """Replace the information attached to a member.

    `nick` None means the session's own member, or in a client the person.
    """

    channel: str | None
    extra: dict[str, Any]
    nick: str | None = None


@dataclass(frozen=True)
class Who:
    """List the members of a channel."""

    channel: str | None


@dataclass(frozen=True)
class History:
    """Show the newest `count` messages of a channel, also those from before the join."""

    channel: str
    count: int = 20


@dataclass(frozen=True)
class ListChannels:
    """List channels.

    In a session, for its agent or a person in its chat, those the session is in; in a
    client all that are not archived.
    """


@dataclass(frozen=True)
class Join:
    """Join into a channel.

    In a session's chat the session's conversation joins, in a client the person. `nick`
    and `wake` None take the defaults.
    """

    channel: str
    nick: str | None = None
    wake: Wake | None = None


@dataclass(frozen=True)
class Part:
    """Leave a channel (a session's conversation, or the person)."""

    channel: str | None


@dataclass(frozen=True)
class SetWake:
    """Change when a channel may start a turn. `nick` None means the session's own member."""

    channel: str | None
    wake: Wake
    nick: str | None = None


@dataclass(frozen=True)
class Rename:
    """Give a member another nick: the session's own member, or in a client the person."""

    channel: str | None
    nick: str


@dataclass(frozen=True)
class Topic:
    """Set a channel's topic; "" clears it."""

    channel: str | None
    text: str


@dataclass(frozen=True)
class Invite:
    """Join a conversation into the channel in view.

    `session` is what the person typed to pick it: an id, the start of one, or a session's
    name.
    """

    session: str
    nick: str | None = None
    wake: Wake | None = None


@dataclass(frozen=True)
class Kick:
    """Take a member out of the channel in view."""

    nick: str


@dataclass(frozen=True)
class Archive:
    """Archive a channel."""

    channel: str | None


@dataclass(frozen=True)
class Help:
    """Show the commands."""


Command = (
    Say
    | History
    | Info
    | SetInfo
    | Who
    | ListChannels
    | Join
    | Part
    | SetWake
    | Rename
    | Topic
    | Invite
    | Kick
    | Archive
    | Help
)


def arc_lines(text: str) -> list[str]:
    r"""Find the `/arc` lines in a text of the main agent.

    A line counts when it starts with "/arc" at the very beginning of a line, followed by
    white space or the end of the line, and stands outside a code fence. A line inside a
    fenced block is an example or a quotation, not a command. As in Markdown, a block ends
    with a line that holds only a marker of the same character, at least as long as the one
    that opened it, and lasts to the end of the text without one. A line that starts with a
    code span of three or more backticks opens no block.

    Args:
        text: The agent's text, any number of lines.

    Returns:
        What follows "/arc" on each such line, without white space at its ends, in the
        order of the lines; "" for a bare "/arc".

    Example:
        `arc_lines("Done.\n/arc #calu-dev pushed to main\n")` is `["#calu-dev pushed to
        main"]`.
    """
    found: list[str] = []
    fence = ""
    for line in text.splitlines():
        match = _FENCE.match(line)
        marker, rest = match.groups() if match else ("", "")
        if fence:
            if marker.startswith(fence) and not rest.strip():
                fence = ""
            continue
        if marker and not (marker[0] == "`" and "`" in rest):
            fence = marker
            continue
        if line == PREFIX or line.startswith((PREFIX + " ", PREFIX + "\t")):
            found.append(line[len(PREFIX) :].strip())
    return found


def _wake(word: str) -> Wake:
    """Read a `wake` value.

    Args:
        word: The word as typed.

    Returns:
        The value.

    Raises:
        ArcError: If the word is not off, mention or all.
    """
    for wake in WAKES:
        if word.lower() == wake:
            return wake
    raise ArcError(f"{word!r} is no wake setting: off, mention or all")


def _options(words: list[str], usage: str) -> tuple[str | None, Wake | None]:
    """Read the options "as NICK" and "wake VALUE" in any order.

    Args:
        words: The words after the command's fixed arguments.
        usage: The usage line for an error.

    Returns:
        The nick and the wake value; None for each that is not given.

    Raises:
        ArcError: If a word is neither option, an option lacks its value, or the nick or
            the value is not valid.
    """
    nick: str | None = None
    wake: Wake | None = None
    rest = list(words)
    while rest:
        option = rest.pop(0).lower()
        if option not in ("as", "wake") or not rest:
            raise ArcError(f"usage: {usage}")
        value = rest.pop(0)
        if option == "as":
            nick = nick_name(value)
        else:
            wake = _wake(value)
    return nick, wake


def parse_arc(arguments: str, agent: bool) -> Command:
    """Parse what follows "/arc" on a line of an agent or of a person in a session's chat.

    Args:
        arguments: The line after "/arc" (`arc_lines` gives it for an agent).
        agent: True for a line of the main agent, which has every command but join, part,
            wake and nick. False for a person, who has all of them.

    Returns:
        `Say` (with `to` for `/arc msg`), `Info`, `SetInfo` (with `nick` None: the session's
        own member), `History` (`DEFAULT_HISTORY` messages unless a number from 1 to
        `MAX_HISTORY` is given), `Who` or `ListChannels`; for a person also `Join`, `Part`,
        `SetWake` (with `nick` None) or `Rename`. Every channel is in its stored form.

    Raises:
        ArcError: If the line is none of the commands, lacks an argument, or names a
            channel or nick that is not valid. For an agent that wrote a person's command
            the message says that only a person can do that.
    """
    usage = AGENT_USAGE if agent else PERSON_USAGE
    # Split at any white space: `arc_lines` accepts a tab too, and an error below quotes `head`.
    head, *after = arguments.strip().split(None, 1) or [""]
    rest = after[0] if after else ""
    if head.startswith("#"):
        if not rest:
            raise ArcError(f"the message for {head} is missing: {usage}")
        return Say(channel_name(head), rest)
    word = head.lower()
    words = rest.split()
    if word == "list" and not words:
        return ListChannels()
    if word == "who" and len(words) == 1:
        return Who(channel_name(words[0]))
    if word == "history" and 1 <= len(words) <= 2:
        # `int` refuses digits such as "²" and a number of thousands of digits.
        number = len(words) == 2 and re.fullmatch(r"\d{1,9}", words[1])
        count = int(words[1]) if number else -1
        if len(words) == 2 and not 1 <= count <= MAX_HISTORY:
            raise ArcError(f"/arc history takes a number of messages from 1 to {MAX_HISTORY}")
        return History(channel_name(words[0]), count if len(words) == 2 else DEFAULT_HISTORY)
    if word == "msg" and len(words) >= 3:
        channel, nick, text = rest.split(None, 2)
        return Say(channel_name(channel), text.strip(), to=nick_name(nick))
    if word == "info" and words[:1] == ["set"]:
        if len(words) < 3:
            raise ArcError(f"/arc info set needs a channel and a JSON object: {usage}")
        channel, extra = rest.split(None, 2)[1:]
        return SetInfo(channel_name(channel), extra_json(extra))
    if word == "info" and len(words) == 2:
        return Info(channel_name(words[0]), nick_name(words[1]))
    if agent:
        if word in _PEOPLE_ONLY:
            raise ArcError(f"only a person can {word}: {usage}")
        raise ArcError(usage)
    if word == "join" and words:
        nick, wake = _options(words[1:], PERSON_USAGE)
        return Join(channel_name(words[0]), nick, wake)
    if word == "part" and len(words) == 1:
        return Part(channel_name(words[0]))
    if word == "wake" and len(words) == 2:
        return SetWake(channel_name(words[0]), _wake(words[1]))
    if word == "nick" and len(words) == 2:
        return Rename(channel_name(words[0]), nick_name(words[1]))
    raise ArcError(f"usage: {usage}")


def parse_client(line: str) -> Command:
    """Parse a line a person typed in an ARC client.

    Text without a slash posts to the channel in view. "//" at the start posts a text that
    begins with one slash.

    Args:
        line: The line as typed.

    Returns:
        The command. `channel` is None where the person named none: the client takes the
        channel in view. `/msg nick text` is a `Say` with `to`; `/info nick` an `Info`;
        `/info set {json}` a `SetInfo` for the person, `/info set nick {json}` one for
        that member.

    Raises:
        ArcError: If the line is empty, the command is not known or lacks an argument, or a
            channel, nick, wake value or JSON object is not valid.
    """
    text = line.strip()
    if not text:
        raise ArcError("nothing to send")
    if text.startswith("//"):
        return Say(None, text[1:])
    if not text.startswith("/"):
        return Say(None, text)
    head, _, rest = text[1:].partition(" ")
    rest = rest.strip()
    word = head.lower()
    words = rest.split()
    match word:
        case "help" | "?":
            return Help()
        case "list":
            return ListChannels()
        case "who" | "names" if len(words) <= 1:
            return Who(channel_name(words[0]) if words else None)
        case "join" if words:
            nick, wake = _options(words[1:], "/join #channel [as nick]")
            if wake is not None:
                raise ArcError("wake is for agents: /invite session [wake ...]")
            return Join(channel_name(words[0]), nick)
        case "part" | "leave" if len(words) <= 1:
            return Part(channel_name(words[0]) if words else None)
        case "archive" if len(words) <= 1:
            return Archive(channel_name(words[0]) if words else None)
        case "topic":
            return Topic(None, rest)
        case "nick" if len(words) == 1:
            return Rename(None, nick_name(words[0]))
        case "me" if rest:
            return Say(None, rest, me=True)
        case "msg" if len(words) >= 2:
            nick, text = rest.split(None, 1)
            return Say(None, text.strip(), to=nick_name(nick))
        case "info" if words[:1] == ["set"]:
            after = rest.split(None, 1)[1] if len(words) > 1 else ""
            if not after or after.startswith("{"):
                return SetInfo(None, extra_json(after or "?"))
            nick, _, extra = after.partition(" ")
            return SetInfo(None, extra_json(extra.strip() or "?"), nick_name(nick))
        case "info" if len(words) == 1:
            return Info(None, nick_name(words[0]))
        case "invite" if words:
            nick, wake = _options(words[1:], "/invite session [as nick] [wake off|mention|all]")
            return Invite(words[0], nick, wake)
        case "kick" if len(words) == 1:
            return Kick(nick_name(words[0]))
        case "wake" if len(words) == 2:
            return SetWake(None, _wake(words[1]), nick_name(words[0]))
        case _:
            raise ArcError(f"unknown or incomplete command /{word}. {CLIENT_HELP}")
