"""The honesty review of a session: when it runs, what it judges, its result.

The functions take the session as their first argument. A write schedules a background
review of its checkout (`_note_change`, `_review_changes`); the gate and the clients ask
for one (`_gate_review`, `honesty_review`, `request_review`). `_run_review` runs the
reviews of several checkouts at the same time, one per checkout (`_review_checkout`,
`_review_once`). `_review_plan` and `_unit_plans` say what is judged, `_reviewer` builds
the reviewer agent, `_apply_review` applies its verdicts, and `_follow_units` records the
code that uses a unit whose contract changed.
"""

import functools
import re
import time
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import anyio
from pydantic_ai import UsageLimits
from pydantic_ai.models import Model

from calu import debuglog
from calu.change_queue import ChangeQueue
from calu.checkers import Step
from calu.checkers.honesty_review import HonestyReviewer, ReviewOutcome, batches
from calu.checkers.large_file import (
    LargeFileJudge,
    LargeFilesSettled,
    pattern_advice,
    settle_large_files,
)
from calu.checkers.unit_check import UnitOutcome, UnitReviewer, UnitUses, unit_batches
from calu.checkouts import Checkout, checkout_name
from calu.config import default_model, use_bedrock_default
from calu.defaults.instructions import (
    large_file_instructions,
    review_instructions,
    unit_check_instructions,
)
from calu.dependents import ContractChange, SeenAs
from calu.honesty import (
    NOTE_PATH_CHARS,
    FileReview,
    FileSeen,
    HonestyMark,
    LargeFile,
    MarkChanges,
    Reviewed,
    ReviewFile,
    ReviewPlan,
    resolve_commit,
    shown,
    told_reason,
)
from calu.models import caches_by_points, resolve_model
from calu.protocol.messages import HonestyReviewResult, Log
from calu.session import (
    claude_notes,
    codalu_link,
    configuration,
    dependents,
    events,
    found_changes,
    honesty_gate,
    honesty_states,
)
from calu.session.shared import CheckoutReviews, ReviewRun, SessionError, log
from calu.unit_ledger import UnitChange, UnitPlan
from calu.unit_texts import NUMBERED, TOP, own_texts, variants

if TYPE_CHECKING:
    from calu.session.core import Session


REVIEW_CERTIFIER = "calu honesty review"
"""Who an honesty review records as the certifier of what it verified."""


REVIEW_RETRY_S = 60.0
"""How long calu starts no review by itself after one that failed without a usable answer
(model error, timeout, malformed answer). The steps that need a review in that time get the
failure as their answer. A person's request runs a review at any time."""


REVIEW_PASSES = 3
"""How many reviews one request runs at most, one after the other: a further one follows a
review that dropped results because files changed while it ran, and a review that another
caller started before this request."""


CHANGE_REVIEW_FOUND = (
    "calu judged the files that changed for honesty. Recorded as dishonest: {marks}. In "
    "each, the code does something other than its name or documentation says, or could not "
    "be judged. Decide which behaviour is intended, then change the code, or change the "
    "name and documentation; neither is preferred. A later change that makes them agree "
    "closes the mark."
)
"""The note to Claude after a background review of changed files opened marks
(`review_runs._review_changes`). It goes to the agent that last edited or ran a command in the
worktree of the marked files. When that agent is not known, it goes to the main agent."""


USER_SAVE_FOUND = (
    "honesty: what you saved in {path} is recorded as dishonest: {label} ({reason}). The agent was "
    "not asked to change it. While code honesty is enforced, commands that run the code wait until "
    "the name, the documentation and the code agree"
)
"""The line for the user after a background review marked a file whose content the user saved."""

CHANGE_REVIEW_WHY = (
    " You get this note because you were the last agent that edited or ran a command in "
    "the worktree of these files."
)
"""What `CHANGE_REVIEW_FOUND` ends with for a subagent."""


REVIEW_ROUNDS = 3
"""How many rounds one honesty review has at most with `honesty.judging` "units": the changed
files, then twice the code that uses a unit whose contract the round before found changed."""


QUEUE_WAIT_S = 60.0
"""How long the result of a write waits for the background review when `honesty.
queue_capacity` changed files are not judged yet (`review_runs._note_change`)."""


def _some(items: Sequence[str]) -> str:
    """Join the first five of a list of names for a sentence a person reads.

    Args:
        items: The names, each cut to `NOTE_PATH_CHARS` characters.

    Returns:
        E.g. "a.py; b.py; c.py; d.py; e.py; and 3 more" for eight names.
    """
    rest = f"; and {len(items) - 5} more" if len(items) > 5 else ""
    return "; ".join(shown(one, NOTE_PATH_CHARS) for one in items[:5]) + rest


def _gone_review(checkout: Checkout) -> HonestyReviewResult:
    """Answer for the honesty review of a checkout that git no longer lists.

    Args:
        checkout: The removed checkout.

    Returns:
        A review that did not run (`ran` False), with a problem that names the checkout and
        nothing for a person to do (`needs_person` False).
    """
    name = checkout_name(checkout.label)
    return HonestyReviewResult(
        ran=False, problem=f"The honesty review ended: git no longer lists the {name}."
    )


def _combined_result(
    results: Sequence[tuple[Checkout, HonestyReviewResult]],
) -> HonestyReviewResult:
    """Combine the answers of the honesty reviews of several checkouts into one.

    Args:
        results: (checkout, its review's answer), in the order to report them; not empty.

    Returns:
        One answer:

        - `ran` is True if at least one review's result was applied.
        - `problem` holds the problems of the reviews that had one, each after the name of
          its checkout, e.g. "In the worktree b: ...". It is "" if none had a problem.
        - `needs_person` is True if a review with a problem said so.
    """
    problems = [
        f"In the {checkout_name(checkout.label)}: {result.problem}"
        for checkout, result in results
        if result.problem
    ]
    return HonestyReviewResult(
        ran=any(result.ran for _checkout, result in results),
        problem=" ".join(problems),
        needs_person=any(result.needs_person for _checkout, result in results if result.problem),
    )


def _reviews_of(session: Session, root: Path) -> CheckoutReviews:
    """Return what the session keeps about the honesty reviews of one checkout.

    Side effects: creates the record at the first call for a checkout.

    Args:
        session: The session.
        root: The checkout's root.

    Returns:
        The record, which the caller changes in place.
    """
    return session._reviews.setdefault(root, CheckoutReviews())


def _changes_of(session: Session, root: Path) -> ChangeQueue[Path]:
    """Return the queue of background reviews of one checkout's changed files.

    Side effects: creates the queue at the first call for a checkout. Its review is
    `_review_changes`, and it holds a due review back while a call that may write to the
    checkout has not ended yet (`_write_coming`).

    Args:
        session: The session.
        root: The checkout's root.

    Returns:
        The queue.
    """
    queue = session._changes.get(root)
    if queue is None:
        queue = ChangeQueue[Path](
            partial(_review_changes, session),
            session.config.honesty.settle_s,
            more_coming=partial(_write_coming, session),
        )
        session._changes[root] = queue
    return queue


def _write_coming(session: Session, roots: Collection[Path]) -> bool:
    """Say whether an edit of some checkouts has begun and has not ended yet.

    Such an edit is between the start of its check and its result: it waits for the edit
    checker or is being written. Its result notes the write itself (`_note_change`). A
    review of the checkout that began in between would judge a file that is about to
    change, and judge it again afterwards. Claude Code runs the edits of one message one
    after another, so while one is checked, the next ones are still to come.

    A shell command does not hold a review back: when its check begins, the edits before
    it are written, and the review is started at once (`_hurry`).

    The queue holds a review for a bounded time only (`ChangeQueue.max_hold_s`), so an
    edit that waits for a person delays the review by that much and no more.

    Args:
        session: The session.
        roots: The roots of the checkouts a review is due for.

    Returns:
        True if a call of an edit tool (`PerCall.edits`) has one of the roots in its
        write scope (`PerCall.write_scope`, set when the call's check begins and taken
        when its result was applied).
    """
    return any(
        call.edits and call.write_scope and not set(call.write_scope).isdisjoint(roots)
        for call in list(session._run_state.calls.values())
    )


def _hurry(session: Session, roots: Iterable[Path]) -> None:
    """Start the background reviews that are due for some checkouts now.

    For the moment the check of a shell command begins. A command that runs project code
    under "enforce" waits for the review of the edits before it. Started here, that review
    runs while the command's checkers judge the command, and the command waits for the
    longer of the two, not for both in a row.

    Side effects: a review that is due for one of the checkouts starts at once
    (`ChangeQueue.hurry`), unless an edit of the checkout is still on its way
    (`_write_coming`). Writes a line to the debug log at level INFO for each. Nothing
    happens for a checkout without a due review.

    Args:
        session: The session.
        roots: The roots of the checkouts the command works in or writes to.
    """
    for root in dict.fromkeys(roots):
        queue = session._changes.get(root)
        if queue is not None and queue.hurry():
            session._debug.info(
                f"honesty: a command is being checked in {events._debug_place(session, root)}: "
                "the review that was due starts now"
            )


def _review_pending(session: Session, roots: Iterable[Path]) -> bool:
    """Say whether a review may still change the marks of some checkouts.

    Args:
        session: The session.
        roots: The roots of the checkouts, a step's for example.

    Returns:
        True if an honesty review runs for one of them, or a review that an agent asked
        for has not ended. With `honesty.judging` "units", a background review of changed
        files that is due or running counts too, and so does a review that failed
        (`CheckoutReviews.failed`): with "units" only a review judges an edit, so the
        edit that corrects a marked file is unjudged after a failed review, and the mark
        says nothing about the file's present content. A review of any other checkout
        does not count.
    """
    units = _judges_units(session)
    for root in roots:
        reviews = session._reviews.get(root)
        if reviews is not None and (reviews.running or reviews.asked):
            return True
        if units and reviews is not None and reviews.failed is not None:
            return True
        queue = session._changes.get(root)
        if units and queue is not None and queue.busy:
            return True
    return False


