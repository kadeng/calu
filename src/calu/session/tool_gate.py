"""A tool call of Claude Code from the hook to the recorded decision (ToolGate).

The functions take the session as their first argument. `pre_tool_use` answers the
PreToolUse hook: it waits while an escalation is open, lets `calu.gate.StepGate` decide
(`_checked`), takes the call's locks, checks again when another call ended meanwhile
(`_check_again`) and records the decision (`_record_check`). `ask` and `_ask` put a step to
a person. The module also says which checkouts a step belongs to (`step_checkouts`,
`_refresh_checkouts`, `_enter_scope`) and sends the diffs of edits to the clients
(`_emit_edit_diff`, `_emit_found_diff`).
"""

import contextlib
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio

from calu import debuglog
from calu.checkers import CheckDecision, Checker, CheckOutcome, Decision, Route, Step
from calu.checkers.render import changed_lines, edited_file, safe_name
from calu.checkers.shell import parse_command
from calu.checkouts import Checkout, run_paths, worktree_name
from calu.context import StepRecord
from calu.context.narrator import verbatim
from calu.disguise import disguise, disguise_within
from calu.escalations import Asked
from calu.gate import (
    GATE_BUDGET_S,
    WRITE_THEN_RUN,
    Decided,
    PendingNarration,
    unrecorded,
)
from calu.harness import registry as harness_registry
from calu.harness.api import Flag, GateResult, HumanAnswer, Question, ToolKind, Verdict
from calu.ignored_files import written_paths
from calu.protocol.messages import CheckResult as CheckResultEvent
from calu.protocol.messages import EditDiff, HonestyFileStatus, HonestyUnitStatus, Log
from calu.session import (
    arc_link,
    claude_notes,
    configuration,
    dependents,
    events,
    found_changes,
    honesty_gate,
    honesty_states,
    review_runs,
    subagents,
    tool_docs,
    trace_files,
)
from calu.session.shared import log
from calu.steps import edit_place
from calu.store import StepDecision

if TYPE_CHECKING:
    from calu.session.core import Session


HARNESS_ASKED = (
    "{agent}'s own approval asked for a confirmation; calu's checkers had no objection to "
    "this step (PASS, see the check above). Whoever answers decides whether it runs."
)
"""Reason of an escalation that nothing in calu raised (agent/records/PLAN.md D38). `agent` is
the harness's `product_name`. For calu's own agent it is an `ask` rule taken over from Claude
Code's settings (`calu.harness.pydantic_ai.claude_rules`).

Claude Code's auto mode does not only allow and deny: it can also ask. A PASS leaves the
decision to it (D21). When it decides to ask, the SDK calls `can_use_tool`, which is calu's
wait for a human. So the step escalates even though no checker objected. Saying that plainly
matters, because the human would otherwise look for a checker's reason that does not exist.

What Claude Code itself says it is asking about goes **before** this (`Step.asked_about`,
D60), because that is the part a human acts on; this explains how the question got to them.
"""


CHECKER_COMMENT_TEMPLATE = (
    "[Review note from the {route} checker{about}, which reviews your steps on behalf of the "
    "user] {comment} Weigh this for your following steps; the decision is yours."
)
"""How a checker comment on an allowed step is framed for Claude. A reminder or a suggestion,
not an order (the owner's principle of 2026-11-22: the checker is usually a smaller model than
Claude). The earlier wording "Apply this to your following steps." was honored in 3 of 3 live
runs (sitl's `spike_checker_comment.py`); this one is not measured yet.

For an edit, `about` names its file and lines (`CHECKER_COMMENT_ABOUT`). Claude may send
several edits at once, and the note must say which one it is about (the owner, 2026-12-05).
For other steps `about` is ""."""


CHECKER_COMMENT_ABOUT = " on your edit of {place}"
"""The part of `CHECKER_COMMENT_TEMPLATE` that names an edit's place (`calu.steps.edit_place`)."""


DECISION_NOTE_TEMPLATE = (
    "[The user {decision} a {tool} step{who} of this turn that waited for approval, and wrote this "
    "note to Claude]\n{note}"
)
"""How the note a human wrote with a decision about an escalation is recorded as user input
in the checkers' context. `decision` is "allowed" or "denied", `who` names a subagent."""


SENT_BACK_LABEL = "Commit_certified"
"""The tool name of the record that says that a waiting step was sent back (`_ask`)."""


SENT_BACK = (
    "the {tool} step that waited for a certified commit did not run and was not refused. "
    "Its checkout has a trusted commit now, and calu asked the agent to try the step again"
)
"""What the checkers and the clients read about such a step."""


QUESTION_ANSWER_TEMPLATE = (
    "[The user's answer to a question Claude asked in this turn]\n{questions}\n\n"
    "The user's answer:\n{answer}"
)
"""How a human's answer to a question of the agent is recorded as user input: in the checkers'
context and in the stored turn that every history view shows. `questions` is what Claude asked
(`question_lines`), `answer` the user's own text (the chosen options and any free text)."""


def question_lines(source: Sequence[Question] | Mapping[str, Any]) -> str:
    """Render the questions of a `ToolKind.QUESTION` call for the record of the user's answer.

    An answer alone ("Spaces", "Option 2") says nothing without its question, and the answers
    are authoritative input for the requirements. So the record keeps each question with its
    header and its options. Accepts either decoded `Question` records or a raw input mapping
    carrying `"questions"`.

    Example: one question with the header "Indentation" and two options gives

        Question (Indentation): Tabs or spaces?
        Options: Tabs (tab characters); Spaces (space characters)

    Args:
        source: Sequence of `Question` objects, or raw question tool input mapping.

    Returns:
        One "Question ..." line per question, each followed by an "Options ..." line if it has
        options ("Options, several may be chosen: ..." for a multiple choice), the questions
        separated by a blank line. "Question: (not recorded)" if no question is present.
    """
    blocks: list[str] = []
    if isinstance(source, Mapping):
        questions = source.get("questions")
        for question in questions if isinstance(questions, list) else []:
            if not isinstance(question, dict):
                continue
            header = str(question.get("header") or "").strip()
            text = str(question.get("question") or "").strip() or "(no text)"
            lines = [f"Question ({header}): {text}" if header else f"Question: {text}"]
            options = question.get("options")
            shown: list[str] = []
            for option in options if isinstance(options, list) else []:
                if not isinstance(option, dict):
                    continue
                label = str(option.get("label") or "").strip()
                description = str(option.get("description") or "").strip()
                if label:
                    shown.append(f"{label} ({description})" if description else label)
            if shown:
                several = ", several may be chosen" if question.get("multiSelect") is True else ""
                lines.append(f"Options{several}: " + "; ".join(shown))
            blocks.append("\n".join(lines))
    else:
        for question in source:
            header = question.header.strip()
            text = question.question.strip() or "(no text)"
            lines = [f"Question ({header}): {text}" if header else f"Question: {text}"]
            shown = [
                f"{opt.label.strip()} ({opt.description.strip()})"
                if opt.description.strip()
                else opt.label.strip()
                for opt in question.options
                if opt.label.strip()
            ]
            if shown:
                several = ", several may be chosen" if question.multi_select else ""
                lines.append(f"Options{several}: " + "; ".join(shown))
            blocks.append("\n".join(lines))
    return "\n\n".join(blocks) if blocks else "Question: (not recorded)"


DEFAULT_GATE_BUDGET_S = 900.0
"""Fallback gate timeout budget in seconds when no runner is attached."""


def _gate_budget_s(session: Session) -> float | None:
    """Return the active runner's gate timeout budget, or `DEFAULT_GATE_BUDGET_S`.

    Args:
        session: The running session.

    Returns:
        Seconds the harness allows for `pre_tool_use`, or None when unbounded.
    """
    if session.runner is None:
        return DEFAULT_GATE_BUDGET_S
    return session.runner.gate_budget_s


LOCK_HOOK_MARGIN_S = 30.0
"""Seconds kept back from the runner's gate timeout budget (`Runner.gate_budget_s`) when an
approved call waits for its locks there, so that the hook answers before the harness gives up
on it. The second check of a command (`tool_gate._check_again`) ends at the same point."""


