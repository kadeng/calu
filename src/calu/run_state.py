"""What a `calu.session.Session` knows about one run: one Claude session from `start` to its end.

A `Session` object outlives runs (`Session.start` may be called again after a run ended). The
fields that describe one run are collected here. A new run starts from the defaults of
`RunState`. A field is carried into the next run only where `RunState.following` names it:

    Session.__init__ ── RunState.before_first_run() ──► no run, `run_done` is set
    Session.start    ── previous.following(tg)      ──► a fresh RunState; carried over: see there

`PerCall` holds what the session remembers about one tool call, by Claude's `tool_use_id`.

The open escalations and the hold they put on other steps are not part of a run's state: they
belong to `calu.escalations.EscalationDesk`, which a start does not replace.

This module holds data only. It does not know the session, the runner, the store or the clients.
"""

from __future__ import annotations

import itertools
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

import anyio
from anyio.abc import TaskGroup

from calu.changes import SnapshotStore
from calu.checkers.model import CodeMark
from calu.checkers.tools import StepTime
from calu.context.narrator import ClaudeOutput
from calu.dependents import ContractChange
from calu.protocol.messages import ChatImage, QueuedMessage
from calu.write_log import WriteLog

STEP_TIMES_KEPT = 500
"""How many step times a session keeps in memory for `step_times` (agent/records/PLAN.md D32)."""


@dataclass
class PendingHonesty:
    """What one tool call changes in the session's honesty state if it succeeds.

    The gate's checkers judge a step before it runs. Their marks and the verification of an
    edit are kept here and applied to `calu.honesty.HonestyState` only after the tool result
    arrived without error (`Session`); a denied or failed call discards the record.
    """

    marks: list[tuple[str, list[CodeMark], list[CodeMark]]] = field(
        default_factory=list[tuple[str, list[CodeMark], list[CodeMark]]]
    )
    """(checker name, its `marks_dirty`, its `marks_clean`) for each run of the honesty checker
    that wrote marks. Marks of other checkers are not kept (agent/records/PLAN.md D224)."""
    edit_path: str | None = None
    """The file an Edit, Write, MultiEdit or NotebookEdit call targets, as the tool names it;
    None for every other call."""
    expected_sha256: str | None = None
    """The SHA-256 of the content the edit produces, computed before the checkers judged it
    (`HonestyState.expect_edit`); None if it could not be predicted."""
    checked: bool = False
    """True if the honesty checker judged the edit and every checker of the edit route approved
    it (agent/records/PLAN.md D224): only then does the edit verify its file."""
    recheck_shown: tuple[int, ...] = ()
    """The ids of some units to judge again: those that the honesty note of the edit's
    checkers showed with their contract (`HonestySnapshot.recheck_shown`). A verified edit
    settles only these (`HonestyState.record_edit`)."""
    clean_commit: bool = False
    """True for a plain `git commit` that the gate decided while the honesty state was clean."""
    head_before: str | None = None
    """HEAD before a `clean_commit` ran; the commit is certified only if HEAD moved."""
    root: Path | None = None
    """The checkout a `clean_commit` runs in (D251); None for the session directory."""
    marks_root: Path | None = None
    """The root of the checkout where the call's checkers had their read tools
    (`calu.session.honesty_states._step_root`); None for the session directory. A path in
    `marks` is read from there (`calu.honesty.mark_place`)."""
    contracts: list[ContractChange] = field(default_factory=list[ContractChange])
    """For an edit with `honesty.dependents` on: the units whose contract the edit changes
    (`calu.session.dependents._contract_answers`). After the edit succeeded, the code that
    uses them is recorded as to judge again."""
    same_contracts: list[str] = field(default_factory=list[str])
    """The definitions ("path:dotted.name") whose signature or doc comment the edit changes
    while, by the honesty checker of the edit, their contract stays as it was. The code that
    uses them keeps its status; the session only logs them."""
    by_user: bool = False
    """True for a save of the user (`calu.session.human_edits._check_written`): its marks do
    not count for the notice that asks Claude to settle the open marks."""


@dataclass(frozen=True)
class Window:
    """The snapshot of one checkout taken before an approved command (D31, D251)."""

    store: SnapshotStore
    """The snapshot repository of that checkout (`RunState.snapshots` for the main one)."""
    prefix: str
    """What is put before the checkout's paths to make them relative to the session directory:
    "" for the main checkout, `.claude/worktrees/wta/` for a nested worktree, the absolute root
    with "/" for a worktree outside the project."""
    tree: str
    """The tree id of the snapshot."""


