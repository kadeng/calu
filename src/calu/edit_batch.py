"""The edits of one message of the model to one file, checked as one change.

Requirement 115. Claude Code runs the tool calls of one message one after another: the
hook of the second edit begins when the first edit has its result. Checked one by one,
three edits of a file wait for three checks, and the checker of the first cannot see
what the third corrects. But the message reaches calu while the first edit waits for its
check: the runner learns of each tool call when the model begins to write it.

    model's message   Edit a.py #1 ─ Edit a.py #2 ─ Edit a.py #3 ─ Edit b.py ─ end
    hook of #1        waits while the model writes #2 and #3 (`MessageWatch.rest`), then
                      one check of #1 + #2 + #3 as one change of a.py
    hook of #2, #3    answered from that check, if the file holds what the check
                      expected and the call is the one that was judged (`Kept.fits`)
    hook of b.py      a check of its own, as before

Which calls join an edit (`joining`): the Edit and MultiEdit calls of the same file that
follow it directly. The first call of any other kind ends the batch: an edit of another
file, a command, a read, a Write. What comes after it is checked when its own hook comes,
and can begin a batch of its own.

The wait must cost an edit that stands alone next to nothing. In 3,542 messages with
edits of real sessions (2026-12-19, `test-plan.md` AV7) a same-file edit followed an edit
in 32 % of the cases; in the others another tool, an edit of another file or the end of
the message followed. So the wait ends as soon as it is known that nothing joins:

    the message ends                                at once
    the model begins a call of another tool         at once: its name comes first
    it begins an Edit of another file               when the `file_path` of its input has
                                                    arrived, which the model writes first
    it begins an Edit of this file                  the wait goes on until that edit is
                                                    written in full: it joins. Waiting for
                                                    it loses no time, because its own hook
                                                    could not begin earlier either
    ... whose texts would exceed the size limit     at once: it would be cut off anyway

The longest wait for each further call is a setting (`changes.edit_batch_wait_s`). The
batch also ends before the edit that takes its texts over the size limit, and before an
edit whose result cannot be predicted (`predicted`).

This module holds the parts without a session: what a runner knows of the message an
agent's model is writing (`MessageWatch`), the rule above, the predicted contents, and
the record kept for the later edits (`Kept`). `calu.session.edit_batches` connects them
to the gate. A runner without knowledge of the message's end, such as the real one for
a subagent or with `claude.stream_partial` off, notes nothing, and every edit is then
checked by itself.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio

from calu.checkers.model import CheckDecision

BATCH_TOOLS = frozenset({"Edit", "MultiEdit"})
"""The tools whose calls can be checked together: each replaces texts in a file."""

type Applied = Callable[[str, Mapping[str, Any], bytes | None], bytes | None]
"""Predicts a file's content after an edit tool's call from the tool's name, its input
and the content before; None if it cannot (`calu.honesty.expected_edit`)."""

ANNOUNCE_WAIT_S = 0.3
"""How long a hook waits for its own call to be announced. The announcement and the hook
travel on different paths, and the hook can be the faster one."""

FILE_PATH = re.compile(r'"file_path"\s*:\s*("(?:[^"\\]|\\.)*")')
"""The `file_path` of a tool call's input in the JSON text the model has written so far."""

INPUT_HEAD_CHARS = 4096
"""How much of a begun call's input is kept to find its `file_path`: the model writes
that key first."""


@dataclass(frozen=True)
class Announced:
    """One tool call of a message, as the model wrote it."""

    tool_use_id: str
    name: str
    input: Mapping[str, Any]


@dataclass
class Begun:
    """A tool call the model has begun to write and not finished."""

    name: str
    """The tool."""
    file_path: str | None = None
    """The `file_path` of its input, once the model has written it."""
    size: int = 0
    """The characters of its input written so far."""
    head: str = ""
    """The first `INPUT_HEAD_CHARS` of its input, as JSON text."""


