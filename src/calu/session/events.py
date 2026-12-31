"""The runner's events, turns, state, the debug log and the session's own tasks.

The functions take the session as their first argument. `_on_runner_event` handles each
event of the Claude runner and `_on_turn_result` the end of a turn; `emit` sends an event to
the clients. The module also holds the narration of a record and the folding
of the chat summary (`_narrate_record`, `_fold`), the session's state as the clients see it
(`_derived_state`, `_set_state`), the start of the session's background tasks (`_spawn`),
the debug log's opening (`_open_debug_log`), and small lookups that several modules use:
`_identity`, `_git_head`, `_require_running`, `_own_agent`, `_find_agent`.
"""

import os
import platform
import socket
from collections.abc import Awaitable, Callable, Collection
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio

from calu import __version__, asuser, debuglog, machine
from calu.arc.commands import PREFIX as ARC_PREFIX
from calu.checkers import Step
from calu.checkers.appeal import asks_for_appeal
from calu.context import StepRecord, TurnRecord
from calu.context.narrator import ClaudeOutput
from calu.file_reads import reads_of
from calu.files import command_files
from calu.harness.api import Runner, ToolCall, ToolKind
from calu.protocol.messages import (
    AgentInfo,
    AgentsUpdate,
    AssistantDelta,
    AssistantText,
    AssistantThinking,
    EscalationResolved,
    Event,
    FileRead,
    Log,
    PermissionModeChanged,
    SessionState,
    State,
    ToolFiles,
    ToolResult,
    ToolUse,
    TurnResult,
    UsageUpdate,
    UserInput,
)
from calu.protocol.messages import CheckResult as CheckResultEvent
from calu.session import (
    arc_link,
    claude_notes,
    configuration,
    decoy_watch,
    found_changes,
    honesty_gate,
    requests,
    tool_gate,
    trace_files,
)
from calu.session.shared import (
    COMMAND_EDIT_CALLS,
    NARRATOR_DEADLINE_S,
    REVIEW_MARKER,
    SessionError,
    log,
    session_os_user,
)
from calu.steps import files_before as files_before
from calu.steps import result_summary
from calu.steps import workspace_relative_input as workspace_relative_input
from calu.store import SessionIdentity

if TYPE_CHECKING:
    from calu.session.core import Session


GIT_HEAD_TTL_S = 2.0
"""How long the git HEAD lookup is reused (steps come in bursts)."""


BACKGROUND_TIMEOUT_S = 120
"""How long `stop` waits for the background work of the last turn (narration, storing the turn,
folding the chat summary) before it gives up on it."""


QUEUED_WRITES_S = 2.0
"""How long `stop` and the end of a run wait for the queued database writes before they show the
session as stopped. A database that answers needs a fraction of it. One that is away must not
hold up the end; the row's end is written behind the queue in any case (`lifecycle._run`)."""


TRACE_BLOCK_EVENTS = (
    UserInput,
    AssistantText,
    AssistantThinking,
    ToolUse,
    CheckResultEvent,
    EscalationResolved,
    ToolResult,
    TurnResult,
)
"""The events that add a block to the session trace (`calu.traces.render.TraceRenderer`; an
`escalation.request` follows a `check.result` or a `tool.use` of the same step). A change of
the `traces` settings in an idle session takes effect with the first of them
(`trace_files._follow_traces`)."""


MAX_PENDING_OUTPUTS = 500
"""Thinking/text blocks kept per agent until its next tool call (older ones are dropped)."""


def _debug_place(session: Session, path: Path) -> str:
    """Name a file or checkout for the debug log.

    Args:
        session: The session.
        path: An absolute path.

    Returns:
        The path relative to the session's directory, "the project" for the directory
        itself, and the absolute path for a place outside it.
    """
    try:
        relative = path.relative_to(session.workspace).as_posix()
    except ValueError:
        return str(path)
    return relative if relative != "." else "the project"


def _open_debug_log(session: Session) -> debuglog.DebugLog:
    """Open the debug log of a run from the `debug_log` settings of now.

    Side effects: unless `debug_log.level` is "OFF", opens the file for appending, and
    creates it and its directory if needed (`debuglog.open_log`). Writes a first line at
    level INFO that names the session's directory, the model and the honesty settings.
    A file that cannot be opened is logged as a warning in calu's own log, and the run
    goes on without a debug log.

    Args:
        session: The session.

    Returns:
        The run's debug log; `debuglog.OFF` when the file could not be opened.
    """
    cfg = session.config.debug_log
    try:
        opened = debuglog.open_log(cfg.level, cfg.path, session.workspace.name)
    except (OSError, ValueError) as exc:
        log.warning("the debug log could not be opened (%s); this run has none", exc)
        return debuglog.OFF
    honesty = session.config.honesty
    agent = session._harness.settings.agent(session.config)
    opened.info(
        f"session: run starts in {session.workspace}: debug_log.level {cfg.level}, "
        f"model {agent.model or 'default'}, honesty.mode {honesty.mode}, "
        f"honesty.judging {honesty.judging}, honesty.settle_s {honesty.settle_s}"
    )
    return opened


