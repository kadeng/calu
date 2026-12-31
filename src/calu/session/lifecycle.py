"""The lifecycle of a session: start, run, stop, interrupt, resume.

The functions take the session as their first argument. `start` starts a Claude session,
and `_run` runs the runner until it ends and then marks the session as stopped or failed.
`stop` ends the run and `interrupt` the current turn. `_stop_soon` and `_stop_quietly` stop
the session for calu's own reasons, and `_stop_after_timeout` after an escalation timed
out. `_resume_after_end` resumes a conversation whose run Claude Code ended on its own, and
`_restore_context` loads the turns and the chat summary of a resumed session.
"""

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Literal, cast, get_args

import anyio
from anyio.abc import TaskGroup

from calu import conversation_settings, debuglog
from calu.config import EMPTY_CHAT_SUMMARY, Effort
from calu.context import TurnRecord
from calu.harness.api import UNSET, Fork, ForkRefused, Runner, unwitnessed_turn
from calu.logfile import one_line
from calu.protocol.messages import Log, State
from calu.session import (
    codalu_link,
    configuration,
    decoy_watch,
    events,
    found_changes,
    human_edits,
    instructions,
    requests,
    tool_gate,
    trace_files,
)
from calu.session.shared import SessionError, log
from calu.store import WaitingMessage

if TYPE_CHECKING:
    from calu.session.core import Session


START_TIMEOUT_S = 120
"""Upper bound for a Claude session to become ready in `Session.start`."""


TRACE_END_TIMEOUT_S = 60
"""How long `stop` waits for the session trace to be written to its end; longer than the
writer's own limit for that (`calu.traces.writer.FLUSH_TIMEOUT_S`)."""


AUTO_RESUME_LIMIT = 3
"""How many times within `AUTO_RESUME_WINDOW_S` a session resumes a run that ended on its own
(`Session.auto_resume`, `_resume_after_end`, D282); one more end in that time leaves it
stopped, so that a Claude Code that ends at every start is not started for ever. A resume
after an escalation timeout (`_stop_after_timeout`) is neither counted nor limited."""


AUTO_RESUME_WINDOW_S = 600.0
"""The time window of `AUTO_RESUME_LIMIT`, in seconds."""


def _named(own: Mapping[str, str]) -> str:
    """Name a conversation's own settings for a log line.

    Args:
        own: Key -> value.

    Returns:
        E.g. "claude.effort = high, honesty.mode = track" (sorted by key).
    """
    return ", ".join(f"{key} = {value}" for key, value in sorted(own.items()))


async def _first_of(*events: anyio.Event) -> None:
    """Return as soon as one of `events` is set.

    Args:
        *events: The events to wait for.
    """
    async with anyio.create_task_group() as tg:

        async def wait(event: anyio.Event) -> None:
            """Wait for `event`, then cancel the waits for the other events.

            Args:
                event: The event to wait for.
            """
            await event.wait()
            tg.cancel_scope.cancel()

        for event in events:
            tg.start_soon(wait, event)