@dataclass
class _Message:
    """The message an agent's model is writing, or wrote last."""

    calls: list[Announced] = field(default_factory=list[Announced])
    """Its tool calls that are written in full, in their order."""
    begun: dict[str, Begun] = field(default_factory=dict[str, Begun])
    """Id -> the calls the model has begun to write and not finished, in their order."""
    ended: bool = False


def joining(
    later: Sequence[Announced],
    begun: Sequence[Begun],
    ended: bool,
    same_file: Callable[[object], bool],
    room: int,
) -> tuple[list[Announced], bool]:
    """Choose the calls of a message that are checked together with an edit before them.

    Args:
        later: The calls the model wrote after that edit, in their order.
        begun: The calls the model has begun and not finished, in their order.
        ended: Whether the message has ended.
        same_file: Says whether a `file_path` names the file of the first edit.
        room: The characters the texts of further edits may have before the batch is
            over its size limit.

    Returns:
        (the calls that join: the Edit and MultiEdit calls of the same file up to the
        first call of any other kind; whether a call that joins may still come). None
        can come when the batch has ended, when the message has ended, or when the call
        the model is writing cannot join: another tool, another file, or more text than
        `room` already. While that call's file is not known, it may still join.
    """
    joined: list[Announced] = []
    for call in later:
        if call.name not in BATCH_TOOLS or not same_file(call.input.get("file_path")):
            return joined, False
        joined.append(call)
    if not begun:
        return joined, not ended
    coming = begun[0]
    used = sum(texts_size(call) for call in joined)
    fits = coming.name in BATCH_TOOLS and coming.size <= room - used
    return joined, fits and (coming.file_path is None or same_file(coming.file_path))