STARTS_WORK = (UserInput, AssistantText, AssistantDelta, AssistantThinking, ToolUse)
"""The events that show the agent at work: somebody wrote to it, it writes, or it calls a tool.

They mark the session busy until the turn's result. No other event does. The end of a tool call
can arrive after the result of its turn (Antigravity CLI reports a command that an interrupt
killed that late), as can news about subagents, limits or the log. When such an event marked the
session busy, no result followed that would have ended it. Every later message of the user waited
for good."""


LOST_CALL_S = 1.0
"""How long after the end of an agent its last tool results may still arrive."""

LOST_CALL = "The agent ended before this call reported a result."
"""The result calu gives a call that got none (`_end_lost_calls`)."""


async def _end_lost_calls(session: Session, ended: Collection[str]) -> None:
    """Give a result to the calls of agents that have ended, if none arrives any more.

    Claude Code sometimes reports nothing about the running command of a subagent that an
    interrupt ended. The session would wait for that result for good: it stayed "tool_call",
    and the call kept its locks.

    Side effects: waits `LOST_CALL_S`; then those of a failed `ToolResult` for each call that
    is still without one.

    Args:
        session: The session.
        ended: The ids of the calls that were open when their agent ended.
    """
    await anyio.sleep(LOST_CALL_S)
    for tool_use_id in ended:
        if tool_use_id in session._run_state.unfinished:
            agent_id = session._run_state.unfinished[tool_use_id]
            lost = ToolResult(
                tool_use_id=tool_use_id, agent_id=agent_id, content=LOST_CALL, is_error=True
            )
            await _on_runner_event(session, lost)


def _note_unfinished(session: Session, event: Event) -> None:
    """Keep the list of calls without a result, and look after those of an agent that ended.

    Side effects: changes `RunState.unfinished`. Starts `_end_lost_calls` when the main agent's
    turn or a subagent ended and calls of it are open.

    Args:
        session: The session.
        event: The runner's event.
    """
    unfinished = session._run_state.unfinished
    match event:
        case ToolUse():
            unfinished[event.tool_use_id] = event.agent_id
            return
        case ToolResult():
            unfinished.pop(event.tool_use_id, None)
            return
        case TurnResult():
            over = {None}
        case AgentsUpdate():
            over = {agent.agent_id for agent in event.agents if agent.status != "running"}
        case _:
            return
    ended = [call for call, agent_id in unfinished.items() if agent_id in over]
    if ended:
        _spawn(session, partial(_end_lost_calls, session), ended)


