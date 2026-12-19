"""Changed contracts and the code that uses them.

The functions take the session as their first argument. They find the contract changes of
an edit or a command (`_contract_changes`, `_follow_command_changes`), look up the code
that uses a changed unit and record it as code to judge again (`_judge_dependents`).
`_expect_edit` is here too: the hash of the content an edit will produce.
"""

import hashlib
import os
import re
import time
from collections.abc import Collection, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import anyio

from calu.checkers import Checker, CheckOutcome, Step
from calu.checkers.policy import EDIT_TOOLS
from calu.checkouts import Checkout
from calu.config import default_model
from calu.dependents import ContractChange, Dependents, contract_changes, find_dependents, parses
from calu.honesty import expected_edit, read_regular
from calu.models import resolve_model
from calu.protocol.messages import Log
from calu.refindex import SearchIndex
from calu.refindex.combined import CombinedIndex
from calu.refindex.judge import MatchJudge
from calu.session import codalu_link, events, honesty_states
from calu.session.shared import log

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
    raw = step.tool_input.get("file_path")
    if session.config.honesty.mode == "off" or step.tool_name not in EDIT_TOOLS or not raw:
        return None
    path = Path(step.cwd or session.workspace) / str(raw)
    try:
        state = await anyio.to_thread.run_sync(
            partial(honesty_states._state_for_path, session), path
        )
        if settle:
            await anyio.to_thread.run_sync(state.settle_before_edit, path)
        return await anyio.to_thread.run_sync(
            state.expect_edit, path, step.tool_name, step.tool_input
        )
    except Exception:
        log.exception("predicting the content of an edit failed")
        return None


async def _contract_changes(session: Session, step: Step) -> list[ContractChange]:
    """Find, before an edit runs, the definitions whose signature or doc comment it changes.

    Args:
        session: The session.
        step: The tool call.

    Returns:
        The changes (`calu.dependents.contract_changes`) for an Edit, Write or MultiEdit of
        a Python file inside the session directory or in a worktree outside it (the path
        as `_contract_key` names it), while `honesty.mode` is not "off" and
        `honesty.dependents` is on. [] for every other call, and if the file cannot be
        read, the edit cannot be predicted, or the computation fails. The caller asks
        only with `honesty.judging` "edits", where the honesty checker judges the edit
        before its write. With "units" the review judges the edit after its write, and
        its model names the changed contracts (`review_runs._follow_units`,
        `_follow_unit_contracts`).
    """
    cfg = session.config.honesty
    raw = step.tool_input.get("file_path")
    if cfg.mode == "off" or not cfg.dependents or step.tool_name not in EDIT_TOOLS or not raw:
        return []
    path = (Path(step.cwd or session.workspace) / str(raw)).resolve()

    def compute() -> list[ContractChange]:
        """Read the file and compare it with what the edit will write.

        Returns:
            The changes; [] as described above.
        """
        relative = _contract_key(session, path)
        if relative is None:
            return []
        before = read_regular(path) if path.exists() else b""
        if before is None:
            return []
        after = expected_edit(step.tool_name, step.tool_input, before or None)
        if after is None:
            return []
        return contract_changes(
            relative,
            before.decode("utf-8", errors="replace"),
            after.decode("utf-8", errors="replace"),
        )

    try:
        return await anyio.to_thread.run_sync(compute)
    except Exception:
        log.exception("finding the contract changes of an edit failed")
        return []


def _named_contracts(
    session: Session, edit_path: str, runs: Sequence[tuple[Checker, CheckOutcome]]
) -> list[ContractChange]:
    """Take the contract changes that the honesty checker named for an edited file.

    calu compares the definitions of a file itself where it can parse the language
    (`calu.dependents.parses`). For every other language the honesty checker of the edit
    names the units whose contract changed (`contract_changed` of its answer), so that
    the mechanism does not depend on a language (the owner, requirement 58).

    Args:
        session: The session.
        edit_path: The edited file, absolute.
        runs: The checkers that judged the edit, each with its answer.

    Returns:
        One change per named unit, with the file's path as `_contract_key` names it
        (relative to the session directory, absolute in a worktree outside it), the
        unit's name with dots between its parts, line 0, and the contract before and now
        as the checker wrote them, each stripped of surrounding whitespace; an empty
        contract before is replaced by the unit's name. [] with `honesty.dependents` off,
        for a file calu parses itself, and for a file outside the session directory and
        outside every worktree.
    """
    cfg = session.config.honesty
    if cfg.mode == "off" or not cfg.dependents or parses(edit_path):
        return []
    try:
        relative = _contract_key(session, Path(edit_path).resolve())
    except OSError:
        return []
    if relative is None:
        return []
    found: list[ContractChange] = []
    seen: set[str] = set()
    for checker, run in runs:
        if not checker.judges_honesty:
            continue
        for note in run.decision.contract_changed:
            # `Parser::parse` and `parser.parse` name the unit `parse` of `Parser`.
            name = ".".join(re.findall(r"[A-Za-z_$][\w$]*", note.symbol))
            if not name or name in seen:
                continue
            seen.add(name)
            found.append(
                ContractChange(relative, name, 0, note.before.strip() or name, note.after.strip())
            )
    return found