class MessageWatch:
    """What a runner knows of the message each agent's model is writing.

    The runner notes five things as they reach it: a message begins, the model begins a
    tool call, a piece of that call's input arrives, the call is written in full, the
    message ends. A runner that does not learn of the beginning and the end notes
    nothing for that agent, and `rest` then answers with no call.
    """

    def __init__(self) -> None:
        """Start with no message of any agent."""
        self._messages: dict[str | None, _Message] = {}
        self._changed = anyio.Event()

    def _note(self) -> None:
        """Wake everyone who waits in `rest`."""
        self._changed.set()
        self._changed = anyio.Event()

    def begins(self, agent: str | None) -> None:
        """Note that an agent's model begins a message; the one before it is forgotten.

        Args:
            agent: The agent's id; None for the main agent.
        """
        self._messages[agent] = _Message()
        self._note()

    def tool_begins(self, agent: str | None, tool_use_id: str, name: str) -> None:
        """Note that the model begins to write a tool call.

        Args:
            agent: The agent's id; None for the main agent.
            tool_use_id: The call's id.
            name: The tool's name.
        """
        message = self._messages.get(agent)
        if message is not None and not any(c.tool_use_id == tool_use_id for c in message.calls):
            message.begun[tool_use_id] = Begun(name)
            self._note()

    def input_grows(self, agent: str | None, tool_use_id: str, piece: str) -> None:
        """Note a further piece of the input of a tool call the model is writing.

        The input arrives as JSON text. Its `file_path` is read from the text as soon
        as the value is complete, long before the call is.

        Args:
            agent: The agent's id; None for the main agent.
            tool_use_id: The call's id; a call that was not noted as begun is ignored.
            piece: The next characters of the input.
        """
        message = self._messages.get(agent)
        call = message.begun.get(tool_use_id) if message is not None else None
        if call is None:
            return
        call.size += len(piece)
        if call.file_path is not None:
            return
        call.head = (call.head + piece)[:INPUT_HEAD_CHARS]
        found = FILE_PATH.search(call.head)
        if found is not None:
            with contextlib.suppress(ValueError):
                call.file_path = str(json.loads(found[1]))
        self._note()

    def announced(self, agent: str | None, call: Announced) -> None:
        """Note a tool call that the model has written in full.

        Ignored for an agent whose message was not noted as begun.

        Args:
            agent: The agent's id; None for the main agent.
            call: The call.
        """
        message = self._messages.get(agent)
        if message is None:
            return
        message.begun.pop(call.tool_use_id, None)
        message.calls.append(call)
        self._note()

    def ends(self, agent: str | None) -> None:
        """Note that an agent's message has ended.

        Args:
            agent: The agent's id; None for the main agent.
        """
        message = self._messages.get(agent)
        if message is not None:
            message.ended = True
            self._note()

    async def rest(
        self,
        agent: str | None,
        tool_use_id: str,
        same_file: Callable[[object], bool],
        wait_s: float,
        room: int,
    ) -> tuple[list[Announced], str]:
        """Wait for the calls of an agent's message that join an edit, and return them.

        Args:
            agent: The agent's id; None for the main agent.
            tool_use_id: The id of the edit whose check is about to begin.
            same_file: Says whether a `file_path` names the file of that edit.
            wait_s: The longest wait for each further call: the time counts anew when a
                call has joined.
            room: The characters the texts of further edits may have (`joining`).

        Returns:
            (the calls after the edit that are checked with it (`joining`); why the wait
            ended, for the log). It ends when no further call can join, or when no call
            joined for `wait_s`. No call and no wait if no message of the agent is
            known. If the message does not hold the edit yet, the wait for it is
            `ANNOUNCE_WAIT_S` at most.
        """
        joined: list[Announced] = []
        known = 0
        deadline = anyio.current_time() + wait_s
        announce_by = anyio.current_time() + min(wait_s, ANNOUNCE_WAIT_S)
        while True:
            message = self._messages.get(agent)
            if message is None:
                return [], "the runner knows no message of this agent"
            ids = [call.tool_use_id for call in message.calls]
            if tool_use_id in ids:
                later = message.calls[ids.index(tool_use_id) + 1 :]
                begun = list(message.begun.values())
                joined, more = joining(later, begun, message.ended, same_file, room)
                if len(joined) > known:
                    known, deadline = len(joined), anyio.current_time() + wait_s
                until = deadline
                if not more:
                    return joined, _why_over(later, joined, begun, message.ended)
            else:
                # The hook was faster than the announcement of its own call.
                until = announce_by
                if message.ended:
                    return [], "the message ended without this call"
            if anyio.current_time() >= until:
                return joined, "the longest wait passed"
            changed = self._changed
            with anyio.move_on_at(until):
                await changed.wait()


def _why_over(
    later: Sequence[Announced], joined: Sequence[Announced], begun: Sequence[Begun], ended: bool
) -> str:
    """Say in a few words why no further call can join an edit (`joining`).

    Args:
        later: The calls written after the edit.
        joined: Those of them that join.
        begun: The calls the model has begun and not finished.
        ended: Whether the message has ended.

    Returns:
        The reason, for a line of the debug log.
    """
    if len(joined) < len(later):
        return f"a call that does not join followed ({later[len(joined)].name})"
    if begun:
        return f"the model began a call that cannot join ({begun[0].name})"
    return "the message ended" if ended else "nothing more can join"


def texts_size(call: Announced) -> int:
    """Measure the texts an Edit or MultiEdit call replaces and writes.

    Args:
        call: The call.

    Returns:
        The characters of all its `old_string` and `new_string` values together.
    """
    return sum(
        len(str(edit.get("old_string", ""))) + len(str(edit.get("new_string", "")))
        for edit in parts(call)
    )


def parts(call: Announced) -> list[Mapping[str, Any]]:
    """List the replacements of an Edit or MultiEdit call.

    Args:
        call: The call.

    Returns:
        One mapping with `old_string`, `new_string` and maybe `replace_all` for each
        replacement, in their order; empty for an input of another shape.
    """
    if call.name == "Edit":
        return [call.input]
    edits = call.input.get("edits")
    if not isinstance(edits, list):
        return []
    return [edit for edit in edits if isinstance(edit, Mapping)]  # pyright: ignore[reportUnknownVariableType]