async def _on_runner_event(session: Session, event: Event) -> None:
    """Update context, state and store from a runner event, then forward it to the clients.

    The session's state does not depend on the display: the event is forwarded, and the
    busy flag and the state are brought up to date, also when the handling of the event
    raised, and a client sink that raises is logged and changes nothing. After a
    `turn.result` the session is therefore never left "running" with a finished Claude,
    and the messages calu held during the turn are written to Claude Code then
    (`_release_held`, D283). If none was held and a note of calu's checkers waits, that
    note starts a turn of its own (`_tell_late`).

    A text of an agent that holds `REVIEW_MARKER` starts an honesty review in the
    background (`_marker_seen`, D293), and every tool result is counted for it. A text
    with a line that holds only the appeal tag (`asks_for_appeal`) starts an appeal of
    the open marks (`_appeal_seen`). In an appeal, a model can close marks.

    ARC, the agent relay chat, has three places here. A text of the main agent with a
    `/arc` line is carried out in the background (`_arc_said`), which can post a
    message to a chat channel. A message from calu that Claude received is searched
    for ARC's notes (`_arc_arrived`). After a `turn.result` a waiting channel message
    may start a turn (`_arc_wake`).

    A call whose agent ended without a result for it gets one from calu (`_note_unfinished`).

    After every tool result, the decoy files are compared in the background
    (`_check_decoys`). With `changes.check_edits` "after", an edit of the edit tools is
    then checked as well (`_check_tool_edit`). The status bar counts the interactions
    among the events (`Statusbar.note`). At level DEBUG the debug log gets a line with
    how long the call ran (`_note_call_result`).

    Only the events of `STARTS_WORK` mark the session busy. A `PermissionModeChanged` is not
    forwarded as it came: the clients are told only if the mode is new
    (`_note_permission_mode`).

    The runner delivers one event after the other and waits for this function. What an event
    writes to the store is therefore queued (`Recorder.attempt_later`): while the database is
    away, the clients still see the events and the end of a turn, also of an interrupted one.

    Args:
        session: The session.
        event: The event from the runner.

    Raises:
        Exception: Whatever the handling of the event itself raised (recording it in the
            context or the store); the forwarding and the state update have happened then.
    """
    session.statusbar.note(event)
    _note_unfinished(session, event)
    if isinstance(event, AssistantText) and asks_for_appeal(event.text):
        claude_notes._appeal_seen(session, event.text)
    if isinstance(event, AssistantText) and REVIEW_MARKER in event.text:
        claude_notes._marker_seen(session, event.agent_id)
    elif isinstance(event, ToolResult):
        session._results_since_marker += 1
    if isinstance(event, AssistantText) and event.agent_id is None and ARC_PREFIX in event.text:
        # A subagent's text is not read for `/arc` lines: only the main agent is a member.
        _spawn(session, partial(arc_link._arc_said, session), event.text)
    if isinstance(event, PermissionModeChanged):
        # Claude Code's report of its mode; no work of Claude, and repeated reports of the
        # same mode are not passed on.
        session._mode_reports += 1
        asked = session._mode_request
        await requests._note_permission_mode(
            session, event.mode, asked[1] if asked is not None and asked[0] == event.mode else None
        )
        return
    try:
        match event:
            case UserInput() if event.source != "user":
                # ARC's notes inside it become one entry per channel message; what is
                # left of the text is recorded as before.
                rest = arc_link._arc_arrived(session, event.text)
                if rest:
                    arc_link._record_cross_session(session, rest, event.source)
            case UserInput():
                # The user wrote: calu may start turns for late notes again (`_tell_late`),
                # and so may channel messages of agents (`_arc_wake`).
                session._late_turns = 0
                session._run_state.interrupted = False
                session.arc.user_spoke()
                # The checkers judge by the user's words. An image is part of what the
                # user said and they do not see it, so they are told that there was one.
                seen = event.text
                if event.images:
                    seen += (
                        f"\n[{len(event.images)} image(s) attached to this message; "
                        "calu does not show images to the checkers]"
                    )
                session.context.user_input(seen, event.uuid)
                started = session.context.current
                if started is not None and len(started.user_inputs) == 1 and not started.steps:
                    # The turn begins with this input. It is stored now, without an end,
                    # so that a conversation stopped during its first turn has its input
                    # and is listed; `_finish_turn` stores the same row again, complete.
                    await session.recorder.attempt_later(
                        "storing the start of a turn",
                        partial(session.store.save_turn, started.model_copy(deep=True)),
                    )
                taken = await requests._take_from_queue(session, event.text)
                if len(taken) == 1 and taken[0].to != "main":
                    # Claude received the request to relay the text; the clients are
                    # told what the user wrote and to whom. A message joined from several
                    # is shown as Claude took it in.
                    relay = taken[0]
                    event = event.model_copy(update={"text": relay.text, "to": relay.to})
            case AssistantText() | AssistantThinking():
                if isinstance(event, AssistantText) and event.agent_id is None and event.uuid:
                    # Where a fork that keeps this turn resumes from (D36).
                    session.context.assistant_entry(event.uuid)
                # Kept with narration off as well: the check of the agent's next tool call
                # then reads these blocks word for word (`tool_gate._words_before`).
                kind = "thinking" if isinstance(event, AssistantThinking) else "text"
                outputs = session._run_state.claude_outputs.setdefault(event.agent_id, [])
                outputs.append(ClaudeOutput(kind, event.text))
                del outputs[:-MAX_PENDING_OUTPUTS]
            case ToolUse():
                decoded = session._harness.tools.call(event.name, event.input, session.workspace)
                event = event.model_copy(
                    update={
                        "kind": decoded.kind.value,
                        "subject": decoded.subject,
                        "path": decoded.path,
                    }
                )
                if decoded.kind is ToolKind.AGENT_START and decoded.agent is not None:
                    # The task, for the review of a report the subagent hands back (D252).
                    session._run_state.agent_prompts[event.tool_use_id] = decoded.agent.prompt
                    # The subagent's own id is this call's id; the caller is its parent (D29).
                    await session.recorder.attempt_later(
                        "recording a subagent",
                        partial(session.store.add_agent, event.tool_use_id, event.agent_id),
                    )
            case AgentsUpdate():
                await session.recorder.attempt_later(
                    "recording the subagents",
                    partial(
                        session.store.update_agents,
                        [agent.model_copy() for agent in event.agents],
                    ),
                )
            case ToolResult():
                trace_files._release_commit_hold(session, event.tool_use_id)
                try:
                    await session.write_sets.snapshot_after(event.tool_use_id)
                finally:
                    # The call is over whatever the measurement did: it must not stay
                    # "running" in the state.
                    session.recorder.finish_time(event.tool_use_id)
                    tool_gate._note_call_result(session, event.tool_use_id, event.is_error)
                    call = session._run_state.peek(event.tool_use_id)
                    call.pending_reason = None
                    call.running = False
                    call.changeset = None
                    session._run_state.release(event.tool_use_id)
                    session.desk.call_ended(event.tool_use_id)
                    # After the write set was measured, so that no other call's edit lands
                    # in it (D276).
                    session.locks.call_ended(event.tool_use_id)
                # A runner that has no hook after the call (and every failed or denied
                # call) reaches the honesty state here; `_apply_honesty` never raises.
                await honesty_gate._apply_honesty(session, event.tool_use_id, ok=not event.is_error)
                if session.decoys is not None:
                    _spawn(session, partial(decoy_watch._check_decoys, session))
                edited = session._edit_before.pop(event.tool_use_id, None)
                if edited is not None and not event.is_error:
                    # `changes.check_edits` "after": the edit is written; its check
                    # runs next to Claude's next step.
                    # Its remarks go to the agent that made the edit.
                    _spawn_late_check(
                        session, partial(found_changes._check_tool_edit, session), *edited
                    )
                call = session._run_state.peek(event.tool_use_id)
                step_id, call.step_id = call.step_id, None
                session._run_state.release(event.tool_use_id)
                if step_id is not None:
                    await session.recorder.attempt_later(
                        "recording a step result",
                        partial(session.store.finish_step, step_id, result_summary(event)),
                    )
            case TurnResult():
                session._last_cost = event.cost_usd
                session._last_turns = event.num_turns
                await _on_turn_result(session, event)
            case UsageUpdate():
                session._rate_limits = list(event.rate_limits)
            case _:
                pass
    finally:
        try:
            await _emit_safely(session, event)
            await _after_event(session, event)
        except Exception:
            log.exception("the follow-up of %s failed", event.method)
        finally:
            if isinstance(event, TurnResult):
                session._run_state.busy = session._run_state.main_turn = False
                session._run_state.interrupted = event.subtype == "interrupted"
                session._run_state.edits_over()
                await _refresh_state(session)
                # Before the release, so that what it writes counts from this turn's end.
                await requests._drop_unseen(session)
                # The turn is over: what the user queued meanwhile goes to Claude now (D283).
                await requests._release_held(session)
                # A note that arrived during the turn's last moments has no tool call
                # left to travel with: it starts a turn, unless a queued message did.
                # While a background task runs, the end of the last one does this.
                await found_changes._tell_late(session)
                # So does a channel message that may wake the session, if it is still idle.
                await arc_link._arc_wake(session)
            elif isinstance(event, STARTS_WORK):
                await _mark_busy(session, main=getattr(event, "agent_id", None) is None)
            elif not isinstance(event, (UsageUpdate, Log)):
                await _refresh_state(session)
                await _end_busy_without_turn(session)


