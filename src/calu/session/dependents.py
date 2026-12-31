"""Changed contracts and the code that uses them.

The functions take the session as their first argument. They find the contract changes of
an edit or a command (`_edit_changes`, `_follow_command_changes`), look up the code
that uses a changed unit and record it as code to judge again (`_judge_dependents`).
`_expect_edit` is here too: the hash of the content an edit will produce.
"""

import hashlib
import os
import re
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import anyio

from calu.checkers import Checker, CheckOutcome, Step
from calu.checkouts import Checkout
from calu.config import default_model, use_bedrock_default
from calu.dependents import ContractChange, Dependents, find_dependents
from calu.harness.api import ToolKind
from calu.honesty import expected_edit, read_regular
from calu.models import resolve_model
from calu.protocol.messages import Log
from calu.refindex import SearchIndex
from calu.refindex.combined import CombinedIndex
from calu.refindex.judge import MatchJudge
from calu.session import codalu_link, events, honesty_states
from calu.session.shared import log
from calu.unit_texts import NUMBERED, TOP, TOP_LABEL, EditedUnits

if TYPE_CHECKING:
    from calu.session.core import Session


DEPENDENTS_FALLBACK = (
    "honesty: the search for the code that uses {cause} did not finish in time or failed "
    "({why}); every hit of the word search counts"
)
"""The log line when the model did not finish (`_judge_dependents`)."""


COMMAND_CONTRACT_CHANGES = 25
"""How many contract changes that no edit made (`dependents._follow_command_changes`) are followed
to the code that uses them before one honesty review. A command that rewrites many files (a
change of branch) would otherwise hold the review for minutes."""


COMMAND_CHANGES_CUT = (
    "honesty: {count} more definition(s) changed their signature or doc comment without an "
    "edit (the first: {first}); the code that uses them is not judged again, because only "
    "{limit} such changes are followed per review"
)
"""The log line when `COMMAND_CONTRACT_CHANGES` cut the list."""


async def _expect_edit(session: Session, step: Step, settle: bool = False) -> str | None:
    """Compute, before an edit is judged, the hash of the content it will produce.

    Side effects: takes the state of the edited file's checkout with `_state_for_path`.
    That brings a worktree outside the honesty scope into it. Its one caller, the check
    of a step (`_checked`), has entered that checkout into the scope before
    (`_enter_scope`).
    `HonestyState.expect_edit` notes the file's units to judge again at this moment.
    With `settle`, the content the file has now is first recorded as its settled content
    if it has none (`HonestyState.settle_before_edit`).

    Args:
        session: The session.
        step: The tool call.
        settle: True with per-unit judging (`review_runs._judges_units`), where the
            review after the write compares the file with its settled content.

    Returns:
        What `HonestyState.expect_edit` returns for an Edit, Write or MultiEdit call while
        `honesty.mode` is not "off"; None for every other call, and if the computation
        failed (the file is then unreviewed after the edit).
    """
    call = step.call
    if (
        session.config.honesty.mode == "off"
        or call.kind is not ToolKind.EDIT
        or call.change is None
        or not call.change.text_edit
        or not call.change.path
    ):
        return None
    path = Path(step.cwd or session.workspace) / call.change.path
    try:
        state = await anyio.to_thread.run_sync(
            partial(honesty_states._state_for_path, session), path
        )
        if settle:
            await anyio.to_thread.run_sync(state.settle_before_edit, path)
        return await anyio.to_thread.run_sync(state.expect_edit, path, call.change)
    except Exception:
        log.exception("predicting the content of an edit failed")
        return None


@dataclass(frozen=True)
class EditChanges:
    """What an edit will change in its file, read before the edit runs."""

    path: str = ""
    """The file as `_contract_key` names it."""
    before: str = ""
    """The file's text before the edit; "" for a new file."""
    after: str = ""
    """Its text after the edit. Both texts are "" when nothing could be read."""
    units: EditedUnits | None = None
    """What the edit does to the units of the file, as codalu names them. None if codalu
    does not read the file (`codalu_link._edited_units`)."""