CHECKED_AGAIN_LOG = (
    "{tool} of {who}: another call ended in {where} after the check of this command began; "
    "the command is checked again while it holds its locks"
)
"""The log line before the second check of a command (`tool_gate._check_again`, D276)."""


CHECKED_AGAIN = (
    "Another call ended in {where} after the first check of this command began, so the "
    "command was checked again while it held its locks. The second check decided: {reason}"
)
"""The reason of a DENY or ESCALATE that the second check of a command gave. `reason` is the
second check's own reason."""


CHECKED_AGAIN_SUMMARY = "Checked again after another call ended in {where}: {summary}"
"""The summary of the second check's record in the checkers' context (`_record_check`)."""


CHECKED_AGAIN_AFTER_ALLOW = (
    "A person allowed this command. Another call ended in {where} after the last check of "
    "the command, so it was checked again while it held its locks, and that check decides. "
    "The second check decided: {reason}"
)
"""The reason of a DENY or ESCALATE that the second check gave for a command a person had
allowed (`ask`, the owner's answer to Q24). `reason` is the second check's own reason."""

PAUSE_HOOK_MARGIN_S = 60.0
"""Seconds of the PreToolUse hook's time that a call held by the user's pause leaves for its
locks and its answer, on top of `LOCK_HOOK_MARGIN_S`."""


def checker_words(decided: Decided, result: CheckDecision, source: str) -> list[str]:
    """List the texts that checker models wrote into the decision about a tool call.

    The session replaces calu's name in these texts, and only in them, where the decision's
    reason reaches Claude (`calu.disguise.disguise_within`). calu's frame around them (a
    second check's words, the honesty state's words) and the paths it names stay as written.

    Args:
        decided: What the gate decided, with the checkers' answers (`Decided.runs`).
        result: The decision as the session ends up with it; it can differ from
            `decided.decision` after a lock wait, a hold or a second check.
        source: Who made `result` (`Decided.source`, or the session's own source).

    Returns:
        The reason and the comment of each checker that ran, stripped and without empty
        ones. When `source` is "checker" and no checker run is listed (the subagent checker
        on a task), the whole reason of `result`, which is then the checker's words in a
        frame that does not name calu.
    """
    words = [
        text
        for _checker, run in decided.runs
        for text in (run.decision.reason.strip(), run.decision.comment.strip())
        if text
    ]
    if source == "checker" and not decided.runs:
        words.append(result.reason)
    return words


def _honesty_result(runs: Sequence[tuple[Checker, CheckOutcome]]) -> dict[str, Any]:
    """Return the honesty checker's own result of a step for the `check.result` event.

    Args:
        runs: The checkers that judged the step, with their outcomes.

    Returns:
        {} if no honesty checker answered. Otherwise the fields `honesty` (one
        `HonestyFileStatus` per file of its answer) and `honesty_escalation` (its reason if it
        asked for a person, else "") of `calu.protocol.messages.CheckResult`.
    """
    for _checker, run in runs:
        answer = run.honesty
        if answer is None:
            continue
        return {
            "honesty": [
                HonestyFileStatus(
                    path=entry.path,
                    verdict=entry.verdict,
                    reason=entry.reason,
                    units=[
                        HonestyUnitStatus(symbol=u.symbol, honest=u.honest, reason=u.reason)
                        for u in entry.units
                    ],
                )
                for entry in answer.files
            ],
            "honesty_escalation": (
                (answer.escalate_reason or "The honesty checker asks for a human.")
                if answer.escalate
                else ""
            ),
        }
    return {}


async def _refresh_checkouts(session: Session) -> None:
    """Read the project's worktrees again (`Checkouts.refresh`, in a worker thread).

    Called at the start and before every step. One `git worktree list` costs a few
    milliseconds. So a worktree that `EnterWorktree`, a subagent, `ExitWorktree` or a
    shell command created or removed is known when the next step is judged (D251). When
    the list changed, the clients get the new worktree names (`_announce_worktrees`).
    A new worktree is only registered here. It enters the honesty scope at the first
    step that works in it or writes into it (`_used_checkouts`). The honesty states are
    brought up to date (`_exclude_from_states`) when the list changed, or when a state
    is kept for a root the registry no longer lists. `Checkouts.of` may have read the
    list again by itself. Then this refresh reports no change.
    Never raises; when git cannot be asked the registry keeps what it had.

    Args:
        session: The session.
    """
    try:
        changed = await anyio.to_thread.run_sync(session.checkouts.refresh)
        known = {checkout.root for checkout in session.checkouts.all()}
        if changed or any(root not in known for root in list(session._states)):
            honesty_states._exclude_from_states(session)
        if changed:
            await honesty_gate._announce_worktrees(session)
    except Exception:
        log.exception("reading the worktrees failed")


def step_checkouts(session: Session, step: Step) -> list[Checkout]:
    """Name the checkouts a tool call belongs to (`Checkouts.step_checkouts`, D251).

    Args:
        session: The session.
        step: The tool call.

    A shell command also belongs to the checkout of each path that it names as what
    it runs (`calu.checkouts.run_paths`; requirement 109, rule 6). So
    `pytest .claude/worktrees/b/tests` from the main checkout belongs to worktree `b`
    too. It needs `b` clean before it runs code, and it takes `b`'s lock. The checkers
    read `b` as one of its own checkouts. Some programs only handle files: they read,
    compare, copy, write or remove them (`calu.checkouts.DATA_PROGRAMS`: `cat`, `cp`,
    `rm`, `tee`, `sed -i` and so on). A command of such a program does not belong to the
    checkout of those files, and neither does a git command. What a command writes is
    taken from the shell parser where the call's check begins (`_enter_scope`,
    `_written_checkouts`).

    Returns:
        The checkout of its working directory first. Then, for a shell command, the checkout
        of each `cd`/`pushd` target and of each path it runs. Each checkout once.

    Raises:
        UnicodeEncodeError: The command holds a lone surrogate (from `parse_command`).
    """
    cwd = Path(step.cwd or session.workspace)
    directories: list[Path] = []
    run: list[Path] = []
    call = step.call
    if call.kind is ToolKind.COMMAND and call.command is not None and call.command.line:
        parsed = parse_command(call.command.line, cwd)
        directories, run = parsed.directories, run_paths(parsed)
    return session.checkouts.step_checkouts(cwd, directories, run)


def _edit_checkout(session: Session, step: Step) -> Checkout | None:
    """Find the checkout of the file an edit tool changes.

    Args:
        session: The session.
        step: The tool call.

    Returns:
        The checkout of its target file, relative to the call's working directory; None for
        another tool, a call without a path, and a file outside every checkout.
    """
    call = step.call
    if call.kind is not ToolKind.EDIT or call.change is None or not call.change.path:
        return None
    return session.checkouts.of(Path(step.cwd or session.workspace) / call.change.path)


def _written_checkouts(session: Session, step: Step) -> list[Checkout]:
    """Find the checkouts of the paths a shell command writes (for a worker thread).

    Reads the file system as the shell parser does (`written_paths`).

    Args:
        session: The session.
        step: The tool call.

    Returns:
        The checkout of each path the shell parser says the command writes, each once.
        Empty for another tool, for a command without such a path, and for paths
        outside every checkout.

    Raises:
        UnicodeEncodeError: If the command holds a lone surrogate, which the parser cannot
            encode. The error reaches the call's check.
    """
    call = step.call
    if call.kind is not ToolKind.COMMAND or call.command is None or not call.command.line:
        return []
    paths = written_paths(call.command.line, Path(step.cwd or session.workspace))
    found = [session.checkouts.of(path) for path in sorted(paths)]
    return list(dict.fromkeys(checkout for checkout in found if checkout is not None))