def _judges_units(session: Session) -> bool:
    """Say whether changed files are judged from the queue, not edit by edit.

    Args:
        session: The session.

    Returns:
        True with `honesty.judging` "units" while `honesty.mode` is not "off" and
        checkers run (not `auto_escalate.unchecked`).
    """
    cfg = session.config.honesty
    return (
        cfg.judging == "units" and cfg.mode != "off" and not session.config.auto_escalate.unchecked
    )


def _no_honesty_per_edit(session: Session) -> bool:
    """Say whether the honesty checker is left out of the checkers of an edit.

    Args:
        session: The session.

    Returns:
        True with `honesty.mode` "off", where nobody would read its marks, and while changed
        files are judged from the queue (`_judges_units`).
    """
    return session.config.honesty.mode == "off" or _judges_units(session)


async def _note_change(session: Session, roots: Collection[Path]) -> None:
    """Have the changed files of some checkouts reviewed in the background.

    Called after a write: the result of an edit tool or a command, a save of the user.
    Each checkout has its own queue (`_changes_of`), so only the written checkouts are
    reviewed, and each by itself. It does nothing unless `_judges_units` holds
    (`honesty.judging` "units"). It also does nothing outside a run or for no checkout.

    With `honesty.queue_capacity` or more changed files not judged yet, this waits for
    the running background reviews of these checkouts first, at most `QUEUE_WAIT_S`
    in all. That is the only wait a write gets from honesty.

    Side effects: for each checkout, starts `ChangeQueue.work` as a background task of
    the run if none runs for it, and with it a warm-up of the reviewer's model
    (`_warm_reviewer`). The review of a checkout then starts
    `honesty.settle_s` after the last such call for it. Writes a line per checkout to
    the debug log at level INFO.

    Args:
        session: The session.
        roots: The roots of the checkouts the write changed.
    """
    if not roots or not _judges_units(session) or session._run_state.tg is None:
        return
    cfg = session.config.honesty
    queues = [_changes_of(session, root) for root in dict.fromkeys(roots)]
    if session._honesty_sent.unreviewed_count >= cfg.queue_capacity:
        with anyio.move_on_after(QUEUE_WAIT_S):
            for queue in queues:
                if queue.busy:
                    await queue.empty()
    for root, queue in zip(dict.fromkeys(roots), queues, strict=True):
        queue.settle_s = cfg.settle_s
        was_busy = queue.busy
        if queue.note([root]):
            events._spawn(session, queue.work)
            # A review will follow: its model can cache the instructions meanwhile.
            events._spawn(session, _warm_reviewer, session, root)
        session._debug.info(
            f"honesty: a write changed {events._debug_place(session, root)}: review due in "
            f"{cfg.settle_s:g} s"
            + ("; a review was due or running already, its due time moved" if was_busy else "")
        )


async def _warm_reviewer(session: Session, root: Path) -> None:
    """Let the per-unit reviewer's model cache the instructions before a review needs them.

    Called when a write makes a review due. The review starts some time later
    (`honesty.settle_s`, and the checks of the edits that follow), which is enough for one
    small request. A review whose instructions are cached sends the tasks of a batch
    together, not the first one alone, if the batch's shared text is small
    (`UnitReviewer.review`).

    Only for a model whose provider caches up to the points calu marks
    (`calu.models.caches_by_points`), and only if the instructions do not count as cached
    already (`UnitReviewer.warm_up`). No request is sent with `honesty.sufficient_trust`
    "user", nor after a person stopped the checkout's last review
    (`CheckoutReviews.stopped_by`), because calu then starts no review of the checkout by
    itself. The request is still sent without a baseline and within `REVIEW_RETRY_S` of a
    failed review, although the review then does not run. A write that
    leaves nothing to judge, such as an edit of a file the honesty checks leave out,
    still costs the request: whether a file needs a review is known only when the review
    plans its work.

    Side effects: the model request of `UnitReviewer.warm_up`, whose answer is dropped, and
    its lines in the debug log. Never raises.

    Args:
        session: The session.
        root: The root of the checkout whose review is due.
    """
    reviews = session._reviews.get(root)
    if session.config.honesty.sufficient_trust == "user" or (reviews and reviews.stopped_by):
        return
    try:
        reviewer = _reviewer(session)
        if isinstance(reviewer, UnitReviewer) and caches_by_points(reviewer.model):
            with debuglog.use(session._debug):
                await reviewer.warm_up()
    except Exception:
        log.warning("warming the reviewer's cache failed", exc_info=True)


async def changes_judged(session: Session) -> None:
    """Wait until no background review of changed files is due or running.

    For a caller that wants the honesty state after the writes so far were judged: a
    test, or a client that shows the state.

    Returns at once with `honesty.judging` "edits", where no such review exists. Also
    returns when the run has ended: a review that was due then is not started.

    Args:
        session: The session.
    """
    while not session._run_state.run_done.is_set():
        busy = [queue for queue in list(session._changes.values()) if queue.busy]
        if not busy:
            return
        await busy[0].empty()
        await anyio.sleep(0.01)


async def _review_changes(session: Session, roots: frozenset[Path]) -> None:
    """Review the changed files now and tell Claude about new marks (`ChangeQueue`).

    The review is calu's own (`_run_review`, not asked for by a person). It judges the
    unreviewed and the marked files of the checkout that was written to
    (`_note_change`), not those of every checkout. Each checkout has its own queue
    (`_changes_of`), so `roots` holds one root. A mark that is open afterwards and
    that Claude was not told about becomes part of a note. A mark in a file whose content
    the user saved in an editor goes into no note: the user gets a `log` warning about it.
    The note goes to the agent
    that last edited or ran a command in the worktree of the marked file
    (`WriteLog.last_agent`). It goes to the main agent when no such agent is known or
    when that agent is a subagent that has ended (`_add_remark`). The marks'
    reasons in it are given as `told_reason` gives them.

    Side effects: as `_run_review`; adds to `_remarks` and `_marks_told`; emits the `log`
    warnings about files the user saved. When no
    checkout of `roots` is in the scope, when the review reports a problem, or when no
    new mark is open, it adds no note. The review and the notes are done by
    `_review_and_note`, which writes to the debug log. Never raises: a failure is
    logged.

    Args:
        session: The session.
        roots: The roots of the checkouts to review. A root that is no longer in the
            honesty scope (`_used_checkouts`) is left out.
    """
    try:
        await _review_and_note(session, roots)
    except Exception:
        log.exception("the background review of changed files failed")


async def _review_and_note(session: Session, roots: frozenset[Path]) -> None:
    """Review the changed files of some checkouts and add a note per agent for new marks.

    The docstring of `_review_changes`, which calls it, has the rules. It
    returns without a note when no checkout of `roots` is in the scope, when the review
    reports a problem, or when no new mark is open. A new mark in a file whose content the
    user saved in an editor goes to the user as a `log` line and into no note.

    Side effects: as `_run_review`; adds to `_remarks` and `_marks_told`. Writes to the
    debug log at level INFO when the review begins, and when no written checkout is in
    the scope.

    Args:
        session: The session.
        roots: The roots of the checkouts to review.

    Raises:
        Exception: Whatever the review or the honesty state raised.
    """
    chosen = [
        checkout for checkout in honesty_states._used_checkouts(session) if checkout.root in roots
    ]
    if not chosen:
        session._debug.info("honesty: background review: no written checkout in the scope")
        return
    places = ", ".join(events._debug_place(session, checkout.root) for checkout in chosen)
    session._debug.info(f"honesty: background review begins in {places}")
    result = await _run_review(session, asked=False, checkouts=chosen)
    if result.problem:
        return
    # The review's end has closed the stale marks and told the clients the state.
    new = [
        mark
        for state in honesty_states._scope_states(session, None)
        for mark in state.open_marks
        if (mark.path, mark.symbol, mark.reason) not in session._marks_told
    ]
    if not new:
        return
    session._marks_told.update((mark.path, mark.symbol, mark.reason) for mark in new)
    # A note would ask the agent to change what the user just wrote, and the agent did so.
    users = await anyio.to_thread.run_sync(
        partial(found_changes._saved_by_user, session), [mark.path for mark in new]
    )
    for mark in new:
        if mark.path in users:
            text = USER_SAVE_FOUND.format(
                path=mark.path, label=mark.label(), reason=told_reason(mark.reason, mark.opened_by)
            )
            await events._emit_safely(session, Log(level="warning", message=text))
    new = [mark for mark in new if mark.path not in users]
    if not new:
        return

    def recipients() -> dict[str | None, list[HonestyMark]]:
        """Sort the new marks by the agent that is told (for a worker thread).

        Returns:
            Agent id -> its marks: the last agent of the worktree of each marked
            file (`WriteLog.last_agent`), None (the main agent) where none is known.
        """
        sorted_marks: dict[str | None, list[HonestyMark]] = {}
        for mark in new:
            checkout = session.checkouts.of(session.workspace / mark.path)
            worker = session._run_state.writes.last_agent(
                checkout.root if checkout is not None else None
            )
            agent = worker.agent if worker is not None else None
            sorted_marks.setdefault(agent, []).append(mark)
        return sorted_marks

    try:
        told = await anyio.to_thread.run_sync(recipients)
    except Exception:
        log.exception("finding the agents for a review's marks failed")
        told = {None: list(new)}
    for agent, marks in told.items():
        found_changes._add_remark(
            session,
            agent,
            CHANGE_REVIEW_FOUND.format(
                marks="; ".join(
                    f"{mark.label()} ({told_reason(mark.reason, mark.opened_by)})" for mark in marks
                )
            )
            + (CHANGE_REVIEW_WHY if agent is not None else "")
            + claude_notes._appeal_hint(session),
        )