async def _edit_changes(session: Session, step: Step) -> EditChanges:
    """Read, before an edit runs, what it will change in its file.

    calu knows no language. codalu names the units, and the checkers judge the change.

    Side effects: reads the file; those of `codalu_link._edited_units`.

    Args:
        session: The session.
        step: The tool call.

    Returns:
        For an Edit, Write or MultiEdit of a file inside the session directory or in a
        worktree outside it: the file's text before and after the edit, and its units.
        Empty for every other call, and if the file cannot be read, the edit cannot be
        predicted, or the computation fails. The caller asks only with `honesty.judging`
        "edits", where the honesty checker judges the edit before its write. With "units"
        the review judges the edit after its write (`review_runs._follow_units`).
    """
    call = step.call
    if (
        call.kind is not ToolKind.EDIT
        or call.change is None
        or not call.change.text_edit
        or not call.change.path
    ):
        return EditChanges()
    change = call.change
    path = (Path(step.cwd or session.workspace) / change.path).resolve()

    def texts() -> EditChanges:
        """Read the file and compute what the edit will write.

        Returns:
            The two texts, without the units; empty as described above.
        """
        relative = _contract_key(session, path)
        if relative is None:
            return EditChanges()
        was = read_regular(path) if path.exists() else b""
        if was is None:
            return EditChanges()
        written = expected_edit(change, was or None)
        if written is None:
            return EditChanges()
        return EditChanges(
            relative,
            was.decode("utf-8", errors="replace"),
            written.decode("utf-8", errors="replace"),
        )

    try:
        edit = await anyio.to_thread.run_sync(texts)
        if edit.before == edit.after:
            return edit
        units = await codalu_link._edited_units(session, edit.path, edit.before, edit.after)
        return replace(edit, units=units)
    except Exception:
        log.exception("reading what an edit changes failed")
        return EditChanges()


def _changed_promises(path: str, units: EditedUnits | None) -> list[ContractChange]:
    """List the units of an edit whose signature or documentation changes, or that go.

    calu compares the two texts codalu gives for each unit and does not look into them. The
    code that uses such a unit relied on the text before.

    Args:
        path: The file, as `_contract_key` names it.
        units: What the edit does to the units; None if that is not known.

    Returns:
        One change per unit, named without the number of a second definition, which is in
        `ContractChange.numbered`: first the changed ones, then the removed ones with line 0
        and an empty contract now. A removed unit is not listed if a changed one has its
        name, and neither is a unit inside a removed one.
    """
    if units is None:
        return []
    found: list[ContractChange] = []
    for unit in units.touched:
        name = NUMBERED.sub("", unit.name)
        if name and not unit.keeps_promise:
            sides = (unit.before.promise, unit.now.promise)
            number = unit.name if unit.name != name else ""
            line = unit.now.first_line
            found.append(ContractChange(path, name, line, *sides, numbered=number))
    names = {change.qualname for change in found}
    for gone in units.removed:
        name = NUMBERED.sub("", gone.name)
        if name not in names:
            names.add(name)
            found.append(ContractChange(path, name, 0, gone.signature or name, ""))
    return found


def _touched_name(said: str, units: EditedUnits) -> str | None:
    """Find the unit of an edit that a checker names.

    Args:
        said: The name as the checker wrote it.
        units: What the edit does to the units.

    Returns:
        The unit's name in `units.touched`: the same name, or the only one that ends in it.
        `TOP` for `TOP_LABEL`. None if the edit touches no such unit.
    """
    names = [unit.name for unit in units.touched]
    wanted = said.strip().removesuffix("()")
    if wanted == TOP_LABEL:
        return TOP if TOP in names else None
    if wanted in names:
        return wanted
    ending = [name for name in names if wanted and name.endswith(f".{wanted}")]
    return ending[0] if len(ending) == 1 else None