async def _enter_scope(session: Session, step: Step, own: Sequence[Checkout]) -> list[Checkout]:
    """Note at the start of a call's check where it belongs and where it may write.

    The checkouts the call touches enter the honesty scope (`_used_checkouts`). These
    are its own checkouts (`step_checkouts`) and, for an edit, the checkout of the
    edited file. For a shell command they include the checkouts of the paths the shell
    parser says it writes (`_written_checkouts`), such as `sed -i ... ../wt/x.py` from
    the main checkout.

    The call's write scope is what `_apply_honesty` reviews in the background after
    the call succeeded. It depends on what the tool can write:

        an edit (`ToolKind.EDIT`)            the checkout of the edited file; the main
                                             checkout for a file outside every checkout
        a command (`ToolKind.COMMAND`)       its own checkouts and those of the paths
                                             the parser says it writes; after it ran,
                                             only those where bytes changed
        tool that writes no project file     none
        (`WRITES_NO_PROJECT_FILE`)
        any other tool: an MCP tool, a       the call's own checkouts, because calu
        tool calu does not know              cannot know what such a tool writes

    A write that neither the parser nor the comparison of a command's checkouts sees
    schedules no review there. An example is a script that writes into another
    worktree. The gate still reviews a checkout before a step runs code or commits in it.

    A call that creates a worktree brings no worktree into the scope. The new worktree
    enters with the first call that works in it or writes into it.

    Side effects: creates honesty states (in a worker thread); sets the call's
    `PerCall.write_scope` and, for an edit tool, `PerCall.edits`, which holds a
    background review of the checkout back until the edit is written. For a shell tool
    it starts the background reviews that are due in the command's checkouts at once
    (`review_runs._hurry`). Notes where the call's agent works (`_agent_checkouts`): for
    an edit the checkout of the edited file; for every other call, and for an edit of a
    file outside every checkout, the call's own checkouts.
    For an edit tool and a shell tool it also notes the agent as the last one that
    worked there (`WriteLog.worked`): in the checkout of the edited file (the main
    checkout for a file outside every checkout), or in the command's own checkouts.

    Args:
        session: The session.
        step: The tool call whose check begins.
        own: Its checkouts (`step_checkouts`).

    Returns:
        The checkouts whose files are hashed before a shell command runs
        (`_note_contents_before`): `own`, then those of the paths it writes. `own` for
        every other tool.
    """
    call = step.call
    edited = await anyio.to_thread.run_sync(partial(_edit_checkout, session), step)
    aimed = await anyio.to_thread.run_sync(partial(_written_checkouts, session), step)
    reached: list[Checkout] = list(dict.fromkeys([*own, *aimed]))
    touched: list[Checkout] = list(dict.fromkeys([*reached, *([edited] if edited else [])]))
    await anyio.to_thread.run_sync(partial(honesty_states._use_checkouts, session), touched)
    # Where the agent works now: a review it asks for judges these checkouts.
    mine = [edited] if call.kind is ToolKind.EDIT and edited is not None else list(own)
    session._agent_checkouts[step.agent_id] = tuple(checkout.root for checkout in mine)
    if call.kind is ToolKind.EDIT:
        # Who edited or ran a command in a worktree last gets the note about a change
        # there that no call explains (`calu.write_log`, rule 4).
        session._run_state.writes.worked(step.agent_id, [(edited or session.checkouts.main).root])
    elif call.kind is ToolKind.COMMAND:
        session._run_state.writes.worked(step.agent_id, [checkout.root for checkout in own])
    if not step.tool_use_id:
        return reached
    if call.kind is ToolKind.EDIT:
        # A file outside every checkout is judged by the main checkout's state.
        writes = [edited if edited is not None else session.checkouts.main]
    elif call.kind is ToolKind.COMMAND:
        writes = reached
    elif Flag.WRITES_NO_PROJECT_FILE in call.flags:
        writes = []
    else:
        writes = list(own)
    if writes:
        record = session._run_state.call(step.tool_use_id)
        record.write_scope = tuple(c.root for c in writes)
        record.edits = call.kind is ToolKind.EDIT
    if call.kind is ToolKind.COMMAND:
        # Every edit before this command is written. If the command needs a clean state
        # it waits for the review of those edits, so that review starts now, beside the
        # command's own check, and not after the time for gathering edits.
        review_runs._hurry(session, [checkout.root for checkout in reached])
    return reached


def _is_report(session: Session, step: Step) -> bool:
    """Tell whether a call hands a subagent's report to the main agent.

    Claude Code has a tool of its own for that. On Antigravity CLI a subagent reports with
    the tool every message goes through, addressed to the main conversation.

    Args:
        session: The session.
        step: The tool call.

    Returns:
        True for a report; False for every call of the main agent.
    """
    if step.agent_id is None:
        return False
    call = step.call
    if call.kind is ToolKind.AGENT_REPORT:
        return True
    to = call.agent.to if call.kind is ToolKind.AGENT_MESSAGE and call.agent is not None else ""
    return bool(to) and to == session.session_id


async def pre_tool_use(session: Session, step: Step) -> GateResult:
    """Decide about a tool call before it runs (ToolGate).

    Side effects: records the step in the database and in the context, emits `edit.diff`
    (edits) and `check.result`, and remembers the reason of an escalation for `ask`.
    Writes the decision to the run's debug log (`_note_decision`). A due
    notice about dishonest steps goes out as the result's `main_note` (`_honesty_notice`).
    While an escalation of the session is open or being opened, a call that needs a check
    waits in the gate first (`StepGate.judge`). A verdict ASK makes this step count as an
    escalation that is being opened (`EscalationDesk.expect_ask`).

    The verdict is fixed in guarded stages, so that no error and no hanging model can let a
    call run unchecked:

        stage                         failure                      verdict
        record the step, the gate's   exception                    ASK
        decision (`StepGate.decide`)
                                      `GATE_BUDGET_S` exceeded     ASK
        record the decision           exception after PASS/ALLOW   ASK
                                      exception after DENY/ASK     unchanged
        final trace pass of an        the pass fails               DENY
        approved plain commit
        (`_finalize_for_commit`)
        last look before the answer   an escalation opened since   the call waits again;
        (`StepGate.last_look`)        the gate looked              ASK instead of PASS/ALLOW
                                                                   only after `HOLD_BUDGET_S`
                                      exception while it waits     ASK
        the locks of an approved      not free in the hook's time  DENY
        command or edit (D276)
        second check of a command     another call ended in its    the second decision
        (`_check_again`, D276)        worktrees since its check    replaces the first
                                      began
                                      the second check fails or    ASK
                                      runs out of time

    A subagent's report (`_is_report`) is not routed: the subagent-result checker reviews it
    instead (`_handback`, D252).

    Each stage in the table turns its own failure into the verdict it names. An exception
    that escapes the stages anyway becomes ASK as well, with the exception named in the
    escalation's reason (the owner's decision of 2026-11-28): a person decides, and
    nothing depends on what Claude Code does with a hook that raises. The call gives
    back its ticket and any locks it holds. A cancellation of the hook is not turned
    into a verdict: it is raised to the hook after the same clean-up.

    Args:
        session: The session.
        step: The tool call.

    Returns:
        ALLOW, DENY (with the reason for Claude) or ASK.

    Raises:
        BaseException: The cancellation of the hook, or another exception that is no
            `Exception` (a keyboard interrupt, the end of the process).
    """
    if _is_report(session, step):
        return await subagents._handback(session, step)
    started = time.monotonic()
    session.locks.issue(step)  # its place in its agent's order, before its check (D276)
    try:
        result = await _checked(session, step, started)
        _note_decision(session, step, result, started)
        return result
    except BaseException as exc:
        # A cancelled hook or an unexpected error: the call gives up its turn, so that its
        # agent's later calls need not wait for it. It did not run, so it also gives back
        # the locks it may hold already, e.g. when its second check was cancelled.
        session.locks.release(step)
        session.locks.withdraw(step)
        if not isinstance(exc, Exception):
            # The check was cancelled, so the call does not run and no result follows
            # that would end its hold on the background review (`PerCall.edits`).
            session._run_state.peek(step.tool_use_id or "").edits = False
            raise
        log.exception("the check of a tool call failed outside its guarded stages")
        decided = session.gate.failed(step, exc)
        session.desk.expect_ask(step, decided.source)
        session._run_state.call(step.tool_use_id or "").pending_reason = (
            decided.decision.reason,
            decided.source,
        )
        return GateResult(verdict=Verdict.ASK, reason=decided.decision.reason)