async def honesty_review(
    session: Session,
    *,
    asked: bool = False,
    wait_s: float | None = None,
    checkouts: Sequence[Checkout] | None = None,
) -> str:
    """Run the honesty review: judge the unreviewed and the marked files.

    The review is specified in `45923e43:agent/records/notes/honesty-spec.md`, section 4.

    `_run_review` has the steps and returns more; this returns its problem only. The
    gate's callback is `_gate_review`, and `request_review` calls `_run_review` itself.

    Args:
        session: The session.
        asked: True when a person asked for the review.
        wait_s: The longest time to wait for the review's end, in seconds; None waits
            until it ends.
        checkouts: The checkouts whose files are judged (the step's, D251); None for
            the honesty scope (`_used_checkouts`).

    Returns:
        "" if a review ran and judged every file it had to (the caller then reads the
        state again); otherwise one sentence saying why none ran, why it failed, which
        files it could not judge, or that it is still running. Never raises.
    """
    return (await _run_review(session, asked, wait_s, checkouts)).problem


async def _gate_review(session: Session, step: Step, wait_s: float | None) -> tuple[str, bool]:
    """Run the honesty review for a step that needs a clean state (the gate's callback).

    Side effects: for a shell command in the mode "enforce" with
    `honesty.exclude_ignored` off (`_watches_ignored`), it first watches every file the
    command names that git ignores (`_watch_ignored`). The review then judges those files, and
    they stay watched afterwards. A failure of that watch is logged and the review runs
    anyway. Then as `_run_review`, for the checkouts of the step.

    Args:
        session: The session.
        step: The tool call.
        wait_s: The longest time to wait for the review's end, in seconds; None waits
            until it ends.

    Returns:
        (the problem as `honesty_review` returns it; True if only a person can settle
        it, `HonestyReviewResult.needs_person`). Never raises.
    """
    if honesty_gate._watches_ignored(session, step):
        try:
            await anyio.to_thread.run_sync(partial(honesty_gate._watch_ignored, session), step)
        except Exception:
            log.exception("watching the ignored files a command names failed")
    result = await _run_review(session, False, wait_s, session.step_checkouts(step))
    return result.problem, result.needs_person


async def _run_review(
    session: Session,
    asked: bool,
    wait_s: float | None = None,
    checkouts: Sequence[Checkout] | None = None,
    again: bool = False,
) -> HonestyReviewResult:
    """Run one honesty review, or say why none runs (specification section 4).

        the plan         `HonestyState.review_plan`: the unreviewed and the marked files,
                         each read once; more than `honesty.review_max_files` -> no review
        without a model  a file whose change is whitespace only is verified
        the reviewer     batches of `honesty.review_batch_files`,
                         `honesty.review_timeout_s` in all (`_reviewer`).
                         `honesty.judging` "units": `UnitReviewer`, one request per unit
                         or file, `honesty.review_concurrency` at a time; after a failure
                         the files whose tasks were all answered still get their result
                         "edits": `HonestyReviewer`, one request per batch,
                         `honesty.review_concurrency` at a time; a failure verifies none
                         of the files it was given
        the result       `HonestyState.apply_current_review`: an honest file is verified
                         at the content the reviewer was shown and stored with the source
                         "review"; findings replace the file's marks; a complete review
                         clears "review required" unless more than
                         `honesty.max_open_marks` marks are open or a lookup is left
                         (`_apply_review`)
        no baseline      a person asked: every file is judged whole; if HEAD then
                         records only verified contents, HEAD is certified with the
                         source of those verifications (`_certify_reviewed`).
                         nobody asked: only the files with an open mark are judged, so
                         that a corrected file loses its mark; without a mark no review
                         runs. Nothing is certified

    Each checkout is reviewed by itself (requirement 109). Its review uses its own
    baseline and a reviewer whose read tools are rooted at it. It has its own record of
    the last review and of a failure (`CheckoutReviews`). At most one review runs per checkout:
    a caller that finds one running there waits for it. The reviews of several
    checkouts run at the same time, and this call waits for all of them
    (`_review_checkout` each).

    A review nobody asked for whose plan holds no file at all ends at once, without a
    model call and without a `log` line, as one that ran. The exception is a changed unit
    whose users still could not be looked up (`dependents._retry_lookups`): the answer is
    then a failed review that names the unit. With `honesty.judging` "edits" an empty plan
    is the usual case after a write of the edit tools, which the honesty checker
    verified before the write.

    A review that the gate asks for does not run when the last review looked at
    everything it would read (`calu.honesty.Reviewed.covers`: every file with the same
    content and marks, the same baseline); the last answer is then given again. It does
    not run within `REVIEW_RETRY_S` of a failed review either; the caller gets that failure
    as its answer.
    A review a person asks for runs anyway. With `honesty.sufficient_trust` "user" a
    review verifies no file, so only a person's request starts one (its findings and the
    clearing of "review required" still apply).

    A worktree outside the session directory is reviewed like every other checkout.

    One request runs up to `REVIEW_PASSES` reviews per checkout, within `wait_s`:

        the review dropped results because files
        changed while it ran                        -> a further review reads those files
        the caller waited for a review that another
        caller started (except: a person waited
        for a review a person asked for)            -> a further review for this caller,
                                                       which the rules above may answer
                                                       without a model call

    While the session runs, the review is a task of the session, not of its caller: a
    caller that stops waiting (`wait_s`, or the gate's own time limit) leaves the review
    running, and its result is applied when it ends. A running review ends with the run.

    Side effects: model calls; changes the honesty state of each reviewed checkout, also
    after a failure as the table says; writes verified contents and
    possibly a trusted commit to the database; emits `honesty.update` when the review
    starts and ends (`review_running`) and `log` events with its progress and outcome.

    Args:
        session: The session.
        asked: True when a person asked for the review.
        wait_s: The longest time to wait for the review's end, in seconds; None waits
            until it ends.
        checkouts: The checkouts whose files are judged; None for the honesty scope
            (`_used_checkouts`).
        again: True when an agent asked with `REVIEW_MARKER`: the review runs although
            the last one looked at the same files. It applies to a review this call
            starts, not to one it finds running.

    Returns:
        For one checkout, its review's answer: `ran` is True if the review ended without a
        failure. When it is False, the results of some files may have been applied all the
        same. `problem` is "" if every file was judged. For several checkouts,
        the answers combined (`_combined_result`). Never raises: an error is the
        problem of a review that did not run, and so is a review that is still running
        after `wait_s`.
    """
    if session.config.honesty.mode == "off":
        return HonestyReviewResult(ran=False, problem="honesty.mode is off.")
    deadline = None if wait_s is None else anyio.current_time() + wait_s
    chosen = list(
        dict.fromkeys(honesty_states._used_checkouts(session) if checkouts is None else checkouts)
    )
    if not chosen:
        return HonestyReviewResult(ran=False, problem="No honesty review ran.")
    if len(chosen) == 1:
        return await _review_checkout(session, chosen[0], asked, deadline, again)
    results: dict[Checkout, HonestyReviewResult] = {}

    async def one(checkout: Checkout) -> None:
        """Review one checkout and keep its answer.

        Args:
            checkout: The checkout.
        """
        results[checkout] = await _review_checkout(session, checkout, asked, deadline, again)

    async with anyio.create_task_group() as tg:
        for checkout in chosen:
            tg.start_soon(one, checkout)
    return _combined_result([(checkout, results[checkout]) for checkout in chosen])


async def _review_checkout(
    session: Session, checkout: Checkout, asked: bool, deadline: float | None, again: bool
) -> HonestyReviewResult:
    """Run the honesty review of one checkout, or wait for the one that runs there.

    `_run_review` has the rules. A review of another checkout is not waited for. Before
    each pass it checks that the registry still lists the checkout. If git removed it,
    no further pass runs, and the review ends with the answer of `_gone_review`.

    Side effects: as `_run_review`, for this checkout.

    Args:
        session: The session.
        checkout: The checkout whose files are judged.
        asked: True when a person asked for the review.
        deadline: The time (`anyio.current_time`) until which to wait for the review's
            end; None waits until it ends.
        again: True when an agent asked with `REVIEW_MARKER`.

    Returns:
        As `_run_review` for one checkout. Never raises.
    """
    reviews = _reviews_of(session, checkout.root)
    result = HonestyReviewResult(ran=False, problem="No honesty review ran.")
    for _ in range(REVIEW_PASSES):
        if not honesty_states._listed(session, checkout):
            return _gone_review(checkout)
        run = reviews.run
        joined = run is not None
        if run is None:
            run = reviews.run = ReviewRun(checkout=checkout, fresh=asked, again=again)
            running = not session._run_state.run_done.is_set()
            tasks = session._run_state.tg if running else None
            if tasks is None:
                await _review_job(session, run)
            else:
                tasks.start_soon(partial(_review_job, session), run)
        left = None if deadline is None else max(0.0, deadline - anyio.current_time())
        with anyio.move_on_after(left):
            await run.done.wait()
        if run.result is None:
            return HonestyReviewResult(
                ran=False,
                problem=(
                    "The honesty review is still running. Its result is applied when it "
                    "ends; the step can be tried again then."
                ),
            )
        result = run.result
        other = joined and not (asked and run.fresh)
        if run.stopped or not (run.dropped or other):
            break
    return result