async def start(
    session: Session,
    tg: TaskGroup,
    resume_id: str | None = None,
    model: str | None = None,
    effort: Effort | Literal["default"] | None = None,
    fork: Fork | None = None,
    session_id: str | None = None,
) -> None:
    """Start a Claude session in `tg` and return once it accepts messages.

    Side effects: changes the model and the effort in the harness's section of `config`
    (`config.claude` for Claude Code) as described under Args.

    Takes the settings the conversation holds itself (`calu.conversation_settings`). A
    resume and a fork read them from the conversation's newest run; a new conversation
    starts without any. They are laid over the stored settings: `config.honesty` and
    the `report_verbosity` of the harness's section become the stored values with the
    conversation's own ones on top. If that changes `config.honesty`, the checkers of the
    tool calls are built again (`_build_route_checkers`), because their prompts depend on it.

    Creates a `sessions` row (state "starting") that records the model, the effort and
    these settings. A `log` line names the settings when there are any. They were audited
    when a client chose them, not at this start.

    Restores the turns and the chat summary of the resumed session from the database.
    Asks `startup_warnings` about the settings of this run, the conversation's own
    included, and emits the answers as `log` warnings. Forgets which settings note the main
    agent got (`_settings_told`) and in which checkouts the agents of an earlier run worked
    (`_agent_checkouts`). Starts with an empty write log (`RunState.writes`). Gives the
    remarks that wait for a subagent of an earlier run to the main agent
    (`_settle_remarks`).

    Places the decoy files while `built_in_rules.decoys` is on (`_plant_decoys`): one in
    the decoy folder of the project, excluded from git, and one in the decoy folder in the
    home of Claude's user.

    Creates the run's snapshot repository if `changes.snapshot` is on
    (`WriteSets.prepare`). With `human_diffs.enabled`, deletes the `*.tmp.diff` files older
    than `human_diffs.keep_days` in the background (`_clean_human_diffs`).

    Opens the debug log of the run from the `debug_log` settings of now
    (`_open_debug_log`): with a level other than "OFF" it appends to its file. The run's
    task starts with that log as the current one, and so do the tasks `_spawn` starts.
    The log stays as it is until the next start.

    Starts the trace file of the run if `traces.enabled` is on (`_start_traces`). That
    creates a file in the trace directory of the project and collects the environment's
    secret values, which the trace must not hold. With `traces.redact` on, a redactor
    model checks each block before it is written.

    Creates a runner and starts it as a task in `tg`. The status bar's schedule for this
    run (`Statusbar.run`) and the watch of the decoy files (`_watch_decoys`) run next to
    it. Once the runner is ready, the row gets the Claude
    session id (with `session_id`: before the first turn). A fork records its origin and
    stores the turns it keeps under its own row (`_restore_context`).

    A start that is rejected because a session runs writes nothing. A start whose runner
    fails or is not ready in time leaves its `sessions` row, which `_run` ends as "failed"
    or "stopped". It records no fork origin and no inherited turns, and for a new
    conversation no conversation id. The row of a failed resume or fork has the id of the
    conversation it read (`_restore_context`).

    A plain resume puts the chat messages the agent had not read when the conversation
    stopped back into the queue, held (`requests._restore_queue`). It starts no turn for them.
    A fork does not take them.

    If the agent would not get all of the project's `AGENTS.md`, a person is asked once the
    session has started, and no message reaches the agent before that
    (`calu.session.instructions`).

    ARC, the agent relay chat: once the runner is ready, the session reads the chat
    channels of its conversation (`ArcLink.sync`). A fork is joined into the channels
    of the conversation it forks from, which writes memberships and join events to the
    database (`ArcLink.forked`). The first note of the run introduces each channel.

    Args:
        session: The session.
        tg: Task group that runs the session; it must outlive the session.
        resume_id: Conversation id to resume, or None for a new session.
        fork: Where to branch off the resumed conversation (agent/records/PLAN.md D36); None
            resumes it whole. Needs `resume_id`; the forked conversation gets its own session
            id, so the one that was forked from is left untouched.
        session_id: The conversation id a new or forked conversation gets, a UUID
            (D203); None lets Claude Code choose, and the id is then known with the first
            turn. Ignored for a plain resume, which keeps `resume_id`.
        model: Claude model alias or id for this and later sessions. None takes, for a
            resume or a fork, the model of the conversation's newest run
            (`SessionStore.last_run_settings`) if that run recorded one; otherwise it
            keeps the configured model.
        effort: Reasoning effort for this and later sessions; "default" uses Claude Code's
            default effort. None takes, for a resume or a fork, the effort the
            conversation chose for itself (`conversation_settings.effort_of`), else the
            effort of the conversation's newest run if that run recorded one; otherwise
            it keeps the configured effort. A failed read of the newest run or of the
            conversation's settings is logged; the configured values stay then.

    Raises:
        SessionError: If a session is already running, if the conversation to resume runs on
            another harness, if `fork` names a turn and the harness cannot fork before one
            (`Capabilities.fork_at_turn`), if the runner ended before it was ready (the
            message names the runner's error), or if it was not ready within
            `START_TIMEOUT_S` seconds (the runner is stopped then).
    """
    if session.state not in ("stopped", "failed") or not session._run_state.run_done.is_set():
        # Nothing of the running session is touched: a rejected start once cleared its
        # thinking and text that were not narrated yet.
        raise SessionError(f"a session is already {session.state}")
    # A new conversation starts with the stored settings; a resume and a fork inherit
    # what the conversation chose for itself.
    own: dict[str, str] = {}
    bridge = session._harness.settings
    if resume_id is not None:
        ran_on = None
        try:
            ran_on = await session.store.last_run_harness(resume_id)
            own = conversation_settings.parse(await session.store.conversation_settings(resume_id))
        except Exception:
            log.warning("reading the conversation's own settings failed", exc_info=True)
        if ran_on not in (None, session.harness_name):
            raise SessionError(
                f"this conversation runs on the harness {ran_on!r} and this session on "
                f"{session.harness_name!r}; continue it with a session of its own"
            )
    if effort is None:
        effort = conversation_settings.effort_of(own, bridge)
    if resume_id is not None and (model is None or effort is None):
        # A resume and a fork run as the conversation ran last, unless the caller named
        # a model or an effort: a new process knows only the configured ones.
        try:
            last_model, last_effort = await session.store.last_run_settings(resume_id)
        except Exception:
            log.warning("reading the model and effort of the last run failed", exc_info=True)
            last_model = last_effort = None
        if model is None:
            model = last_model
        if effort is None and last_effort in get_args(Effort):
            effort = cast(Effort, last_effort)
    if (
        fork is not None
        and fork.before_turn is not None
        and not session._harness.capabilities(session.config).fork_at_turn
    ):
        raise SessionError(
            f"{session._harness.product_name} does not support forking before a specific turn."
        )
    session._own_settings = own
    laid = conversation_settings.apply(session.settings.config, own, bridge)
    session.config = bridge.with_agent(
        session.config,
        model=UNSET if model is None else model,
        effort=UNSET if effort is None else (None if effort == "default" else effort),
        report_verbosity=bridge.agent(laid).report_verbosity,
    )
    if session.config.honesty != laid.honesty:
        session.config.honesty = laid.honesty
        session.checkers = configuration._build_route_checkers(session)
    # Read before this run's row exists, put back once the agent runs: after a start that
    # failed, the next one still finds the messages. A fork leaves them to its origin.
    unread_messages = (
        await _unread_messages(session, resume_id) if resume_id and fork is None else []
    )
    # The debug log of this run, from the settings of now; it is kept until the next start.
    session._debug = events._open_debug_log(session)
    session._calls_approved.clear()
    # A run begins: everything that describes one run starts from its default, except
    # what `RunState.following` carries over. That includes Claude's output that was not
    # narrated: text of an earlier session must not reach this one.
    session._run_state = session._run_state.following(tg)
    # No agent of an earlier run asks for a review any more.
    session._agent_checkouts.clear()
    session._tool_docs.clear()
    # No subagent of an earlier run can be told anything: what waits for one goes to
    # the main agent.
    found_changes._settle_remarks(session, everyone=True)
    session._ended_agents.clear()
    # A new run: the main agent hears the settings again with its first checked call.
    session._settings_told = ""
    await decoy_watch._plant_decoys(session)
    await session.write_sets.prepare()
    session.state = "stopped"
    await session.recorder.attempt(
        "creating the session row", session.store.start(events._identity(session))
    )
    if own:
        await session.recorder.attempt(
            "recording the conversation's own settings",
            session.store.set_conversation_settings(own),
        )
        await session.emit(Log(message=f"this conversation's own settings: {_named(own)}"))
    await events._set_state(session, "starting")
    inherited = await _restore_context(session, resume_id, fork)
    chosen = session_id if resume_id is None or fork is not None else None
    await tool_gate._refresh_checkouts(session)
    # The baseline of this run: the nearest trusted ancestor of HEAD as it is now.
    session._trust_stale = True
    await session.announce_honesty()
    # In a worker thread: some checks start a program (`agy --version`, a test of bubblewrap)
    # or ask AWS, and the other sessions of `calu serve` go on meanwhile.
    of_this_run = replace(session.settings, config=session.config)
    for warning in await anyio.to_thread.run_sync(session.startup_warnings, of_this_run):
        await session.emit(Log(level="warning", message=warning))
    session._permission_mode = None  # the new run reports its own
    unread = await instructions._check_instructions(session)
    runner = session.runner = session.runner_factory()
    # The runner puts this level into the system prompt; only a later change is told.
    session._reporting_told = bridge.agent(session.config).report_verbosity
    # After the runner is set and without an await in between: the end of an earlier run
    # closes the trace only while its own runner is the current one (`_run`).
    trace_files._start_traces(session, tg, resume_id, fork is not None, chosen)
    if session.config.human_diffs.enabled:
        tg.start_soon(partial(human_edits._clean_human_diffs, session))
    # The run's task, and with it the runner, its hooks and its events, keeps the debug
    # log as the current one (`debuglog.use`): a task takes the context of its start.
    with debuglog.use(session._debug):
        tg.start_soon(partial(_run, session), runner, resume_id, fork, chosen)
    tg.start_soon(session.statusbar.run, session._run_state.run_done)
    if session.decoys is not None:
        tg.start_soon(partial(decoy_watch._watch_decoys, session), session._run_state.run_done)

    ready = anyio.Event()

    async def wait_ready() -> None:
        """Wait until the runner is ready, then set `ready`."""
        await runner.wait_ready()
        ready.set()

    async with anyio.create_task_group() as waiters:
        waiters.start_soon(wait_ready)
        with anyio.move_on_after(START_TIMEOUT_S):
            await _first_of(ready, session._run_state.run_done)
        waiters.cancel_scope.cancel()

    if session._run_state.run_done.is_set():
        raise SessionError(
            f"{session._harness.agent_name} session ended during start: "
            f"{session._run_state.run_error or 'exit'}"
        )
    if not ready.is_set():
        await runner.stop()
        raise SessionError(
            f"{session._harness.agent_name} session was not ready within {START_TIMEOUT_S} s"
        )
    # As early as possible: a session that stops before its first turn (an escalation that
    # timed out, for example) must still be resumable by its conversation id (D27). An
    # id calu chose is known now, and so is the id of a plain resume, which Claude Code
    # keeps; Claude Code reports it with the first turn only. Without the resumed id, a
    # timeout in the first turn of a resumed run named `calu sessions` instead of
    # `calu run --resume <id>` (test plan M15).
    plain_resume = resume_id if fork is None else None
    await events._record_conversation(session, runner.session_id or chosen or plain_resume)
    if plain_resume:
        await session.recorder.attempt_later("keeping the session's name", session.store.keep_name)
    await session.recorder.written()  # a session that has started has its id in the database
    # ARC: this run tells the agent about its channels again. A fork joins the channels
    # of the conversation it forks from; a resume has its memberships already.
    session._arc_sent.clear()
    session.arc.begin_run()
    if fork is not None and resume_id is not None:
        await session.arc.forked(resume_id)
    else:
        await session.arc.sync()
    if session._permission_mode is None and runner.mode is not None:
        # The harness reports its mode with the first turn; until then the mode calu
        # started it in is the best a client can be shown.
        await requests._note_permission_mode(session, runner.mode, None)
    if fork is not None and resume_id is not None:
        # So that the fork's page can say where its first turns come from, and the
        # conversation it left can be found from it.
        await session.recorder.attempt(
            "recording what the session is a fork of",
            session.store.set_fork_origin(resume_id, fork.before_turn),
        )
    # Only now, with Claude Code running: a fork whose start failed must not leave a
    # conversation behind that is listed and cannot be resumed.
    for turn in inherited:
        await session.recorder.attempt(
            "storing an inherited turn with the fork", session.store.save_turn(turn)
        )
    await requests._restore_queue(session, unread_messages)
    await events._set_state(session, "idle")
    if unread:
        # Not a tracked background task: reading the history waits for those.
        tg.start_soon(instructions._ask_about_instructions, session, unread)