def _named_contracts(
    session: Session, edit: EditChanges, runs: Sequence[tuple[Checker, CheckOutcome]]
) -> list[ContractChange]:
    """Take the contract changes that the honesty checker of an edit named.

    A changed signature or documentation shows in the texts (`_changed_promises`). What only
    the checker sees is a unit that now does something else for its users while both stay
    the same. For a file codalu does not read, the checker names every changed contract, so
    that the mechanism does not depend on a language (the owner, requirement 58).

    Args:
        session: The session.
        edit: What the edit changes.
        runs: The checkers that judged the edit, each with its answer.

    Returns:
        One change per named unit, line 0, with the contract before and now as the checker
        wrote them, each stripped of surrounding whitespace; an empty contract before is
        replaced by the unit's name, or by `TOP_LABEL` for the top level. `TOP_LABEL` names
        the file's top level (`TOP`). If the units of the edit are known, a name that is
        none of them is left out, and a contract now that is empty or equal to the one
        before becomes "<before> (what it does changed)", because the unit still exists.
        [] with `honesty.mode` or `honesty.dependents` off and for a file outside the
        session directory and outside every worktree.
    """
    cfg = session.config.honesty
    if cfg.mode == "off" or not cfg.dependents or not edit.path:
        return []
    found: dict[str, ContractChange] = {}
    for checker, run in runs:
        if not checker.judges_honesty:
            continue
        for note in run.decision.contract_changed:
            if edit.units is None and note.symbol.strip() == TOP_LABEL:
                name = TOP
            elif edit.units is None:
                # `Parser::parse` and `parser.parse` name the unit `parse` of `Parser`.
                name = ".".join(re.findall(r"[A-Za-z_$][\w$]*", note.symbol))
                if not name:
                    continue
            else:
                touched = _touched_name(note.symbol, edit.units)
                if touched is None:
                    continue
                name = NUMBERED.sub("", touched)
            before = note.before.strip() or name or TOP_LABEL
            after = note.after.strip()
            if edit.units is not None and after in ("", before):
                # The unit is still there: an empty contract would say that it is gone, and
                # an equal one that nothing changed.
                after = f"{before} (what it does changed)"
            found.setdefault(name, ContractChange(edit.path, name, 0, before, after, "answer"))
    return list(found.values())


@dataclass(frozen=True)
class ContractAnswers:
    """What is known about the contracts of the units an edit touches."""

    followed: list[ContractChange]
    """The changed contracts, whose users have to be judged again."""
    same: list[ContractChange]
    """The units whose signature or documentation changed while the checker calls their
    contract unchanged."""


def _contract_answers(
    session: Session, edit: EditChanges, runs: Sequence[tuple[Checker, CheckOutcome]]
) -> ContractAnswers:
    """Sort the units an edit touches by what is known about their contracts.

        signature or documentation   the checker says     the unit is
        changed or gone              unchanged            the same (not for a gone unit, and
                                                          not for one with an open mark)
        changed or gone              anything else        followed
        the same                     changed              followed

    A unit the checker names as changed and as unchanged counts as changed. The checker
    compares with the file as it was before this edit. If the unit was dishonest there, its
    users were judged against an earlier contract, which the checker does not see: a leak
    that an edit adds and the next one admits is "unchanged" for the second edit. Only
    `honesty.judging` "edits" asks: with "units" the review judges an edit after its write.

    Args:
        session: The session.
        edit: What the edit changes.
        runs: The checkers that judged the edit, each with its answer; empty if the edit
            was not checked.

    Returns:
        The answers. Without the units of the edit (`EditChanges.units`) only what the
        checker named. Nothing is followed with `honesty.mode` or `honesty.dependents` off.
    """
    cfg = session.config.honesty
    named = _named_contracts(session, edit, runs)
    called = {change.qualname for change in named}
    said = {
        mark.symbol
        for checker, run in runs
        if checker.judges_honesty
        for mark in run.decision.contract_unchanged
    }
    if edit.units is None:
        return ContractAnswers(named, [])
    names = (_touched_name(symbol, edit.units) for symbol in said)
    kept = {NUMBERED.sub("", name) for name in names if name is not None} - called
    state = honesty_states._known_state(session, edit.path) if kept else None
    if state is not None:
        # A mark without a unit is about the whole file.
        marked = {mark.symbol for mark in state.open_marks if mark.path == edit.path}
        kept = set[str]() if "" in marked else kept - marked
    follows = cfg.mode != "off" and cfg.dependents
    changed = _changed_promises(edit.path, edit.units) if follows else []
    same = [change for change in changed if change.qualname in kept and change.after]
    followed = [change for change in changed if change not in same]
    worded = {change.qualname for change in followed}
    followed += [change for change in named if change.qualname not in worded]
    return ContractAnswers(followed, same)