async def _review_job(session: Session, run: ReviewRun) -> None:
    """Run a checkout's honesty review in flight and hand its answer to everyone who waits.

    The review has up to `REVIEW_ROUNDS` rounds (`_review_once` each). A further round
    runs when the round before named units whose contract changed, and code that uses
    them was newly recorded as to judge again (`ReviewRun.followed`, only with
    `honesty.judging` "units"). The answer handed on is the last round's. What is
    still to judge again after the last round stays so, and the state is not clean.

    A review whose scope was cancelled (`run.scope`) is a stopped one: the run of the
    session ended, or a person stopped it (`stop_review`, which sets `run.stopped_by`
    first). Its answer says which. A round that was cut off before it applied its
    verdicts applies none; one cut off while it applied them keeps those already
    applied. After a person's stop the answer has `needs_person`.

    Side effects: as `_run_review`; sets `run.result`, `run.dropped`, `run.stopped` and
    `run.done`, and frees the checkout for its next review. The review runs with the
    run's debug log as the current one (`debuglog.use`), also when a client's request
    started it. That log gets a line at level INFO for each further round, with its
    reason, and one when the review ended: the number of rounds, whether it ran, its
    problem if it has one, and the time of all rounds. Never raises, except for
    cancellation from outside.

    Args:
        session: The session.
        run: The record of this review; `run.fresh` says whether a person asked for it.
    """
    dlog = session._debug
    started = time.monotonic()
    rounds = 1
    try:
        with debuglog.use(dlog), run.scope:
            run.followed = False
            run.result = await _review_once(session, run)
            for _round in range(REVIEW_ROUNDS - 1):
                # A round that named units whose contract changed, with code that uses
                # them: that code is judged in a further round, the new contract shown.
                followed, run.followed = run.followed, False
                if not followed:
                    break
                # The files are the same as in the round before; what changed is the
                # units to judge again, so this round must not be skipped as a repeat.
                run.again = True
                rounds += 1
                dlog.info(
                    f"honesty: review: round {rounds} of at most {REVIEW_ROUNDS} begins: "
                    "the round before recorded new units to judge again"
                )
                run.result = await _review_once(session, run)
        if run.result is None or run.scope.cancelled_caught:
            # A stop can come during a further round. The answer of the round before is
            # then not the review's answer; what that round applied stays applied.
            run.stopped = True
            run.result = HonestyReviewResult(
                ran=False,
                problem=(
                    _stopped_problem(run.stopped_by)
                    if run.stopped_by
                    else "The honesty review was stopped with the session."
                ),
                needs_person=bool(run.stopped_by),
            )
    except Exception as exc:
        log.exception("the honesty review failed")
        problem = f"The honesty review failed ({type(exc).__name__}: {exc})."
        run.result = HonestyReviewResult(ran=False, problem=problem)
        # Recorded like a failure the reviewer reported: the edits this review was to
        # judge are unjudged, so a mark of theirs is not final (`_review_pending`).
        _reviews_of(session, run.checkout.root).failed = (anyio.current_time(), run.result)
    finally:
        reviews = _reviews_of(session, run.checkout.root)
        if reviews.run is run:
            reviews.run = None
        run.done.set()
        result = run.result
        if result is None:
            said = "cancelled"
        else:
            said = ("ran" if result.ran else "did not run") + (
                f": {debuglog.cut(result.problem, 300)}" if result.problem else ""
            )
        dlog.info(
            f"honesty: review ended after {rounds} round(s): {said}", time.monotonic() - started
        )


def _stopped_problem(client: str) -> str:
    """Say that a person stopped the honesty review and how the next one starts.

    Args:
        client: The client through which the person stopped it.

    Returns:
        The problem of a review that a person stopped, and of every review calu would
        start by itself afterwards.
    """
    return (
        f"The honesty review was stopped by a person ({client}). calu starts no review of "
        "this checkout by itself until a person asks for one with `/honesty-review`."
    )


async def stop_review(session: Session, client: str = "unknown") -> int:
    """Stop the honesty reviews in flight because a person asked for it (`honesty.review.stop`).

    A review stopped while its reviewer works applies nothing of that round: its files
    stay unreviewed and its marks open (`_review_job` has the other case). Everyone who
    waits for it gets the answer that a person stopped it. Afterwards calu starts no
    review of that checkout by itself, for the gate or in the background, until a person
    asks for one (`request_review`).

    Side effects: cancels the scope of every review in flight and records the stop in the
    checkout's `CheckoutReviews.stopped_by`. With a review stopped it emits a `log` event
    that names the client, and `honesty.update` once the reviews have ended. It waits
    for their end.

    Args:
        session: The session.
        client: Who asked, for the log and the reviews' answer.

    Returns:
        How many reviews were stopped; 0 if none was in flight, and then nothing changes.
    """
    runs: list[ReviewRun] = []
    for reviews in list(session._reviews.values()):
        if reviews.run is not None:
            reviews.stopped_by = reviews.run.stopped_by = client
            reviews.run.scope.cancel()
            runs.append(reviews.run)
    if not runs:
        return 0
    for run in runs:
        await run.done.wait()
    await events._emit_safely(
        session,
        Log(
            level="warning",
            message=f"honesty: {len(runs)} review(s) in flight stopped by {client}; "
            "the next one starts with /honesty-review",
        ),
    )
    await session.announce_honesty()
    return len(runs)


def _failed_review(
    reviews: CheckoutReviews, problem: str, *, further: bool, pause: bool
) -> HonestyReviewResult:
    """Record that a review of a checkout failed and build its answer.

    Args:
        reviews: What the session keeps about the checkout's reviews; `failed` and
            `failures` change.
        problem: Why it failed, as full sentences.
        further: Whether the next review has less to do than this one had. Then it may
            start at once, and the failures before this one no longer count.
        pause: Whether calu waits `REVIEW_RETRY_S` before the next one: after a failure of
            the reviewer's model, but not after one of a lookup.

    Returns:
        The answer. It asks for a person from the second failure in a row that brought
        nothing further: the agent can do nothing about an outage or a review that never
        gets an answer.
    """
    if further:
        reviews.failed, reviews.failures = None, 0
        return HonestyReviewResult(ran=False, problem=problem)
    reviews.failures += 1
    if reviews.failures > 1:
        problem += f" It is failure number {reviews.failures} in a row without any progress."
    result = HonestyReviewResult(ran=False, problem=problem, needs_person=reviews.failures > 1)
    reviews.failed = (anyio.current_time(), result) if pause else None
    return result


