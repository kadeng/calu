"""The write log of a session, and the attribution of a found change to its cause.

A session finds some changes of files only after they were written: when a shell command
ends, it compares the files of the command's checkouts with what they were when the
command's check began. Several agents work at the same time, so the change need not be the
command's. This module keeps what the session knows about its tool calls. From that it
decides whose change a found change is (`agent/records/notes/checker-notes-attribution.md`,
section 7):

    rule  condition                                        the change is
    1     the edit checkers judged this change already     nobody's: it is skipped
          (the same file, bytes before and bytes now),
          or judged its parts: recorded edit calls and
          changes judged after their write lead from the
          bytes before to the bytes now, and the last of
          them was judged after its write
    2     the same, and the last of them is an edit call   those calls' (`Cause.EDITS`)
    3     an edit call of the file is still open           looked at again when it closes
    3a    the file holds the content a person's editor     the person's (`Cause.USER_SAVE`):
          saved, reported after the command's check        it is not checked
          began (`WriteLog.user_saved`)
    4a    no command of another agent ran in the file's    the command's agent's
          checkout while the command ran                   (`Cause.COMMAND`)
    4     an agent edited or ran a command in the file's   that agent's (`Cause.WORKTREE`)
          checkout last
    5     nothing of the above                             unknown (`Cause.UNKNOWN`)

A long command shows why rule 1 looks at the parts. While it runs, a subagent edits a file and
then changes it with a command of its own. That command's end finds the second change alone,
and it is checked. The end of the long command finds both as one change.

Rules 1, 2 and 3a are exact: they compare SHA-256 hashes of file contents. Rules 4a and 4 are
heuristics.

Rules 1 to 3a need a record that is there. A lost record therefore skips no check. Rules 2,
3a and 4a need the record of the command, and so does rule 1 for a change judged in parts.
Without it such a change still goes to the last agent of the file's checkout (rule 4).
Without that agent the cause is unknown (rule 5). In both cases the change is checked.

The saves come from `human_diffs.add`. The session enters a save only if the file holds the
saved text when the request arrives, with the hash of the file's bytes. The VSCode extension
sends the request after a save. The JetBrains plugin sends it when the IDE is about to write
the file, so its saves can be missing from the log. A save reported after the look that
found the change explains nothing: that change was attributed already.

`WriteLog` holds the data: one log per run of a session, in memory, of bounded size.
`attribute` makes the decision; it is a function that only reads the log. The module
imports nothing from calu and reads no file: the session gives it the hashes.
"""

from __future__ import annotations

import enum
from collections import OrderedDict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path

ABSENT = ""
"""The content hash of a file that does not exist."""

CALLS_KEPT = 256
"""How many edit calls and how many commands a `WriteLog` keeps; the oldest goes first."""

CONTENTS_KEPT = 1024
"""How many checked changes a `WriteLog` keeps; the oldest goes first."""


@dataclass
class EditRecord:
    """One call of an edit tool (Edit, Write, MultiEdit, NotebookEdit)."""

    tool_use_id: str
    """Claude's id of the call."""
    agent: str | None
    """The protocol id of the agent that made the call; None for the main agent."""
    file: str
    """The edited file, as the session names files in this log."""
    sha_before: str
    """The SHA-256 of the file's bytes when the call's check began; `ABSENT` for no file."""
    sha_expected: str | None
    """The SHA-256 of the content the tool input produces from those bytes; None if it
    cannot be predicted."""
    whole: bool
    """True for a call that replaces the whole content (Write): its result does not depend
    on the bytes before."""
    opened: int
    """The log's position when the call's check began."""
    closed: int | None = None
    """The log's position when the call ended; None while it is open."""
    sha_after: str | None = None
    """The SHA-256 of the file's bytes read when the call ended (`ABSENT` for no file);
    None while the call is open, and for a file that could not be read."""

    def step(self) -> tuple[str | None, str] | None:
        """Say which change of content this call provably made.

        The call made a change only if the file held the predicted content when the call
        ended. If the file holds other bytes, something else wrote to it as well. A call
        whose result cannot be predicted proves nothing.

        Returns:
            (hash of the content before, hash of the content after). The first is None for
            a call that replaces the whole content, so it applies from any starting content.
            The result is None for an open call. It is also None for a call whose file did
            not hold the predicted content at its end.
        """
        if self.closed is None or self.sha_after is None or self.sha_after != self.sha_expected:
            return None
        return (None if self.whole else self.sha_before), self.sha_after


