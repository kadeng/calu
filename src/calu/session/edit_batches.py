"""The edits of one message to one file, decided by one check (requirement 115).

The functions take the session as their first argument. `decide` stands where the check
of a tool call asks the gate (`calu.session.tool_gate._checked`). The rules, the wait for
the message and the record kept for the later edits are in `calu.edit_batch`; its module
docstring has the picture.

    an Edit of a file             waits while the model writes further edits of that file
                                  directly after it, builds one MultiEdit of this edit
                                  and those, and asks the gate about that. An approval
                                  or a denial is kept for each later edit of the batch
    a later Edit of the batch     gets the kept decision if it fits (`Kept.fits`): no
                                  model is asked. If it does not fit, the edit is decided
                                  like any other call
    every other call              the gate decides, as before

An escalation is kept for no edit. The person decides about the first edit, and the
edits after it come to `decide` again, where they form a batch without the first.

When edits are checked together (`_batching`): `changes.edit_batch_wait_s` and
`changes.edit_batch_chars` above 0, `changes.check_edits` "before", `locking.enabled`
off, checkers on, and the honesty checker not asked before the write (`honesty.judging`
"units", or `honesty.mode` "off"). The honesty checker verifies a file at the content one
edit gives it, which one check of several edits cannot do. With one of the two settings
at 0, `decide` asks the gate about the step at once, as calu did before this module: no
wait, no message is looked at.
"""

from __future__ import annotations

import os
import time
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import anyio

from calu.checkers import CheckDecision, Decision, Step
from calu.checkers.policy import Route
from calu.edit_batch import (
    BATCH_TOOLS,
    Announced,
    Kept,
    combined_input,
    predicted,
    texts_size,
)
from calu.gate import Decided, PendingNarration
from calu.honesty import expected_edit, read_regular
from calu.session import review_runs
from calu.session.shared import log

if TYPE_CHECKING:
    from calu.session.core import Session

JUDGED_TOGETHER = (
    "This check judged the {size} edits of this message to {path} as one change, and its "
    "answer holds for all of them.\n\n{reason}"
)
"""The reason of a batch's first edit when the checkers did not simply approve."""

PASSED_TOGETHER = (
    "Checked with the edits before it: the {size} edits of one message to {path} were "
    "judged as one change, and this is edit {position} of them."
)
"""The reason of a later edit of an approved batch."""

REFUSED_TOGETHER = (
    "The {size} edits of this message to {path} were checked as one change and refused, "
    "this one with them. The reason was:\n\n{reason}"
)
"""The reason of a later edit of a refused batch."""


def _batching(session: Session, step: Step) -> bool:
    """Say whether an edit may be checked together with other edits of its message.

    Args:
        session: The session.
        step: The tool call.

    Returns:
        True for an Edit or MultiEdit call with an id and a file, under the settings the
        module docstring names.
    """
    cfg = session.config
    return (
        step.tool_name in BATCH_TOOLS
        and bool(step.tool_use_id)
        and bool(step.tool_input.get("file_path"))
        and cfg.changes.edit_batch_wait_s > 0
        and cfg.changes.edit_batch_chars > 0
        and cfg.changes.check_edits == "before"
        and not cfg.locking.enabled
        and not cfg.auto_escalate.unchecked
        and (cfg.honesty.mode == "off" or review_runs._judges_units(session))
    )


def _target(session: Session, cwd: str | None, file_path: object) -> str:
    """Name the file an edit tool's call writes, so that two names of one file are equal.

    Args:
        session: The session.
        cwd: The call's working directory; None for the session directory.
        file_path: The call's `file_path`.

    Returns:
        The path with links resolved; "" for a call without a `file_path`.
    """
    if not file_path:
        return ""
    return os.path.realpath(Path(cwd or session.workspace) / str(file_path))


async def decide(session: Session, step: Step, pending: PendingNarration | None) -> Decided:
    """Decide about a tool call; an edit, if possible, together with others of its message.

    Side effects: those of `StepGate.decide`, for one check of the batch or of the step.
    The first edit of a batch waits for the rest of the model's message first
    (`MessageWatch.rest`). Keeps the decision for the batch's later edits in
    `RunState.edit_batches` and takes the entry of the step. Writes lines to the debug
    log at level INFO.

    Args:
        session: The session.
        step: The tool call, with its checkout set.
        pending: Claude's thinking and text before the call, or None.

    Returns:
        The decision. For a later edit of a batch it has the source "batch" and no
        checker run. For the first edit of a batch it is the gate's decision about the
        combined change; a reason that is not a plain approval says that it is about all
        the edits. Never raises an `Exception`: a failure here leaves the step to the
        gate alone.
    """
    try:
        kept = session._run_state.edit_batches.pop(step.tool_use_id or "", None)
        if kept is not None:
            answer = await _from_kept(session, step, kept)
            if answer is not None:
                return answer
        batch = await _gather(session, step) if _batching(session, step) else None
    except Exception:
        log.exception("building a batch of edits failed; the edit is checked by itself")
        batch = None
    if batch is None:
        return await session.gate.decide(step, pending)
    calls, contents = batch
    path = str(step.tool_input["file_path"])
    together = step.model_copy(
        update={"tool_name": "MultiEdit", "tool_input": combined_input(path, calls)}
    )
    decided = await session.gate.decide(together, pending)
    verdict = decided.decision
    if verdict.decision.approves or verdict.decision is Decision.DENY:
        target = Path(_target(session, step.cwd, path))
        for position, (call, before) in enumerate(zip(calls, contents, strict=True), start=1):
            if position > 1:
                session._run_state.edit_batches[call.tool_use_id] = Kept.of(
                    position, len(calls), verdict, decided.rules, target, call.input, before
                )
    if verdict.decision is Decision.PASS:
        return decided
    framed = JUDGED_TOGETHER.format(size=len(calls), path=path, reason=verdict.reason)
    return replace(decided, decision=verdict.model_copy(update={"reason": framed}))