async def _review_once(session: Session, run: ReviewRun) -> HonestyReviewResult:
    """Do one round of a checkout's honesty review in flight (`_review_job`).

    A round of a checkout that the registry no longer lists ends with the answer of
    `_gone_review`. It is checked at the start, after the plan, as soon as the reviewer
    returns, and before the reviewer's result is applied. A round that ends at one of
    these checks applies nothing. Up to the reviewer's return it reaches the
    checkout's state only through `_listed_state` and `_known_state`, which create none
    for a removed checkout. After a removal found when the reviewer returns, it searches no
    checkout for the users of the judged units.

    Files that are too large to review are judged beside the reviewer
    (`_judge_large_files`), unless `honesty.judge_large_files` is off. A content that this
    check leaves to a person is remembered for the session
    (`HonestyShared.large_refused`), so only a review a person asks for judges it again.
    For such a file nobody looks up the code that uses its changed units.

    Side effects: as `_run_review`, for the checkout of `run`; sets `run.dropped` when
    results were dropped because files changed while the review ran, and
    `run.followed` when the round recorded new units to judge again. It writes to the
    current debug log: at level INFO the files of the plan, the reviewer's start and end,
    and how many files are judged unit by unit or why all are judged whole; at level
    DEBUG each phase with its duration (`DebugLog.timed`).

    Args:
        session: The session.
        run: The record of this review. `run.fresh` (a person asked) runs the review also
            when the last one looked at the same files, within `REVIEW_RETRY_S` of a
            failed one, and without a baseline. `run.again` (an agent asked with
            `REVIEW_MARKER`) runs it when the last one looked at the same files, and
            nothing more. After a person stopped a review of the checkout
            (`CheckoutReviews.stopped_by`), only a review with `run.fresh` runs; it
            clears that record. A review that was started without a
            person's request stays that: it certifies no commit, also when a person
            waits for it meanwhile.

    Returns:
        As `_run_review`.

    Raises:
        Exception: Whatever git, the worker thread or the store raised; `_review_job`
            turns it into the problem of a review that did not run.
    """
    cfg = session.config.honesty
    fresh = run.fresh
    checkout = run.checkout
    reviews = _reviews_of(session, checkout.root)
    where = "" if checkout.main else f" ({checkout_name(checkout.label)})"
    if cfg.sufficient_trust == "user" and not fresh:
        return HonestyReviewResult(
            ran=False,
            problem=(
                "No honesty review was started: honesty.sufficient_trust is 'user', so "
                "only a person's certification verifies a file (`/trust`, `/trust-file`)."
            ),
            needs_person=True,
        )
    if not fresh and reviews.failed is not None:
        failed_at, failure = reviews.failed
        if anyio.current_time() - failed_at < REVIEW_RETRY_S:
            return failure.model_copy(
                update={
                    "problem": (
                        f"{failure.problem} calu starts the next review by itself "
                        f"{REVIEW_RETRY_S:.0f} s after that failure at the earliest; "
                        "`/honesty-review` runs one now."
                    )
                }
            )
    if fresh:
        reviews.stopped_by = ""
    elif reviews.stopped_by:
        return HonestyReviewResult(
            ran=False, problem=_stopped_problem(reviews.stopped_by), needs_person=True
        )
    if not honesty_states._listed(session, checkout):
        return _gone_review(checkout)
    dlog = session._debug
    with dlog.timed("honesty: review: changes of shell commands"):
        await dependents._follow_command_changes(session, [checkout])
        unfollowed = await dependents._retry_lookups(session, checkout)
    with dlog.timed("honesty: review: waiting for the honesty state, trust and plan"):
        async with session._honesty_lock:
            await honesty_gate._refresh_trust(session)
            plan = await anyio.to_thread.run_sync(
                partial(_review_plan, session),
                honesty_gate._take_written(session),
                cfg.review_max_files,
                checkout,
                fresh,
            )
    dlog.info(
        f"honesty: review plan{where}: for the reviewer: "
        f"{', '.join(file.path for file in plan.files) or 'none'}; whitespace-only or "
        f"generated: {len(plan.shortcuts)}; not judgeable: {len(plan.skipped)}; "
        f"verified already: {plan.verified_already}"
    )
    if not honesty_states._listed(session, checkout):
        return _gone_review(checkout)
    base = plan.baseline
    if base is None and not fresh and not (plan.count or plan.problem):
        return HonestyReviewResult(
            ran=False,
            problem=(
                "The honesty review did not run: there is no baseline; a person "
                "certifies a commit with `/trust` or asks for a review with "
                "`/honesty-review`."
            ),
            needs_person=True,
        )
    if plan.problem:
        return HonestyReviewResult(
            ran=False,
            problem=f"The honesty review did not run: {plan.problem}.",
            needs_person=True,
        )
    if not fresh and not (plan.files or plan.shortcuts or plan.skipped):
        if unfollowed:
            return _failed_review(reviews, unfollowed, further=False, pause=False)
        # Nothing to judge: nothing to report either. A review that was required ends here.
        if plan.review_required:
            async with session._honesty_lock:
                await anyio.to_thread.run_sync(partial(_apply_review, session, checkout), {})
            await session.announce_honesty()
        return HonestyReviewResult(ran=True)
    if not fresh and not run.again and reviews.last is not None:
        reviewed, last = reviews.last
        if reviewed.covers(plan):
            dlog.info(
                "honesty: review: nothing changed since the last review of these files; "
                "no model is asked and its result is given again"
            )
            if not last.problem:
                return last
            return last.model_copy(
                update={
                    "problem": (
                        f"{last.problem} Nothing changed since that review, so it was "
                        "not repeated; `/honesty-review` runs it again."
                    )
                }
            )
    split = unit_batches if cfg.judging == "units" else batches
    groups = split(plan.files, cfg.review_batch_files, cfg.review_batch_bytes)
    await events._emit_safely(
        session,
        Log(
            level="info",
            message=(
                f"honesty: review started: {plan.count} file(s) to judge "
                f"({len(plan.files)} by the reviewer in {len(groups)} batch(es), "
                f"{len(plan.shortcuts) - len(plan.generated)} with a "
                "whitespace-only change, "
                f"{len(plan.generated)} generated (honesty.generated_paths, "
                "honesty.generated_contents), "
                f"{len(plan.skipped)} that the review cannot judge)"
                + (
                    f"; {plan.verified_already} further file(s) are verified already"
                    if plan.verified_already
                    else ""
                )
                + where
            ),
        ),
    )
    reviews.running = True
    reviews.files = tuple(file.path for file in plan.files)
    try:
        await session.announce_honesty()
        async with configuration._checking_scope(session):
            with dlog.timed("honesty: review: units of the changed files (outline)"):
                unit_plans: dict[str, UnitPlan] = {}
                unit_uses: dict[tuple[str, str], UnitUses] = {}
                if _judges_units(session):
                    unit_plans = await _unit_plans(session, plan.files)
                    try:
                        unit_uses = await codalu_link._uses(session, plan.files, unit_plans)
                    except Exception:
                        # The tasks then lack this part, and the reviewer reads the
                        # called code with its tools, as it did before.
                        log.warning("asking codalu what the judged units use failed", exc_info=True)
                else:
                    # Read now, not from `cfg`: the settings may have changed since the
                    # review began, and `_judges_units` decided from the present ones.
                    present = session.config
                    dlog.info(
                        f"honesty: review: all {len(plan.files)} file(s) are judged whole: "
                        f"honesty.judging is {present.honesty.judging}, honesty.mode is "
                        f"{present.honesty.mode}, unchecked is {present.auto_escalate.unchecked}"
                    )
            known = session._unit_ledger.known()
            names = codalu_link.NameChanges()
            outcome = ReviewOutcome()
            large = LargeFilesSettled(left={file.path: file.why for file in plan.large})

            async def judge_large() -> None:
                """Judge the files that are too large to review (`_judge_large_files`)."""
                nonlocal large
                large = await _judge_large_files(session, checkout, plan.large)

            async def compare_names() -> None:
                """Find what the names of the review's files mean now (`_name_changes`).

                After a failure no file settles, and the next review asks again.
                """
                nonlocal names
                drifted = {(path, name) for path, one in unit_plans.items() for name in one.drifted}
                # A new or removed unit whose users an earlier round looked up is done.
                fresh_units = {
                    (path, name)
                    for path, one in unit_plans.items()
                    for name in (*one.appeared, *(gone for gone, _text in one.vanished))
                }
                try:
                    with dlog.timed("honesty: review: what names mean now (codalu)"):
                        names = await codalu_link._name_changes(
                            session, plan.files, drifted, fresh_units
                        )
                except Exception:
                    log.exception("comparing what names mean failed")
                    held = frozenset(file.path for file in plan.files)
                    names = codalu_link.NameChanges(held=held)

            with dlog.timed(
                f"honesty: reviewer for {len(plan.files)} file(s)", debuglog.Level.INFO
            ):
                async with anyio.create_task_group() as beside:
                    if _judges_units(session):
                        # It needs the texts the plan read and no verdict, and codalu takes
                        # seconds for it on a large project, so it runs beside the reviewer.
                        beside.start_soon(compare_names)
                    if plan.large and session.config.honesty.judge_large_files:
                        beside.start_soon(judge_large)
                    outcome = await _reviewer(session, unit_plans, checkout, unit_uses).review(
                        plan.files, base.short if base else "", partial(_review_progress, session)
                    )
    finally:
        reviews.running = False
        reviews.files = ()
    if not honesty_states._listed(session, checkout):
        return _gone_review(checkout)
    # Also after a failure: the answers that arrived count, so the next review has less to do.
    # The code that uses a unit whose contract changed is recorded before the verdicts
    # are, so the state is never clean in between. A file whose users could not be
    # looked up keeps its result back: it stays unreviewed and the next review asks.
    with dlog.timed("honesty: review: users of changed contracts (file verdicts)"):
        by_file, waiting = await _follow_unit_contracts(session, outcome)
    with dlog.timed("honesty: review: users of changed units (unit verdicts)"):
        by_unit, more, of_units, unfinished = await _follow_units(
            session, unit_plans, plan.files, outcome, names
        )
    by_name = await _follow_names(session, names, outcome)
    waiting |= more | names.held
    problem = outcome.problem or unfollowed
    if waiting and not problem:
        problem = (
            f"The code that uses changed units of {len(waiting)} file(s) could not be found: "
            f"{_some(sorted(waiting))}."
        )
    run.followed = not problem and (by_file or by_unit or by_name)
    judged = {
        path: of_units.get(path, review)
        for path, review in outcome.results.items()
        if path not in waiting
    }
    kept_back = {
        "the users of a contract the reviewer named could not be looked up": waiting,
        "the users of a changed unit could not be looked up, so the file is not settled": more,
        "the lookup of names that mean another unit failed": names.held,
    }
    if any(kept_back.values()):
        dlog.info(
            "honesty: review: results kept back, so these files stay unreviewed: "
            + "; ".join(
                f"{why}: {_some(sorted(paths))}" for why, paths in kept_back.items() if paths
            )
        )
    if run.followed:
        dlog.info(
            "honesty: review: units to judge again were newly recorded "
            f"(from the reviewer's contracts: {by_file}, from unit verdicts: {by_unit}, "
            f"from names that mean another unit: {by_name}); a further round judges them"
        )
    async with session._honesty_lock:
        if not honesty_states._listed(session, checkout):
            # git removed the checkout while the reviewer ran: its results judge files
            # that are gone, and `_apply_review` would give them to another state.
            return _gone_review(checkout)
        with dlog.timed("honesty: review: applying the verdicts"):
            changes, store, seen = await anyio.to_thread.run_sync(
                partial(
                    _apply_review,
                    session,
                    checkout,
                    unfinished=unfinished,
                    complete=not problem,
                    generated=large.generated,
                ),
                {**plan.shortcuts, **judged, **large.results},
            )
        session.honesty.shared.large_refused.update(large.refused)
        for sha256 in changes.withdrawn:
            await session.recorder.attempt(
                "withdrawing the stored trust of a file content",
                session.store.distrust_file(sha256, REVIEW_CERTIFIER),
            )
        await honesty_gate._keep_open(session)
        for sha256, path in store:
            await session.recorder.attempt(
                "storing a verified file content",
                session.store.trust_file(sha256, path, "review", REVIEW_CERTIFIER),
            )
        uncertified = ""
        if base is None and fresh:
            uncertified = await _certify_reviewed(session, checkout)
    await claude_notes._report_marks(session, changes)
    skipped = {
        path: large.left.get(path, why) for path, why in plan.skipped if path not in large.results
    }
    left = [
        *(f"{path} ({why})" for path, why in skipped.items()),
        *(f"{path} ({why})" for path, why in outcome.unjudged.items()),
        *changes.ignored,
    ]
    parts: list[str] = []
    if left:
        parts.append(
            f"The honesty review could not judge {len(left)} file(s): {_some(left)}. "
            "A person certifies such a file with `/trust-file PATH`."
        )
    if changes.dropped:
        run.dropped = True
        dropped = _some([f"{path} ({why})" for path, why in changes.dropped])
        parts.append(
            f"{len(changes.dropped)} file(s) changed while the honesty review ran: "
            f"{dropped}. The next review reads them; a step that needs it starts one."
        )
    if uncertified:
        parts.append(uncertified)
    if problem:
        further = bool(judged) or session._unit_ledger.known() != known
        result = _failed_review(
            reviews, " ".join([problem, *parts]), further=further, pause=bool(outcome.problem)
        )
        await events._emit_safely(
            session, Log(level="warning", message=f"honesty: {result.problem}{where}")
        )
        await session.announce_honesty()
        return result
    reviews.failed, reviews.failures = None, 0
    result = HonestyReviewResult(ran=True, problem=" ".join(parts), needs_person=bool(left))
    reviews.last = (
        Reviewed(
            baseline=base.commit_id if base else "",
            review_required=changes.review_required,
            seen={
                **{path: plan.seen[path] for path in skipped},
                **{path: plan.seen[path] for path in outcome.unjudged if path in plan.seen},
                **seen,
            },
        ),
        result,
    )
    await events._emit_safely(
        session,
        Log(
            level="info",
            message=(
                f"honesty: review finished: {len(store)} file(s) verified, "
                f"{len(changes.opened)} finding(s), {len(left)} file(s) not judged, "
                f"{len(changes.dropped)} changed meanwhile "
                f"({outcome.input_tokens} input tokens, {outcome.cache_read_tokens} of "
                f"them from the cache, and {outcome.output_tokens} output tokens)" + where
            ),
        ),
    )
    await session.announce_honesty()
    return result


def _recheck_ids(session: Session) -> set[int]:
    """List the ids of the units to judge again of every checkout in the scope.

    Args:
        session: The session.

    Returns:
        The ids. A unit that is recorded anew has an id that was not there before; a
        unit that `HonestyState.add_recheck` kept has its old one.
    """
    return {unit.id for state in list(session._states.values()) for unit in state.recheck}