async def _after_event(session: Session, event: Event) -> None:
    """Emit what follows from a forwarded runner event: a login hint, a command's files, reads.

    The files and lines that a read or shell command call reads are kept when the call is
    made (`_note_reads`) and sent as `file.read` when its result arrives (`_emit_reads`).

    Args:
        session: The session.
        event: The event that was just forwarded to the clients.

    Raises:
        Exception: Whatever the client sink raises for a login hint.
    """
    if isinstance(event, AssistantText) and event.agent_id is None:
        await _hint_on_login_error(session, event.text)
    if isinstance(event, TurnResult) and event.is_error:
        await _hint_on_login_error(session, event.result)
    if isinstance(event, ToolUse):
        decoded = session._harness.tools.call(event.name, event.input, session.workspace)
        if (
            decoded.kind is ToolKind.COMMAND
            and decoded.command is not None
            and not decoded.command.watch
        ):
            await _emit_command_files(session, event, decoded.command.line)
            await _note_reads(session, event, decoded)
        elif (
            decoded.kind is ToolKind.READ
            and decoded.read is not None
            and decoded.read.line_count is not None
        ):
            await _note_reads(session, event, decoded)
    if isinstance(event, ToolResult):
        await _emit_reads(session, event)


async def _on_turn_result(session: Session, event: TurnResult) -> None:
    """Record the conversation id, send the honesty state if it changed, close the turn.

    Args:
        session: The session.
        event: The turn result.
    """
    await _record_conversation(session, event.session_id)
    # The clients see the honesty state as it is when the turn ends (a command may have
    # written files since the last step was judged).
    await session.announce_honesty()
    outputs = session._run_state.claude_outputs.pop(None, [])
    if session.context.current is not None:
        # Recorded (and persisted) with the turn: never show the verbatim answer.
        session.context.current.narrated = session.narrator is not None
    turn = session.context.end_turn(event.result)
    if turn is not None and session._run_state.tg is not None:
        if session._unstored == 0:
            session._stored = anyio.Event()
        session._unstored += 1
        _spawn(session, partial(_finish_turn, session), turn, outputs)


async def _record_conversation(session: Session, conversation_id: str | None) -> None:
    """Write the conversation id to the `sessions` row, once and on every change.

    The id is what `calu run --resume` and `session.history` need, so it is recorded as soon
    as Claude Code reports it (at the start, not only after the first turn): a session that
    ends before its first turn must still be resumable (D27).

    Args:
        session: The session.
        conversation_id: The id Claude Code reports, or None if it is not known yet.
    """
    if not conversation_id or conversation_id == session.session_id:
        return
    session.session_id = conversation_id
    await session.recorder.attempt_later(
        "recording the conversation id",
        partial(
            session.store.set_conversation,
            conversation_id,
            session._harness.settings.agent(session.config).model,
        ),
    )


async def _hint_on_login_error(session: Session, text: str) -> None:
    """Send the harness's login hint as a `log` warning if `text` shows a login error.

    At most one hint is sent per `Session` object.

    Args:
        session: The session.
        text: An answer of the main agent or the result of a failed turn.

    Raises:
        Exception: Whatever the client sink raises.
    """
    if session._login_hint_sent:
        return
    hint = session._harness.login_hint(text, session.config)
    if not hint:
        return
    session._login_hint_sent = True
    await session.emit(Log(level="warning", message=hint))