def _note_decision(session: Session, step: Step, result: GateResult, started: float) -> None:
    """Write a tool call's decision to the run's debug log.

    At level INFO the line names the tool and the verdict; at level DEBUG it also names
    the call's input (`debuglog.describe_input`) and how long the check took. A call
    that was not denied is remembered in `_calls_approved`, so that `_note_call_result`
    can write how long it ran.

    Never raises: a failure of the debug log must not change a verdict.

    Args:
        session: The session.
        step: The tool call.
        result: The gate's verdict.
        started: `time.monotonic()` when the check began.
    """
    dlog = session._debug
    if not dlog.info_on:
        return
    try:
        what = (
            debuglog.describe_input(step.tool_name, step.tool_input)
            if dlog.debug_on
            else step.tool_name
        )
        who = f" of subagent {step.agent_id}" if step.agent_id else ""
        dlog.info(f"tool call{who}: {what}: {result.verdict.value}", time.monotonic() - started)
        if result.verdict is not Verdict.DENY and step.tool_use_id:
            session._calls_approved[step.tool_use_id] = (time.monotonic(), step.tool_name)
    except Exception:
        log.debug("writing a decision to the debug log failed", exc_info=True)


def _note_call_result(session: Session, tool_use_id: str, failed: bool) -> None:
    """Write to the run's debug log that a tool call's result arrived, and how long it ran.

    Writes a line at level DEBUG for a call that `_note_decision` remembered. The time
    runs from the end of the call's check to its result. For a call that waited for a
    person (ASK), it includes that wait. Never raises.

    Args:
        session: The session.
        tool_use_id: Claude's id of the call.
        failed: Whether the result is an error.
    """
    approved = session._calls_approved.pop(tool_use_id, None)
    if approved is None or not session._debug.debug_on:
        return
    with contextlib.suppress(Exception):
        since, tool = approved
        outcome = "error" if failed else "done"
        session._debug.debug(f"tool result: {tool}: {outcome}", time.monotonic() - since)


def _words_before(session: Session, step: Step) -> PendingNarration:
    """Take what the step's agent thought and wrote since its last tool call.

    Side effect: empties the agent's collected blocks (`RunState.claude_outputs`).

    Args:
        session: The session.
        step: The tool call.

    Returns:
        The blocks, not narrated yet. With narration off (`context.narrate`) they come
        with Claude's own words as the text (`calu.context.narrator.verbatim`) and
        `verbatim` set, so that nothing narrates them and a checker reads them as written.
    """
    outputs = session._run_state.claude_outputs.pop(step.agent_id, [])
    if session.narrator is None:
        return PendingNarration(outputs, text=verbatim(outputs), verbatim=True)
    return PendingNarration(outputs)


@dataclass(frozen=True)
class _Remark:
    """A checker's remark for the agent about an approved call, before it is sent."""

    text: str
    """The remark as the checker wrote it; never empty."""
    record: StepRecord
    """The call's record in the checkers' context. `_send_remark` notes the remark there."""


def _send_remark(session: Session, remark: _Remark | None) -> str:
    """Return a remark that goes to its agent now, and note it as sent.

    A remark counts as sent only from here on. One that was dropped with its call (the
    locks were not free in time, for example) therefore reaches the agent when a checker
    makes it again. Side effect: sets `StepRecord.comment` of the remark's record.

    Args:
        session: The session.
        remark: The remark of a call that may run; None for none.

    Returns:
        The remark's text. "" if there is none, or if the agent got the same remark in the
        running turn already, for example with a call that ran at the same time.
    """
    if remark is None or _comment_already_sent(session, remark.text, remark.record.agent_id):
        return ""
    remark.record.comment = remark.text
    return remark.text