async def _unread_messages(session: Session, conversation_id: str) -> list[WaitingMessage]:
    """Read the chat messages a conversation's agent had not read when it stopped.

    Never raises: a failed read is logged and reported as a `log` warning.

    Args:
        session: The session.
        conversation_id: The conversation that is resumed.

    Returns:
        The messages, oldest first; empty without any and after a failed read.
    """
    try:
        return await session.store.queued_messages(conversation_id)
    except Exception as exc:
        log.warning("reading the queued messages failed", exc_info=True)
        await events._emit_safely(
            session,
            Log(
                level="warning",
                message="The messages that waited in the queue when this conversation stopped "
                f"could not be read: {one_line(str(exc))}",
            ),
        )
        return []


async def _run(
    session: Session,
    runner: Runner,
    resume_id: str | None = None,
    fork: Fork | None = None,
    session_id: str | None = None,
) -> None:
    """Run `runner` until it ends; then mark the session as stopped or failed.

    Never raises: runner errors are logged and reported as a `log` event. A run that
    ended without a `stop` since it began, because Claude Code ended or failed on its own,
    is resumed afterwards in a task of its own with `auto_resume` (`_resume_after_end`,
    D282).

    Side effects at the end of the run: cancels the honesty reviews in flight, releases the
    session's locks and denies the open escalations. Empties the queue of chat messages the
    agent did not read; the stored copy stays for a resume, and clients get a `log` warning
    that says so (`requests._empty_queue`). Waits for the background work of the
    last turn, ends the trace, records the end in the `sessions` row and deletes the
    write-set snapshots.

    Args:
        session: The session.
        runner: The runner of this session.
        resume_id: Conversation id to resume, or None.
        fork: Where to branch off the resumed conversation, or None (agent/records/PLAN.md D36).
        session_id: The id a new or forked conversation gets, or None (D203).
    """
    stops = session._stops
    try:
        await runner.run(
            session, partial(events._on_runner_event, session), resume_id, fork, session_id
        )
    except Exception as exc:
        log.exception("%s session failed", session._harness.agent_name)
        session._run_state.run_error = f"{type(exc).__name__}: {exc}"
        hints = session._harness.failure_hint(str(exc), session.config)
        if isinstance(exc, ForkRefused) and not hints:
            hints = (
                "The harness refused the fork point: resume the conversation whole "
                "(without --fork-before-turn), or pick another turn."
            )
        suffix = f" {hints}" if hints else ""
        await events._emit_safely(
            session,
            Log(
                level="error",
                message=f"{session._harness.agent_name} session failed: {exc}{suffix}",
            ),
        )
    finally:
        session._run_state.run_done.set()  # first, so that `stop` never waits for a broken client
        for reviews in list(session._reviews.values()):
            if reviews.run is not None:
                # An honesty review in flight ends with the run; it has verified nothing.
                reviews.run.scope.cancel()
        with anyio.CancelScope(shield=True):
            session.locks.close()  # every lock and ticket of the session (D276)
            await session.desk.cancel_all(f"The {session._harness.agent_name} session ended.")
            await requests._empty_queue(session)
            await events._wait_quiet(session)  # the last turn is recorded before the session ends
            final: State = "failed" if session._run_state.run_error else "stopped"
            await events._set_state_safely(session, final)
            if session.runner is runner:
                await trace_files._end_traces(session, f"The session ended ({final}).")
            # A queued state written after the end would show the ended session as working.
            await session.recorder.written()
            await session.recorder.attempt(
                "recording the end of the session", session.store.end(final)
            )
            await session.write_sets.discard()
        tg = session._run_state.tg
        if session.auto_resume and session._stops == stops and tg is not None:
            agent = session._harness.product_name
            why = session._run_state.run_error or f"{agent} ended the session"
            tg.start_soon(partial(_resume_after_end, session), tg, stops, why)