@dataclass
class PerCall:
    """What the session remembers about one tool call, by Claude's `tool_use_id`.

    Every field starts empty and is set and emptied on its own, at the moment the session learns
    or uses it. A record in which every field is empty says the same as no record
    (`RunState.release` removes it).
    """

    step_id: int | None = None
    """Id of the call's `steps` row; None if the row could not be stored or the call's result
    was recorded already."""
    time_seq: int | None = None
    """Sequence number of the call's entry in `RunState.times`; None once the call ended."""
    before: tuple[tuple[Window, ...], int | None, str] | None = None
    """The snapshots taken before an approved command (agent/records/PLAN.md D31): one window
    per checkout the step belongs to (D251), the `steps` row id and the checker's summary of
    the step. None if no snapshot is open for the call.
    """
    overlapped: bool = False
    """True if another command ran in one of the same checkouts while this call's snapshot was
    open, so the write set cannot be attributed to one of them."""
    changeset: str | None = None
    """The diff a commit would record, for the escalation's row; None if the call has none."""
    running: bool = False
    """True while the call is approved and has not finished."""
    pending_reason: tuple[str, str] | None = None
    """(reason, source) of an escalation the session decided on and for which `ask` has not been
    called yet; None otherwise."""
    pending_rule: str = ""
    """The temporary rule a checker suggested with that escalation (`StepVerdict.
    suggested_rule`), for the person's dialog; "" for none."""
    honesty: PendingHonesty | None = None
    """What the call changes in the honesty state once it succeeded; None if nothing, or once
    it was applied or discarded."""
    write_scope: tuple[Path, ...] | None = None
    """The roots of the checkouts the call may write to, set when its check began
    (`calu.session.tool_gate._enter_scope`). None for a call that writes nothing, such as a
    read-only tool, and once `calu.session.honesty_gate._apply_honesty` took it."""
    edits: bool = False
    """True for a call of an edit tool, from the start of its check on. While such a call
    has its `write_scope`, a background review of that checkout waits for its write
    (`calu.session.review_runs._write_coming`)."""
    written: tuple[str, ...] | None = None
    """The paths the call's measured write set names (`WriteSets.measure`), relative to the
    workspace; () for a command that wrote nothing. None when no write set was measured, and
    once `calu.session.honesty_gate._apply_honesty` took it."""

    def is_empty(self) -> bool:
        """Say whether the record holds nothing any more.

        Returns:
            True if every field has its default value.
        """
        return self == PerCall()