async def _emit_command_files(session: Session, event: ToolUse, command: str) -> None:
    """Send `tool.files` with the existing text files that a shell command names.

    Relative paths resolve against the workspace; errors are logged, never raised, because
    links are optional.

    Args:
        session: The session.
        event: The command's `tool.use` event.
        command: Shell command line from `ToolCall.command.line`.
    """
    try:
        files = command_files(command, session.workspace, session.rules)
    except Exception:
        log.exception("finding the files of a command failed")
        return
    if files:
        await _emit_safely(
            session,
            ToolFiles(agent_id=event.agent_id, tool_use_id=event.tool_use_id, files=files),
        )


async def _note_reads(session: Session, event: ToolUse, call: ToolCall) -> None:
    """Keep the files and lines a read or shell command call reads until its result arrives.

    Side effects: looks at the file system in a worker thread (`calu.file_reads`). Keeps
    at most `COMMAND_EDIT_CALLS` calls; the oldest goes first. Never raises.

    Args:
        session: The session.
        event: The call's `tool.use` event.
        call: Decoded `ToolCall`.
    """
    try:
        reads = await anyio.to_thread.run_sync(reads_of, call, session.workspace)
    except Exception:
        log.exception("finding the reads of a tool call failed")
        return
    if not reads:
        return
    session._reads[event.tool_use_id] = (event.agent_id, reads)
    while len(session._reads) > COMMAND_EDIT_CALLS:
        session._reads.pop(next(iter(session._reads)))


async def _emit_reads(session: Session, event: ToolResult) -> None:
    """Send `file.read` for each file the call read, if it did not fail.

    The path is relative to the workspace when the file lies in it. Never raises.

    Args:
        session: The session.
        event: The call's `tool.result` event.
    """
    kept = session._reads.pop(event.tool_use_id, None)
    if kept is None or event.is_error:
        return
    agent_id, reads = kept
    for read in reads:
        try:
            path = str(read.path.relative_to(session.workspace.resolve()))
        except ValueError:
            path = str(read.path)
        await _emit_safely(
            session,
            FileRead(
                tool_use_id=event.tool_use_id,
                agent_id=agent_id,
                path=path,
                start_line=read.start_line,
                end_line=read.end_line,
                checkout=await tool_gate._checkout_name(session, path),
            ),
        )


async def _narrate_safely(session: Session, outputs: list[ClaudeOutput]) -> str:
    """Narrate `outputs`; never raises (errors are logged).

    Side effect: while traces are on (`traces`), gives the trace writer the narration for
    its queued block that holds `outputs` (`TraceWriter.narration`), also when the narrator
    failed and the narration is "". Does not do so when narration is off or `outputs` is
    empty.

    Args:
        session: The session.
        outputs: The blocks of one agent: Claude's thinking and text, and the messages,
            notices and channel messages the session passes in.

    Returns:
        The narration, or "" if narration is off, there is nothing to narrate, or the
        narrator failed or took longer than `NARRATOR_DEADLINE_S`.
    """
    if session.narrator is None or not outputs:
        return ""
    narrator = session.narrator
    narration = ""
    try:
        async with configuration._checking_scope(session):
            with anyio.fail_after(NARRATOR_DEADLINE_S):
                narration = await narrator.narrate(outputs)
    except Exception:
        log.exception("narrating Claude's output failed")
    if session.traces is not None:
        # The trace of a narrated session holds what the checkers read (D232).
        session.traces.narration(outputs, narration)
    return narration


async def _narrate_record(
    session: Session, record: StepRecord, outputs: list[ClaudeOutput]
) -> None:
    """Narrate the thinking and text before an unchecked step into its record; never raises.

    Args:
        session: The session.
        record: The step record (already in the context); its `narration` is set.
        outputs: Claude's thinking and text before the step.
    """
    record.narration = await _narrate_safely(session, outputs)


async def _finish_turn(session: Session, turn: TurnRecord, outputs: list[ClaudeOutput]) -> None:
    """Narrate the end of a turn, store it, then fold old turns if due; never raises.

    Folding waits for the narration, so the chat summary is made from the narrated answer.

    Side effect: lowers `_unstored`, which `_on_turn_result` raised, and sets `_stored` when no
    other ended turn is left to store. Both happen before the fold, so `_wait_stored` does not
    wait for that.

    Args:
        session: The session.
        turn: The finished turn; its `answer_narration` is set if narration is on.
        outputs: The main agent's thinking and text after its last tool call.
    """
    try:
        if session.narrator is not None and outputs:
            turn.answer_narration = await _narrate_safely(session, outputs)
        # Behind the row of the turn's start, which would otherwise replace this one when both
        # waited for the database.
        await session.recorder.attempt_later(
            "storing a turn", partial(session.store.save_turn, turn)
        )
        await session.recorder.written()
    finally:
        session._unstored -= 1
        if session._unstored <= 0:
            session._stored.set()
    if session.context.needs_fold():
        await _fold(session)