async def stop(session: Session) -> None:
    """Stop the Claude session and wait until its runner has ended.

    Open escalations are cancelled (their tool calls are denied). No held message is written
    to the agent any more (`RunState.stopping`). Claude's text that was
    not narrated yet is dropped. Waits for the background work of the last turn (narration,
    storing the turn, folding), at most `BACKGROUND_TIMEOUT_S` seconds, for the queued
    database writes, at most `QUEUED_WRITES_S` seconds (`events._wait_quiet`), and for the
    session trace to be written to its end, at most `TRACE_END_TIMEOUT_S` seconds. Gives
    back the session's codalu ledgers (`codalu_link._close`).
    A background review of changed files that is due and has not started is not
    started any more (`ChangeQueue.drop`, for every checkout); the next session finds
    those files again. Empties the write log of the run (`RunState.writes`).
    With no session running, it still drops the pending reviews and clears the write log
    and the pending narration; it then gives the codalu ledgers back and sets the state to
    "stopped" (a state "failed" stays), without waiting for a runner. A run that ends after
    this call was ended by calu, and is not resumed automatically (`auto_resume`).

    Args:
        session: The session.
    """
    session._stops += 1
    for queue in list(session._changes.values()):
        queue.drop()
    session._run_state.claude_outputs.clear()
    # No change found after this stop is attributed from the calls of the stopped run.
    session._run_state.writes.clear()
    if not session._run_state.run_done.is_set():
        # Before the denials: they can end the turn, and its end must not hand the next
        # message of the queue to an agent that is about to end.
        session._run_state.stopping = True
        await session.desk.cancel_all("The session was stopped.")
        assert session.runner is not None
        await session.runner.stop()
        await session._run_state.run_done.wait()
    await events._wait_quiet(session)
    with anyio.move_on_after(TRACE_END_TIMEOUT_S):
        # The run's last act is to write what its trace still holds (`_run`).
        await session._trace_closed.wait()
    await codalu_link._close(session)
    if session.state not in ("stopped", "failed"):
        await events._set_state_safely(session, "stopped")