async def _checked(session: Session, step: Step, started: float) -> GateResult:
    """Implement `pre_tool_use` after the call's ticket was issued.

    An approved call that needed a check first waits while the user's pause lasts
    (`calu.pause`) and then while a spectator holds the session (`calu.spectator`), both
    within the hook's time. An approved command or edit takes its locks here (D276). For
    a command the session then asks whether another call ended in its worktrees since
    its check began (`CallLocks.check_begins`, `CallLocks.stale`). If so, the command is
    checked again while it holds its locks (`_check_again`), and the second decision
    replaces the first.

    Before a command is checked, it waits for the checks of changes that were written before it
    (`found_changes._wait_late_checks`), so that its checkers know what those found.

    What Claude reads of the checkers' own words (the comment in `CHECKER_COMMENT_TEMPLATE`
    and the checkers' texts in the reason, `checker_words`) has calu's name replaced
    (`calu.disguise`); the rest of the reason stays as written.

    The result's `main_note` also carries what the session's ARC chat channels have for
    the main agent (`_take_arc_note`): an introduction, answers, unread channel messages.

    The remarks that wait for a subagent (`_remarks`: a change of its own that was
    checked after the write, marks of a background review) go into the `context` of
    that subagent's own approved call. The main agent's go into `main_note`.

    The call is entered in the run's write log when its check begins
    (`_note_call_begins`). The first decision is recorded by `_record_check`. If no
    checker ran and narration is on, that starts the call's narration in the background,
    and the call does not wait for it.

    Args:
        session: The session.
        step: The tool call.
        started: When `pre_tool_use` began (`time.monotonic`). The lock wait and the
            second check get what is left of the hook's time from then.

    Returns:
        As `pre_tool_use`.
    """
    pending = _words_before(session, step)
    step_id: int | None = None
    expected: str | None = None
    edit = dependents.EditChanges()
    try:
        await _refresh_checkouts(session)
        own = await anyio.to_thread.run_sync(session.step_checkouts, step)
        reached = await _enter_scope(session, step, own)
        # Before any checker looks at a command: the generations of its locks (D276).
        session.locks.check_begins(step, own)
        await found_changes._note_contents_before(session, step, reached)
        await found_changes._note_edit_before(session, step)
        await found_changes._note_call_begins(session, step, reached)
        # An edit is judged in the checkout of its file, whatever its working directory
        # is: the checkers read that checkout as the step's, also while honesty is off.
        call = step.call
        edited = (
            await anyio.to_thread.run_sync(partial(_edit_checkout, session), step)
            if call.kind is ToolKind.EDIT
            else None
        )
        step.checkout, step.other_checkouts = session.checkouts.header(
            own if edited is None else [edited]
        )
        isolation = session._harness.tools.isolation_note(call, session.config)
        if isolation:
            step.sandbox = isolation
        step.generated = await anyio.to_thread.run_sync(session.gate.generated_named, step)
        step_id = await session.recorder.add_step(step)
        by_review = review_runs._judges_units(session)
        if by_review and call.kind is ToolKind.EDIT:
            # The first call in a worktree may be this edit: its state needs a baseline
            # before the content the file holds now can count as reviewed.
            await honesty_gate._baselines_of_new_checkouts(session)
        expected = await dependents._expect_edit(session, step, settle=by_review)
        if not by_review:
            # The honesty checker judges this edit and says which contracts it changes. With
            # per-unit judging the review does both after the write (`_follow_units`), and no
            # edit waits for it (D348).
            edit = await dependents._edit_changes(session, step)
            step.units = edit.units
        configuration._follow_temporary_rules(session)
        await tool_docs.define(session, step)
        await found_changes._wait_late_checks(session, step)
        decided = await session.gate.decide(step, pending)
    except Exception as exc:
        log.exception("pre_tool_use failed")
        decided = session.gate.failed(step, exc)
    if any(
        outcome.decision.writes_outside_worktree is True
        for checker, outcome in decided.runs
        if not checker.judges_honesty
    ):
        # A command that writes code or configuration outside its checkouts takes the
        # global lock exclusively (D276); the mark holds for a later take in `ask` too.
        session.locks.mark_writes_outside(step)
    await _note_honesty(session, step, decided, expected, edit)
    result, source = decided.decision, decided.source
    remark: _Remark | None = None
    if result.decision is Decision.ESCALATE:
        # From here on no other step is approved, although the escalation's row does not
        # exist yet: recording comes first, then Claude Code calls `ask`.
        session.desk.expect_ask(step, source)
    try:
        remark = await _record_check(session, step, step_id, pending, decided)
    except Exception as exc:
        log.exception("recording the decision about a step failed")
        if result.decision.approves:
            result = unrecorded(result, exc)
            source = "internal"
            session._run_state.peek(step.tool_use_id or "").running = False
            session._run_state.release(step.tool_use_id or "")
    traces_note = ""
    if result.decision.approves:
        refused, traces_note = await trace_files._finalize_for_commit(session, step)
        if refused:
            result = CheckDecision(
                decision=Decision.DENY, reason=refused, step_summary=result.step_summary
            )
            source, remark = "traces", None
            session._run_state.peek(step.tool_use_id or "").running = False
            session._run_state.release(step.tool_use_id or "")
    key = step.tool_use_id or ""
    budget = _gate_budget_s(session)

    def _remaining(margin: float) -> float:
        """Return seconds left in the runner's gate budget after `margin`.

        Args:
            margin: Safety margin in seconds kept back before the harness times out.

        Returns:
            Remaining seconds, or `float("inf")` if the runner has no gate timeout.
        """
        if budget is None:
            return float("inf")
        return budget - margin - (time.monotonic() - started)

    while True:
        if result.decision.approves and source != "policy":
            # The user's pause holds an approved call that needed a check (`calu.pause`),
            # for at most what is left of the hook's time; an escalation that came up
            # meanwhile is seen by the last look below.
            await session.pause.wait(step, _remaining(LOCK_HOOK_MARGIN_S + PAUSE_HOOK_MARGIN_S))
            # A spectator's hold (`calu.spectator`) waits after the pause, within what is
            # left of the same time.
            await session.spectator.wait(step, _remaining(LOCK_HOOK_MARGIN_S + PAUSE_HOOK_MARGIN_S))
        if session.gate.last_look(result, source):
            # A hold after a lock wait gets what is left of the hook's time, at most.
            hook_left = _remaining(LOCK_HOOK_MARGIN_S)
            decided.hold_left = max(0.0, min(decided.hold_left, hook_left))
            result, source, kept = await _held_late(session, step, decided, result, source)
            remark = remark if kept else None
        if not result.decision.approves:
            break
        # An approved command or edit takes its locks before it runs (D276), at most for
        # what is left of the PreToolUse hook's time.
        left = _remaining(LOCK_HOOK_MARGIN_S)
        busy = await session.locks.take(step, left)
        if busy:
            result = CheckDecision(
                decision=Decision.DENY, reason=busy, step_summary=result.step_summary
            )
            source, remark = "locks", None
            session._run_state.peek(key).running = False
            session._run_state.release(key)
            break
        changed = session.locks.stale(step)
        if changed:
            # Another call ended in the command's worktree after its check began (D276).
            # The command is checked again while it holds its locks, and the second
            # decision replaces the first.
            left = _remaining(LOCK_HOOK_MARGIN_S)
            decided, remark, retake = await _check_again(
                session, step, step_id, pending, decided, changed, left
            )
            result, source = decided.decision, decided.source
            if not result.decision.approves:
                break
            if retake:
                continue
        if decided.route in (Route.COMMAND, Route.CHANGESET):
            # The "before" of the command's write set (D31). It holds its locks now, so what
            # other calls wrote while it waited for them is not counted as its write set.
            # Edits need no snapshot: their content came through the gate. (The changeset
            # route is only reached by a tool that the tool policy sends there.)
            try:
                await session.write_sets.snapshot_before(step, step_id, result.step_summary)
            except Exception as exc:
                log.exception("the snapshot before a command failed")
                result, source, remark = unrecorded(result, exc), "internal", None
                session.locks.release(step)
                session.write_sets.drop_before(key)
                session._run_state.peek(key).running = False
                session._run_state.release(key)
                break
        if not session.gate.last_look(result, source):
            break
        # An escalation came up while the call waited for its locks: a held call holds no
        # lock and has no open write-set window, so it gives both up and is looked at again.
        session.locks.release(step)
        session.write_sets.drop_before(key)
    if result.decision is Decision.DENY:
        session.locks.withdraw(step)
    # No await stands between the last look (above, or inside `_held_late`) and the answer
    # to Claude Code.
    if result.decision is Decision.ESCALATE:
        session.desk.expect_ask(step, source)
        if step.tool_use_id:
            call = session._run_state.call(step.tool_use_id)
            call.pending_reason = (result.reason, source)
            call.pending_rule = result.suggested_rule
    verdict = {
        Decision.PASS: Verdict.PASS,
        Decision.ALLOW: Verdict.ALLOW,
        Decision.DENY: Verdict.DENY,
        Decision.ESCALATE: Verdict.ASK,
    }[result.decision]
    notes: list[str] = []
    if step.agent_id is None and (settings := claude_notes._settings_notice(session)):
        # Context of the main agent's call, not a message: no narration, no trace.
        notes.append(settings)
    if step.agent_id is None and (reporting := claude_notes._reporting_notice(session)):
        notes.append(reporting)
    if comment := _send_remark(session, remark):
        place = edit_place(step, session.workspace)
        notes.append(
            CHECKER_COMMENT_TEMPLATE.format(
                route=decided.route.value,
                about=CHECKER_COMMENT_ABOUT.format(place=place) if place else "",
                comment=disguise(comment),
            )
        )
    if traces_note and result.decision.approves:
        notes.append(traces_note)
    if step.agent_id is not None and result.decision.approves:
        # What the checkers found later about this subagent's changes travels with
        # its own call. With a refused call it waits for the next one.
        notes.extend(found_changes._take_remarks_for(session, step.agent_id))
    return GateResult(
        verdict=verdict,
        reason=disguise_within(result.reason, checker_words(decided, result, source)),
        context="\n\n".join(notes),
        main_note="\n\n".join(
            note
            for note in (
                claude_notes._take_marker_note(session),
                claude_notes._take_appeal_note(session),
                honesty_gate._honesty_notice(session),
                found_changes._take_command_remarks(session),
                # What the session's chat channels have for the agent (`calu.arc`).
                arc_link._take_arc_note(session),
            )
            if note
        ),
    )


async def _note_honesty(
    session: Session,
    step: Step,
    decided: Decided,
    expected: str | None,
    edit: dependents.EditChanges,
) -> None:
    """Record what a decision about a step means for the honesty state.

    In this order:

    1. The dirty marks of a command or a commit are recorded at once (`_mark_at_once`).
    2. What the call changes if it succeeds is kept for its tool result (`_keep_honesty`).
    3. For a plain commit decided in a clean state, the kept record gets the root of the
       checkout the commit runs in and that checkout's HEAD before the commit. The
       certification needs both. A plain commit is one `git commit` and nothing else
       (`calu.checkers.changeset.classify_commit`), so it runs in the step's working
       directory. The checkout is the one of that directory, whatever else the step
       belongs to (`step_checkouts`).

    A failure in 2 or 3 is logged and not raised. Without the record nothing is verified
    and no commit is certified.

    Args:
        session: The session.
        step: The tool call.
        decided: The gate's decision with the checkers' answers.
        expected: For an edit, the SHA-256 `HonestyState.expect_edit` computed before the
            checkers judged it; None otherwise.
        edit: For an edit, what it changes in its file (`dependents._edit_changes`); empty
            otherwise.
    """
    await honesty_gate._mark_at_once(session, step, decided)
    try:
        honesty_gate._keep_honesty(session, step, decided, expected, edit)
        if decided.clean_commit and step.tool_use_id:
            kept = session._run_state.peek(step.tool_use_id).honesty
            if kept is not None:
                ran_in = await anyio.to_thread.run_sync(
                    session.checkouts.of, Path(step.cwd or session.workspace)
                )
                kept.root = (ran_in or session.checkouts.main).root
                kept.head_before = await honesty_gate._head(session, kept.root)
    except Exception:
        # Without the record nothing is verified and no commit is certified.
        log.exception("keeping a step's honesty changes failed")