async def _contract_read_from(session: Session, cause: str, path: str, sha256: str | None) -> None:
    """Tell a file's honesty state which content a changed contract was read from.

    A review reads a file once, at its start. The contract of a unit that the review
    names comes from that content, also when the file changed since. The state needs
    to know that (`HonestyState.cause_read`), so that a unit judged against an earlier
    content is not taken as judged against the present one.

    Side effects: sets the entry of `cause` in the state of the file's checkout. Does
    nothing without a hash.

    Args:
        session: The session.
        cause: The changed unit, as "path:dotted.name" (`ContractChange.cause`).
        path: Its file, relative to the session directory or absolute.
        sha256: The SHA-256 of the content the review read; None if not known.
    """
    if sha256:
        state = await anyio.to_thread.run_sync(
            partial(honesty_states._state_for_path, session), session.workspace / path
        )
        state.cause_read[cause] = sha256


async def _follow_unit_contracts(session: Session, outcome: ReviewOutcome) -> tuple[bool, set[str]]:
    """Record the users of the units whose contract a review found changed.

    Only a review by `UnitReviewer` names such units (`UnitOutcome.contracts`), and only
    with `honesty.dependents` on. The users are found and recorded as to judge again by
    `_judge_dependents`, one changed unit at a time. Left out are the units of a file
    that the same batch showed whole and judged honest
    (`ContractOfUnit.judged_with`): they were judged with the change in view.

    A unit is not remembered as followed here. The caller applies the result of its
    file afterwards, which moves the file's settled content (`HonestyState.settled`),
    and the next review compares with that.

    Side effects: as `_judge_dependents`; emits a `log` event that says how many files
    were asked which contracts changed, which units were named, and how many named
    units were not used because their file has a finding or was not fully judged.

    Args:
        session: The session.
        outcome: The outcome of a review round that ran, before its results are applied.

    Returns:
        (True if units to judge again were newly recorded, so that another round of the
        review has something to judge; the files with a changed unit whose users could
        not be looked up, whose results the caller must not apply). A unit that was
        recorded before and kept its id (`HonestyState.add_recheck`) is not new: this
        round judged it already, or the next review does.
    """
    if not isinstance(outcome, UnitOutcome) or not session.config.honesty.dependents:
        return False, set()
    named = ", ".join(f"{c.path}:{c.symbol}" for c in outcome.contracts) or "none"
    message = (
        f"honesty: review: {outcome.asked} file(s) asked which contracts changed; named: {named}"
    )
    if outcome.unused:
        message += (
            f"; {outcome.unused} named unit(s) not used, their file has a finding "
            "or was not fully judged (asked again later)"
        )
    # Judged unit by unit, no file is asked for its contracts as a whole: nothing to report then.
    if outcome.asked or outcome.contracts or outcome.unused:
        await events._emit_safely(session, Log(level="info", message=message))
    before = _recheck_ids(session)
    failed: set[str] = set()
    for contract in outcome.contracts:
        # `Parser::parse` and `parser.parse` name the unit `parse` of `Parser`.
        name = ".".join(re.findall(r"(?:[^\W\d]|\$)[\w$]*", contract.symbol))
        change = ContractChange(
            contract.path, name, 0, contract.before or name, contract.now, "answer"
        )
        read = outcome.results.get(contract.path)
        await _contract_read_from(
            session, change.cause, contract.path, read.sha256 if read is not None else None
        )
        if not await dependents._judge_dependents(session, [change], judged=contract.judged_with):
            failed.add(contract.path)
    return bool(_recheck_ids(session) - before), failed


def _plan_line(file: ReviewFile, plan: UnitPlan) -> str:
    """Say what a review asks the model about the units of one file, and why, for the debug log.

    Args:
        file: The file of the review.
        plan: Its plan.

    Returns:
        One line. It names each unit that gets an honesty task with the reason: an open
        mark, a unit it uses whose contract changed (with that unit), or its own text,
        which differs from the settled one. Then the units with a contract question, the
        new units and the units that are gone. A file's top level is written "(top
        level)".
    """

    def name(unit: str) -> str:
        """Name a unit for the line.

        Args:
            unit: Its name in the outline; "" for the top level.

        Returns:
            The name, or "(top level)".
        """
        return unit or "(top level)"

    marked = set[str]().union(*(variants(plan.now, mark.symbol) for mark in file.marks))
    causes = {
        unit: entry.cause for entry in file.recheck for unit in variants(plan.now, entry.symbol)
    }
    judged = [
        name(unit)
        + (
            " (open mark)"
            if unit in marked
            else f" (uses {causes[unit]}, whose contract changed)"
            if unit in causes
            else " (its text changed)"
        )
        for unit in plan.judge
    ]
    parts = [f"honesty tasks: {', '.join(judged) or 'none'}"]
    if plan.ask:
        parts.append(f"contract questions: {', '.join(name(q.name) for q in plan.ask)}")
    if plan.appeared:
        parts.append(f"new: {', '.join(name(unit) for unit in plan.appeared)}")
    if plan.vanished:
        parts.append(f"gone: {', '.join(name(unit) for unit, _text in plan.vanished)}")
    return f"honesty: review: units of {file.path}: " + "; ".join(parts)


async def _unit_plans(session: Session, files: Sequence[ReviewFile]) -> dict[str, UnitPlan]:
    """Plan the review of each file that has an outline, unit by unit.

    `45923e43:agent/records/notes/unit-graph-design.md`, sections 2 and 3: the text the review
    read and the text of the file's settled content (`ReviewFile.earlier`) are outlined.
    Both are cut into own texts (`calu.unit_texts.own_texts`), and the ledger says which
    units need an honesty task and which a contract question (`UnitLedger.plan`). Each
    question shows the changed units it may be about (`UnitLedger.with_uses`).

    The outlines come from codalu (`codalu_link._outlines`): where the session uses it
    (`honesty.codalu.mode` is not "off", and the program is installed) and it
    has facts for the file.

    A file gets no plan, and is then judged as one unit, when codalu does not outline
    both texts, when an open mark or a unit to judge again names no unit of the outline
    (a unit to judge again that the settled content has is gone and counts for nothing),
    and when an open mark names no unit at all: that mark is about the whole file.

    Side effects: asks codalu (`codalu_link._outlines`); changes the ledger as
    `UnitLedger.plan` does. Writes one line to the debug log at level INFO: how many
    files got a plan, and for the others the reason with the number and the first names
    of the files. At level DEBUG each file with a plan gets a line that names its units
    with a task and the reason of each (`_plan_line`). Never raises: a file whose units
    cannot be named is logged and gets no plan.

    Args:
        session: The session.
        files: The files of the review, from a plan made with `from_settled`.

    Returns:
        Path -> the plan of each file that has one.
    """
    found: dict[str, UnitPlan] = {}
    whole: dict[str, list[str]] = {}
    try:
        by_codalu = await codalu_link._outlines(session, files)
    except Exception:
        log.warning("outlining files with codalu failed", exc_info=True)
        by_codalu = {}
    for file in files:
        try:
            text = file.text if file.whole else file.content
            if file.path not in by_codalu:
                whole.setdefault("no outline from codalu", []).append(file.path)
                continue
            now, before = by_codalu[file.path]
            units = own_texts(text, now)
            earlier = {} if file.earlier is None else own_texts(file.earlier, before)
            # A unit to judge again that the settled content has and the file has no more is
            # gone: there is nothing to judge. Renamed or moved, it is a new unit of its own.
            again = {
                unit.symbol
                for unit in file.recheck
                if variants(units, unit.symbol) or not variants(earlier, unit.symbol)
            }
            # A name without a number stands for every definition of it, a property's
            # setter beside its getter (`variants`).
            meant = [
                variants(units, symbol) for symbol in {mark.symbol for mark in file.marks} | again
            ]
            held = set[str]().union(*meant)
            # A mark without a unit is about the whole file, not about its top level.
            if not all(meant) or any(not mark.symbol for mark in file.marks):
                whole.setdefault("a mark or a unit to judge again names no unit", []).append(
                    file.path
                )
                continue
            # None: the worktree left the session's honesty scope since the review was planned.
            state = honesty_states._known_state(session, file.path)
            found[file.path] = session._unit_ledger.plan(
                file.path,
                "" if state is None else state.settled.get(state.key(file.path), ""),
                earlier,
                units,
                held,
                known_honest=file.contracts_only,
            )
            if session._debug.debug_on:
                session._debug.debug(_plan_line(file, found[file.path]))
        except Exception as exc:
            log.warning("naming the units of %s failed", file.path, exc_info=True)
            whole.setdefault(f"failed with {type(exc).__name__}", []).append(file.path)
    reasons = "; ".join(
        f"{reason}: {len(paths)} ({_some(paths)})" for reason, paths in sorted(whole.items())
    )
    session._debug.info(
        f"honesty: review: {len(found)} of {len(files)} file(s) are judged unit by unit"
        + (f"; judged whole: {reasons}" if reasons else "")
    )
    return session._unit_ledger.with_uses(found)