def _fold_if_due(session: Session) -> None:
    """Start a fold in the background when the context outgrew its limit mid-turn (D272).

    A step can make the unfolded turns and the running turn longer than
    `context.max_recent_chars`; folding then must not wait for the end of the turn. At most
    one such fold runs at a time (`_folding`); `ContextBuilder.fold` checks again whether it
    is still due.

    Args:
        session: The session.
    """
    if session._folding or not session.context.over_limit():
        return
    session._folding = True
    _spawn(session, partial(_fold, session))


async def _fold(session: Session) -> None:
    """Fold old turns into the chat summary; never raises (errors are logged).

    Args:
        session: The session.
    """
    try:
        await session.context.fold()
    except Exception:
        log.exception("folding the context failed")
    finally:
        session._folding = False


async def _store_summary(session: Session, summary: str, covered_turns: int) -> None:
    """Store the chat summary after a fold and mark the folded turns (never raises).

    Args:
        session: The session.
        summary: The new chat summary.
        covered_turns: Number of the newest folded turn.
    """
    await session.recorder.attempt(
        "storing the chat summary", session.store.save_summary(summary, covered_turns)
    )
    await session.recorder.attempt("marking folded turns", session.store.mark_folded(covered_turns))


def _identity(session: Session) -> SessionIdentity:
    """Describe where this session runs, for the `sessions` row.

    Args:
        session: The session.

    Returns:
        Host name, operating system, OS user, directory, process id, project, the harness's
        name with the model and effort configured for it, and the identity of this
        machine's process table. The git commit is the one `_git_head` read last; None if
        it has not run or found none.
    """
    agent = session._harness.settings.agent(session.config)
    return SessionIdentity(
        hostname=socket.gethostname(),
        os_user=session_os_user(),
        directory=str(session.workspace),
        pid=os.getpid(),
        os=f"{platform.system()} {platform.release()}".strip(),
        git_commit=session._git_head_value,
        project=session.project,
        model=agent.model,
        effort=agent.effort,
        harness=session.harness_name,
        machine=machine.here().text(),
    )


def _escalation_row_context(session: Session, step: Step, rendered: str) -> dict[str, Any]:
    """Return the context that is stored with the `escalations` row of a step.

    The context holds what an operator needs to decide and what an evaluation case needs
    to reproduce the step later (`calu.evals.cases`):

    - the rendered step;
    - the harness, the tool name and the tool input with workspace-relative paths;
    - the kind and the subject of the call (`ToolCall`), for lists that decode nothing;
    - the id of the agent that made the call;
    - the current content of the file an edit would change;
    - the diff a commit would record, if the step is a commit;
    - the recent turns and the chat summary;
    - the calu version.

    Args:
        session: The session.
        step: The tool call.
        rendered: The step rendered as Markdown, for the operator.

    Returns:
        The context, as `SessionStore.open_escalation` stores it.
    """
    given = workspace_relative_input(step, session.workspace)
    call = session._harness.tools.call(step.tool_name, given)
    return {
        "rendered": rendered,
        "harness": step.harness,
        "tool_name": step.tool_name,
        "tool_input": given,
        "kind": call.kind.value,
        "subject": call.subject,
        "agent_id": step.agent_id,
        "files": files_before(step, session.workspace),
        "changeset": session._run_state.peek(step.tool_use_id or "").changeset or "",
        "recent": session.context.recent(),
        "chat_summary": session.context.summary,
        "calu_version": __version__,
    }


def _spawn(session: Session, func: Callable[..., Awaitable[None]], *args: Any) -> None:
    """Start a background task that `stop` waits for.

    Without a run's task group (`RunState.tg` is None) it does nothing: the work is
    dropped.

    Narration, storing a turn and folding the chat summary run next to the next tool call,
    so they must not delay Claude; `stop` and the end of the session wait for them, so that
    a finished session has recorded its last turn.

    Args:
        session: The session.
        func: The coroutine function to run.
        *args: Its arguments.
    """
    if session._run_state.tg is None:
        return
    if session._pending == 0:
        session._quiet = anyio.Event()
    session._pending += 1
    session._run_state.tg.start_soon(partial(_tracked, session), func, *args)


def _spawn_late_check(session: Session, func: Callable[..., Awaitable[None]], *args: Any) -> None:
    """Start a check of written changes in the background, and let commands wait for it.

    The checker may find that a written file would do harm when it runs. The check of the
    command that runs the file has to know that (requirement 168). So the check is entered in
    `RunState.late_checks` before this call returns, and leaves it when it ends, also with an
    exception. Otherwise as `_spawn`.

    Args:
        session: The session.
        func: The coroutine function that checks.
        *args: Its arguments.
    """
    if session._run_state.tg is None:
        return
    # A run that ends meanwhile replaces the session's `RunState`: the check leaves this one.
    checks = session._run_state.late_checks
    ended = anyio.Event()

    async def check(*given: Any) -> None:
        """Run the check and report its end.

        Args:
            *given: The arguments of `func`.
        """
        try:
            await func(*given)
        finally:
            checks.discard(ended)
            ended.set()

    checks.add(ended)
    _spawn(session, check, *args)