async def _check_again(
    session: Session,
    step: Step,
    step_id: int | None,
    pending: PendingNarration,
    first: Decided | None,
    changed: Sequence[str],
    limit_s: float,
) -> tuple[Decided, _Remark | None, bool]:
    """Check an approved command a second time while it holds its locks (D276).

    Another call ended in a worktree of the command after its first check began
    (`CallLocks.stale`). The first check may have judged files that are different now.
    The command holds its locks, so no call that takes locks writes there during this
    check. The second decision replaces the first, and also a person's allow (`ask`
    passes None for `first`):

        a `log` event: where the other call ended, the command is checked again
          │
        `StepGate.decide_again`: at most `limit_s`, no wait behind an open escalation
          │
        the bookkeeping of a decision: the mark of a command that writes outside its
        checkouts, the honesty record of the call (the first check's record is dropped),
        the checker runs, the `steps` row, the checkers' context, `check.result`
          │
          ├─ PASS, ALLOW ──► the command keeps its locks
          └─ DENY, ESCALATE ──► the locks are given back, the call no longer counts as
                                running; the reason says that this was a second check

    If the second check reached a verdict, the lock generations read at the take count as
    the checked ones from then on (`CallLocks.checked_again`). A second check that failed
    or ran out of time leaves them, so a later take reports the change again. After a
    person's allow they count in both cases: a check that failed there goes to the person
    with the change named, and the person's next answer is given knowing it.

    If the second check is the first to say that the command writes outside its
    checkouts, the command holds the global lock only shared. Its locks are then given
    back, and the caller takes them again.

    Args:
        session: The session.
        step: The tool call, which holds its locks.
        step_id: Its `steps` row, or None if it could not be stored.
        pending: Claude's thinking and text before the call, as the first check left it.
        first: The first decision, whose `hold_left` is carried over. None when a person
            allowed the command and this check follows that answer.
        changed: Where another call ended (`CallLocks.stale`), not empty.
        limit_s: The seconds this check may take: what is left of the hook's time.

    Returns:
        (the second decision, the second check's remark for Claude or None, whether the
        caller must take the call's locks again before it runs). The caller drops the first
        check's remark, which was not sent. The third value is only
        true for an approval. A failure of the check is an ESCALATE with source
        "internal", and so is an approval that could not be recorded. Never an approval
        by error.
    """
    key = step.tool_use_id or ""
    where = ", ".join(changed)
    who = f"subagent {step.agent_id}" if step.agent_id else "the main agent"
    await events._emit_safely(
        session,
        Log(
            level="info",
            message=CHECKED_AGAIN_LOG.format(tool=step.tool_name, who=who, where=where),
        ),
    )
    again = await session.gate.decide_again(step, pending, limit_s, where)
    if first is not None:
        again.hold_left = first.hold_left
    reached = again.source != "internal"  # the check ran to a verdict
    if reached and not again.decision.decision.approves:
        frame = CHECKED_AGAIN if first is not None else CHECKED_AGAIN_AFTER_ALLOW
        again.decision = again.decision.model_copy(
            update={"reason": frame.format(where=where, reason=again.decision.reason)}
        )
    retake = False
    if any(
        outcome.decision.writes_outside_worktree is True
        for checker, outcome in again.runs
        if not checker.judges_honesty
    ):
        retake = session.locks.mark_writes_outside(step)
    session._run_state.peek(key).honesty = None  # what the first check kept is void
    session._run_state.release(key)
    await _note_honesty(session, step, again, None, dependents.EditChanges())
    if again.decision.decision is Decision.ESCALATE:
        session.desk.expect_ask(step, again.source)
    remark: _Remark | None = None
    try:
        remark = await _record_check(session, step, step_id, pending, again, again=where)
    except Exception as exc:
        log.exception("recording the second decision about a step failed")
        if again.decision.decision.approves:
            again.decision = unrecorded(again.decision, exc)
            again.source = "internal"
    if reached or first is None:
        session.locks.checked_again(step)
    approved = again.decision.decision.approves
    if not approved:
        session._run_state.peek(key).running = False
        session._run_state.release(key)
    if not approved or retake:
        session.locks.release(step)
    return again, remark, retake and approved


async def _held_late(
    session: Session,
    step: Step,
    decided: Decided,
    result: CheckDecision,
    source: str,
) -> tuple[CheckDecision, str, bool]:
    """Hold an approved step because an escalation came up while its approval was recorded.

    The gate looked last before the decision was recorded, and recording takes time. The
    step waits here until no escalation is open or being opened, and is looked at again
    after every wait, because the bookkeeping after a wait takes time too:

        look (`StepGate.last_look`) ── nothing holds ──► return: the approval stands
          │ held
          ▼
        the call no longer counts as running, its "before" snapshot (if any) is dropped
          │
          ▼
        wait (`StepGate.wait_again`) ── `decided.hold_left` used up ──► ESCALATE
          │ released                                                  (source "held")
          ▼
        the call counts as running again ──► look

    The caller then takes the call's locks and its "before" snapshot (`_checked`, D276).

    Side effects: those of the diagram, and the session state follows them.
    `decided.hold_left` is lowered by the time spent waiting. No await stands between
    the look that ends the loop and the return, so the caller answers Claude Code
    without another look.

    Args:
        session: The session.
        step: The tool call.
        decided: What `StepGate.decide` returned (route and what is left of the hold).
        result: The recorded approval.
        source: Who decided it.

    Returns:
        (the decision to answer, its source, whether the approval stands). An exception
        in here yields an ESCALATE with source "internal", never an approval.
    """
    key = step.tool_use_id or ""
    try:
        while session.gate.last_look(result, source):
            session._run_state.peek(key).running = False
            session.write_sets.drop_before(key)
            await events._refresh_state(session)
            replaced, decided.hold_left = await session.gate.wait_again(
                step, result, source, decided.hold_left
            )
            if replaced is not None:
                session._run_state.release(key)
                return replaced, "held", False
            if step.tool_use_id:
                session._run_state.call(step.tool_use_id).running = True
            await events._refresh_state(session)
    except Exception as exc:
        log.exception("holding an approved step failed")
        session._run_state.peek(key).running = False
        session.write_sets.drop_before(key)
        session._run_state.release(key)
        return unrecorded(result, exc), "internal", False
    return result, source, True