async def _follow_units(
    session: Session,
    unit_plans: Mapping[str, UnitPlan],
    files: Sequence[ReviewFile],
    outcome: ReviewOutcome,
    names: codalu_link.NameChanges,
) -> tuple[bool, set[str], dict[str, FileReview], dict[str, tuple[str, tuple[int, ...]]]]:
    """Bring a round's answers about single units into the ledger and record their users.

    For each file with a plan: the verdicts go into the ledger; for each change that
    `UnitLedger.to_follow` names (an asked unit whose contract changed, an asked
    unit with the same contract whose changed lines are used by units inside it, or a new
    or removed unit; all but the removed ones honest now), the units that use it are
    recorded as to judge again (`_follow_unit`), and then the unit counts as followed. For
    an unchanged contract these are only the units inside. `to_follow` names no inner units
    for a new or removed unit: they are new or removed themselves and are followed on their
    own. With `honesty.dependents` off
    nothing is looked up and every such unit counts as followed. The same holds for a unit
    that only moved: the code that uses it keeps its verdict (requirement 126). The users of
    a new or removed unit of `NameChanges.followed` are recorded by `_follow_names`.

    Side effects: as `_judge_dependents`; changes the ledger; one `log` event names the moved
    units.

    Args:
        session: The session.
        unit_plans: The plans of the round (`_unit_plans`).
        files: The files of the round.
        outcome: The round's outcome, before its results are applied.
        names: What the names of the files mean now (`codalu_link._name_changes`).

    Returns:
        (True if units to judge again were newly recorded (`_follow_unit_contracts`
        says what counts as new);

        the files without a finding that are not settled, because the users of one of
        their units could not be looked up: the caller must not apply their results;

        path -> the result to apply for each other file with a plan: the reviewer's,
        which settles only the units to judge again that were judged honest or are gone;

        path -> (the SHA-256 the review read, the ids of the units to judge again that were
        judged honest) for each file whose result is not applied, because it waits or
        because the review ended before all its tasks were answered).
    """
    if not isinstance(outcome, UnitOutcome) or not unit_plans:
        return False, set(), {}, {}
    before = _recheck_ids(session)
    ledger = session._unit_ledger
    waiting: set[str] = set()
    results: dict[str, FileReview] = {}
    unfinished: dict[str, tuple[str, tuple[int, ...]]] = {}
    moved: list[str] = []
    by_path = {file.path: file for file in files}
    for path, plan in unit_plans.items():
        review = outcome.results.get(path)
        verdicts = {unit: said for (at, unit), said in outcome.verdicts.items() if at == path}
        ledger.record_verdicts(plan, verdicts)
        answers = {unit: said for (at, unit), said in outcome.answers.items() if at == path}
        # Judged honest in the batch that showed this file's change: nothing to repeat.
        seen_with = {
            key
            for key, honest in outcome.verdicts.items()
            if honest and outcome.batch_of.get(key[0]) == outcome.batch_of.get(path)
        }
        for change in ledger.to_follow(plan, answers, names.other.get(path)):
            # For a new or a removed unit the comparison of names may have the answer.
            whole = not (change.before and change.now)
            only_moved = whole and (path, change.name) in names.moved
            if only_moved:
                moved.append(f"{path}:{change.name}")
            if (
                only_moved
                or (whole and (path, change.name) in names.followed)
                or not session.config.honesty.dependents
                or await _follow_unit(session, plan, change, seen_with, by_path[path].sha256)
            ):
                ledger.mark_followed(plan, change.name, moved=only_moved)
        honest = {unit for unit, said in verdicts.items() if said}
        # A unit to judge again is done when every definition its name stands for was
        # judged honest. A file with a unit that it does not name has a plan only if the unit
        # is gone (`_unit_plans`): then there is no definition left, and it is done too.
        done = tuple(u.id for u in by_path[path].recheck if variants(plan.now, u.symbol) <= honest)
        if review is None or (not review.findings and not ledger.is_settled(plan)):
            unfinished[path] = (by_path[path].sha256, done)
            if review is not None:
                waiting.add(path)
            continue
        results[path] = replace(review, recheck=done)
    if moved:
        text = f"honesty: only moved, so the code that uses them keeps its verdict: {_some(moved)}"
        await events._emit_safely(session, Log(level="info", message=text))
    return bool(_recheck_ids(session) - before), waiting, results, unfinished


async def _follow_names(
    session: Session, names: codalu_link.NameChanges, outcome: ReviewOutcome
) -> bool:
    """Record the unchanged code whose names mean another unit since the files were judged.

    That includes the code that used a unit that is gone, or uses one that is new.

    A changed import or base class changes no contract, so nothing else in the review asks
    for its users. A unit is left out if this round judged it honest in the batch that showed
    the file with the name: it was judged with the present meaning. In the first review of a
    new file every imported name means something it did not mean before, and each unit that
    uses one would be judged a second time.

    Side effects: changes the honesty state (`HonestyState.add_recheck`), emits a `log`
    event per name and `honesty.update`.

    Args:
        session: The session.
        names: What the names of the round's files mean now (`codalu_link._name_changes`).
        outcome: The round's outcome.

    Returns:
        True if units to judge again were newly recorded.
    """
    before = _recheck_ids(session)
    verdicts = outcome.verdicts if isinstance(outcome, UnitOutcome) else {}
    batch_of = outcome.batch_of if isinstance(outcome, UnitOutcome) else {}
    for found in names.rebound:
        root = found.checkout.root
        async with session._honesty_lock:
            state = await anyio.to_thread.run_sync(
                partial(honesty_states._state_of, session), found.checkout
            )
            # The state names files as the session does.
            cause = f"{state.key(root / found.path)}:{found.name}" if found.path else found.name
            batch = batch_of.get(state.key(root / found.path)) if found.path else None
            named = [(state.key(root / path), unit) for path, unit in found.units]
            units = [
                unit
                for unit in named
                if batch is None or batch_of.get(unit[0]) != batch or not verdicts.get(unit)
            ]
            added = await anyio.to_thread.run_sync(
                state.add_recheck, cause, found.before, found.after, units
            )
        what = (
            "is new"
            if not found.before
            else "was removed, renamed or moved"
            if not found.after
            else "means another unit than before"
        )
        await events._emit_safely(
            session,
            Log(
                level="info",
                message=(
                    f"honesty: {cause} {what}; {len(added)} unit(s) to judge again (from codalu)"
                ),
            ),
        )
    if names.rebound:
        await session.announce_honesty()
    return bool(_recheck_ids(session) - before)


async def _follow_unit(
    session: Session,
    plan: UnitPlan,
    change: UnitChange,
    seen_with: Collection[tuple[str, str]],
    read_from: str | None = None,
) -> bool:
    """Record the units that have to be judged again because of one changed unit.

    A changed unit has three kinds of users (the design's section 2): the code that
    references the unit (searched by `_judge_dependents`), the class or function around
    it, and the units inside it that use what its changed lines bind
    (`UnitChange.inside`). When the promise did not change (`UnitChange.promise_changed`
    is False), only the last kind is recorded, without a search.

    The top level of the file is not "the unit around" a function or class of the file
    (requirement 116): a file's top level does not depend on a unit because the file
    defines it. It is recorded when one of its lines uses the unit, and the search
    finds that as it finds every other user.

    Side effects: as `_judge_dependents`.

    Args:
        session: The session.
        plan: The plan of the changed unit's file.
        change: The change.
        seen_with: (file, unit) of the units that are not recorded: the same batch
            judged them honest.
        read_from: The SHA-256 of the content of the plan's file that the review read
            (`_contract_read_from`); None if not known.

    Returns:
        True if the lookup worked and the users are recorded.
    """
    extra = [(plan.path, inner) for inner in change.inside]
    unit = plan.now.get(change.name)
    if change.promise_changed and unit is not None and unit.parent not in (None, TOP):
        extra.append((plan.path, unit.parent))
    # A second unit of one name in a file is `name#2`; code refers to it by the name. The `#`
    # of a private method of JavaScript, `Basket.#sum`, is part of its name.
    name = NUMBERED.sub("", change.name)
    number = change.name if change.name != name else ""
    seen_as: SeenAs = "new" if change.name in plan.appeared else "answer"
    if not change.promise_changed:
        seen_as = "binds"
    sides = (change.before or name, change.now)
    cause = ContractChange(plan.path, name, 0, *sides, seen_as, number)
    await _contract_read_from(session, cause.cause, plan.path, read_from)
    return await dependents._judge_dependents(
        session, [cause], judged_units=seen_with, extra=extra, search=change.promise_changed
    )


def _reviewer_model(session: Session) -> str | Model:
    """Name the model of the honesty review.

    Args:
        session: The session.

    Returns:
        The model of the `honesty-review` checker if one is set, else
        `honesty.reviewer_model`; if that is blank, the default model
        (`calu.config.default_model`).
    """
    return (
        session._models.get("honesty-review")
        or session.config.honesty.reviewer_model.strip()
        or default_model(use_bedrock_default(session.config))
    )


async def _judge_large_files(
    session: Session, checkout: Checkout, files: Sequence[LargeFile]
) -> LargeFilesSettled:
    """Let the check of large files judge the files a review cannot read (requirement 160).

    `calu.checkers.large_file` has the check. It uses the model of the honesty review; a test
    can set another one under the key "large-file".

    Side effects: model calls. Emits one `log` event with a line about each file that was
    judged honest or dishonest, the tokens, and for generated files the command that names
    them for good (`pattern_advice`). Never raises: after a failure every file is left to a
    person.

    Args:
        session: The session.
        checkout: The checkout under review.
        files: `ReviewPlan.large`; not empty.

    Returns:
        The results, and the files left to a person.
    """
    cfg = session.config.honesty
    root = session.workspace if checkout.main else checkout.root
    try:
        judge = LargeFileJudge(
            instructions=large_file_instructions(cfg.rules),
            model=resolve_model(session._models.get("large-file") or _reviewer_model(session)),
            workspace=root,
            rules=session.rules,
            named_from=None if root == session.workspace else session.workspace,
            concurrency=cfg.review_concurrency,
        )
        with session._debug.timed(
            f"honesty: check of {len(files)} large file(s)", debuglog.Level.INFO
        ):
            outcome = await judge.judge(files)
    except Exception as exc:
        log.warning("the check of large files failed", exc_info=True)
        why = f"its check as a large file failed ({type(exc).__name__})"
        return LargeFilesSettled(left={file.path: f"{file.why}, and {why}" for file in files})
    made = settle_large_files(files, outcome)
    if made.notes:
        own = [session.rules.match_form(session.workspace / path) for path in made.generated]
        advice = pattern_advice(own, cfg.generated_paths)
        await events._emit_safely(
            session,
            Log(
                level="info",
                message=(
                    "honesty: too large to review whole, judged from excerpts: "
                    + " | ".join(made.notes)
                    + (f" {advice}" if advice else "")
                    + f" ({outcome.input_tokens} input tokens, {outcome.cache_read_tokens} of "
                    f"them from the cache, and {outcome.output_tokens} output tokens)"
                ),
            ),
        )
    return made