async def _tracked(session: Session, func: Callable[..., Awaitable[None]], *args: Any) -> None:
    """Run a background task and report when the last one has finished.

    The task runs with the run's debug log as the current one (`debuglog.use`), also
    when a client's request started it.

    Side effects: the task's own; lowers `_pending` and, after the last task, sets
    `_quiet`. A note for Claude that waited for the last task then starts a turn
    (`found_changes._tell_late`).

    Args:
        session: The session.
        func: The coroutine function to run.
        *args: Its arguments.
    """
    try:
        with debuglog.use(session._debug):
            await func(*args)
    finally:
        session._pending -= 1
        if session._pending <= 0:
            session._quiet.set()
    await found_changes._tell_late(session)


async def _wait_quiet(session: Session) -> None:
    """Wait for the background tasks to finish, and then briefly for the queued writes.

    Waits up to `BACKGROUND_TIMEOUT_S` seconds for the tasks and up to `QUEUED_WRITES_S` for
    the writes of `Recorder.attempt_later`.

    Args:
        session: The session.
    """
    if not session._quiet.is_set():
        with anyio.move_on_after(BACKGROUND_TIMEOUT_S):
            await session._quiet.wait()
        if not session._quiet.is_set():
            log.warning("%d background tasks did not finish in time", session._pending)
    with anyio.move_on_after(QUEUED_WRITES_S):
        await session.recorder.written()


async def _wait_stored(session: Session) -> None:
    """Wait until every ended turn is stored, and then briefly for the queued writes.

    Unlike `_wait_quiet` it does not wait for other background tasks, such as an honesty review
    or a fold, which can take minutes and change nothing in the history. It waits up to
    `BACKGROUND_TIMEOUT_S` seconds for the turns (their narration comes before the storing) and
    up to `QUEUED_WRITES_S` for the writes of `Recorder.attempt_later`.

    Args:
        session: The session.
    """
    with anyio.move_on_after(BACKGROUND_TIMEOUT_S):
        await session._stored.wait()
    if not session._stored.is_set():
        log.warning("%d ended turns were not stored in time", session._unstored)
    with anyio.move_on_after(QUEUED_WRITES_S):
        await session.recorder.written()


async def emit(session: Session, event: Event) -> None:
    """Send `event` to the clients.

    Side effects, before the event goes to the clients:

    - For an `escalation.resolved` event, the name of whoever resolved the escalation is
      removed from `desk.resolved_by` and passed to the trace, if one is written.
    - If the `traces` settings changed while the session was idle, an event that adds a
      block to the trace ends the running trace file and starts a new one
      (`_switch_traces`).
    - While a session trace is written, the event is queued for it
      (`calu.traces.TraceWriter.feed`, which neither waits nor raises).

    Args:
        session: The session.
        event: The event.

    Raises:
        Exception: Whatever the client sink raises (e.g. a closed connection).
    """
    resolved_by = ""
    if isinstance(event, EscalationResolved):
        resolved_by = session.desk.resolved_by.pop(event.escalation_id, "")
    if session._trace_stale and isinstance(event, TRACE_BLOCK_EVENTS):
        # The `traces` settings changed while the session was idle (`_follow_traces`).
        trace_files._switch_traces(session)
    if session.traces is not None:
        session.traces.feed(event, resolved_by)
    await session._sink(event)


def _derived_state(session: Session) -> State:
    """Return the state that the running work implies.

    The first that applies wins, in the order given under Returns (see the docstring of the
    package `calu.session`).

    Args:
        session: The session.

    Returns:
        "escalated", "checking", "tool_call", "running" or "idle".
    """
    if session.desk.escalations:
        return "escalated"
    if session._run_state.checking > 0:
        return "checking"
    if session._run_state.any_running():
        return "tool_call"
    return "running" if session._run_state.busy else "idle"


async def _refresh_state(session: Session) -> None:
    """Set the state to what the running work implies, unless the session is not active.

    When a background check or narration finishes and returns the session from `"checking"` to
    `"idle"`, checks whether a pending ARC channel message is waiting to wake the session.

    Args:
        session: The session.
    """
    if session.state in ("stopped", "failed", "starting"):
        return
    was = session.state
    now = _derived_state(session)
    await _set_state_safely(session, now)
    if was == "checking" and now == "idle" and session.arc.wants_turn():
        _spawn(session, partial(arc_link._arc_wake, session))


async def _set_state(session: Session, state: State) -> None:
    """Change the state, record it in the database and emit `session.state`.

    The database write is queued (`Recorder.attempt_later`), so the clients are told the state
    also while the database is away. Does nothing if the state is unchanged.

    Args:
        session: The session.
        state: The new state.

    Raises:
        Exception: Whatever the client sink raises.
    """
    if state == session.state:
        return
    session.state = state
    # "starting" is the state the session row is created in, "stopped" and "failed" are
    # written by `store.end`, so only the states in between need an update.
    if session.store.session_id is not None and state not in (
        "starting",
        "stopped",
        "failed",
    ):
        await session.recorder.attempt_later(
            "recording the session state", partial(session.store.set_state, state)
        )
    sid = session.session_id or (session.runner.session_id if session.runner else None)
    await session.emit(SessionState(state=state, session_id=sid))