async def _follow_command_changes(session: Session, checkouts: Sequence[Checkout] | None) -> None:
    """Record the code to judge again for contract changes that no checked edit made.

    An edit's contract changes are found at the gate (`_edit_changes`). A file can
    also change without an edit: a command rewrites it (`sed`, a formatter, `git
    checkout`), or an edit could not be predicted. Such a file is unreviewed. Before an
    honesty review plans its work, this compares the units of each unreviewed file with the
    ones of the text it had when it was last verified, else of the baseline's
    (`HonestyState.earlier_text`, `codalu_link._edited_units`). It records the
    users of every unit whose signature or documentation changed, as `_judge_dependents`
    does for an edit. The same review then judges them. A file codalu does not read is not
    followed.

    A file is compared once per content, and again with the same content after another one
    was verified for it or the baseline moved: the code that uses its units may have been
    judged against that one since. At most `COMMAND_CONTRACT_CHANGES` changes are
    followed per call; the rest is named in a warning and not followed. The comparison
    has no time limit. The search for users that follows it takes at most
    `honesty.dependents_timeout_s`; after that the word search alone is asked.
    Does nothing with `honesty.mode` off or `honesty.dependents` off. A file that has
    no earlier text (a new file) has no users to find. Does nothing either with
    `honesty.judging` "units". There the review's model says which contracts changed
    (`_follow_unit_contracts`).

    A checkout that the registry no longer lists is skipped; it gets no state.

    Side effects: reads git and the unreviewed files; as `_judge_dependents`. Never
    raises: a failure is logged, and an honesty review is then required.

    Args:
        session: The session.
        checkouts: The checkouts the review judges; None for the honesty scope
            (`_used_checkouts`).
    """
    cfg = session.config.honesty
    if cfg.mode == "off" or not cfg.dependents or cfg.judging == "units":
        return

    def texts() -> list[tuple[str, str, str]]:
        """Read the unreviewed files that were not compared yet with their earlier text.

        Side effects: notes in `Session._followed` what each file is compared as.

        Returns:
            (path, text last verified or else the baseline's, text now) of each. A path is
            relative to the session directory, or absolute for a file of a worktree outside
            it (`HonestyState.key`). A checkout that the registry no longer lists is skipped
            and gets no state.
        """
        found: list[tuple[str, str, str]] = []
        root = session.workspace.resolve()
        chosen = honesty_states._used_checkouts(session) if checkouts is None else checkouts
        for checkout in dict.fromkeys(chosen):
            state = honesty_states._listed_state(session, checkout)
            if state is None:
                continue
            unreviewed = state.snapshot().unreviewed
            if unreviewed.everything:
                continue
            commit = state.baseline.commit_id if state.baseline else ""
            for key in unreviewed.paths:
                target = state.workspace / key
                now = (read_regular(target) if target.exists() else b"") or b""
                seen = (str(state.workspace), key)
                digest = hashlib.sha256(now).hexdigest()
                verified = state.verified.get(key)
                last = session._followed.get(seen)
                # The record itself is compared: the same content verified a second time is a
                # new record, and something else was in the file in between.
                if last and last[:2] == (digest, commit) and last[2] is verified:
                    continue
                session._followed[seen] = (digest, commit, verified)
                before = state.earlier_text(key)
                if before is None:
                    continue
                try:
                    relative = target.resolve().relative_to(root).as_posix()
                except ValueError:
                    relative = key  # a file outside the session directory
                found.append((relative, before, now.decode("utf-8", errors="replace")))
        return found

    try:
        async with session._honesty_lock:
            compared = await anyio.to_thread.run_sync(texts)
        changes: list[ContractChange] = []
        for path, before, now in compared:
            units = await codalu_link._edited_units(session, path, before, now)
            changes += _changed_promises(path, units)
        if len(changes) > COMMAND_CONTRACT_CHANGES:
            left = changes[COMMAND_CONTRACT_CHANGES:]
            await events._emit_safely(
                session,
                Log(
                    level="warning",
                    message=COMMAND_CHANGES_CUT.format(
                        count=len(left), first=left[0].cause, limit=COMMAND_CONTRACT_CHANGES
                    ),
                ),
            )
            changes = changes[:COMMAND_CONTRACT_CHANGES]
        if changes:
            await _judge_dependents(
                session,
                changes,
                deadline=anyio.current_time() + cfg.dependents_timeout_s,
                keep_failed=True,
            )
    except Exception:
        log.exception("following the contract changes of commands failed")
        # The next review compares every file again.
        session._followed.clear()
        for checkout in honesty_states._used_checkouts(session) if checkouts is None else checkouts:
            session._states.get(checkout.root, session.honesty).review_required = True