def predicted(
    before: bytes, calls: Sequence[Announced], limit: int, apply: Applied
) -> tuple[list[Announced], list[bytes]]:
    """Predict the file's content before each edit of a batch, and cut the batch to size.

    Args:
        before: The file's bytes now, before the first edit.
        calls: The first edit and the calls that join it (`joining`), in their order.
        limit: The most characters the replaced and written texts of the batch may have
            together (`texts_size`).
        apply: Predicts the file's content after one call (`calu.honesty.expected_edit`).

    Returns:
        (the calls that stay in the batch; for each of them the content the file has
        before it runs, if the ones before it ran as predicted). The batch ends before
        the first call that takes it over `limit` or whose result cannot be predicted
        (its text is not in the file, for example). The first call always stays.
    """
    kept: list[Announced] = []
    contents: list[bytes] = []
    size = 0
    for call in calls:
        size += texts_size(call)
        if kept and size > limit:
            break
        after = apply(call.name, call.input, before)
        if after is None and kept:
            break
        kept.append(call)
        contents.append(before)
        if after is None:
            break
        before = after
    return kept, contents


def combined_input(file_path: str, calls: Sequence[Announced]) -> dict[str, Any]:
    """Build the input of one MultiEdit that does what the edits of a batch do in a row.

    Args:
        file_path: The file, as the first edit names it.
        calls: The batch's calls.

    Returns:
        The input: `file_path` and `edits`, every replacement of every call in order.
    """
    edits = [dict(edit) for call in calls for edit in parts(call)]
    return {"file_path": file_path, "edits": edits}


@dataclass(frozen=True)
class Kept:
    """The decision about a batch, kept for one of its edits after the first."""

    position: int
    """Which edit of the batch this is, counted from 1; the first one is not kept."""
    size: int
    """How many edits the batch has."""
    decision: CheckDecision
    """The checkers' decision about the batch: an approval or a denial."""
    rules: str | None
    """What the allow and deny lists found for the batch's file (`calu.gate.Decided.rules`)."""
    path: Path
    """The file."""
    input: Mapping[str, Any]
    """The call's input as the batch judged it."""
    before_sha256: str
    """The SHA-256 of the content the file has before this edit, if the edits before it
    ran as the check expected."""

    @classmethod
    def of(
        cls,
        position: int,
        size: int,
        decision: CheckDecision,
        rules: str | None,
        path: Path,
        tool_input: Mapping[str, Any],
        before: bytes,
    ) -> Kept:
        """Build the record for one later edit of a batch.

        Args:
            position: Which edit of the batch it is, counted from 1.
            size: How many edits the batch has.
            decision: The decision about the batch.
            rules: What the allow and deny lists found for the batch.
            path: The file.
            tool_input: The edit's input as the batch judged it.
            before: The content the file has before this edit, as predicted.

        Returns:
            The record, with the SHA-256 of `before`.
        """
        digest = hashlib.sha256(before).hexdigest()
        return cls(position, size, decision, rules, path, dict(tool_input), digest)

    def fits(self, tool_input: Mapping[str, Any], present: bytes | None) -> bool:
        """Say whether the kept decision is about the call that is about to run.

        Args:
            tool_input: The call's input as its hook gives it.
            present: The file's bytes now; None if it cannot be read.

        Returns:
            True if the input is the one that was judged and, for an approval, the file
            holds exactly what the check expected at this point. A denial needs no
            content: the edits before this one were denied with it, so the file is not
            what an approval would expect.
        """
        if dict(tool_input) != dict(self.input):
            return False
        if not self.decision.decision.approves:
            return True
        return present is not None and hashlib.sha256(present).hexdigest() == self.before_sha256