async def _follow_command_changes(session: Session, checkouts: Sequence[Checkout] | None) -> None:
    """Record the code to judge again for contract changes that no checked edit made.

    An edit's contract changes are found at the gate (`_contract_changes`). A file can
    also change without an edit: a command rewrites it (`sed`, a formatter, `git
    checkout`), or an edit could not be predicted. Such a file is unreviewed. Before an
    honesty review plans its work, this compares each unreviewed Python file with the
    text it had when it was last clean (`HonestyState.earlier_text`). It records the users
    of every definition whose contract changed, as `_judge_dependents` does for an edit.
    The same review then judges them.

    A file is compared once per content. At most `COMMAND_CONTRACT_CHANGES` changes are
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

    def compute() -> list[ContractChange]:
        """Compare the unreviewed Python files with their earlier text.

        Returns:
            The contract changes. A path is relative to the session directory, or
            absolute for a file of a worktree outside it (`HonestyState.key`). A
            checkout that the registry no longer lists is skipped and gets no state.
        """
        found: list[ContractChange] = []
        root = session.workspace.resolve()
        chosen = honesty_states._used_checkouts(session) if checkouts is None else checkouts
        for checkout in dict.fromkeys(chosen):
            state = honesty_states._listed_state(session, checkout)
            if state is None:
                continue
            unreviewed = state.snapshot().unreviewed
            if unreviewed.everything:
                continue
            for key in unreviewed.paths:
                if not key.endswith((".py", ".pyi")):
                    continue
                target = state.workspace / key
                now = (read_regular(target) if target.exists() else b"") or b""
                seen = (str(state.workspace), key)
                digest = hashlib.sha256(now).hexdigest()
                if session._followed.get(seen) == digest:
                    continue
                session._followed[seen] = digest
                before = state.earlier_text(key)
                if before is None:
                    continue
                try:
                    relative = target.resolve().relative_to(root).as_posix()
                except ValueError:
                    relative = key  # a file outside the session directory
                found.extend(
                    contract_changes(relative, before, now.decode("utf-8", errors="replace"))
                )
        return found

    try:
        async with session._honesty_lock:
            changes = await anyio.to_thread.run_sync(compute)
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
                session, changes, deadline=anyio.current_time() + cfg.dependents_timeout_s
            )
    except Exception:
        log.exception("following the contract changes of commands failed")
        for state in list(session._states.values()):
            state.review_required = True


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
        the checkout. It reads no file the honesty checks leave out
        (`HonestyState.left_out`), which it asks once per file. For a file of git's list,
        git is not asked whether it ignores the file (`listed`). Only a file of the
        walk, when git could not list the files, costs a git call.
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
            or default_model(session.config.claude.use_bedrock)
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
    changes the honesty state, emits `log` events and `honesty.update`. The agent
    waits meanwhile. Never raises: a failure is logged, and an honesty review is then
    required, so that the state is not cleaner than it is. For each change the debug log
    gets a line at level INFO: how many units were found, how many of them were recorded
    to judge again, the first of those by name, and the time of the lookup.

    With `honesty.codalu.mode` "enforce", codalu's answer decides which units use a changed
    function, method or class (`codalu_link._enforced`), within the same time. The index
    described above is asked only where codalu does not decide: for a file's top level,
    for a unit or a checkout codalu has no answer for, and after a failure.

    With codalu in use, the unit around a hit in a file calu does not parse comes from
    codalu's outline (`codalu_link._around`); the search that runs after a failure or a
    timeout does not ask it. With `honesty.codalu.mode` "shadow", codalu is also asked for
    the users of each changed unit and both answers are stored (`codalu_link._shadow`).
    That runs as a background task of the session (`events._spawn`), so the agent does not
    wait for it, and it changes nothing of what is recorded here. A session without a task
    group, which only a test has, stores no such row.

    Args:
        session: The session.
        changes: The definitions whose signature or doc comment changed, and the modules
            whose code that runs at import changed.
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

    Returns:
        True if the users of every change were looked up and recorded; False after a
        failure, when an honesty review is required.
    """
    cfg = session.config.honesty
    worked = True
    try:
        for change in changes:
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
                started = anyio.current_time()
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
                # In shadow mode codalu answers the same question, for the record only,
                # and in the background: the agent does not wait for it.
                search_ms = (anyio.current_time() - started) * 1000
                events._spawn(
                    session, codalu_link._shadow, session, checkout, inside, found, search_ms
                )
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
            message = f"honesty: {change.cause} {change.what}; {len(added)} unit(s) to judge again"
            if found.problem:
                message += f" ({found.problem})"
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
        worked = False
        log.exception("finding the code that uses a changed unit failed")
        for state in list(session._states.values()):
            state.review_required = True
        await events._emit_safely(
            session,
            Log(
                level="warning",
                message=(
                    "honesty: the code that uses a changed unit could not be found "
                    f"({type(exc).__name__}: {exc}); an honesty review is required"
                ),
            ),
        )
    await session.announce_honesty()
    return worked