async def _gather(session: Session, step: Step) -> tuple[list[Announced], list[bytes]] | None:
    """Wait for the edits that join an edit, and predict the file before each of them.

    Side effects: waits while the model writes further edits of the file
    (`MessageWatch.rest`, `changes.edit_batch_wait_s` for each); reads the file; writes
    one line to the debug log at level INFO with the time waited and why the wait ended,
    also when no edit joined, so that the log shows what the wait costs single edits.

    Args:
        session: The session.
        step: An Edit or MultiEdit call for which `_batching` holds.

    Returns:
        (the batch's calls with the step's own first; the file's content before each of
        them). None if the runner knows no message with this call, no later call joins
        it, the file cannot be read, or the batch that can be predicted and fits the
        size limit is the step alone.
    """
    runner = session.runner
    if runner is None:
        return None
    target = _target(session, step.cwd, step.tool_input.get("file_path"))
    first = Announced(step.tool_use_id or "", step.tool_name, step.tool_input)
    limit = session.config.changes.edit_batch_chars

    def same_file(file_path: object) -> bool:
        """Say whether a call of the message writes the step's file.

        Args:
            file_path: The `file_path` of an edit tool's call.

        Returns:
            True if it names that file. The calls of one message have one working
            directory: nothing between two edits of a batch changes it.
        """
        return _target(session, step.cwd, file_path) == target

    started = time.monotonic()
    later, why = await runner.messages.rest(
        step.agent_id,
        first.tool_use_id,
        same_file,
        session.config.changes.edit_batch_wait_s,
        limit - texts_size(first),
    )
    waited = time.monotonic() - started
    where = step.tool_input["file_path"]
    if not later:
        session._debug.info(f"edit batch: no further edit of {where} joins this one: {why}", waited)
        return None
    before = await anyio.to_thread.run_sync(read_regular, Path(target))
    if before is None:
        return None
    calls, contents = predicted(before, [first, *later], limit, expected_edit)
    session._debug.info(
        f"edit batch: {len(calls)} of {1 + len(later)} edit(s) of {where} in a row are "
        f"checked as one change ({why})"
        + (
            ""
            if len(calls) > len(later)
            else "; the rest exceeds the size limit or cannot be predicted"
        ),
        waited,
    )
    return (calls, contents) if len(calls) > 1 else None


async def _from_kept(session: Session, step: Step, kept: Kept) -> Decided | None:
    """Answer a later edit of a batch from the batch's decision, if that decision fits.

    Side effects: reads the file; writes a line to the debug log at level INFO.

    Args:
        session: The session.
        step: The tool call whose entry `kept` was.
        kept: The entry.

    Returns:
        The decision with the source "batch"; None if the call is not the one the batch
        judged, the file does not hold what the batch expected at this point, or edits
        are no longer checked together. The caller then decides about the step alone.
    """
    target = Path(_target(session, step.cwd, step.tool_input.get("file_path")))
    present = await anyio.to_thread.run_sync(partial(read_regular, target))
    where = f"edit {kept.position} of {kept.size} to {step.tool_input.get('file_path')}"
    if (
        not _batching(session, step)
        or target != kept.path
        or not kept.fits(step.tool_input, present)
    ):
        session._debug.info(
            f"edit batch: {where}: the call or the file is not what the batch's check "
            "judged; it is checked by itself"
        )
        return None
    approved = kept.decision.decision.approves
    template = PASSED_TOGETHER if approved else REFUSED_TOGETHER
    reason = template.format(
        size=kept.size,
        path=step.tool_input.get("file_path"),
        position=kept.position,
        reason=kept.decision.reason,
    )
    session._debug.info(
        f"edit batch: {where}: {kept.decision.decision.value} with the batch, no model asked"
    )
    return Decided(
        route=Route.EDIT,
        decision=CheckDecision(
            decision=kept.decision.decision,
            reason=reason,
            step_summary=kept.decision.step_summary,
        ),
        source="batch",
        rules=kept.rules,
        borrowed=() if approved else (kept.decision.reason,),
    )