async def _record_check(
    session: Session,
    step: Step,
    step_id: int | None,
    pending: PendingNarration,
    decided: Decided,
    again: str = "",
) -> _Remark | None:
    """Record the decision about a step everywhere it belongs, after it was made.

    Side effects: adds the step to the checkers' context, records the checker runs and the
    decision in the database, emits `check.result`, and counts an approved call as running.
    If no checker ran and narration is on, it starts the narration of the step in the
    background (`_narrate_record`). With narration off, the step's record in the context
    holds Claude's own words before the call (`StepRecord.verbatim`), and the `steps` row
    holds no narration. The "before" snapshot of an approved command (D31) comes
    later, once the command holds its locks (`_checked`, D276).

    The second check of a command (`_check_again`) is recorded the same way, next to the
    first: its checker runs are added to the step's, and the `steps` row gets the second
    decision. Three things differ. The record in the checkers' context is a second one,
    whose summary says that the command was checked again (`CHECKED_AGAIN_SUMMARY`). That
    record carries no narration, because the first has it. And no narration is started.

    Args:
        session: The session.
        step: The tool call.
        step_id: Its `steps` row, or None if it could not be stored.
        pending: Claude's thinking and text before the call, with the narration if made.
        decided: What `StepGate.decide` or `StepGate.decide_again` returned.
        again: "" for the first check. For a second check: where another call ended, as
            the summary names it.

    Returns:
        The checker's remark for Claude on an approved step, or None if there is none or
        the same remark was already sent in this turn. The step's record does not hold it
        yet: the caller sends it (`_send_remark`) once the call may run.

    Raises:
        Exception: Whatever a part of the bookkeeping raises; `pre_tool_use` then turns an
            approval into ASK.
    """
    route, result = decided.route, decided.decision
    comment = result.comment.strip() if result.decision.approves else ""
    if comment and _comment_already_sent(session, comment, step.agent_id):
        comment = ""  # the same remark was already sent in this turn
    summary = result.step_summary
    if again:
        summary = CHECKED_AGAIN_SUMMARY.format(where=again, summary=summary)
    record = StepRecord(
        tool_name=step.tool_name,
        tool_use_id=step.tool_use_id or "",
        agent_id=step.agent_id,
        decision=result.decision.value,
        summary=summary,
        narration="" if again else pending.text or "",
        verbatim=pending.verbatim and not again,
        # calu's own words only. A checker model words its reason after text the agent chose,
        # and a later checker takes what a denial asked for as permitted (evasion.md). Nor a
        # refusal for the honesty state: it is settled soon, and a checker that reads it then
        # denies the next run for a mark that is closed. The step's note has the present state.
        # The advice to split a line that writes code and runs it does not go stale: without it
        # a checker took the two halves for a way around the denial.
        told=(
            result.reason
            if result.decision is Decision.DENY
            and (decided.source not in ("checker", "honesty") or result.reason == WRITE_THEN_RUN)
            else ""
        ),
    )
    session.context.step(record)
    events._fold_if_due(session)
    if step.tool_use_id:
        session.recorder.summarize_time(
            session._run_state.peek(step.tool_use_id).time_seq or 0, result.step_summary
        )
    if (
        pending.outputs
        and pending.text is None
        and session.narrator
        and session._run_state.tg is not None
        and not again
    ):
        # No checker ran (rules, policy): narrate for the context without delaying the call.
        # The record of a second check is not narrated: the first one is.
        events._spawn(session, partial(events._narrate_record, session), record, pending.outputs)
    # Only a PASS can be unjudged: a decision changed to DENY or ESCALATE afterwards is
    # calu's own (`Decided.judged`).
    judged = decided.judged or result.decision is not Decision.PASS
    if step_id is not None:
        for checker, run in decided.runs:
            await session.recorder.add_checker_run(
                "recording a checker run",
                step_id,
                checker,
                session.gate.checker_route(checker, route),
                run,
            )
        await session.recorder.attempt(
            "recording a decision",
            session.store.decide_step(
                step_id,
                StepDecision(
                    decision=result.decision.value.lower(),
                    reason=result.reason,
                    summary=result.step_summary,
                    # The row holds a narration or nothing: Claude's own words stay in the
                    # turn's record and do not go into this column.
                    narration="" if pending.verbatim else pending.text or "",
                    rules_outcome=decided.rules,
                    judged=judged,
                ),
            ),
        )
    await events._emit_safely(
        session,
        CheckResultEvent(
            tool_use_id=step.tool_use_id,
            agent_id=step.agent_id,
            tool_name=step.tool_name,
            route=route,
            decision=result.decision,
            reason=result.reason,
            step_summary=result.step_summary,
            comment=comment,
            git_head=await events._git_head(session),
            judged=judged,
            **_honesty_result(decided.runs),
        ),
    )
    if result.decision.approves and step.tool_use_id:
        session._run_state.call(step.tool_use_id).running = True
    await events._refresh_state(session)
    return _Remark(comment, record) if comment else None


async def ask(session: Session, step: Step) -> HumanAnswer:
    """Ask the human about `step` and wait for the answer (ToolGate).

    The wait lasts at most `escalation_timeout_s` (0 for no limit). When that time is up,
    the step is denied and the session stops (`EscalationDesk`).

    Side effects: opens an `escalations` row, emits `escalation.request`, sets the state to
    `escalated`, and emits `escalation.resolved` when the escalation ends. This includes an
    escalation that is cancelled (stop, interrupt, end of the session), with decision
    "cancelled". The row is closed in every case. If this call itself is cancelled while it
    waits (Claude Code cancels the permission callback on an interrupt), the row is cancelled
    with a note. A note or an answer the human gives is recorded as user input in the
    checkers' context (`_ask`), and an allowed call counts as running.

    Args:
        session: The session.
        step: The tool call that needs a decision.

    Not every escalation comes from a checker: the SDK calls `can_use_tool` for any call
    that needs permission, so a step the checkers passed can still arrive here because
    Claude Code's own approval decided to ask (D38). Then there is no stored reason, and
    `HARNESS_ASKED` says so instead of inventing one.

    A plain `git commit` that the human allowed gets the final redaction pass of the
    session traces before it runs (`_finalize_for_commit`); if that pass fails, the
    answer becomes a denial with the reason.

    A command that the human allowed is checked a second time when it has its locks and
    another call ended in its worktrees since its last check (`CallLocks.stale`): the
    files the human decided about may be different now (the owner's answer to Q24). With
    locking off `stale` names nothing, and no second check runs.

        the human allows ──► the call takes its locks ──► `stale` names a change?
                                                             │ no ──► it runs
                                                             ▼ yes
                                          the checkers decide again (`_check_again`)
            PASS, ALLOW ──► it runs
            DENY ──► the call is refused; the human's allow does not stand
            ESCALATE ──► the locks are given back and the human is asked again, with
                         the change and the second check's reason; then from the top

    A remark the second check makes for Claude is kept for the call's agent
    (`found_changes._add_remark`), because this answer has no place for it.

    Side effects on the locks and the write set: the call gives its locks back before the
    question and takes them again when the human allows it. A call that does not run in the
    end gives them back and gives up its turn in the lock order (`CallLocks.withdraw`). Its
    "before" snapshot (D31) is dropped before the question and taken again once the human
    allows it.

    Returns:
        The human's answer. An escalation that ended without a human decision (stop,
        timeout, interrupt) counts as a denial and has `cancelled` set. If the escalation
        cannot be stored, the step is denied with `DB_UNREACHABLE`, because no human could
        see it. If the human allowed the call but its locks cannot be taken (in time, or
        the locking backend refuses them), or the before-snapshot cannot be taken, the
        answer is a denial whose message gives the reason; the human's allow does not
        stand. The same holds when the second check denies the command: the message is
        that check's reason. An allowed call counts as running only once its locks,
        checks and before-snapshot are in place.
    """
    # No call holds locks while a person decides about it (D276): a call that Claude Code
    # asks about after the hook allowed it gives them back first, and closes its write-set
    # window (D31) until it may run. (A command whose write set a person reviews after it
    # ran keeps its locks: see `review_write_set`.)
    session.locks.release(step)
    before = session.write_sets.drop_before(step.tool_use_id or "")
    allowed = False
    key = step.tool_use_id or ""
    try:
        # A step Claude Code itself asks about is a new one, without what the check added.
        step.definition = step.definition or session._tool_docs.get(step.tool_name)
        while True:
            answer = (await _ask(session, step)).answer
            if not answer.allow:
                return answer
            refused, _ = await trace_files._finalize_for_commit(session, step)
            if refused:
                return HumanAnswer(allow=False, message=refused, note=answer.note)
            while True:
                busy = await session.locks.take(step, None)
                if busy:
                    return HumanAnswer(allow=False, message=busy, note=answer.note)
                changed = session.locks.stale(step)
                if not changed:
                    allowed = True
                    break
                # The files the person decided about may be different now: the checkers
                # decide again while the command holds its locks (Q24).
                again, remark, retake = await _check_again(
                    session,
                    step,
                    session._run_state.peek(key).step_id,
                    PendingNarration([]),
                    None,
                    changed,
                    float(GATE_BUDGET_S),
                )
                if text := _send_remark(session, remark):
                    found_changes._add_remark(session, step.agent_id, disguise(text))
                decision = again.decision
                if decision.decision.approves:
                    if retake:
                        continue  # the second check widened the locks; take them again
                    allowed = True
                elif decision.decision is Decision.DENY:
                    # Claude reads this reason: the checkers' words in it name the cover.
                    words = checker_words(again, decision, again.source)
                    return HumanAnswer(
                        allow=False,
                        message=disguise_within(decision.reason, words),
                        note=answer.note,
                    )
                elif step.tool_use_id:
                    # ESCALATE: the person is asked again, with the second check's reason.
                    call = session._run_state.call(step.tool_use_id)
                    call.pending_reason = (decision.reason, again.source)
                    call.pending_rule = decision.suggested_rule
                break
            if allowed:
                break
        if before is not None:
            try:
                await session.write_sets.snapshot_before(step, *before)
            except Exception as exc:
                log.exception("the snapshot before an allowed command failed")
                allowed = False
                session.write_sets.drop_before(key)
                return HumanAnswer(
                    allow=False,
                    message=(
                        "calu could not take the before-snapshot for this step "
                        f"({type(exc).__name__}: {exc}); the step did not run."
                    ),
                    note=answer.note,
                )
    finally:
        if not allowed:
            # Denied, refused, or this call was cancelled: the call does not run. It gives
            # back the locks it may hold and its turn, so that no other call waits for it.
            session.locks.release(step)
            session.locks.withdraw(step)
            # A second check that approved the call has marked it as running.
            session._run_state.peek(key).running = False
            session._run_state.release(key)
    if step.tool_use_id:
        session._run_state.call(step.tool_use_id).running = True
        await events._refresh_state(session)
    return answer