async def interrupt(session: Session) -> None:
    """Stop Claude's current turn; the session stays usable.

    Side effects: drops the main agent's text and thinking that were not narrated yet;
    forgets the steps counted for open escalations and wakes the held calls; ends
    the pending reviews of foreground subagent results as cancelled, with no note to Claude.
    Open escalations stay open. Background subagents keep running if a turn is open; without
    one, Claude Code ends them, and the session is idle once they have ended
    (`events._end_busy_without_turn`). Nothing here waits for the database.

    Args:
        session: The session.

    Raises:
        SessionError: If no session runs.
    """
    runner = events._require_running(session)
    # the main agent's text of the interrupted turn
    session._run_state.claude_outputs.pop(None, None)
    rows = session.desk.turn_interrupted()
    if rows:
        # Beside the interrupt: while the database is away, this write waits.
        events._spawn(session, session.desk.cancel_interrupted, rows)
    run = session._run_state
    run.subagents_stopped = run.busy and not run.main_turn
    await runner.interrupt()
    await events._end_busy_without_turn(session)


def _stop_soon(session: Session) -> None:
    """Start stopping the session in a task of its own, if a run has a task group.

    For callers that run inside a tool call that is being held: waiting for the runner to
    end there would deadlock.

    Args:
        session: The session.
    """
    if session._run_state.tg is not None:
        # Not a tracked background task: `stop` waits for those, and this one calls it.
        session._run_state.tg.start_soon(partial(_stop_quietly, session))