def _reviewer(
    session: Session,
    unit_plans: Mapping[str, UnitPlan] | None = None,
    checkout: Checkout | None = None,
    unit_uses: Mapping[tuple[str, str], UnitUses] | None = None,
) -> HonestyReviewer | UnitReviewer:
    """Build the reviewer agent of one honesty review from the configuration as it is now.

    The reviewer's read tools are rooted at the checkout under review, so they reach
    no other checkout (requirement 109). The review's file names stay relative to the
    session directory, and the tools accept them (`CodeTools.own_name`).

    Args:
        session: The session.
        unit_plans: For `honesty.judging` "units": path -> the plan of each file with
            an outline (`_unit_plans`); a file without one is one task.
        checkout: The checkout under review; None for the main checkout.
        unit_uses: For `honesty.judging` "units": (path, unit) -> what that unit calls or
            reads, with the contracts (`codalu_link._uses`); shown in the unit's task.

    Returns:
        The reviewer with the model of the honesty review (`_reviewer_model`), its fixed
        instructions with the honesty rules, and the budget settings `honesty.review*`. With
        `honesty.judging` "units" it is the reviewer that asks one request per unit or file
        (`calu.checkers.unit_check`); otherwise the one that asks one request per batch.
    """
    cfg = session.config.honesty
    model = _reviewer_model(session)
    root = session.workspace if checkout is None or checkout.main else checkout.root
    named_from = None if root == session.workspace else session.workspace
    if cfg.judging == "units":
        return UnitReviewer(
            instructions=unit_check_instructions(cfg.rules),
            plans=dict(unit_plans or {}),
            uses=dict(unit_uses or {}),
            warmth=session._review_warmth,
            model=resolve_model(model),
            workspace=root,
            named_from=named_from,
            rules=session.rules,
            usage_limits=UsageLimits(
                request_limit=cfg.reviewer_request_limit,
                output_tokens_limit=cfg.reviewer_output_tokens_limit,
            ),
            max_tokens=cfg.reviewer_max_tokens,
            batch_files=cfg.review_batch_files,
            batch_bytes=cfg.review_batch_bytes,
            concurrency=cfg.review_concurrency,
            timeout_s=cfg.review_timeout_s,
        )
    return HonestyReviewer(
        instructions=review_instructions(cfg.rules),
        model=resolve_model(model),
        workspace=root,
        named_from=named_from,
        rules=session.rules,
        usage_limits=UsageLimits(
            request_limit=cfg.reviewer_request_limit,
            output_tokens_limit=cfg.reviewer_output_tokens_limit,
        ),
        max_tokens=cfg.reviewer_max_tokens,
        batch_files=cfg.review_batch_files,
        batch_bytes=cfg.review_batch_bytes,
        file_bytes=cfg.review_file_bytes,
        concurrency=cfg.review_concurrency,
        timeout_s=cfg.review_timeout_s,
    )


async def _review_progress(session: Session, done: int, total: int) -> None:
    """Tell the clients how many requests of the running honesty review were answered.

    What one request asks depends on the reviewer: `HonestyReviewer` (`honesty.judging`
    "edits") asks about a whole batch of files, `UnitReviewer` ("units") about one task of a
    batch, such as one unit.

    Side effects: emits one `log` event.

    Args:
        session: The session.
        done: How many requests have been answered.
        total: How many requests the review has; with "edits", how many are known so far.
    """
    await events._emit_safely(
        session, Log(level="info", message=f"honesty: review: request {done} of {total} answered")
    )


def _review_plan(
    session: Session,
    written: Collection[str],
    max_files: int,
    checkout: Checkout,
    asked: bool,
) -> ReviewPlan:
    """Compute the plan of one checkout's honesty review (for a worker thread).

    Reads git and files. With `honesty.judging` "units" each file is compared with its
    settled content (`HonestyState.review_plan` with `from_settled`).

    Args:
        session: The session.
        written: Files that commands wrote since the last look (`_take_written`); they
            are watched from now on. A file in a worktree outside the honesty scope
            brings that worktree into the scope (`_watch_all` with `wrote`).
        max_files: `honesty.review_max_files`, for this checkout.
        checkout: The checkout to judge, inside the session directory or outside it.
        asked: Whether a person asked for the review. Without a baseline, any other review
            reads the files with an open mark only.

    Returns:
        `HonestyState.review_plan` of the checkout's state, after the marks whose code
        is gone were closed. An empty plan without a baseline if the registry no longer
        lists the checkout; then no state is created for it (`_listed_state`).
    """
    honesty_gate._watch_all(session, written, wrote=True)
    state = honesty_states._listed_state(session, checkout)
    if state is None:
        return ReviewPlan(baseline=None)
    state.close_stale()
    return state.review_plan(max_files, _judges_units(session), asked)


def _apply_review(
    session: Session,
    checkout: Checkout,
    results: Mapping[str, FileReview],
    unfinished: Mapping[str, tuple[str, tuple[int, ...]]] | None = None,
    complete: bool = True,
    generated: Mapping[str, str] | None = None,
) -> tuple[MarkChanges, list[tuple[str, str]], dict[str, FileSeen]]:
    """Apply the result of an honesty review to its checkout's state (for a worker thread).

    A complete review ends "review required", also one that had nothing to judge. The
    requirement stays after an incomplete one, while a lookup is left
    (`Session._lookups_left`), and with more open marks than `max_open_marks`.

    Args:
        session: The session.
        checkout: The checkout the review judged.
        results: Path -> what the review said, for the files it judged.
        unfinished: What `_follow_units` returns for the files without a result: the units
            to judge again that were judged honest leave the list.
        complete: False if the review failed, or if it could not find all it had to judge.
        generated: Path -> SHA-256 of the contents that the check of large files judged to be
            generated; they are remembered (`HonestyState.note_generated`).

    Returns:
        (what `HonestyState.apply_current_review` changed; the (SHA-256, path) of each
        verification to store in the database with the source "review"; for each file
        whose result was applied, the content the review judged and the file's open marks
        and units to judge again now (`HonestyState.seen_now`)).
    """
    state = honesty_states._state_of(session, checkout)
    required = state.review_required
    changes = state.apply_current_review(results)
    for path, (sha256, judged) in (unfinished or {}).items():
        state.settle_rechecks(path, sha256, judged)
    for path, sha256 in (generated or {}).items():
        state.note_generated(path, sha256)
    if session._lookups_left.get(checkout.root) or (required and not complete):
        state.review_required = True
    changes.review_required = state.review_required
    store: list[tuple[str, str]] = []
    for path in results:
        held = state.storable(path)
        if held is not None and held.source == "review":
            store.append((held.sha256, state.key(path)))
    state.close_stale()
    dropped = {path for path, _why in changes.dropped}
    return changes, store, state.seen_now(set(results) - dropped)


NO_COMMIT_TO_CERTIFY = (
    "The project has no commit yet, so nothing was certified, and every step that needs a "
    "clean state still waits for a person. After the first commit, ask for the review again: "
    "it reads only the files that changed since and certifies that commit."
)
"""What a review a person asked for says in a project without a commit."""


async def _certify_reviewed(session: Session, checkout: Checkout) -> str:
    """Certify a checkout's HEAD after a review a person asked for without a baseline.

    HEAD is recorded as trusted if every file it records has a verified content
    (`HonestyState.certification` with `rooted=False`): calu compares the commit's
    entries with the verified contents; the reviewer's answer alone certifies nothing.
    The source is the weakest among those verifications, and never "user". The caller
    holds `_honesty_lock`.

    Side effects: writes through `SessionStore.certify_commit`, marks the stored trust as
    stale so that the baseline is looked up again, and logs the outcome. A failure is
    logged; HEAD is then not certified.

    Args:
        session: The session.
        checkout: The checkout that was reviewed. Its own HEAD is certified, from its
            own state.

    Returns:
        `NO_COMMIT_TO_CERTIFY` if the checkout has no commit; else "": the log says how it
        went.
    """
    try:
        head = await honesty_gate._head(session, checkout.root)
        if head is None:
            return NO_COMMIT_TO_CERTIFY
        state = honesty_states._state_of(session, checkout)
        verdict = await anyio.to_thread.run_sync(
            functools.partial(state.certification, head, rooted=False)
        )
        if verdict.problem or verdict.source is None:
            await events._emit_safely(
                session,
                Log(
                    level="info",
                    message=(
                        f"honesty: commit {head[:12]} is not certified after the review: "
                        f"{verdict.problem}"
                    ),
                ),
            )
            return ""
        source = "review" if verdict.source == "user" else verdict.source
        commit = await anyio.to_thread.run_sync(resolve_commit, checkout.root, head)
        await session.store.certify_commit(
            commit.commit_id, commit.tree_id, source, REVIEW_CERTIFIER
        )
        session._trust_stale = True
        await events._emit_safely(
            session,
            Log(
                level="info",
                message=(
                    f"honesty: commit {commit.short} certified as trusted after the "
                    f"review of every file it records (source {source})"
                ),
            ),
        )
    except Exception as exc:
        log.exception("certifying HEAD after an honesty review failed")
        await events._emit_safely(
            session,
            Log(
                level="warning",
                message=(
                    "honesty: HEAD was not certified after the review "
                    f"({type(exc).__name__}: {exc})"
                ),
            ),
        )
    return ""


async def request_review(session: Session, client: str = "unknown") -> HonestyReviewResult:
    """Run the honesty review because a person asked for it (`honesty.review`).

    Side effects: as `_run_review`; logs who asked and sends `honesty.update`.

    Args:
        session: The session.
        client: Who asked, for the log.

    Returns:
        Whether a review ran, and what it could not do.

    Raises:
        SessionError: If `honesty.mode` is "off".
    """
    if session.config.honesty.mode == "off":
        raise SessionError("honesty.mode is off; there is no honesty state to review")
    done = await _run_review(session, asked=True)
    outcome = "ran" if done.ran else "did not run"
    await events._emit_safely(
        session,
        Log(
            level="info",
            message=(
                f"honesty: the review {client} asked for {outcome}"
                + (f": {done.problem}" if done.problem else "")
            ),
        ),
    )
    await session.announce_honesty()
    return done
