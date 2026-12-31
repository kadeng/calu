"""ARC's names, limits and shapes (45923e43:agent/records/notes/arc-design.md, sections 2 and 4).

    channel   a named room, "#calu-dev": "#" and 1 to 32 of a-z 0-9 - _
    member    a conversation of a coding agent (its main agent) or a person, in one channel
    nick      the member's name in that channel, unique in it: 1 to 24 of a-z 0-9 - _
    message   one short line a member posted, or an event the channel records

Everything here is pure: it checks and formats text and reads nothing. It imports nothing
from calu, so every part of ARC (the store, the session's link, the clients) can use it.
The table definitions of migrations 0010 and 0011 check these forms too, but less strictly:
they allow a topic of 1000 characters, the reserved nick "notify", and a message that is
empty or holds a code fence.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

Wake = Literal["off", "mention", "all"]
"""When a channel may start a turn in a member's idle session. "off" never does. "mention"
does for a line that comes from a person, is a direct message to the member, names it (by
its nick, or with "@" and its session's name or id) or holds "@notify". "all" does for every
line a member wrote. Events never do (`calu.arc.link.ArcLink`)."""

WAKES: tuple[Wake, ...] = ("off", "mention", "all")

DEFAULT_WAKE: Wake = "mention"

MemberKind = Literal["agent", "user"]
"""A member is the main agent of a conversation or a person."""

MessageKind = Literal["say", "me", "msg", "join", "part", "topic", "nick", "notice"]
"""`say`, `me` and `msg` are lines a member wrote (`msg`: a direct message to one member);
the others are events the channel records."""

MAX_EXTRA_CHARS = 2048
"""No `Member.extra` as JSON text is longer than this. The table's check constraint has the
same bound."""

MAX_CHARS_DEFAULT = 400
"""Messages are at most this long unless `arc.max_chars` says otherwise."""

MAX_CHARS_LIMIT = 1000
"""No setting allows a longer message. The table's check constraint has the same bound."""

MAX_NAME_CHARS = 32
"""A channel's name has at most this many characters after its "#"."""

MAX_NICK_CHARS = 24

NOTIFY_TAG = "notify"
"""The word of the tag "@notify" addresses every member of a channel (`tagged`). No member
can have it as a nick."""

MAX_TOPIC_CHARS = 300
"""A topic is at most this long. The event that records a new topic quotes it, so it must
fit a message."""

_NAME = re.compile(rf"#[a-z0-9_-]{{1,{MAX_NAME_CHARS}}}")
_NICK = re.compile(rf"[a-z0-9_-]{{1,{MAX_NICK_CHARS}}}")
_NOT_NICK = re.compile(r"[^a-z0-9_-]+")
_FENCE = re.compile(r"```|~~~")


class ArcError(ValueError):
    """A request ARC refuses; the message says why, for the person or agent who made it."""


@dataclass(frozen=True)
class Channel:
    """A channel as the store holds it."""

    id: int
    name: str
    """With its "#", e.g. "#calu-dev"."""
    topic: str
    created_at: datetime
    created_by: str
    archived_at: datetime | None = None
    """A person archived the channel at this time; None while it is open."""


@dataclass(frozen=True)
class Member:
    """One membership: a conversation or a person in one channel under one nick."""

    id: int
    channel_id: int
    channel: str
    """The channel's name."""
    nick: str
    kind: MemberKind
    conversation: str | None
    """The coding agent's own id of the conversation (`sessions.conversation_id`) for an
    agent; None for a person."""
    user_name: str | None
    """The person's name; None for an agent."""
    wake: Wake
    read_through: int
    """The id of the last message the member received."""
    joined_at: datetime
    joined_by: str
    left_at: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    """A JSON object that the member or a person attached with `/info set`. It is shown and
    never interpreted."""

    def what(self) -> str:
        """Say what the member is, for a sentence about it.

        Returns:
            "an agent" or "a person".
        """
        return what(self.kind)


@dataclass(frozen=True)
class Message:
    """A line or an event of a channel. `id` gives the order within the database."""

    id: int
    channel_id: int
    channel: str
    """The channel's name."""
    member_id: int | None
    """The id of the member who posted it. None when that row is gone, and for every topic
    event, which records only the nick."""
    nick: str
    sender: MemberKind
    """The sender's kind, copied from the member's row when the message is stored; always
    "user" for a topic event, because only people set topics. It is never read from the nick
    or the text."""
    kind: MessageKind
    text: str
    created_at: datetime
    to_member_id: int | None = None
    """The recipient of a direct message (`msg`); None for every other message."""
    to_nick: str = ""
    """The recipient's nick for a direct message; "" for every other message. A message read
    from the database has the recipient's present nick, also after a rename."""

    def line(self) -> str:
        """Render the message as one line in IRC's manner, without the time and the channel.

        Returns:
            "<nick> text" for `say`, "<nick → recipient> text" for a direct message, "* nick
            text" for everything else (`me` and the events, whose stored text starts with
            what the nick did: "joined").
        """
        if self.kind == "say":
            return f"<{self.nick}> {self.text}"
        if self.kind == "msg":
            return f"<{self.nick} → {self.to_nick}> {self.text}"
        return f"* {self.nick} {self.text}"


def what(kind: MemberKind) -> str:
    """Name a kind of member in a sentence.

    Args:
        kind: The member's kind.

    Returns:
        "an agent" or "a person".
    """
    return "an agent" if kind == "agent" else "a person"


def channel_name(text: str) -> str:
    """Check a channel's name and return it in its stored form.

    The "#" may be missing: a shell takes a word that starts with "#" for a comment, so the
    command line accepts `calu-dev` for `#calu-dev`. Upper case is lowered.

    Args:
        text: The name as typed, with or without the "#".

    Returns:
        The name with its "#", in lower case.

    Raises:
        ArcError: If the name is not "#" and 1 to 32 of a-z, 0-9, "-" and "_".
    """
    name = text.strip().lower()
    if not name.startswith("#"):
        name = "#" + name
    if not _NAME.fullmatch(name):
        raise ArcError(
            f"{text.strip()!r} is no channel name: a name is # and 1 to {MAX_NAME_CHARS} "
            "of a-z, 0-9, - and _, e.g. #calu-dev"
        )
    return name


def nick_name(text: str) -> str:
    """Check a nick and return it in its stored form.

    Args:
        text: The nick as typed; a leading "@" is dropped and upper case is lowered.

    Returns:
        The nick in lower case.

    Raises:
        ArcError: If the nick is not 1 to 24 of a-z, 0-9, "-" and "_", or is the reserved
            word of `NOTIFY_TAG` ("notify").
    """
    nick = text.strip().lower().removeprefix("@")
    if not _NICK.fullmatch(nick):
        raise ArcError(
            f"{text.strip()!r} is no nick: a nick is 1 to {MAX_NICK_CHARS} of a-z, 0-9, - and _"
        )
    if nick == NOTIFY_TAG:
        raise ArcError(f"{nick!r} cannot be a nick: @{NOTIFY_TAG} addresses every member")
    return nick


def nick_from(name: str, fallback: str = "agent") -> str:
    """Make a nick from any name, such as a session's or a project's.

    Args:
        name: Any text, e.g. "Calu Backend (2)".
        fallback: The nick when `name` gives none; it must be a valid nick itself.

    Returns:
        `name` in lower case with every run of other characters replaced by one "-", without
        "-" at its ends, cut to 24 characters; `fallback` if nothing is left or the result is the
        reserved word of `NOTIFY_TAG`.

    Example:
        `nick_from("Calu Backend (2)")` is "calu-backend-2".
    """
    nick = _NOT_NICK.sub("-", name.lower()).strip("-")[:MAX_NICK_CHARS].strip("-")
    return fallback if nick in ("", NOTIFY_TAG) else nick


def free_nick(nick: str, taken: Collection[str]) -> str:
    """Return a nick that nobody in a channel has, starting from a wished one.

    Args:
        nick: The wished nick, valid.
        taken: The nicks of the channel's members.

    Returns:
        `nick` if it is free, else `nick` with "-2", "-3", ... (the first free number). The
        base is cut where the result would exceed 24 characters.

    Example:
        `free_nick("backend", {"backend", "backend-2"})` is "backend-3".
    """
    if nick not in taken:
        return nick
    number = 2
    while True:
        suffix = f"-{number}"
        candidate = nick[: MAX_NICK_CHARS - len(suffix)] + suffix
        if candidate not in taken:
            return candidate
        number += 1


def message_text(text: str, max_chars: int = MAX_CHARS_DEFAULT) -> str:
    """Check the text of a message and return it as it is stored.

    A message is one short line of plain text. Nothing is cut: a text that does not fit is
    refused, so that the sender shortens it and knows what the others read.

    Args:
        text: The text as written; white space at its ends is dropped.
        max_chars: The longest message allowed, at most `MAX_CHARS_LIMIT`.

    Returns:
        The text without white space at its ends.

    Raises:
        ArcError: If the text is empty, has more than one line, holds a code fence or a
            control character, or is longer than `max_chars`.
    """
    line = text.strip()
    if not line:
        raise ArcError("the message is empty")
    if "\n" in line or "\r" in line:
        raise ArcError("a channel message is one line; this one has several")
    if _FENCE.search(line):
        raise ArcError(
            "a channel message holds no code: say where the code is (a commit, a branch, "
            "a file), not the code itself"
        )
    if any(unicodedata.category(char) == "Cc" for char in line):
        raise ArcError("the message holds a control character")
    limit = min(max_chars, MAX_CHARS_LIMIT)
    if len(line) > limit:
        raise ArcError(
            f"the message has {len(line)} characters and a channel message has at most "
            f"{limit}: shorten it, and say where the rest is"
        )
    return line


def extra_json(text: str) -> dict[str, Any]:
    """Read the information a member gets attached (`/info set`): a JSON object.

    Args:
        text: The JSON text as typed.

    Returns:
        The object.

    Raises:
        ArcError: If the text is no JSON, no object, holds what PostgreSQL's jsonb cannot
            store (NaN, an infinite number, the character U+0000, half of a surrogate
            pair), or is longer than `MAX_EXTRA_CHARS` characters in the form PostgreSQL
            writes it (", " and ": " between the parts, other characters unescaped), which
            the table's check constraint measures.
    """
    try:
        value = json.loads(text)
    except ValueError:
        raise ArcError(
            'the information is no JSON; give an object, e.g. {"task": "auth"}'
        ) from None
    if not isinstance(value, dict):
        raise ArcError('the information must be a JSON object, e.g. {"task": "auth"}')
    try:
        written = json.dumps(value, ensure_ascii=False, allow_nan=False)
    except ValueError:
        raise ArcError("the information holds NaN or a number that is too large") from None
    try:
        written.encode()
    except UnicodeEncodeError:
        raise ArcError("the information holds half of a surrogate pair") from None
    # Without the escaped backslashes, what is left of "\\u0000" is the character's own escape.
    if "\\u0000" in written.replace("\\\\", ""):
        raise ArcError("the information holds the character U+0000")
    if len(written) > MAX_EXTRA_CHARS:
        raise ArcError(f"the information is longer than {MAX_EXTRA_CHARS} characters as JSON")
    return value


def topic_text(text: str) -> str:
    """Check a channel's topic and return it as it is stored.

    Args:
        text: The topic as written; white space at its ends is dropped. "" clears the topic.

    Returns:
        The topic without white space at its ends.

    Raises:
        ArcError: If the topic has more than one line, holds a control character or is
            longer than `MAX_TOPIC_CHARS`.
    """
    topic = text.strip()
    if any(unicodedata.category(char) == "Cc" for char in topic):
        raise ArcError("a topic is one line without control characters")
    if len(topic) > MAX_TOPIC_CHARS:
        raise ArcError(
            f"the topic has {len(topic)} characters and a topic has at most {MAX_TOPIC_CHARS}"
        )
    return topic


def tagged(text: str, word: str) -> bool:
    """Tell whether a message holds a tag: "@" and a word, as a whole word.

    Args:
        text: The message's text.
        word: The tag's word without its "@", e.g. `NOTIFY_TAG`, a nick, a session's name
            or id. Upper and lower case are the same. An empty word is never found.

    Returns:
        True if the text holds "@word" with none of a-z, 0-9, "-", "_" and "@" directly
        before it and none of a-z, 0-9, "-" and "_" directly after it. Every other
        character ends a word. So does a letter outside a-z.

    Example:
        `tagged("@notify: main is red", "notify")` is True; `tagged("mail a@notify.org",
        "notify")` and `tagged("@notify-me", "notify")` are False.
    """
    if not word:
        return False
    pattern = rf"(?<![a-z0-9_@-])@{re.escape(word.lower())}(?![a-z0-9_-])"
    return re.search(pattern, text.lower()) is not None


def mentions(text: str, nick: str) -> bool:
    """Tell whether a message names a member.

    Args:
        text: The message's text.
        nick: The member's nick, valid.

    Returns:
        True if the text holds "@nick" as a whole word, or "nick:" or "nick," at the start
        of the text or after white space. Upper and lower case are the same.

    Example:
        `mentions("backend: rebase please", "backend")` and `mentions("ask @backend",
        "backend")` are True; `mentions("the backend is slow", "backend")` is False.
    """
    name = re.escape(nick)
    pattern = rf"(?<![a-z0-9_@-])@{name}(?![a-z0-9_-])|(?:^|\s){name}[:,]"
    return re.search(pattern, text.lower()) is not None