@dataclass
class CommandRecord:
    """One call of a shell tool."""

    tool_use_id: str
    """Claude's id of the call."""
    agent: str | None
    """The protocol id of the agent that made the call; None for the main agent."""
    roots: frozenset[Path]
    """The roots of the checkouts the command belongs to or writes to, as far as the
    session knows."""
    opened: int
    """The log's position when the command's check began."""
    closed: int | None = None
    """The log's position when the command ended; None while it is open."""


@dataclass(frozen=True)
class Worker:
    """The agent that edited or ran a command in a checkout last."""

    agent: str | None
    """Its protocol id; None for the main agent."""


class Cause(enum.Enum):
    """What `attribute` found out about a change. The module docstring has the rules."""

    CHECKED = "checked"
    EDITS = "edits"
    OPEN_EDIT = "open edit"
    USER_SAVE = "user save"
    COMMAND = "command"
    WORKTREE = "worktree"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Attribution:
    """Whose change a found change is."""

    cause: Cause
    """The rule that decided."""
    agent: str | None = None
    """The agent the change is attributed to; None for the main agent. With `EDITS` it is
    the agent of the last edit call of the chain. With `COMMAND` it is the command's agent.
    With `WORKTREE` it is the last agent of the checkout. For the other causes it has no
    meaning."""
    calls: tuple[str, ...] = ()
    """With `EDITS`: the ids of the edit calls that lead from the content before to the
    content now, in order."""
    alone: bool = False
    """With `COMMAND`: True if no other command at all ran in the file's checkout
    meanwhile, so the change is this one command's. False if other commands of the same
    agent ran there. The change then comes from one of that agent's commands. For a file
    outside every checkout, the commands of all checkouts count."""