async def _stop_quietly(session: Session) -> None:
    """Stop the session for a reason of calu's own; never raises.

    The reasons are too many failed store writes (`calu.recorder`) and incomplete standing
    instructions that nobody agreed to run with (`calu.session.instructions`).

    Args:
        session: The session.
    """
    try:
        await session.stop()
    except Exception:
        log.exception("stopping the session failed")


def _stop_after_timeout_soon(session: Session) -> None:
    """Start stopping the session after an escalation timeout, in a task of its own.

    For the desk, which calls this inside the tool call that is being held. With
    `auto_resume` the task resumes the conversation after the stop
    (`_stop_after_timeout`).

    Args:
        session: The session.
    """
    tg = session._run_state.tg
    if tg is not None:
        # Not a tracked background task: `stop` waits for those, and this one calls it.
        tg.start_soon(partial(_stop_after_timeout, session), tg)


async def _stop_after_timeout(session: Session, tg: TaskGroup) -> None:
    """Stop the session after an escalation timed out, then resume it if so configured.

    The stop ends the turn and Claude Code's process (D27). With `auto_resume` the same
    conversation is started again at once (`_resume_now`). Never raises: a failure is
    logged.

    Side effects: those of `stop` and of `_resume_now`.

    Args:
        session: The session.
        tg: The task group of the run that timed out; it outlives the run and runs the
            resumed one.
    """
    try:
        await session.stop()
    except Exception:
        log.exception("stopping the session after an escalation timeout failed")
        return
    if session.auto_resume:
        await _resume_now(
            session,
            tg,
            "The session was stopped by the escalation timeout: nobody decided the step in "
            "time, so it was denied and the turn ended.",
        )