def _contract_key(session: Session, path: Path) -> str | None:
    """Name an edited file for its contract changes, as the honesty state names it.

    For a worker thread: asks the registry for the file's checkout.

    Args:
        session: The session.
        path: The file, absolute and resolved.

    Returns:
        The path relative to the session directory. For a file of a worktree outside
        that directory, its absolute path (`HonestyState.key`); `_judge_dependents`
        finds the worktree from it. None for a file outside the session directory and
        outside every such worktree.
    """
    try:
        return path.relative_to(session.workspace.resolve()).as_posix()
    except ValueError:
        pass
    checkout = session.checkouts.of(path)
    return path.as_posix() if checkout is not None and checkout.outside else None


def _checkout_path(session: Session, path: str | Path) -> tuple[Checkout, str]:
    """Say which checkout a file belongs to, and name the file inside it.

    A reference index works in one checkout and names files relative to its root
    (requirement 109, rule 4). The session names files relative to the session
    directory.

    Args:
        session: The session.
        path: Absolute, or relative to the session directory.

    Returns:
        (the file's checkout, the file relative to that checkout's root). For a file of
        no checkout, and for a file of the repository above the session directory: the
        main checkout and `path` as it was given.
    """
    checkout = session.checkouts.of(path)
    if checkout is not None:
        written = Path(os.path.normpath(session.workspace / path))
        for target in (written, Path(os.path.realpath(written.parent)) / written.name):
            try:
                return checkout, target.relative_to(checkout.root).as_posix()
            except ValueError:
                continue
    return session.checkouts.main, str(path)


def _nested(session: Session, checkout: Checkout) -> list[str]:
    """Name the other checkouts that lie inside a checkout's directory.

    Their files are not the checkout's: neither the word search nor codalu reads them.

    Args:
        session: The session.
        checkout: A checkout of the registry.

    Returns:
        The root of each worktree below the checkout's root, relative to that root.
    """
    root = checkout.root
    return [
        other.root.relative_to(root).as_posix()
        for other in session.checkouts.others
        if other.root != root and root in other.root.parents
    ]


def _search_index(session: Session, checkout: Checkout) -> SearchIndex:
    """Build the word search of one checkout.

    Args:
        session: The session.
        checkout: A checkout of the registry.

    Returns:
        A search of the checkout's own files. It reads nothing of a worktree nested in
        the checkout. If the checkout has an honesty state, it also reads no file the
        honesty checks leave out (`HonestyState.left_out`), which it asks once per file.
        For a file of git's list, git is not asked whether it ignores the file
        (`listed`). Only a file of the walk, when git could not list the files, costs a git call.
    """
    root = checkout.root
    nested = _nested(session, checkout)
    state = session._states.get(root)
    if state is None:
        return SearchIndex(root, nested=nested)
    answers: dict[str, bool] = {}

    def left_out(name: str, listed: bool) -> bool:
        """Say whether the honesty checks leave a file of the checkout out.

        Args:
            name: The file, relative to the checkout's root.
            listed: True if the file comes from git's list of files git does not ignore.

        Returns:
            What the checkout's honesty state says about it.
        """
        if name not in answers:
            answers[name] = state.left_out(state.key(root / name), listed)
        return answers[name]

    return SearchIndex(root, nested=nested, left_out=left_out)


def _dependents_index(session: Session, checkout: Checkout) -> CombinedIndex:
    """Build the reference index that finds the code using a changed unit.

    The index is the checkout's own (requirement 109, rule 4). Its word search reads
    the checkout's files (`_search_index`). Its reference judge reads the checkout's
    files; it is used if `honesty.dependents_judge` is on. The judge's model is the test
    model named "reference-judge" if the session was given one, else
    `honesty.reviewer_model`, else the default model. The judge's answers are kept in
    memory for the session, for all checkouts together.

    Args:
        session: The session.
        checkout: The checkout of the changed unit.

    Returns:
        The combined index (`calu.refindex.combined`), which names files relative to
        the checkout's root.
    """
    cfg = session.config.honesty
    judge = None
    if cfg.dependents_judge:
        model = (
            session._models.get("reference-judge")
            or cfg.reviewer_model.strip()
            or default_model(use_bedrock_default(session.config))
        )
        if session._judge is None:
            session._judge = MatchJudge(session.workspace, resolve_model(model))
        else:
            session._judge.model = resolve_model(model)
        judge = session._judge
        if judge.root != checkout.root:
            judge = MatchJudge(checkout.root, judge.model, cache=judge.cache)
    return CombinedIndex(_search_index(session, checkout), judge)