@dataclass
class WriteLog:
    """What a session remembers about the tool calls that write files. See the module.

    Every method returns at once. The session changes the log from its event loop only, but
    also reads it from worker threads, without a lock (`attribute`, `saved_since`). A read
    that iterates over the log can raise `RuntimeError` there if the log changes meanwhile;
    `calu.session.found_changes._attribute` then answers `UNKNOWN`. Otherwise no method
    raises.
    """

    edits: OrderedDict[str, EditRecord] = field(default_factory=OrderedDict[str, EditRecord])
    """The edit calls by `tool_use_id`, oldest first; at most `CALLS_KEPT`."""
    commands: OrderedDict[str, CommandRecord] = field(
        default_factory=OrderedDict[str, CommandRecord]
    )
    """The shell commands by `tool_use_id`, oldest first; at most `CALLS_KEPT`."""
    last: OrderedDict[Path, Worker] = field(default_factory=OrderedDict[Path, Worker])
    """Checkout root -> the agent that edited a file of it or ran a command in it last; at
    most `CALLS_KEPT` roots."""
    checked: OrderedDict[tuple[str, str, str], None] = field(
        default_factory=OrderedDict[tuple[str, str, str], None]
    )
    """(file, SHA-256 before, SHA-256 after) for the changes the checkers of the edit route
    judged after the write, or are judging; at most `CONTENTS_KEPT`. A change is keyed by
    both contents. So a file that returns to a content checked earlier makes another change,
    and that change is checked again."""
    saves: OrderedDict[tuple[str, str], int] = field(
        default_factory=OrderedDict[tuple[str, str], int]
    )
    """(file, SHA-256 of the saved content) -> the log's position when a person's editor
    reported the save (`user_saved`); at most `CONTENTS_KEPT`, the oldest goes first."""
    position: int = 0
    """Counts the events the log was told of, so that their order is known."""

    def _next(self) -> int:
        """Advance the log's position.

        Returns:
            The new position.
        """
        self.position += 1
        return self.position

    def clear(self) -> None:
        """Forget everything: the calls, the last agents, the checked changes, the saves."""
        self.edits.clear()
        self.commands.clear()
        self.last.clear()
        self.checked.clear()
        self.saves.clear()

    def user_saved(self, file: str, sha256: str) -> None:
        """Note that a person's editor saved a file with some content.

        A second save of the same content moves it to the newest position.

        Args:
            file: The saved file, named as in the edit records.
            sha256: The SHA-256 of the file's bytes after the save, as the session read
                them when `human_diffs.add` reported the save.
        """
        self.saves.pop((file, sha256), None)
        self.saves[file, sha256] = self._next()
        while len(self.saves) > CONTENTS_KEPT:
            self.saves.popitem(last=False)

    def saved_since(self, file: str, sha256: str, since: int) -> bool:
        """Say whether a person's editor saved a file with some content after a position.

        Args:
            file: The file.
            sha256: The SHA-256 of the content.
            since: The log position; 0 for any save the log keeps.

        Returns:
            True if `user_saved` was called for this content later than `since` and the
            entry is still kept.
        """
        return self.saves.get((file, sha256), 0) > since

    def worked(self, agent: str | None, roots: Iterable[Path]) -> None:
        """Note that an agent edits a file of some checkouts or runs a command in them.

        Args:
            agent: The agent's protocol id; None for the main agent.
            roots: The roots of the checkouts.
        """
        for root in roots:
            self.last[root] = Worker(agent)
            self.last.move_to_end(root)
        while len(self.last) > CALLS_KEPT:
            self.last.popitem(last=False)

    def last_agent(self, root: Path | None) -> Worker | None:
        """Name the agent that edited or ran a command in a checkout last.

        Args:
            root: The checkout's root; None for a file outside every checkout.

        Returns:
            The `Worker` whose `agent` is None for the main agent; None if nothing is known
            about the checkout or the file is outside every checkout.
        """
        return None if root is None else self.last.get(root)

    def edit_begins(
        self,
        tool_use_id: str,
        agent: str | None,
        file: str,
        sha_before: str,
        sha_expected: str | None,
        whole: bool,
    ) -> None:
        """Record an edit call whose check begins. A second call for one id replaces the first.

        Args:
            tool_use_id: Claude's id of the call.
            agent: The calling agent's protocol id; None for the main agent.
            file: The edited file.
            sha_before: The hash of the file's bytes now; `ABSENT` for no file.
            sha_expected: The hash of the content the call will produce; None if unknown.
            whole: Whether the call replaces the whole content.
        """
        self.edits.pop(tool_use_id, None)
        self.edits[tool_use_id] = EditRecord(
            tool_use_id, agent, file, sha_before, sha_expected, whole, self._next()
        )
        while len(self.edits) > CALLS_KEPT:
            self.edits.popitem(last=False)

    def edit_ends(self, tool_use_id: str, sha_after: str | None) -> bool:
        """Close the record of an edit call. Only the first call for an id does anything.

        Args:
            tool_use_id: Claude's id of the call.
            sha_after: The hash of the file's bytes now; `ABSENT` for no file, None if the
                file could not be read.

        Returns:
            True if an open record was closed.
        """
        record = self.edits.get(tool_use_id)
        if record is None or record.closed is not None:
            return False
        record.closed = self._next()
        record.sha_after = sha_after
        return True

    def open_edit(self, tool_use_id: str) -> EditRecord | None:
        """Return the record of an edit call that has not ended.

        Args:
            tool_use_id: Claude's id of the call.

        Returns:
            The record; None if there is none or it is closed.
        """
        record = self.edits.get(tool_use_id)
        return record if record is not None and record.closed is None else None

    def edit_open_on(self, file: str) -> bool:
        """Say whether an edit call of a file has not ended.

        Args:
            file: The file.

        Returns:
            True if the log holds an open edit record of it.
        """
        return any(one.file == file and one.closed is None for one in self.edits.values())

    def command_begins(self, tool_use_id: str, agent: str | None, roots: Collection[Path]) -> None:
        """Record a shell command whose check begins. A second call for one id replaces the first.

        Args:
            tool_use_id: Claude's id of the call.
            agent: The calling agent's protocol id; None for the main agent.
            roots: The roots of the checkouts the command belongs to or writes to.
        """
        self.commands.pop(tool_use_id, None)
        self.commands[tool_use_id] = CommandRecord(
            tool_use_id, agent, frozenset(roots), self._next()
        )
        while len(self.commands) > CALLS_KEPT:
            self.commands.popitem(last=False)

    def command_ends(self, tool_use_id: str) -> None:
        """Close the record of a shell command. Only the first call for an id does anything.

        Args:
            tool_use_id: Claude's id of the call.
        """
        record = self.commands.get(tool_use_id)
        if record is not None and record.closed is None:
            record.closed = self._next()

    def note_checked(self, file: str, before: str, after: str) -> None:
        """Note that the checkers of the edit route judge a change of a file.

        Args:
            file: The file.
            before: The SHA-256 of the content before the change; `ABSENT` for no file.
            after: The SHA-256 of the content after it.
        """
        self.checked[file, before, after] = None
        self.checked.move_to_end((file, before, after))
        while len(self.checked) > CONTENTS_KEPT:
            self.checked.popitem(last=False)

    def forget_checked(self, file: str, before: str, after: str) -> None:
        """Take back `note_checked`, for a check that failed.

        Args:
            file: The file.
            before: The SHA-256 of the content before the change.
            after: The SHA-256 of the content after it.
        """
        self.checked.pop((file, before, after), None)

    def was_checked(self, file: str, before: str, after: str) -> bool:
        """Say whether the checkers of the edit route judged a change of a file.

        Args:
            file: The file.
            before: The SHA-256 of the content before the change.
            after: The SHA-256 of the content after it.

        Returns:
            True if `note_checked` was called for this change and the entry is still kept.
            The same content reached from another content before is another change.
        """
        return (file, before, after) in self.checked