async def _resume_after_end(session: Session, tg: TaskGroup, stops: int, why: str) -> None:
    """Resume a conversation whose run Claude Code ended on its own (D282).

    Called by `_run` in a task of its own for a run that ended without `stop`. Nothing is
    resumed if `stop` was called since (a client or the end of `calu run` stopped the
    session in the meantime), or if a run already started again. Nor is it resumed if this
    would be the `AUTO_RESUME_LIMIT`+1-th resume by this function within
    `AUTO_RESUME_WINDOW_S`. In that last case a `log` error says so and names how to resume
    by hand. Never raises.

    Side effects: those of `_resume_now`; notes the time of the resume.

    Args:
        session: The session.
        tg: The task group of the run that ended; it runs the resumed one.
        stops: The number of `stop` calls when the run began (`Session._stops`).
        why: What ended the run: the runner's error, or that Claude Code ended it.
    """
    claude_id = session.session_id
    if session._stops != stops or session.state not in ("stopped", "failed") or claude_id is None:
        return
    agent = session._harness.product_name
    now = anyio.current_time()
    session._auto_resumed = [t for t in session._auto_resumed if now - t < AUTO_RESUME_WINDOW_S]
    if len(session._auto_resumed) >= AUTO_RESUME_LIMIT:
        await events._emit_safely(
            session,
            Log(
                level="error",
                message=f"{agent} ended the session again ({one_line(why)}); it was "
                f"resumed {AUTO_RESUME_LIMIT} times within "
                f"{AUTO_RESUME_WINDOW_S / 60:.0f} minutes, so it stays stopped. "
                f"`/start {claude_id}` in a client or `calu run --resume {claude_id}` takes "
                "the conversation up again.",
            ),
        )
        return
    session._auto_resumed.append(now)
    await _resume_now(session, tg, f"{agent} ended the session ({one_line(why)}).")


async def _resume_now(session: Session, tg: TaskGroup, cause: str) -> None:
    """Start the stopped session's conversation again at once, waiting for the user (D282).

    `start` with the conversation id only, which takes the model of the last run and the
    effort the conversation chose for itself, else that of the last run: a new
    `sessions` row that reads the turns of the earlier ones (D65), in state "idle". Nothing
    is sent to Claude, so the session waits for the user's next message. `cause` appears
    only in the `log` message. Never raises.

    Side effects: those of `start`; emits a `log` warning that names `cause` and says that
    the conversation was resumed, or a `log` error if the start failed, naming how to
    resume by hand. Nothing happens without a conversation id.

    Args:
        session: The session.
        tg: The task group that runs the resumed session.
        cause: Why the session stopped, one or two sentences for the user.
    """
    claude_id = session.session_id
    if claude_id is None:
        return
    try:
        await session.start(tg, resume_id=claude_id)
    except Exception as exc:
        log.exception("resuming the session failed")
        await events._emit_safely(
            session,
            Log(
                level="error",
                message=f"{cause} It could not be resumed ({one_line(str(exc))}); "
                f"`/start {claude_id}` in a client or `calu run --resume {claude_id}` takes "
                "the conversation up again.",
            ),
        )
        return
    await events._emit_safely(
        session,
        Log(
            level="warning",
            message=f"{cause} The conversation is resumed and waits for you; send a "
            'message (for example "continue") to go on from where it stopped.',
        ),
    )