@dataclass
class RunState:
    """The state of one run of a `Session`. See the module docstring.

    Create one with `before_first_run` (no run yet) or `following` (a run begins). The session
    replaces its `RunState` only in `Session.start`; everything else changes the fields of the
    current one.
    """

    tg: TaskGroup | None = None
    """The task group that runs the session's tasks; None before the first run."""
    run_done: anyio.Event = field(default_factory=anyio.Event)
    """Set once the runner of this run has ended."""
    run_error: str | None = None
    """Why the runner failed, or None if it has not failed."""
    session_id: str | None = None
    """The conversation id, once known."""
    busy: bool = False  # Claude works on a turn
    checking: int = 0  # checker and narrator calls in flight
    step_seq: itertools.count[int] = field(default_factory=lambda: itertools.count(1))
    times: deque[StepTime] = field(default_factory=lambda: deque(maxlen=STEP_TIMES_KEPT))
    calls: dict[str, PerCall] = field(default_factory=dict[str, PerCall])
    """What is remembered about single tool calls, by `tool_use_id`. Calls without an id share
    the key "". Read with `peek`, write with `call`, and let `release` remove a record."""
    snapshots: SnapshotStore | None = None  # the optional write-set snapshot (D31)
    worktree_snapshots: dict[Path, SnapshotStore] = field(default_factory=dict[Path, SnapshotStore])
    """The snapshot repositories of the worktrees, by checkout root (D251), created when a
    command first runs in one; empty while `snapshots` is None."""
    # agent id (None = main agent) -> thinking and text since that agent's last tool call
    claude_outputs: dict[str | None, list[ClaudeOutput]] = field(
        default_factory=dict[str | None, list[ClaudeOutput]]
    )
    agent_prompts: dict[str, str] = field(default_factory=dict[str, str])
    """Subagent id (the id of its Agent call) -> the task Claude gave it, from the call's input;
    the review of a report it hands back reads it (D252)."""
    handed_back: dict[str, bool] = field(default_factory=dict[str, bool])
    """The subagents that handed their report back (`SubagentHandback`, D252) -> whether a
    checker or a person judged it then. At the level Unchecked nobody may have. An empty final
    result of theirs needs no review."""

    relays: list[str] = field(default_factory=list[str])
    """The user's texts for a subagent that calu asked the main agent to relay with
    `SendMessage` (`Session.send_chat`), until the relay is seen: a `SendMessage` that carries
    one of them is the user's words, not Claude's, and is not reviewed as a task."""
    writes: WriteLog = field(default_factory=WriteLog)
    """The run's edit calls and shell commands, the agent that worked in each checkout
    last, and the contents checked after their write (`calu.write_log`). The session reads
    it to decide whose change a change found after a command is. `Session.stop` empties
    it."""
    late_checks: set[anyio.Event] = field(default_factory=set[anyio.Event])
    """One event per check of written changes that has not ended yet
    (`calu.session.events._spawn_late_check`). The event is set when the check ends, or when a
    check opens an escalation, which holds commands itself. A command waits for them
    (`calu.session.found_changes._wait_late_checks`)."""
    main_turn: bool = False
    """Whether a turn of the main agent is open or about to begin: from its first sign of work,
    or a message written to it, to the turn's result. False while only background subagents
    keep the session `busy`."""
    interrupted: bool = False
    """The user interrupted the last turn and has not written since. calu then starts no turn
    of its own for a late note (`calu.session.found_changes._tell_late`)."""
    instructions_open: bool = False
    """The agent would not get all of the project's standing instructions, and nobody has decided
    yet whether it runs anyway (`calu.session.instructions`). Until then calu writes nothing to
    it: messages of the user wait in `held`."""
    subagents_stopped: bool = False
    """An interrupt came while no turn of the main agent was open. It ends the background
    subagents, and no turn result follows that would end `busy`
    (`calu.session.events._end_busy_without_turn`)."""
    unfinished: dict[str, str | None] = field(default_factory=dict[str, str | None])
    """The tool calls the runner reported and no result came for yet: id -> the id of the
    subagent that made it, None for the main agent. A call of an agent that has ended gets a
    result from calu (`calu.session.events._end_lost_calls`)."""
    turns_ended: int = 0
    """How many turns of this run have ended (`TurnResult` events)."""
    written: dict[str, int] = field(default_factory=dict[str, int])
    """The messages of `queue` that were written to Claude Code, by their id, each with the
    value of `turns_ended` when it was written. An entry leaves with its message when Claude
    takes it in (`calu.session.requests._take_from_queue`). A message whose replay was not
    seen while a whole turn after its own ended is dropped from the queue
    (`calu.session.requests._drop_unseen`)."""

    # `following` carries `queue`, `held`, `send_now` and `clock_alarm` into the next run.
    # `store_failures` and `stopping` below them start from their defaults in each run.
    queue: list[tuple[QueuedMessage, str]] = field(default_factory=list[tuple[QueuedMessage, str]])
    """The chat messages Claude has not read yet, each with the text that was sent for it."""
    held: dict[str, list[ChatImage]] = field(default_factory=dict[str, list[ChatImage]])
    """The messages of `queue` that calu still holds, by their id, with their images: queued
    for the main agent while a turn ran. When a turn ends, the oldest held message is written
    to Claude Code. If `send_now` holds ids, the messages in it are written instead (D283).
    Until then the messages can be withdrawn or sent at once (`Session.retract_queued`,
    `Session.send_queued_now`)."""
    send_now: set[str] = field(default_factory=set[str])
    """The ids of the held messages the user chose to send at once
    (`Session.send_queued_now`). The end of the interrupted turn writes these alone and
    empties the set (`calu.session.requests._release_held`). The other held messages stay
    held until the next turn ends."""
    images: dict[str, list[ChatImage]] = field(default_factory=dict[str, list[ChatImage]])
    """The images of the messages of `queue` by their id, held or not, for the stored copy of
    the queue (`calu.session.requests._store_queue`)."""
    queue_asked: tuple[str, ...] = ()
    """The ids of the messages in the copy of the queue that was last given to the store."""
    queue_stored: tuple[str, ...] = ()
    """The ids of the messages in the copy the store has confirmed. It differs from
    `queue_asked` while a write waits, after one failed, and on a database without a place
    for the queue."""
    clock_alarm: str | None = None  # a backward clock jump no human has answered yet (D32)
    store_failures: int = 0  # database writes that failed in a row (D59)
    stopping: bool = False
    """A stop of this run has begun or was asked for. A failed database write then asks for no
    other one (`calu.recorder.Recorder.failed`), and no held message is written to the agent
    any more (`calu.session.requests._release_held`)."""
    later: deque[tuple[str, Callable[[], Awaitable[None]]]] = field(
        default_factory=deque[tuple[str, Callable[[], Awaitable[None]]]]
    )
    """The database writes that run beside the runner's events, oldest first, each with what it
    records (`calu.recorder.Recorder.attempt_later`). The first one may be running."""
    later_done: anyio.Event | None = None
    """Set when `later` is empty again; a new one is made for each first entry of `later`. None
    until then."""

    @classmethod
    def before_first_run(cls) -> RunState:
        """Return the state of a session that has not run yet.

        Returns:
            A `RunState` with the defaults and `run_done` set, because no runner is running.
        """
        state = cls()
        state.run_done.set()
        return state

    def following(self, tg: TaskGroup) -> RunState:
        """Return the state for the run that begins after this one.

        Every field has its default again, with these exceptions, which keep what `self` has
        (the same objects, so a task that still holds one of them sees the same content):

        - `queue`, `held` and `send_now`: the end of a run empties them, not its start. A resume
          of the conversation fills them again from the store
          (`calu.session.requests._restore_queue`).
        - `clock_alarm`: it stays until a human has decided the escalation that shows it.

        `store_failures` and `stopping` start from their defaults like the rest. So the next
        run counts failed database writes from zero and can stop again.

        `run_done` of the result is not set: a run is beginning.

        Args:
            tg: The task group that runs the new session.

        Returns:
            The new state. `self` is not changed.
        """
        return RunState(
            tg=tg,
            queue=self.queue,
            held=self.held,
            send_now=self.send_now,
            clock_alarm=self.clock_alarm,
        )

    def call(self, tool_use_id: str) -> PerCall:
        """Return the record of a tool call for writing, creating it if there is none.

        Args:
            tool_use_id: Claude's id of the call ("" for a call without one).

        Returns:
            The record in `calls`.
        """
        return self.calls.setdefault(tool_use_id, PerCall())

    def peek(self, tool_use_id: str) -> PerCall:
        """Return the record of a tool call for reading, without creating one.

        Args:
            tool_use_id: Claude's id of the call ("" for a call without one).

        Returns:
            The record in `calls`, or an empty record that is not in `calls` if there is none.
            Emptying a field of the result is therefore always safe; setting one is lost for an
            unknown call, which is what `call` is for.
        """
        return self.calls.get(tool_use_id) or PerCall()

    def release(self, tool_use_id: str) -> None:
        """Remove the record of a tool call if nothing is left in it.

        Callers use it after they emptied a field, so that the record goes with the last field.
        A record emptied without it (`edits_over`) stays in `calls` and says the same as none.
        (`forget` removes the record of a step that is no tool call.)

        Args:
            tool_use_id: Claude's id of the call; an unknown id is ignored.
        """
        record = self.calls.get(tool_use_id)
        if record is not None and record.is_empty():
            del self.calls[tool_use_id]

    def forget(self, tool_use_id: str) -> None:
        """Remove the record of a call that gets no tool result, with whatever is in it.

        This is for a step that is no tool call of Claude Code, such as the review of a
        subagent's result. No result event arrives that would empty its fields, so `release`
        would keep the record. Its `running` mark would then keep the session in the state
        "tool_call".

        Args:
            tool_use_id: The id the step was recorded under; an unknown id is ignored.
        """
        self.calls.pop(tool_use_id, None)

    def edits_over(self) -> None:
        """Record that no edit tool call of the run is still on its way.

        For the end of a turn. An edit whose check was interrupted, or that waited for a
        person when the turn was stopped, gets no tool result that would clear its
        `PerCall.edits`. Left set, it would hold every later background review of its
        checkout back for the longest time the queue allows.
        """
        for record in self.calls.values():
            record.edits = False

    def any_running(self) -> bool:
        """Say whether an approved tool call has not finished yet.

        Returns:
            True if at least one record in `calls` has `running` set.
        """
        return any(record.running for record in self.calls.values())