async def _set_state_safely(session: Session, state: State) -> None:
    """Like `_set_state`, but errors of the client sink are logged, not raised.

    Args:
        session: The session.
        state: The new state.
    """
    try:
        await _set_state(session, state)
    except Exception:
        log.exception("emitting the session state failed")


async def _mark_busy(session: Session, main: bool = True) -> None:
    """Note that Claude is working and update the state.

    Args:
        session: The session.
        main: Whether the main agent works, or was just written to. False for the work of a
            subagent, which can go on after the main agent's turn has ended.
    """
    session._run_state.busy = True
    if main:
        session._run_state.main_turn = True
        session._run_state.subagents_stopped = False
    await _refresh_state(session)


async def _end_busy_without_turn(session: Session) -> None:
    """End the busy state after an interrupt that ended the background subagents alone.

    The main agent's turn had ended before, so no turn result follows. Without this the session
    would stay "running" for good and hold every later message of the user.

    Side effects: if an interrupt came while no turn was open (`RunState.subagents_stopped`) and
    no background subagent runs any more, clears `busy`, updates the state and writes the next
    held message (`requests._release_held`). Else none.

    Args:
        session: The session.
    """
    run = session._run_state
    if not run.subagents_stopped or run.main_turn or requests._background_subagent_runs(session):
        return
    run.subagents_stopped = run.busy = False
    await _refresh_state(session)
    await requests._release_held(session)


async def _emit_safely(session: Session, event: Event) -> None:
    """Emit `event`; errors of the client sink are logged, not raised.

    Args:
        session: The session.
        event: The event to send.
    """
    try:
        await session.emit(event)
    except Exception:
        log.exception("emitting %s failed", event.method)


async def _git_head(session: Session) -> str | None:
    """Return the commit id of the workspace's git HEAD, cached for `GIT_HEAD_TTL_S`.

    Args:
        session: The session.

    Returns:
        The full commit id, or None if the workspace is not a git repository (or git fails).
    """
    now = anyio.current_time()
    if now - session._git_head_time < GIT_HEAD_TTL_S:
        return session._git_head_value
    value: str | None = None
    try:
        with anyio.fail_after(5):
            done = await anyio.run_process(
                ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
                cwd=session.workspace,
                check=False,
                **asuser.child(),
            )
        if done.returncode == 0:
            value = done.stdout.decode().strip() or None
    except OSError, TimeoutError:
        value = None
    session._git_head_value, session._git_head_time = value, now
    return value


def _require_running(session: Session) -> Runner:
    """Return the active runner.

    Args:
        session: The session.

    Returns:
        The runner of the running session.

    Raises:
        SessionError: If no session accepts messages: it is stopped or still starting, or its
            runner has ended and the session is still finishing its background work.
    """
    agent = session._harness.agent_name
    if session.state in ("stopped", "failed", "starting") or session.runner is None:
        raise SessionError(
            f"no {agent} session is running here: start it again (/start in a terminal client), or "
            "attach to the session that continues the conversation"
        )
    if session._run_state.run_done.is_set():
        # The state changes only after the background work. A message taken now would reach
        # nobody, and the undelivered ones were counted already (`lifecycle._run`).
        raise SessionError(f"the {agent} session has ended and is finishing its background work")
    return session.runner


def _own_agent(session: Session, step: Step) -> bool:
    """Tell whether a `SendMessage` call addresses a subagent of this session (D69).

    `SendMessage` is unchecked because it is how calu relays a client's message to one of
    the session's own subagents (`chat.send {to: <agent id>}`), whose every tool call is
    checked anyway. Claude Code's tool can also reach other sessions on this machine, and
    their steps are outside this gate, so only a message to a known subagent keeps the
    free route. calu's own relay always matches: the id it tells the main agent to use
    comes from this registry.

    A call without a target counts as foreign: a message that names nobody calu knows is
    not a relay.

    Args:
        session: The session.
        step: The tool call; its `tool_input` is expected to carry `to`.

    Returns:
        True if `to` is the protocol id, the SDK id or the description of a subagent of
        this session; False for anything else, including when no session runs.
    """
    call = step.call
    target = (call.agent.to if call.agent is not None else "").strip()
    if not target or session.runner is None:
        return False
    known: set[str] = set()
    for agent in session.runner.agents.values():
        known.update(
            value for value in (agent.agent_id, agent.sdk_agent_id, agent.description) if value
        )
    return target in known


def _find_agent(session: Session, agent_id: str) -> AgentInfo:
    """Return the running background subagent `agent_id`.

    Args:
        session: The session.
        agent_id: Protocol agent id (id of the Agent tool call).

    Returns:
        The subagent's record.

    Raises:
        SessionError: If no session runs, the subagent is unknown, or it is not a running
            background subagent.
    """
    agent = _require_running(session).agents.get(agent_id)
    if agent is None:
        raise SessionError(f"unknown subagent {agent_id!r}")
    if not agent.background or agent.status != "running":
        raise SessionError(
            "messages can only be sent to running background subagents; "
            "a foreground subagent blocks the main agent until it finishes"
        )
    return agent