def judged_chain(
    log: WriteLog, file: str, before: str, now: str, since: int
) -> list[EditRecord | None]:
    """Find the judged changes that lead from one content of a file to another.

    These are the edit calls, which are judged before or after their write, and the changes
    of `WriteLog.checked`. Only edit calls that ended after `since` count, and each only for
    the change it provably made (`EditRecord.step`).

    Args:
        log: The write log.
        file: The file.
        before: The hash of the content at the log position `since`.
        now: The hash of the present content.
        since: The log position from which the change is looked for.

    Returns:
        A shortest chain: the record of each edit call, and None for a change of
        `WriteLog.checked`. The first starts at `before` or replaces the whole content. Each
        next one starts at the content the one before it wrote. The last one wrote `now`.
        Empty if there is no such chain.
    """
    steps: list[tuple[EditRecord | None, str | None, str]] = []
    for record in log.edits.values():
        step = record.step()
        if record.file == file and step is not None and (record.closed or 0) > since:
            steps.append((record, step[0], step[1]))
    steps += [(None, start, end) for name, start, end in log.checked if name == file]
    # Breadth first over the contents reached; each content keeps the row that reached it.
    reached: dict[str, list[EditRecord | None]] = {before: []}
    frontier = [before]
    while frontier:
        following: list[str] = []
        for content in frontier:
            for record, start, end in steps:
                if (start is None or start == content) and end not in reached:
                    reached[end] = [*reached[content], record]
                    following.append(end)
        if now in reached:
            return reached[now]
        frontier = following
    return []


def attribute(
    log: WriteLog,
    *,
    file: str,
    root: Path | None,
    before: str,
    now: str,
    command: str,
    wait_for_edits: bool = True,
) -> Attribution:
    """Attribute a change found after a shell command to its cause.

    The rules are tried in the order of the module docstring. Nothing is changed.

    Args:
        log: The session's write log.
        file: The changed file, named as in the log's edit records.
        root: The root of the file's checkout; None for a file outside every checkout.
        before: The hash of the file's bytes when the command's check began; `ABSENT` if
            it did not exist then.
        now: The hash of its bytes now.
        command: Claude's id of the command after which the change was found.
        wait_for_edits: False skips rule 3. It is for a change that was already looked at
            again.

    Returns:
        The attribution, by the first rule that holds:

        1. `CHECKED`: the edit checkers judged this change already, or its parts, the last
           of them after its write.
        2. `EDITS`: judged changes lead from `before` to `now`, the last one an edit call.
        3. `OPEN_EDIT`: an edit call of the file is open (only with `wait_for_edits`).
        3a. `USER_SAVE`: a person's editor saved the file with the content `now`, reported
            after the command's check began.
        4a. `COMMAND`: no command of another agent ran in the file's checkout meanwhile;
            for a file outside every checkout, in any checkout.
        4. `WORKTREE`: the last agent that edited or ran a command in the checkout.
        5. `UNKNOWN`.

        Rules 2, 3a and 4a need the record of the command, and so does rule 1 for a change
        judged in parts. Without that record, no edit chain or save explains the change,
        and only a change that was judged as a whole is `CHECKED`. `OPEN_EDIT` does not
        need the command's record.
    """
    if log.was_checked(file, before, now):
        return Attribution(Cause.CHECKED)
    found = log.commands.get(command)
    if found is not None:
        chain = judged_chain(log, file, before, now, found.opened)
        if chain:
            last = chain[-1]
            if last is None:
                return Attribution(Cause.CHECKED)
            calls = tuple(one.tool_use_id for one in chain if one is not None)
            return Attribution(Cause.EDITS, last.agent, calls)
    if wait_for_edits and log.edit_open_on(file):
        return Attribution(Cause.OPEN_EDIT)
    if found is not None and log.saved_since(file, now, found.opened):
        return Attribution(Cause.USER_SAVE)
    if found is not None:
        others = [
            other
            for other in log.commands.values()
            if other is not found
            and (other.closed is None or other.closed > found.opened)
            and (root is None or root in other.roots)
        ]
        if all(other.agent == found.agent for other in others):
            return Attribution(Cause.COMMAND, found.agent, alone=not others)
    worker = log.last_agent(root)
    if worker is not None:
        return Attribution(Cause.WORKTREE, worker.agent)
    return Attribution(Cause.UNKNOWN)