async def _restore_context(
    session: Session, resume_id: str | None, fork: Fork | None = None
) -> list[TurnRecord]:
    """Load the turns and the chat summary of the session that is resumed.

    A new session (or a database error) starts with no turns and the empty summary.

    Side effects: sets the turns, the next turn number and the summary of
    `session.context`. `SessionStore.load_previous` writes `resume_id` into this session's
    `sessions` row while that has no conversation id.

    A resume, and a fork that keeps the whole conversation, number their first turn after
    the highest turn the conversation recorded (`SessionStore.highest_turn`). The restored
    turns are only those the chat summary does not cover, and when it covers all of them
    none is restored.

    A fork keeps only the turns before its fork point, and its first turn takes the number
    of the first discarded one. The fork runs under a session id of its own, and a
    conversation is read back by that id (`SessionStore.load_previous`): the caller
    therefore stores the returned turns under the fork's own `sessions` row once the
    runner is ready. Without that copy, resuming the fork later would find only the turns
    the fork ran itself. The chat summary is copied by `load_previous`.

    A summary that already covers a turn the fork discards cannot be unfolded. That is
    reported as a `log` warning, and the fork's copy of the summary is recorded as
    covering the turns before the fork point only, so that the turns the fork runs are
    read back when it is resumed.

    A turn may not have ended when the fork is made: it waited on a decision, or its
    session was cut off. The fork copies such a turn with its inputs and its prompt uuid,
    without steps and answer, because its row holds none before it ends. The copy gets
    `ended_at` set to now, because the fork never continues that turn. Claude Code's copy
    of the transcript holds the turn's prompt, and the fork's own first input starts the
    next turn. The steps of the turn stay with the session that ran them (a fork inherits
    no `steps` rows, D65).

    A conversation the store knows nothing about gets one turn that reports what the
    harness's transcript says the user wrote (`_unwitnessed`).

    Args:
        session: The session.
        resume_id: Conversation id to resume, or None for a new session.
        fork: Where the resumed conversation is branched off, or None.

    Returns:
        The turns the caller has to store under this session's row: what a fork
        inherits, and the turn that describes a conversation the store does not know.
        Empty for a new session and for a plain resume of a conversation the store knows.
    """
    turns: list[TurnRecord] = []
    summary = ""
    unknown_to_store = False
    if resume_id is not None:
        try:
            turns, summary = await session.store.load_previous(resume_id)
        except Exception:
            log.exception("restoring the context of %s failed", resume_id)
        else:
            if not turns and not summary:
                unwitnessed = await _unwitnessed(session, resume_id)
                if unwitnessed is not None:
                    # Stored with this session also on a plain resume: the store holds
                    # nothing of this conversation yet.
                    turns, unknown_to_store = [unwitnessed], True
    before = fork.before_turn if fork is not None else None
    if before is not None:
        # `turns` are the turns the summary does not cover. If the lowest of them is
        # above the fork point (or there is none), the summary reaches past it.
        if summary and min((turn.index for turn in turns), default=before + 1) > before:
            await events._emit_safely(
                session,
                Log(
                    level="warning",
                    message=(
                        "the chat summary the checkers read also covers turns this "
                        f"fork discards (turn {before} and later). Correct it with "
                        "`calu summary <session id> --edit` (`calu sessions` "
                        "shows the id)."
                    ),
                ),
            )
            await session.recorder.attempt(
                "recording what the fork's summary covers",
                session.store.save_summary(summary, before - 1),
            )
        turns = [turn for turn in turns if turn.index < before]
    if fork is not None:
        forked_at = datetime.now(UTC)
        turns = [
            turn if turn.ended_at is not None else turn.model_copy(update={"ended_at": forked_at})
            for turn in turns
        ]
    next_index = before
    if resume_id is not None and before is None:
        # After the highest turn the conversation recorded, not after the highest one
        # restored: with every turn folded none is restored, and the number 1 again would
        # give two turns of one conversation the same number.
        highest = 0
        try:
            highest = await session.store.highest_turn(resume_id)
        except Exception:
            log.exception("reading the highest turn of %s failed", resume_id)
        next_index = max([highest, *(turn.index for turn in turns)]) + 1
    session.context.restore(turns, next_index=next_index)
    session.context.summary = summary or EMPTY_CHAT_SUMMARY
    return turns if fork is not None or unknown_to_store else []


async def _unwitnessed(session: Session, resume_id: str) -> TurnRecord | None:
    """Describe a conversation the store does not know from the harness's transcript.

    Side effect: reports as a `log` event that the conversation ran without calu, or, on a
    harness that only runs under calu, that calu's database has no record of it.

    Args:
        session: The session.
        resume_id: The harness's id of the conversation that is resumed or forked.

    Returns:
        One turn that tells the checkers what the transcript says the user asked for
        (`calu.harness.api.unwitnessed_turn`); None without a
        transcript reader, without a readable transcript or without a typed message in it.
    """
    if session.transcript_inputs is None:
        return None
    product = session._harness.product_name
    outside_calu = session._harness.capabilities(session.config).foreign_conversations
    try:
        inputs = await anyio.to_thread.run_sync(session.transcript_inputs, resume_id)
    except Exception:
        log.exception("reading %s's transcript of %s failed", product, resume_id)
        return None
    turn = unwitnessed_turn(inputs, product, outside_calu)
    if turn is not None:
        if outside_calu:
            origin = (
                f"the conversation {resume_id} was started in {product} without "
                "calu: none of its steps was checked."
            )
        else:
            origin = (
                f"calu's database has no record of the conversation {resume_id}, which ran "
                f"earlier on {product}: it is not known which of its steps were checked."
            )
        await events._emit_safely(
            session,
            Log(
                level="warning",
                message=(
                    f"{origin} The checkers are told what its "
                    f"transcript says the user wrote ({len(inputs)} message(s))."
                ),
            ),
        )
    return turn