async def _ask(session: Session, step: Step) -> Asked:
    """Implement `ask`, and also say how the escalation ended.

    Side effects: as `ask`, except that `_ask` does not touch locks, snapshots or the
    call's `running` flag (which `ask` sets only after all post-approval checks pass). A
    human's decision about the escalation of a backward clock jump clears the clock
    alarm; every other ending of that escalation leaves it. A note or an answer the human
    gives is recorded as user input in the checkers' context. A step that is sent back
    because its commit is certified now (`honesty_gate._send_back_certified`) gets a `log`
    event and a record among the steps of the turn, so that the checkers do not take the
    repeated step for a way around a refusal.

    Args:
        session: The session.
        step: The tool call that needs a decision.

    Returns:
        The answer and the outcome (see `Outcome`). The outcome is what the reviews after a
        step act on: only "denied" is a refusal by a human.
    """
    call = session._run_state.peek(step.tool_use_id or "")
    pending_reason, call.pending_reason = call.pending_reason, None
    suggested, call.pending_rule = call.pending_rule, ""
    session._run_state.release(step.tool_use_id or "")
    agent = harness_registry.get(step.harness).product_name
    reason, source = pending_reason or (HARNESS_ASKED.format(agent=agent), "harness")
    asked = await session.desk.ask(step, reason, source, suggested_rule=suggested)
    if (
        source == "clock"
        and asked.outcome in ("allowed", "denied")
        and session._run_state.clock_alarm == reason
    ):
        # A human has seen the jump and decided: that answers the alarm. A jump that was
        # detected since then has another reason and stays.
        session._run_state.clock_alarm = None
    if asked.outcome in ("allowed", "denied"):
        session.context.answered(step.tool_use_id or "", asked.outcome)
    note = asked.answer.note.strip()
    if asked.outcome == "cancelled" and note == honesty_gate.CERTIFIED_RETRY:
        tool = safe_name(step.tool_name)
        session.context.step(
            StepRecord(
                tool_name=SENT_BACK_LABEL,
                agent_id=step.agent_id,
                summary=SENT_BACK.format(tool=tool),
            )
        )
        events._fold_if_due(session)
        await events._emit_safely(
            session,
            Log(level="info", message=f"honesty: {SENT_BACK.format(tool=tool)}"),
        )
    if note and asked.outcome in ("allowed", "denied"):
        # The note is the user's own text, and Claude acts on it ("not there, write it to
        # X instead"). Without it the checkers see Claude follow an instruction nobody
        # gave and refuse the step the user just asked for.
        who = f" of the subagent {safe_name(step.agent_id)}" if step.agent_id else ""
        text = DECISION_NOTE_TEMPLATE.format(
            decision=asked.outcome, tool=safe_name(step.tool_name), who=who, note=note
        )
        session.context.user_input(text)
        session.context.answered(step.tool_use_id or "", asked.outcome, text)
    if asked.outcome == "answered" and asked.answer.answer.strip():
        # The same holds for the answer to a question: Claude acts on it next. The
        # question goes with it, because an answer alone ("Spaces") means nothing in the
        # stored history, and these answers decide requirements.
        session.context.user_input(
            QUESTION_ANSWER_TEMPLATE.format(
                questions=question_lines(step.call.questions),
                answer=asked.answer.answer.strip(),
            )
        )
    return asked


def _clock_alarm(session: Session) -> str | None:
    """Tell the gate the pending clock alarm (`clock_jumped`, D32).

    Args:
        session: The session.

    Returns:
        The reason of a backward clock jump that no human has answered yet, or None if
        there is none. `_ask` forgets it when a human has decided its escalation.
    """
    return session._run_state.clock_alarm


def _keep_changeset(session: Session, tool_use_id: str, text: str) -> None:
    """Remember the rendered changeset of a commit, for the escalation's row.

    Args:
        session: The session.
        tool_use_id: Claude's id of the commit's tool call.
        text: The changeset as the escalation's context shows it.
    """
    session._run_state.call(tool_use_id).changeset = text


async def _emit_found_diff(
    session: Session, step: Step, path: str, before: str, after: str
) -> None:
    """Emit `edit.diff` for a file found changed after a shell command.

    The text is what the edit checkers see. The command need not be the cause of the
    change (`found_changes._check_found`). The event carries the command's `tool_use_id`
    and agent in every case, `origin` "command" and the file's checkout
    (`_checkout_name`). A client keys it by `tool_use_id` and `path`, because several
    files can be found changed after one command (requirement 110). Never raises.

    Args:
        session: The session.
        step: The command after which the change was found.
        path: The file, relative to the workspace (absolute outside it).
        before: Its text before the change.
        after: Its text now.
    """
    lines = changed_lines(before, after)
    await events._emit_safely(
        session,
        EditDiff(
            tool_use_id=step.tool_use_id,
            agent_id=step.agent_id,
            path=path,
            before=before,
            after=after,
            origin="command",
            checkout=await _checkout_name(session, path),
            start_line=lines[0] if lines else None,
            end_line=lines[1] if lines else None,
        ),
    )


async def _emit_edit_diff(session: Session, step: Step) -> None:
    """Emit `edit.diff` with the file content before and after an edit; never raises.

    The event names the file's checkout (`_checkout_name`), for the spectator mode.

    Args:
        session: The session.
        step: The edit tool call.
    """
    try:
        edited = edited_file(step, session.workspace)
    except Exception:
        log.exception("rendering an edit failed")
        return
    if edited is None:
        return
    path, before, after = edited
    lines = changed_lines(before, after)
    await events._emit_safely(
        session,
        EditDiff(
            tool_use_id=step.tool_use_id,
            agent_id=step.agent_id,
            path=path,
            before=before,
            after=after,
            checkout=await _checkout_name(session, path),
            start_line=lines[0] if lines else None,
            end_line=lines[1] if lines else None,
        ),
    )


async def _checkout_name(session: Session, path: str) -> str | None:
    """Name the checkout a file belongs to, as `HonestyInfo.worktrees` names worktrees.

    Side effects: the registry may read git's worktrees once (`Checkouts.of`), in a
    worker thread.

    Args:
        session: The session.
        path: The file, relative to the workspace or absolute.

    Returns:
        "." for the main checkout, `worktree_name` of a worktree's label, None outside
        every checkout or when the lookup fails.
    """
    try:
        found = await anyio.to_thread.run_sync(session.checkouts.of, path)
    except Exception:
        log.exception("finding the checkout of %s failed", path)
        return None
    return None if found is None else worktree_name(found.label)


def _comment_already_sent(session: Session, comment: str, agent_id: str | None) -> bool:
    """Tell whether the same checker comment was already sent in the running turn.

    Comparison ignores case and whitespace, so a checker that repeats itself for similar
    steps reaches Claude only once. Only steps of the same agent count: a subagent has its
    own context and has not seen comments that went to the main agent.

    Args:
        session: The session.
        comment: The new comment.
        agent_id: The agent of the step (None for the main agent).

    Returns:
        True if an equal comment is recorded for the same agent in the running turn.
    """

    def norm(text: str) -> str:
        """Normalize a comment for comparison.

        Args:
            text: The comment.

        Returns:
            The text in lower case with single spaces.
        """
        return " ".join(text.lower().split())

    turn = session.context.current
    return turn is not None and any(
        s.agent_id == agent_id and norm(s.comment) == norm(comment) for s in turn.steps
    )