async def _judge_dependents(
    session: Session,
    changes: Sequence[ContractChange],
    deadline: float | None = None,
    judged: Collection[str] = (),
    *,
    judged_units: Collection[tuple[str, str]] = (),
    extra: Sequence[tuple[str, str]] = (),
    search: bool = True,
    keep_failed: bool = False,
) -> bool:
    """Record the code that uses each changed unit as to judge again.

    The users of a unit are looked for in the unit's own checkout and nowhere else
    (requirement 109, rule 4): the main checkout, a worktree inside the session
    directory or one outside it. Each git worktree has its own copy of every file. So
    code in the main checkout uses the main checkout's unit, not the one a subagent
    changed in its worktree.

    For each change: the combined index of the checkout (`_dependents_index`) finds the
    places that use the unit, within `honesty.dependents_timeout_s`, and not beyond
    `deadline` if one is given. If that runs out or fails, the checkout's word search
    alone is asked, and every hit counts. The units around the places are recorded in
    the checkout's honesty state (`HonestyState.add_recheck`), except those in a file
    of `judged`.

    Side effects: reads the project's files, may ask codalu and make model calls,
    changes the honesty state, emits `log` events and `honesty.update`. Notes each
    recorded change in the session's unit ledger (`UnitLedger.note_change`) for later
    contract questions, and drops the kept failed lookup of the same unit. The caller
    waits meanwhile: the agent too, unless a background review calls this. Never raises: a
    failure is logged, the other changes are still looked up, and an honesty review of the
    checkout concerned is then required, so that its state is not cleaner than it is. For each
    change the debug log gets a line at level INFO: how many units were found, how many of
    them were recorded to judge again, the first of those by name, and the time of the
    lookup.

    With `honesty.codalu.mode` "enforce", codalu's answer decides which units use a changed
    function, method or class (`codalu_link._enforced`), within the same time. The index
    described above is asked only where codalu does not decide: for a file's top level,
    for a unit or a checkout codalu has no answer for, and after a failure.

    With codalu in use, the unit around a hit in a file calu does not parse comes from
    codalu's outline (`codalu_link._around`); the search that runs after a failure or a
    timeout does not ask it.

    Args:
        session: The session.
        changes: The units whose contract changed: their signature or documentation, or
            what they do for their users as a checker or reviewer named it. New and removed
            units and a file's top level (`TOP`) can be among them. With `search` False
            also a unit that keeps its contract while names its changed lines bind are
            used by the units in `extra`.
        deadline: The time (`anyio.current_time`) after which neither codalu nor a
            model is asked any more, for all changes together; None for no such limit.
        judged: Files, relative to the session directory, whose units are not recorded:
            the same review judged them honest with the changed units in its context.
        judged_units: (file, unit) of single units that are not recorded, for the
            same reason.
        extra: (file, unit) of units to record for every change besides the ones the
            index finds: the unit around the changed one, and the units inside it
            that use what its changed lines bind (`calu.unit_ledger.UnitChange`).
        search: False records `extra` alone and asks no index.
        keep_failed: True keeps a change whose lookup failed (`Session._lookups_left`), so
            that the next review looks again (`_retry_lookups`). A review that gets False
            back holds the changed file back itself and asks again.

    Returns:
        True if the users of every change were looked up and recorded; False after a
        failure, when an honesty review is required.
    """
    cfg = session.config.honesty
    failed: list[tuple[ContractChange, Exception]] = []
    for change in changes:
        try:
            checkout, local = _checkout_path(session, change.path)
            root = checkout.root
            # The index names files relative to the checkout's root.
            inside = replace(change, path=local)
            limit = cfg.dependents_timeout_s
            if deadline is not None:
                limit = min(limit, deadline - anyio.current_time())
            looked_up = time.monotonic()
            # In enforce mode codalu decides; None means it does not decide this change.
            enforced = None
            if search:
                enforced = await codalu_link._enforced(session, checkout, inside, limit)
            if not search:
                found = Dependents(units=())
            elif enforced is not None:
                found = enforced
            else:
                index = _dependents_index(session, checkout)
                # The unit around a hit in a file calu does not parse comes from
                # codalu's outline; without codalu such a file counts whole.
                around = await codalu_link._around(session, checkout)
                if deadline is not None:
                    # codalu may have used some of the time.
                    limit = min(limit, deadline - anyio.current_time())
                try:
                    # No time left: `fail_after` with a tiny limit times out at the
                    # first wait of the search.
                    with anyio.fail_after(max(limit, 0.001)):
                        found = await find_dependents(index, root, inside, around)
                except Exception as exc:
                    why = "timeout" if isinstance(exc, TimeoutError) else type(exc).__name__
                    await events._emit_safely(
                        session,
                        Log(
                            level="warning",
                            message=DEPENDENTS_FALLBACK.format(cause=change.cause, why=why),
                        ),
                    )
                    # Without `around`: this search has no time limit, so it asks nobody
                    # who could keep it waiting. A file calu cannot parse counts whole.
                    found = await find_dependents(_search_index(session, checkout), root, inside)
            async with session._honesty_lock:
                state = await anyio.to_thread.run_sync(
                    partial(honesty_states._state_for_path, session),
                    session.workspace / change.path,
                )
                # The state names files as the session does.
                named = [(state.key(root / path), symbol) for path, symbol in found.units]
                units = [
                    unit
                    for unit in dict.fromkeys([*named, *extra])
                    if unit[0] not in judged and unit not in judged_units
                ]
                added = await anyio.to_thread.run_sync(
                    state.add_recheck, change.cause, change.before, change.after, units
                )
            # The name alone stands for the contract of a unit that did not exist before.
            was = "" if change.before == change.qualname else change.before
            session._unit_ledger.note_change(change.cause, was, change.after)
            message = f"honesty: {change.cause} {change.what}; {len(added)} unit(s) to judge again"
            if found.problem:
                message += f" ({found.problem})"
            session._lookups_left.get(root, {}).pop(change.cause, None)
            await events._emit_safely(session, Log(level="info", message=message))
            first = ", ".join(f"{unit.path}:{unit.symbol}" for unit in added[:8])
            session._debug.info(
                f"honesty: users of {change.cause}: {len(found.units)} unit(s) found, "
                f"{len(units)} of them not judged with the change already, {len(added)} "
                "recorded to judge again"
                + (f": {first}" if added else "")
                + (f" and {len(added) - 8} more" if len(added) > 8 else ""),
                time.monotonic() - looked_up,
            )
        except Exception as exc:
            log.exception("finding the code that uses %s failed", change.cause)
            failed.append((change, exc))
    for change, exc in failed:
        checkout, _local = _checkout_path(session, change.path)
        if keep_failed:
            left = session._lookups_left.setdefault(checkout.root, {})
            older = left.get(change.cause)
            # The users were judged against the contract before the first change.
            left[change.cause] = replace(change, before=older.before) if older else change
        # After the entry above: a review that ends now looks for it (`_apply_review`).
        session._states.get(checkout.root, session.honesty).review_required = True
        await events._emit_safely(
            session,
            Log(
                level="warning",
                message=(
                    f"honesty: the code that uses {change.cause} could not be found "
                    f"({type(exc).__name__}: {exc}); an honesty review is required"
                ),
            ),
        )
    await session.announce_honesty()
    return not failed


async def _retry_lookups(session: Session, checkout: Checkout) -> str:
    """Look up the users of the changed units whose lookup failed before, for a review.

    A review judges the units that are recorded as to judge again. The users of these
    changes are not recorded yet, so without this the review would find nothing to do and
    the checkout would count as clean.

    Side effects: those of `_judge_dependents`; a change that fails again is kept.

    Args:
        session: The session.
        checkout: The checkout the review judges.

    Returns:
        "" if no lookup is left; else a sentence that names the first unit whose users
        could not be found.
    """
    left = list(session._lookups_left.get(checkout.root, {}).values())
    if left:
        await _judge_dependents(session, left, keep_failed=True)
    still = list(session._lookups_left.get(checkout.root, {}))
    if not still:
        return ""
    more = f" and {len(still) - 1} more" if len(still) > 1 else ""
    return (
        f"The code that uses {still[0]}{more} could not be found, so calu can't tell what "
        "has to be judged again."
    )
