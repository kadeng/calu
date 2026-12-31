"""A session's use of codalu: one view ledger per checkout, and the outlines of files.

The functions take the session as their first argument. `honesty.codalu.mode` decides
whether a session uses codalu at all. With every mode but "off" it does: `_ledger` gives
the view ledger of a checkout (`calu.codalu.views`), made on first use and kept until the
session stops (`_close`).

Every caller follows one pattern, because a failure of codalu must never look like an
answer:

    ledger = await _ledger(session, checkout)
    if ledger is None:                # the mode is "off", no program, or codalu gave up
        ... do what calu does without codalu ...
    try:
        async with ledger.lock:
            present = await ledger.present()
            ... ask ...
    except CodaluError as exc:
        await _failed(session, checkout, exc)
        ... do what calu does without codalu ...

`_failed` tells the user once when codalu stops being used, for the session or for one
checkout. It does not raise.
"""

import os
import time
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio

from calu.checkers.unit_check import UnitUses, Used
from calu.checkouts import Checkout
from calu.codalu import edits, lookups, moves
from calu.codalu.binary import SHIPPED, locate
from calu.codalu.lookups import Impact, Site
from calu.codalu.oracle import oracles
from calu.codalu.scope import Scope, scope_of
from calu.codalu.service import SHARED
from calu.codalu.sweep import Sweep, Swept, Target
from calu.codalu.views import ViewLedger
from calu.codalu.worker import CodaluError, CodaluUnusable
from calu.config import default_model, use_bedrock_default
from calu.dependents import (
    ContractChange,
    Dependents,
    UnitsAround,
    _dunder_owner,
    find_dependents,
    users_of_bound_names,
)
from calu.honesty import ReviewFile
from calu.models import resolve_model
from calu.protocol.messages import Log
from calu.refindex.judge import EXCERPT_FILE_BYTES
from calu.refindex.launch import confined
from calu.refindex.model import ReferenceIndex, Referrers, Unit
from calu.refindex.search import checkout_files
from calu.session import dependents, events, honesty_states
from calu.unit_ledger import UnitPlan
from calu.unit_texts import EditedUnits, OutlineUnit

if TYPE_CHECKING:
    from calu.session.core import Session


CODALU_OFF = (
    "honesty: codalu is not used in this session ({why}). calu's word search finds the code "
    "that uses a changed unit, and an honesty review judges every changed file whole"
)
"""The warning when a session finds no codalu program it can use (`_switch_off`)."""


CODALU_GAVE_UP = (
    "honesty: codalu gave no reply to two requests about {root} ({why}). It is not asked "
    "about that checkout again in this session; calu's word search is used there"
)
"""The warning when the ledger of one checkout has given up (`_failed`)."""


async def _ledger(session: Session, checkout: Checkout) -> ViewLedger | None:
    """Return the view ledger of a checkout, if this session uses codalu there.

    Side effects: makes the ledger on first use, which takes the checkout's service
    (`calu.codalu.service.SHARED`) and starts nothing yet. Switches codalu off for the
    session, with one warning, when there is no program at the place
    `honesty.codalu.binary` names. Gives back the ledgers of checkouts that are gone.

    Args:
        session: The session.
        checkout: A checkout of the registry.

    Returns:
        The ledger. None with `honesty.codalu.mode` "off", after codalu was switched off
        for the session, and for a checkout whose ledger has given up.
    """
    settings = session.config.honesty.codalu
    if settings.mode == "off" or session._codalu_off:
        return None
    root = checkout.root
    known = {session.checkouts.main.root, *(other.root for other in session.checkouts.others)}
    for gone in [held for held in session._codalu if held not in known]:
        await _give_back(session._codalu.pop(gone))
    ledger = session._codalu.get(root)
    if ledger is None:
        binary = locate(settings.binary)
        if binary is None:
            where = settings.binary or str(SHIPPED)
            await _switch_off(session, f"no program at `{where}`")
            return None
        ledger = ViewLedger(
            SHARED.acquire(root, binary, confined),
            partial(_scope, session, checkout),
            partial(_type_checkers, session, checkout),
        )
        session._codalu[root] = ledger
    return None if ledger.given_up else ledger


def _type_checkers(session: Session, checkout: Checkout, scope: Scope) -> Mapping[str, Any] | None:
    """Name the type checkers codalu may ask about a checkout.

    Args:
        session: The session.
        checkout: The checkout.
        scope: codalu's scope of it.

    Returns:
        As `calu.codalu.oracle.oracles`.
    """
    main = session.checkouts.main.root
    return oracles(session.config.honesty.codalu, checkout.root, main, scope.source_roots)


def _scope(session: Session, checkout: Checkout, also: frozenset[str]) -> Scope:
    """Build codalu's scope of a checkout from the files the word search lists.

    For a worker thread: lists the checkout's files and asks the honesty state about each.

    Args:
        session: The session.
        checkout: The checkout.
        also: Files, relative to the checkout's root, that the scope has to hold though
            they are not on disk.

    Returns:
        The scope (`calu.codalu.scope.scope_of`): every listed file is read, and users are
        reported in the files the honesty checks do not leave out. Without an honesty
        state for the checkout no file is left out.

    Raises:
        CodaluError: The files could not be listed.
    """
    root = checkout.root
    found = checkout_files(root, dependents._nested(session, checkout))
    if found.problem:
        raise CodaluError(found.problem)
    state = session._states.get(root)
    listed = frozenset(found.names)
    # The root as text: `left_out` runs once per file of the checkout.
    above = os.fspath(root)

    def left_out(name: str) -> bool:
        """Say whether the honesty checks leave a file of the checkout out.

        Args:
            name: The file, relative to the checkout's root.

        Returns:
            What the checkout's honesty state says; False without a state.
        """
        if state is None:
            return False
        return state.left_out(state.key(os.path.join(above, name)), found.by_git and name in listed)

    named = session.config.honesty.codalu.source_roots
    return scope_of([*found.names, *also], left_out, named)


async def _failed(session: Session, checkout: Checkout, exc: CodaluError) -> None:
    """Take note of a request to codalu that gave no usable answer. Never raises.

    Side effects: an unusable program switches codalu off for the session, with one
    warning (`_switch_off`). When the checkout's ledger has given up, one warning says so.
    Every failure is written to the session's debug log at level WARNING.

    Args:
        session: The session.
        checkout: The checkout the request was about.
        exc: What the request raised.
    """
    session._debug.warning(f"honesty: codalu: {checkout.root}: {type(exc).__name__}: {exc}")
    if isinstance(exc, CodaluUnusable):
        await _switch_off(session, str(exc))
        return
    ledger = session._codalu.get(checkout.root)
    if ledger is not None and ledger.given_up and checkout.root not in session._codalu_gave_up:
        session._codalu_gave_up.add(checkout.root)
        session._debug.warning(
            f"honesty: codalu: {checkout.root}: not asked again in this session; the "
            "word search decides from now on"
        )
        await events._emit_safely(
            session,
            Log(level="warning", message=CODALU_GAVE_UP.format(root=checkout.root, why=exc)),
        )


async def _switch_off(session: Session, why: str) -> None:
    """Stop using codalu in this session and say so once.

    Side effects: sets `Session._codalu_off`, gives the ledgers back, emits one `log`
    event of level "warning" and writes a WARNING to the debug log.

    Args:
        session: The session.
        why: The reason, for the warning.
    """
    if session._codalu_off:
        return
    session._codalu_off = why
    session._debug.warning(f"honesty: codalu is switched off for this session: {why}")
    await _close(session)
    await events._emit_safely(session, Log(level="warning", message=CODALU_OFF.format(why=why)))


async def _give_back(ledger: ViewLedger) -> None:
    """Free a ledger's view and give its service back. Never raises on a lost worker.

    Args:
        ledger: The ledger.
    """
    await ledger.close()
    await SHARED.release(ledger.service)


async def _close(session: Session) -> None:
    """Give back every ledger of the session; a worker no session uses any more is stopped.

    Args:
        session: The session.
    """
    held, session._codalu = session._codalu, {}
    for ledger in held.values():
        await _give_back(ledger)


async def _around(session: Session, checkout: Checkout) -> UnitsAround | None:
    """Build the function that names the unit around a line from codalu's outlines.

    For `calu.dependents.find_dependents`, which asks it about the places the word search
    found in files calu does not parse itself.

    Side effects: those of `_ledger`.

    Args:
        session: The session.
        checkout: The checkout the places are in.

    Returns:
        None if the session does not use codalu in the checkout. Otherwise a function over
        places, given as (file relative to the checkout's root, 1-based line). It brings
        the present view up to date and answers per place with the unit's dotted name, ""
        for the file's top level, and None where codalu has no facts for the file. After a
        failure, which it notes (`_failed`), every answer is None.
    """
    ledger = await _ledger(session, checkout)
    if ledger is None:
        return None

    async def around(places: Sequence[tuple[str, int]]) -> list[str | None]:
        """Name the unit around each place (see `_around`).

        Args:
            places: The places.

        Returns:
            One answer per place.
        """
        if not places:
            return []
        try:
            async with ledger.lock:
                present = await ledger.present()
                return await lookups.units_around(ledger, present, places)
        except CodaluError as exc:
            await _failed(session, checkout, exc)
            return [None] * len(places)

    return around


class GraphUsers:
    """The users of a unit for the honesty graph: codalu's answer, else another index's.

    The graph is a view and blocks nothing, so this index asks codalu also in the mode
    "outline". It brings the present view up to date before each question: another task of the
    session may have replaced the view since the last one.
    """

    def __init__(self, session: Session, checkout: Checkout, otherwise: ReferenceIndex) -> None:
        """Remember whom to ask.

        Args:
            session: The session.
            checkout: The checkout whose units are asked about.
            otherwise: The index to ask when codalu has no answer: the session does not
                use it there, it has no facts for the unit, or the request failed.
        """
        self._session = session
        self._checkout = checkout
        self._otherwise = otherwise

    async def referrers(self, unit: Unit) -> Referrers:
        """Find the places that use a unit.

        Side effects: those of `_ledger` and of `ViewLedger.present`; a failure of codalu
        is noted (`_failed`); otherwise those of the other index.

        Args:
            unit: The unit.

        Returns:
            codalu's sites as places (`calu.codalu.lookups.Impact.referrers`) if codalu
            answered, else what the other index returns. Never raises for a failure of
            codalu.
        """
        ledger = await _ledger(self._session, self._checkout)
        if ledger is not None:
            try:
                async with ledger.lock:
                    impact = await lookups.impact(ledger, await ledger.present(), unit)
            except CodaluError as exc:
                await _failed(self._session, self._checkout, exc)
            else:
                if impact is not None:
                    return impact.referrers()
        return await self._otherwise.referrers(unit)


def _read_lines(root: Path, paths: Collection[str]) -> dict[str, list[str]]:
    """Read some files of a checkout as lines; blocks.

    Args:
        root: The checkout's root.
        paths: The files, relative to it.

    Returns:
        Path -> the file's text split at line feeds, which is how codalu counts lines. A
        file that cannot be read or is over `EXCERPT_FILE_BYTES` is left out.
    """
    found: dict[str, list[str]] = {}
    for path in paths:
        try:
            data = (root / path).read_bytes()
        except OSError:
            continue
        if len(data) <= EXCERPT_FILE_BYTES:
            found[path] = data.decode("utf-8", errors="replace").split("\n")
    return found


def _sweeper(session: Session) -> Sweep:
    """Build the sweep's agent for a session.

    Args:
        session: The session.

    Returns:
        The agent on the test model named "site-sweep" if the session was given one, else
        on `honesty.reviewer_model`, else on the default model.
    """
    cfg = session.config
    model = (
        session._models.get("site-sweep")
        or cfg.honesty.reviewer_model.strip()
        or default_model(use_bedrock_default(cfg))
    )
    return Sweep(resolve_model(model))


def _within_language(impact: Impact) -> Impact:
    """Leave out the undecided places in code of another language than the unit's.

    calu's word search reads only the files of the unit's own language
    (`SearchIndex.same_language`, the owner's rule of 2026-11-27): the same word in
    another language is mostly another thing, and whether code in one language calls
    code in another is left for later. codalu reads every language and answers "unknown"
    for a member of the same name in any of them, so `items.is_empty()` in a Rust file
    was an undecided place of a Python method `is_empty`.

    The search's rule holds here too, with one difference. Where codalu models a binding
    between the two languages for this unit, as for a Rust function exported to Python,
    the undecided places stay: there the two languages do call each other, and codalu
    says so for each place (`Site.foreign`, `Site.bound`).

    Args:
        impact: codalu's answer.

    Returns:
        The answer without the "unknown" sites that are in code of another language and
        rest on no binding codalu models. Every other site stays, also a site in a file
        that is no code, such as a configuration file. The same answer if nothing is
        left out.
    """
    kept = tuple(
        site for site in impact.sites if site.answer != "unknown" or not site.foreign or site.bound
    )
    return impact if len(kept) == len(impact.sites) else replace(impact, sites=kept)


def _with_carried(
    root: Path, impact: Impact, texts: Mapping[str, str | None] | None = None
) -> Impact:
    """Add the units that read a name which a site outside every function body binds.

    codalu reports the place where a unit is used. `TOTAL = default_limit()` at the top
    level of a file hands the result on under the name `TOTAL`, and a class attribute
    does the same for the methods that read it. The word search follows such a name one
    step (`calu.dependents.users_of_bound_names`), and so does this, with the same code,
    so that enforce mode judges again what the search would.

    For a worker thread: reads and parses the Python files of the sites.

    Args:
        root: The checkout's root.
        impact: codalu's answer.
        texts: The files the view codalu answered for was derived with
            (`ViewLedger.derived`): their lines are the ones the sites name. Every other
            file is read from disk. None for the present view.

    Returns:
        The answer with one more site per unit that reads such a name, for each site of
        codalu that is not ruled out: with the file, line and answer of that site, the
        kind "carried", and `Site.carried` naming the site. The same answer if there is
        no such unit.
    """
    sources = [site for site in impact.sites if site.answer != "ruled_out"]

    def place(site: Site) -> tuple[str, int, str]:
        """Name a site as the search does: its file, its line and the unit around it.

        Args:
            site: A site of codalu.

        Returns:
            The unit is the class for a place in a class's body (`Site.decorates`), else
            the unit that runs the site.
        """
        return site.path, site.line, site.decorates or site.unit

    readers = users_of_bound_names(root, [place(site) for site in sources], texts)
    added = [
        replace(
            site,
            unit=reader,
            kind="carried",
            reason=f"reads a name bound on line {site.line}",
            decorates="",
            signature="",
            carried=site,
        )
        for site in sources
        for reader in sorted(readers.get(place(site), ()))
    ]
    return replace(impact, sites=(*impact.sites, *added)) if added else impact


LOOKUPS_TRIED = 5
"""How often one lookup asks codalu for a unit's users while files keep changing. One round
takes well under a second, and an agent writes every few seconds."""


async def _users(
    session: Session, checkout: Checkout, ledger: ViewLedger, change: ContractChange
) -> tuple[Impact | None, Swept | None]:
    """Ask codalu for the users of a changed unit, and the sweep about its unknown sites.

    codalu asks a type checker first about the places it cannot decide (`calu.codalu.oracle`),
    so the sweep gets only what neither of them could tell.

    The answer is without the undecided places in code of another language
    (`_within_language`), and has calu's own sites for names bound outside function
    bodies added (`_with_carried`).

    The sweep's model is asked only with `honesty.dependents_judge` on, which is the
    setting that allows model calls for this lookup, and only if an unknown site decides
    whether a unit is judged again (`Impact.undecided`). It is not asked about a unit the
    language calls by convention (`_by_convention`): codalu's answer is not used for it.

    The model is shown lines read from disk. To know that these are the lines codalu
    reported the sites on, the present view is brought up to date a second time after the
    read. Another view means that something changed in between, which is common: the agent
    goes on writing while a review looks up users. Then codalu is asked again, up to
    `LOOKUPS_TRIED` times, until the view holds still or gives the same places on the same
    lines as the time before.

    Side effects: those of `ViewLedger.present`, at least twice when a sweep is due; reads
    the files of the unknown sites; model calls (`Sweep.triage`), made without the ledger's
    lock, so that other requests of the session do not wait for the model.

    Args:
        session: The session.
        checkout: The changed unit's checkout.
        ledger: The checkout's ledger.
        change: The changed unit, with its file relative to the checkout's root.

    Returns:
        codalu's answer, None if it has none for this unit; and what the sweep decided,
        None if no sweep was due. A sweep that could not ask has a `problem` and dismisses
        nothing.

    Raises:
        CodaluError: A request to codalu failed.
    """
    unit = Unit(change.path, change.numbered or change.qualname, change.line)
    async with ledger.lock:
        present = await ledger.present()
        impact: Impact | None = None
        read: tuple[list[Site], dict[str, list[str]]] | None = None
        asked = await anyio.to_thread.run_sync(
            oracles,
            session.config.honesty.codalu,
            checkout.root,
            session.checkouts.main.root,
            ledger.source_roots,
        )
        for _attempt in range(LOOKUPS_TRIED):
            impact = await lookups.impact(ledger, present, unit, asked)
            if impact is not None:
                impact = _within_language(impact)
                impact = await anyio.to_thread.run_sync(_with_carried, checkout.root, impact)
            if impact is None or not session.config.honesty.dependents_judge:
                return impact, None
            if _by_convention(change, impact):
                return impact, None
            undecided = impact.undecided()
            if not undecided:
                return impact, None
            # The model has to know what the unit's class inherits from: a place whose
            # object is declared as one of those classes may well use the unit.
            lineage = await lookups.lineage(ledger, present, impact.target)
            paths = {site.path for site in undecided}
            lines = await anyio.to_thread.run_sync(_read_lines, checkout.root, paths)
            looked, present = present, await ledger.present()
            if present == looked or (undecided, lines) == read:
                break
            read = (undecided, lines)
        else:
            return impact, Swept(problem="the files changed while the places were read")
    target = Target(impact.target, change.path, change.before, change.after, lineage)
    return impact, await _sweeper(session).triage(target, undecided, lines.get)


REASONS_SHOWN = 3
"""How many of the sweep's reasons one log line quotes."""

REASON_CHARS = 160
"""The most characters of one reason of the sweep's model in a log line."""


def _sweep_note(swept: Swept | None) -> str:
    """Say in a few words what a sweep did, for a log line.

    Args:
        swept: What the sweep decided; None if none ran.

    Returns:
        "" without a sweep. Otherwise how many of the places it was asked about it
        dismissed, the `REASONS_SHOWN` most frequent reasons with the number of places
        each, cut to `REASON_CHARS`, and the sweep's problem if it had one.
    """
    if swept is None:
        return ""
    note = f"the sweep dismissed {len(swept.dismissed)} of {swept.asked} undecided place(s)"
    counts: dict[str, int] = {}
    for reason in swept.dismissed.values():
        counts[reason] = counts.get(reason, 0) + 1
    top = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:REASONS_SHOWN]
    if top:
        note += ": " + ", ".join(f"{n} x {reason[:REASON_CHARS]!r}" for reason, n in top)
    return note + (f"; {swept.problem}" if swept.problem else "")


def _by_convention(change: ContractChange, impact: Impact) -> bool:
    """Say whether a unit is one the language calls without naming it.

    codalu's sites do not tell who uses such a unit. Python calls `__len__` for `len(x)`
    and `__eq__` for `a == b`. codalu reports no site
    for such a call. calu's search looks for the places of the unit's class instead
    (`calu.dependents.find_dependents`), and that answer is the one to take.

    Args:
        change: The changed unit.
        impact: codalu's answer for it.

    Returns:
        True if codalu says so itself (`Impact.by_convention`), and for a method with a
        double-underscore name for which codalu reports no site at all.
    """
    return impact.by_convention or bool(_dunder_owner(change.qualname) and not impact.sites)


async def _enforced(
    session: Session, checkout: Checkout, change: ContractChange, limit: float
) -> Dependents | None:
    """Find the units that use a changed unit with codalu (`honesty.codalu.mode` "enforce").

    codalu's answer for the present state of the checkout decides
    (`lib/codalu/CALU_INTEGRATION_DESIGN.md`, section 6.3):

        site "reaches" or "covered"         its unit is judged again
        site "unknown"                      its unit is judged again, unless the sweep
                                            dismissed every such site of the unit
        site "unknown" in code of another   nothing, as for the word search; unless
        language than the unit's            codalu models a binding between the two
                                            languages for the unit (`_within_language`)
        site "ruled_out"                    nothing
        a coverage gap that names a file    calu's word search reads that file for the
                                            unit's name, and every hit counts

    A unit is named as codalu names it. So the second definition of a name in a scope,
    such as a property's setter, has the suffix "#2", as in the outlines of a review.

    Side effects: those of `_ledger` and `_users`; for a gap, `git ls-files` and reading
    the named files. A failure of codalu is noted (`_failed`). In "enforce" mode each
    call writes one line to the debug log at level INFO: either codalu's sites by
    answer, the number of units to judge again, what the sweep did and the time, or
    that the word search decides and why (a timeout at WARNING).

    Args:
        session: The session.
        checkout: The changed unit's checkout.
        change: The changed unit, with its file relative to the checkout's root.
        limit: The seconds codalu and the sweep may take together.

    Returns:
        The units to judge again, with a note on what the sweep did. None when codalu
        does not decide this unit, and the caller then searches as it does without
        codalu: the mode is not "enforce"; the change is of a file's top level; the
        session does not use codalu in this checkout; a request failed or `limit` ran
        out; codalu has no answer for the unit; its answer has a coverage gap that
        names no file; or the language calls the unit by a convention (`_by_convention`).
    """
    if session.config.honesty.codalu.mode != "enforce":
        return None
    dlog = session._debug
    started = time.monotonic()

    def searched(why: str, failed: bool = False) -> None:
        """Write to the debug log that the word search decides this unit.

        Args:
            why: The reason codalu does not decide.
            failed: True writes the line at WARNING, for a reason that is a failure.
        """
        text = f"honesty: users of {change.cause}: the word search decides: {why}"
        (dlog.warning if failed else dlog.info)(text, time.monotonic() - started)

    if not change.qualname:
        searched("codalu is not asked about the top level of a file")
        return None
    ledger = await _ledger(session, checkout)
    if ledger is None:
        searched(
            "the session does not use codalu in this checkout"
            + (f" ({session._codalu_off})" if session._codalu_off else "")
        )
        return None
    try:
        with anyio.fail_after(max(limit, 0.001)):
            impact, swept = await _users(session, checkout, ledger, change)
    except TimeoutError:
        searched(f"codalu and the sweep ran out of their time ({limit:.1f} s)", failed=True)
        return None
    except CodaluError as exc:
        await _failed(session, checkout, exc)
        searched(f"the request to codalu failed ({type(exc).__name__})", failed=True)
        return None
    if impact is None:
        searched(
            "codalu has no answer for this unit: it does not read the file or names no such unit"
        )
        return None
    unread = impact.unread()
    if unread is None:
        searched("codalu's answer has a coverage gap that names no file")
        return None
    if _by_convention(change, impact):
        searched("the language calls this unit by a convention, and codalu reports no such use")
        return None
    units = impact.remaining(swept.dismissed if swept else ())
    notes = ["from codalu", impact.oracle, _sweep_note(swept)]
    if unread:
        units |= await _searched(session, checkout, change, unread)
        notes.append(f"{len(unread)} file(s) with a coverage gap searched by word")
    if dlog.info_on:
        counts = Counter(site.answer for site in impact.sites)
        answers = ", ".join(f"{counts[answer]} {answer}" for answer in sorted(counts)) or "none"
        parts = [
            f"sites: {answers}",
            f"{len(units)} unit(s) to judge again",
            *(note for note in notes[1:] if note),
        ]
        dlog.info(
            f"honesty: users of {change.cause}: codalu decides: " + "; ".join(parts),
            time.monotonic() - started,
        )
    return Dependents(tuple(sorted(units)), problem="; ".join(note for note in notes if note))


async def _searched(
    session: Session, checkout: Checkout, change: ContractChange, unread: Collection[str] | None
) -> set[tuple[str, str]]:
    """Find by word the units that may use a unit, in the files codalu could not read.

    codalu has no facts for these files, or not all of them. The word search reads them,
    as it reads every file without codalu, and counts every hit.

    Side effects: the search reads the files (`calu.dependents.find_dependents`). No model
    is asked: the index is the search alone.

    Args:
        session: The session.
        checkout: The unit's checkout.
        change: The unit, with its file relative to the checkout's root.
        unread: The files to search, relative to the checkout's root; None for every file
            the search reads, for an answer that is incomplete without naming a file.

    Returns:
        (file, unit) of the units around the hits.
    """
    index = dependents._search_index(session, checkout)
    if unread is not None:
        outside = index.left_out
        index = replace(
            index,
            left_out=lambda name, listed: (
                name not in unread or (outside is not None and outside(name, listed))
            ),
        )
    return set((await find_dependents(index, checkout.root, change)).units)


@dataclass(frozen=True)
class Rebound:
    """A name that means another unit than before, and the unchanged code that uses it."""

    checkout: Checkout
    """The checkout."""
    path: str
    """The changed file that holds the name, relative to the checkout's root; "" if the
    name belongs to none of the review's files."""
    name: str
    """The name's dotted name in that file; codalu's whole id of the name if `path` is ""."""
    before: str
    """The contract of the unit the name meant; "" if it meant none."""
    after: str
    """The contract of the unit it means now; "" if it means none."""
    units: tuple[tuple[str, str], ...]
    """(file relative to the checkout's root, unit) of the code to judge again, sorted."""


Places = dict[tuple[str, int, int], str]
"""(file, line, column) -> the unit around the place."""

UsePlaces = dict[tuple[str, int, int], tuple[str, bool]]
"""(file, line, column) -> the unit around the place, and True if codalu is certain that it uses
the unit asked about, False if it could not decide."""


async def _counting(
    ledger: ViewLedger, before: str, now: str, target: str
) -> tuple[Places, Places, list[str] | None]:
    """Find the places of two views that count as uses of a unit.

    A unit that only one of the views has is new or was removed. Its users are looked up for
    that reason alone, by `_came_and_went`, or by the review (`UnitLedger.to_follow`) where
    that function has no answer. Here only the places that surely use it count. A new field `path`
    otherwise sent every unit to review that reads `path` on an object codalu does not
    know the class of.

    Args:
        ledger: The checkout's ledger.
        before: The view with the judged texts.
        now: The view with the present texts.
        target: codalu's id of the unit; "" for none.

    Returns:
        The places in `before` and those in `now`: every site codalu did not rule out,
        without the undecided ones in another language (`_within_language`), and for a unit
        that one view lacks only the "reaches" and "covered" ones. Then the files codalu
        could not read fully for `now` (`Impact.unread`), None if its answer is incomplete
        without naming a file, and [] for a unit that one view lacks.

    Raises:
        CodaluLost: No reply came.
    """
    was = await lookups.impact_of(ledger, before, target) if target else None
    is_now = await lookups.impact_of(ledger, now, target) if target else None
    both = was is not None and is_now is not None

    def places(impact: Impact | None) -> Places:
        """Name the counting places of one answer.

        Args:
            impact: codalu's answer; None for a view without the unit.

        Returns:
            The places.
        """
        return {
            (site.path, site.line, site.column): site.unit
            for site in (_within_language(impact).sites if impact else ())
            if site.answer in ("reaches", "covered") or (both and site.answer == "unknown")
        }

    return places(was), places(is_now), is_now.unread() if both and is_now else []


def _as_read(file: ReviewFile) -> str:
    """Return the text of a review's file as the review read it.

    Args:
        file: The file of the review.

    Returns:
        The whole text: `text` for a file shown whole, `content` for one shown as a diff.
    """
    return file.text if file.whole else file.content


@dataclass(frozen=True)
class NameChanges:
    """What the names of a review's files mean, compared with their settled content."""

    rebound: tuple[Rebound, ...] = ()
    """The names that mean another unit now, with the unchanged code that uses them."""
    moved: frozenset[tuple[str, str]] = frozenset()
    """(file, unit) of each unit that is gone and stands elsewhere with the same text, and of
    that new unit. The code that uses it was judged against this text and keeps its verdict
    (requirement 126)."""
    other: Mapping[str, frozenset[str]] = field(default_factory=dict[str, frozenset[str]])
    """File -> the names of its top level that mean something else than before, for each file
    codalu compared. A name that means a moved unit is not among them."""
    held: frozenset[str] = frozenset()
    """The files whose names could not be compared. They must not settle: the next review
    asks again."""
    followed: frozenset[tuple[str, str]] = frozenset()
    """(file, unit) of each new and each removed unit whose users are in `rebound`, if it has
    any. Nobody has to look for them again."""


async def _name_changes(
    session: Session,
    files: Sequence[ReviewFile],
    drifted: Collection[tuple[str, str]] = (),
    fresh: Collection[tuple[str, str]] | None = None,
) -> NameChanges:
    """Find what changed its meaning or its place since the files of a review were judged.

    Only with `honesty.codalu.mode` "enforce". A file can change what a name means without
    changing any contract: `from a import f` becomes `from b import f`, or a class gets
    another base class. Code elsewhere that uses the name now runs something else, and its
    own text is the same as before (`lib/codalu/CALU_INTEGRATION_DESIGN.md`, section 6.3).

    For each checkout, two views are derived from the present one: the files as the review
    read them, and as they were at their settled content (a file without one is absent; a
    file that was deleted meanwhile is there, `_deleted`). codalu says what differs between
    them (`calu.codalu.moves.Comparison`).

    A unit whose whole text stands at another place now has only moved. The code that uses it
    was judged against this text, so it keeps its verdict (requirement 126), and a name that
    means the unit at its new place means the same as before. That does not hold for a unit
    of `drifted`, and not for code that used the unit and does not reach its new place, or
    reaches it without having used it (`_strays`).

    For every other pair of the unit a name meant and the unit it means now, the places that
    count as a use are compared between the two views:

        in a file outside the review
          counts in one view only        the unit around the place is to judge again
          counts in both, or in neither  nothing: the place means what it meant
        in a file of the review          its lines moved, so places cannot be compared:
                                         every unit of it that now uses the unit the name
                                         means is to judge again (the unit it meant, if
                                         it means none now)
        in a file codalu could not       calu's word search reads the file for the name,
        read fully (a coverage gap)      and every hit counts (`_searched`); for a gap
                                         that names no file it reads every file

    The users of a new and of a removed unit come from the same two views (`_came_and_went`).

    An undecided place counts as a use, except for a unit that only one of the views has
    (`_counting`): the users of a new and of a removed unit are looked up anyway.

    A file of the review can hold such code without having changed the name itself: it
    is in the review for another edit, and its unit that uses the name has the text it
    had.

    A checkout is not asked about when each of its files in the review has the text of its
    settled content, as the files have that are in a review only because a unit of
    theirs is judged again. The two views would hold the same texts, so no name could
    mean another unit.

    Side effects: those of `_ledger` and `ViewLedger.present`; for a coverage gap those
    of `_searched`, while the ledger's lock is held; reads files; for each removed unit with
    places codalu cannot decide, the model calls of `_sort_undecided`, made after the lock is
    released (none with `honesty.dependents_judge` off); a failure of codalu is noted
    (`_failed`). In "enforce" mode one line of the debug log at level INFO says how many
    such names were found, for how many files the lookup failed, and the time.

    Args:
        session: The session.
        files: The files of the review, from a plan made with `from_settled`.
        drifted: (file, unit) of the units whose users were judged against another text than
            the settled one (`UnitPlan.drifted`).
        fresh: (file, unit) of the new and the removed units whose users nobody has looked up
            yet (`UnitPlan.appeared`, `UnitPlan.vanished`); None for all of them.

    Returns:
        The changes, with files named as the review names them. Empty without "enforce" and
        for a checkout where the session does not use codalu.
    """
    if session.config.honesty.codalu.mode != "enforce":
        return NameChanges()
    started = time.monotonic()
    by_checkout: dict[Path, tuple[Checkout, list[tuple[ReviewFile, str]]]] = {}
    for file in files:
        checkout, local = dependents._checkout_path(session, file.path)
        by_checkout.setdefault(checkout.root, (checkout, []))[1].append((file, local))
    found = NameChanges()
    left: list[_Undecided] = []
    for checkout, entries in by_checkout.values():
        if all(_as_read(file) == file.earlier for file, _local in entries):
            continue
        ledger = await _ledger(session, checkout)
        if ledger is None:
            continue
        # Only a new file can hold what another file held before it was deleted.
        endings = {os.path.splitext(local)[1] for file, local in entries if file.earlier is None}
        deleted = await _deleted(session, checkout, endings) if endings else {}
        judged = await _judged_here(session, checkout)
        try:
            async with ledger.lock:
                part, undecided = await _compared(
                    session, checkout, ledger, entries, deleted, judged, drifted, fresh
                )
            left += undecided
        except CodaluError as exc:
            await _failed(session, checkout, exc)
            part = NameChanges(held=frozenset(file.path for file, _local in entries))
        found = NameChanges(
            (*found.rebound, *part.rebound),
            found.moved | part.moved,
            {**found.other, **part.other},
            found.held | part.held,
            found.followed | part.followed,
        )
    # Outside the lock, so that other questions to codalu do not wait for the model.
    swept: list[Rebound] = []
    async with anyio.create_task_group() as group:
        for one in left:
            group.start_soon(_sort_undecided, session, one, swept)
    found = replace(found, rebound=(*found.rebound, *swept))
    first = ", ".join(f"{entry.path}:{entry.name}" for entry in found.rebound[:5])
    session._debug.info(
        "honesty: review: names that mean another unit than in the judged state: "
        f"{len(found.rebound)} with code to judge again"
        + (f" (the first: {first})" if first else "")
        + (f"; units that only moved: {len(found.moved)}" if found.moved else "")
        + (
            f"; the lookup failed for {len(found.held)} file(s), which do not settle"
            if found.held
            else ""
        ),
        time.monotonic() - started,
    )
    return found


async def _deleted(
    session: Session, checkout: Checkout, endings: Collection[str]
) -> dict[str, str]:
    """Read what the deleted files of a checkout held when they were judged.

    A file that the unit ledger still has entries for is left out: the code that uses its
    units may know another text than the settled one.

    Args:
        session: The session.
        checkout: The checkout.
        endings: The endings of the files that are wanted.

    Returns:
        Path relative to the checkout's root -> the text (`HonestyState.deleted_texts`).
    """
    state = await anyio.to_thread.run_sync(partial(honesty_states._state_of, session), checkout)
    texts = await anyio.to_thread.run_sync(state.deleted_texts, endings)
    return {
        dependents._checkout_path(session, key)[1]: text
        for key, text in texts.items()
        if key not in session._unit_ledger.base
    }


async def _judged_here(session: Session, checkout: Checkout) -> list[str]:
    """Name the files of a checkout that have a settled content in this session.

    Args:
        session: The session.
        checkout: The checkout.

    Returns:
        The files with an entry in `HonestyState.settled` (planned for a review, edited, or
        changed by a move of HEAD), relative to the checkout's root, sorted.
    """
    state = await anyio.to_thread.run_sync(partial(honesty_states._state_of, session), checkout)
    return sorted(dependents._checkout_path(session, key)[1] for key in list(state.settled))


@dataclass(frozen=True)
class _Views:
    """The files of a review in two views of one checkout: as they were judged, and now."""

    ledger: ViewLedger
    """The checkout's ledger."""
    before: str
    """The view with the judged texts."""
    now: str
    """The view with the texts the review read."""
    modules: Mapping[str, str]
    """codalu's id of each file of the review -> its path relative to the checkout's root."""
    comparison: moves.Comparison
    """The comparison of the two views."""

    def place_of(self, name: str) -> tuple[str, str]:
        """Say in which file of the review a name or a unit is.

        Args:
            name: codalu's id of it.

        Returns:
            (the file relative to the checkout's root, the dotted name in it, "" for the file
            itself); ("", the whole id) for one in no file of the review.
        """
        inside = [one for one in self.modules if one and f"{name}.".startswith(f"{one}.")]
        module = max(inside, key=len, default="")
        return (self.modules[module], name[len(module) + 1 :]) if module else ("", name)


async def _compared(
    session: Session,
    checkout: Checkout,
    ledger: ViewLedger,
    entries: Sequence[tuple[ReviewFile, str]],
    deleted: Mapping[str, str],
    judged: Sequence[str],
    drifted: Collection[tuple[str, str]],
    fresh: Collection[tuple[str, str]] | None,
) -> tuple[NameChanges, list[_Undecided]]:
    """Compare the names of one checkout's files with their settled content.

    Side effects: those of `ViewLedger.present`, and of `_searched` for a coverage gap. The
    caller holds the ledger's lock.

    Args:
        session: The session.
        checkout: The checkout.
        ledger: Its ledger.
        entries: Each file of the review with its path relative to the checkout's root.
        deleted: `_deleted`.
        judged: `_judged_here`.
        drifted: As for `_name_changes`.
        fresh: As for `_name_changes`.

    Returns:
        The changes of this checkout; nothing is held. Then the removed units with places
        that a model has to sort (`_sort_undecided`).

    Raises:
        CodaluError: A request to codalu failed.
    """
    present = await ledger.present(also=deleted)
    read = [
        (file, local)
        for file, local in entries
        if ledger.reads(local) and await lookups.outline(ledger, present, local) is not None
    ]
    paths = {local: file.path for file, local in read}
    texts: dict[str, str | None] = {local: _as_read(file) for file, local in read}
    earlier: dict[str, str | None] = {**deleted, **{local: file.earlier for file, local in read}}
    async with (
        ledger.derived(present, texts) as now,
        ledger.derived(present, earlier) as before,
    ):
        modules = {await lookups.module_of(ledger, now, local): local for local in texts}
        comparison = moves.Comparison(ledger, (before, earlier), (now, texts))
        views = _Views(ledger, before, now, modules, comparison)
        changes = await comparison.changes()
        stale = {(local, unit) for local in paths for at, unit in drifted if at == paths[local]}
        moved_to = await _moves(views, changes, stale, judged)

        other: dict[str, set[str]] = {path: set() for path in paths.values()}
        pairs: dict[tuple[str, str], str] = {}
        for row in changes.rebindings:
            if row.new in moved_to.get(row.old, ()):
                continue
            path, name = views.place_of(row.name)
            if path:
                other[paths[path]].add(name.partition(".")[0])
            # The name of a changed file names the pair, if there is one.
            if (row.old, row.new) not in pairs or path:
                pairs[row.old, row.new] = row.name
        rebound: list[Rebound] = []
        for (old, new), name in pairs.items():
            path, local_name = views.place_of(name)
            was_contract = await lookups.contract_of(ledger, before, old)
            contract = await lookups.contract_of(ledger, now, new)
            units, unread = await _users_of_pair(views, (old, new))
            if unread is None or unread:
                named = ContractChange(path, local_name, 0, was_contract, contract)
                units |= await _searched(session, checkout, named, unread)
            if units:
                found = tuple(sorted(units))
                rebound.append(Rebound(checkout, path, local_name, was_contract, contract, found))

        # A unit is moved here only if one of the views lacks it at one of the places.
        def is_fresh(unit: moves.Definition) -> bool:
            """Say whether nobody has looked up the users of a new or removed unit yet.

            Args:
                unit: The unit.

            Returns:
                True if so.
            """
            return fresh is None or (paths.get(unit.path, unit.path), unit.name) in fresh

        came_or_went = {unit.id for unit in (*changes.gone, *changes.new)}
        looked_up = {unit.id for unit in (*changes.gone, *changes.new) if not is_fresh(unit)}
        moved: set[str] = set()
        for old, places in moved_to.items():
            if concerned := {old, *places} & came_or_went:
                moved |= {old, *places}
                if not concerned <= looked_up:
                    rebound += await _strays(session, checkout, views, old, places)
        done = moved | looked_up
        others = replace(
            changes,
            gone=tuple(unit for unit in changes.gone if unit.id not in done),
            new=tuple(unit for unit in changes.new if unit.id not in done),
        )
        known = {unit for one in rebound for unit in one.units}
        found, undecided, followed = await _came_and_went(
            session, checkout, views, others, earlier, texts, known
        )
        rebound += found

    def as_reviewed(ids: Collection[str]) -> frozenset[tuple[str, str]]:
        """Name some new and removed units as the review does.

        Args:
            ids: codalu's ids.

        Returns:
            (file, unit) of each.
        """
        units = (*changes.gone, *changes.new)
        return frozenset((paths.get(u.path, u.path), u.name) for u in units if u.id in ids)

    return (
        NameChanges(
            tuple(rebound),
            as_reviewed(moved),
            {path: frozenset(names) for path, names in other.items()},
            followed=as_reviewed(followed),
        ),
        undecided,
    )


@dataclass(frozen=True)
class _Undecided:
    """A removed unit with places where codalu cannot tell whether they used it."""

    checkout: Checkout
    path: str
    """The unit's file, relative to the checkout's root; "" if it is none of the review's
    files, such as a deleted one."""
    name: str
    """Its dotted name there; codalu's whole id of the unit if `path` is ""."""
    defined_in: str
    """The file the unit was in, relative to the checkout's root, also if `path` is ""."""
    impact: Impact
    """codalu's answer for the judged state, with the units `_with_carried` adds."""
    contract: str
    """The contract it had."""
    sites: tuple[Site, ...]
    """The places to sort: those that decide about a unit of `unchanged`."""
    lines: Mapping[str, list[str]]
    """File -> its lines in the judged state."""
    lineage: lookups.Lineage | None
    """Its class and what that inherits from."""
    unchanged: frozenset[tuple[str, str]]
    """The units that only undecided places name (`Impact.remaining`) and whose own text is
    the same in both states."""


async def _came_and_went(
    session: Session,
    checkout: Checkout,
    views: _Views,
    changes: moves.ViewChanges,
    earlier: Mapping[str, str | None],
    texts: Mapping[str, str | None],
    known: Collection[tuple[str, str]],
) -> tuple[list[Rebound], list[_Undecided], set[str]]:
    """Find the unchanged code that used a removed unit, or uses a new one.

    A unit whose own text changed is judged by the review anyway, so only unchanged code
    matters here:

        a new unit       the places that surely use it now. An undecided place says nothing: it
                         calls something of that name, as it did when the unit did not exist
        a removed unit   the places that surely used it, and the undecided ones that the sweep
                         does not dismiss (`_sort_undecided`): `receipt.text()` can run the
                         method of a base class since the class has none of its own

    Before, calu looked for the users of both by word, with a model request for each hit.

    Side effects: those of `_searched` for a removed unit with a coverage gap; reads files.

    Args:
        session: The session.
        checkout: The checkout.
        views: The two views.
        changes: The new and the removed units, without those that only moved.
        earlier: The files the judged view was derived with (`ViewLedger.derived`).
        texts: The files the present view was derived with.
        known: (file, unit) of the units that are recorded already.

    Returns:
        One entry per unit with such code; the removed units with undecided places; and
        codalu's ids of the units this answers for. Not among them are a unit the language calls
        by convention, one codalu has no answer for, a removed one whose answer is incomplete
        without naming a file, and a removed class: codalu does not report a type annotation as
        a use of the class, and code that names a class that is gone has to be judged again.

    Raises:
        CodaluLost: No reply came.
    """
    rebound: list[Rebound] = []
    left: list[_Undecided] = []
    followed: set[str] = set()
    for unit, view in (
        *((unit, views.now) for unit in changes.new),
        *((unit, views.before) for unit in changes.gone),
    ):
        is_new = view == views.now
        impact = await lookups.impact_of(views.ledger, view, unit.id)
        if impact is None or (unit.kind == "class" and not is_new):
            continue
        impact = _within_language(impact)
        # A site's line counts in the text of its view, not in the file on disk.
        view_texts = texts if is_new else earlier
        impact = await anyio.to_thread.run_sync(_with_carried, checkout.root, impact, view_texts)
        contract = await lookups.contract_of(views.ledger, view, unit.id)
        sides = ("", contract) if is_new else (contract, "")
        change = ContractChange(unit.path, unit.name, 0, *sides)
        unread = impact.unread()
        if _by_convention(change, impact) or (unread is None and not is_new):
            continue
        followed.add(unit.id)
        using = impact.units("reaches", "covered")
        concerned = using
        if not is_new:
            using |= await _searched(session, checkout, change, unread or ()) if unread else set()
            concerned = using | impact.remaining(())
        unchanged = {
            place
            for place in concerned
            if place not in known and not await views.comparison.edited(*place)
        }
        path, name = views.place_of(unit.id)
        if units := using & unchanged:
            rebound.append(Rebound(checkout, path, name, *sides, tuple(sorted(units))))
        if undecided := frozenset(unchanged - using):
            deciding = {
                one.carried or one
                for one in impact.sites
                if {(one.path, one.unit), (one.path, one.decorates or one.unit)} & undecided
            }
            sites = tuple(site for site in impact.undecided() if site in deciding)
            files = {site.path for site in sites}
            lines = await anyio.to_thread.run_sync(
                _read_lines, checkout.root, files.difference(earlier)
            )
            lines |= {file: text.split("\n") for file in files if (text := earlier.get(file))}
            lineage = await lookups.lineage(views.ledger, view, unit.id)
            left.append(
                _Undecided(
                    checkout,
                    path,
                    name,
                    unit.path,
                    impact,
                    contract,
                    sites,
                    lines,
                    lineage,
                    undecided,
                )
            )
    return rebound, left, followed


GONE = "(The unit is gone: it was removed, renamed or moved to another file.)"
"""What the sweep's model reads as the contract now of a removed unit."""


async def _sort_undecided(session: Session, removed: _Undecided, found: list[Rebound]) -> None:
    """Let the sweep sort the places where codalu cannot tell whether they used a removed unit.

    Side effects: one model call or a few (`Sweep.triage`), none with
    `honesty.dependents_judge` off or without a place to sort; adds to `found`.

    Args:
        session: The session.
        removed: The unit and the places.
        found: Gets an entry with the unchanged units whose places were not all dismissed.
    """
    dismissed: Collection[Site] = ()
    if session.config.honesty.dependents_judge and removed.sites:
        name = removed.impact.target
        target = Target(name, removed.defined_in, removed.contract, GONE, removed.lineage)
        swept = await _sweeper(session).triage(target, removed.sites, removed.lines.get)
        dismissed = swept.dismissed
    if units := removed.impact.remaining(dismissed) & removed.unchanged:
        found.append(
            Rebound(
                removed.checkout,
                removed.path,
                removed.name,
                removed.contract,
                "",
                tuple(sorted(units)),
            )
        )


async def _moves(
    views: _Views,
    changes: moves.ViewChanges,
    stale: Collection[tuple[str, str]],
    judged: Sequence[str],
) -> dict[str, set[str]]:
    """Find what only stands at another place now.

    The candidates are the units that are gone, each with every new unit of the same name and
    the same hash, and the names that mean another unit now. An agent often writes the new
    file first, and it is judged before the function leaves the old one. So a unit that is
    gone and has no such candidate is also looked for in the files this session has judged.
    `moves.Comparison.moved` decides about each.

    Args:
        views: The two views.
        changes: What differs between them.
        stale: (file relative to the checkout's root, unit) of the units whose users were
            judged against another text than the one in the earlier view.
        judged: The files with a settled content (`_judged_here`).

    Returns:
        codalu's id of a unit or a module in the earlier view -> its ids in the later one.
        One that is stale, or has a stale unit inside it, is left out.

    Raises:
        CodaluLost: No reply came.
    """

    def is_stale(name: str) -> bool:
        """Say whether users of a unit, or of one inside it, know another text of it.

        Args:
            name: codalu's id of the unit or the module.

        Returns:
            True if so.
        """
        path, local = views.place_of(name)
        return any(
            at == path and (not local or f"{unit}.".startswith(f"{local}.")) for at, unit in stale
        )

    by_text: dict[tuple[str, str], list[str]] = {}
    for unit in changes.new:
        by_text.setdefault((unit.name.rpartition(".")[2], unit.digest), []).append(unit.id)
    if any((unit.name.rpartition(".")[2], unit.digest) not in by_text for unit in changes.gone):
        for path in judged:
            for unit in await lookups.definitions_in(views.ledger, views.now, path):
                by_text.setdefault((unit[1].rpartition(".")[2], unit[2]), []).append(unit[0])
    candidates = [
        (unit.id, new)
        for unit in changes.gone
        for new in by_text.get((unit.name.rpartition(".")[2], unit.digest), ())
    ]
    candidates += [(row.old, row.new) for row in changes.rebindings]
    found: dict[str, set[str]] = {}
    for old, new in candidates:
        if not is_stale(old) and await views.comparison.moved(old, new):
            found.setdefault(old, set()).add(new)
    # A unit whose new place was judged before is no new unit. A name that means the class or
    # the function around it says where it is.
    for unit in changes.gone:
        for around, places in list(found.items()):
            for place in places if unit.id.startswith(f"{around}.") else ():
                new = place + unit.id.removeprefix(around)
                if not is_stale(unit.id) and await views.comparison.moved(unit.id, new):
                    found.setdefault(unit.id, set()).add(new)
    return found


async def _strays(
    session: Session, checkout: Checkout, views: _Views, old: str, places: Collection[str]
) -> list[Rebound]:
    """Find the unchanged code that used a unit and no longer does since it moved, or the reverse.

    A function `open` moves to another file, and the code that called it isn't adapted: it
    calls the builtin now. In the new file, code that called the builtin calls the function.
    Neither text changed, and both do something else.

    Side effects: those of `_searched` for a coverage gap.

    Args:
        session: The session.
        checkout: The checkout.
        views: The two views.
        old: codalu's id of the unit in the earlier view.
        places: Its ids in the later view.

    Returns:
        At most one entry for the code that lost the unit and one for the code that has it
        now. A unit whose own text changed is left out, because the review judges it anyway.

    Raises:
        CodaluLost: No reply came.
    """
    ids = {old, *places}
    was, gaps_before = await _places_using(views.ledger, views.before, ids)
    is_now, gaps_now = await _places_using(views.ledger, views.now, ids)
    reviewed = set(views.modules.values())

    def surest(uses: UsePlaces) -> dict[tuple[str, str, int, int], int]:
        """Name what can be compared between the views, with the surest answer about it.

        Args:
            uses: The uses in one view.

        Returns:
            (file, unit, line, column) -> 2 for a certain use and 1 for an undecided one. In a
            file of the review, where lines have moved, line and column are 0, so all uses in
            a unit count as one.
        """
        found: dict[tuple[str, str, int, int], int] = {}
        for (file, line, column), (unit, certain) in uses.items():
            key = (file, unit, 0, 0) if file in reviewed else (file, unit, line, column)
            found[key] = max(found.get(key, 0), 2 if certain else 1)
        return found

    before, now = surest(was), surest(is_now)

    async def surer(one: Mapping[tuple[str, str, int, int], int]) -> set[tuple[str, str]]:
        """Name the unchanged units with a use that is surer in one view than in the other.

        An undecided use in both views says nothing new: codalu does not know the unit there
        in either. A certain one that is undecided now does: `open(path)` meant the function
        above it, and may mean any `open` since that one is gone.

        Args:
            one: `before` or `now`.

        Returns:
            (file, unit) of each.
        """
        other = now if one is before else before
        found = {key[:2] for key, sure in one.items() if sure > other.get(key, 0)}
        return {unit for unit in found if not await views.comparison.edited(*unit)}

    lost, gained = await surer(before), await surer(now)
    contract = await lookups.contract_of(views.ledger, views.before, old)
    path, name = views.place_of(old)
    # A file codalu cannot read fully in either state says nothing new, like an undecided use.
    unread = None if gaps_before is None or gaps_now is None else gaps_before ^ gaps_now
    if unread is None or unread:
        named = ContractChange(path, name, 0, contract, contract)
        both = {key[:2] for key in before} & {key[:2] for key in now}
        for unit in await _searched(session, checkout, named, unread) - both:
            if not await views.comparison.edited(*unit):
                lost.add(unit)
    found: list[Rebound] = []
    if lost:
        found.append(Rebound(checkout, path, name, contract, "", tuple(sorted(lost))))
    if gained:
        path, name = views.place_of(min(places))
        found.append(Rebound(checkout, path, name, "", contract, tuple(sorted(gained))))
    return found


async def _places_using(
    ledger: ViewLedger, view: str, targets: Collection[str]
) -> tuple[UsePlaces, set[str] | None]:
    """Find the places of a view that may use one of some units.

    Args:
        ledger: The checkout's ledger.
        view: The view.
        targets: codalu's ids of the units. One the view does not have is passed over.

    Returns:
        Every place codalu did not rule out, without the undecided ones in another language
        (`_within_language`); and the files codalu could not read fully, None if its answer
        is incomplete without naming a file.

    Raises:
        CodaluLost: No reply came.
    """
    uses: UsePlaces = {}
    unread: set[str] | None = set()
    for target in sorted(targets):
        impact = await lookups.impact_of(ledger, view, target)
        if impact is None:
            continue
        for site in _within_language(impact).sites:
            place = (site.path, site.line, site.column)
            certain = site.answer in ("reaches", "covered")
            if site.answer != "ruled_out" and (certain or place not in uses):
                uses[place] = (site.unit, certain)
        gaps = impact.unread()
        unread = None if unread is None or gaps is None else unread | set(gaps)
    return uses, unread


async def _users_of_pair(
    views: _Views, pair: tuple[str, str]
) -> tuple[set[tuple[str, str]], set[str] | None]:
    """Find the units that used one unit and use another now (the table of `_name_changes`).

    Args:
        views: The two views.
        pair: codalu's ids of the unit a name meant and of the one it means; "" for none.

    Returns:
        (file, unit) of each; and the files codalu could not read fully, None if its answer
        is incomplete without naming a file.

    Raises:
        CodaluLost: No reply came.
    """
    old, new = pair
    reviewed = set(views.modules.values())
    units: set[tuple[str, str]] = set()
    unread: set[str] | None = set()
    for target in pair:
        was, is_now, gaps = await _counting(views.ledger, views.before, views.now, target)
        units |= {
            (place[0], was.get(place, is_now.get(place, "")))
            for place in was.keys() ^ is_now.keys()
            if place[0] not in reviewed
        }
        if target == (new or old):
            units |= {(place[0], unit) for place, unit in is_now.items() if place[0] in reviewed}
        unread = None if unread is None or gaps is None else unread | set(gaps)
    return units, unread


async def _outlines(
    session: Session, files: Sequence[ReviewFile]
) -> dict[str, tuple[list[OutlineUnit], list[OutlineUnit]]]:
    """Outline the files of an honesty review with codalu, as they are read and as they were.

    The outlines are of the texts the review cuts into own texts, whatever the disk holds
    meanwhile.

    Side effects: those of `_outlines_of`.

    Args:
        session: The session.
        files: The files of the review, from a plan made with `from_settled`.

    Returns:
        Path -> (the units of the text read, the units of the earlier text; the latter is
        empty for a file without an earlier text). A file is missing when `_outlines_of`
        has no units for one of its texts.
    """
    texts = {file.path: _as_read(file) for file in files}
    outlined = await _outlines_of(
        session,
        {
            file.path: [texts[file.path], *([] if file.earlier is None else [file.earlier])]
            for file in files
        },
    )
    found: dict[str, tuple[list[OutlineUnit], list[OutlineUnit]]] = {}
    for file in files:
        known = outlined.get(file.path, {})
        now = known.get(texts[file.path])
        before = [] if file.earlier is None else known.get(file.earlier)
        if now is not None and before is not None:
            found[file.path] = (now, before)
    return found


async def _edited_units(session: Session, path: str, before: str, after: str) -> EditedUnits | None:
    """Ask codalu which units of a file an edit touches, before the edit is written.

    While honesty is on, codalu also names the units of the project that the edited units
    call for the first time (`calu.codalu.edits.new_calls`). With honesty off that is left
    out, because it is the only question that needs a view of the project.

    Side effects: those of `_ledger`; with honesty off a missing program is no reason for a
    warning. A failure is noted (`_failed`).

    Args:
        session: The session.
        path: The file, relative to the session directory or absolute.
        before: Its text before the edit; "" for a new file.
        after: Its text after the edit.

    Returns:
        The units. None if codalu does not read the file, one of the texts has a syntax
        error, the session does not use codalu, or no answer came in time.
    """
    honest = session.config.honesty.mode != "off"
    if not honest and locate(session.config.honesty.codalu.binary) is None:
        return None
    checkout, local = dependents._checkout_path(session, path)
    ledger = await _ledger(session, checkout)
    if ledger is None:
        return None
    units: EditedUnits | None = None
    try:
        units = await edits.touched(ledger, local, before, after)
        if units is not None and honest:
            units = replace(units, calls=await edits.new_calls(ledger, local, after, units))
    except TimeoutError:
        session._debug.info(f"honesty: codalu did not name the units of {path} in time")
    except CodaluError as exc:
        await _failed(session, checkout, exc)
    return units


async def _outlines_of(
    session: Session, texts: Mapping[str, Sequence[str]]
) -> dict[str, dict[str, list[OutlineUnit]]]:
    """Outline texts that files have or had, such as between two edits.

    codalu parses each text by itself (`lookups.parse`). No view is needed, so this waits
    for no other question of the session.

    Side effects: those of `_ledger`; a failure is noted (`_failed`) and costs the rest of
    that checkout's texts their outlines.

    Args:
        session: The session.
        texts: Path, as a review names it -> the texts of that file to outline.

    Returns:
        Path -> text -> its units. A text is missing when the session does not use codalu in
        the file's checkout, when codalu does not read the language, when the text does not
        parse, and after a failure.
    """
    by_checkout: dict[Path, tuple[Checkout, list[tuple[str, str]]]] = {}
    for path in texts:
        if texts[path]:
            checkout, local = dependents._checkout_path(session, path)
            by_checkout.setdefault(checkout.root, (checkout, []))[1].append((path, local))
    found: dict[str, dict[str, list[OutlineUnit]]] = {}
    for checkout, entries in by_checkout.values():
        ledger = await _ledger(session, checkout)
        if ledger is None:
            continue
        try:
            for path, local in entries:
                for text in texts[path]:
                    units = await lookups.parse(ledger, local, text)
                    if units is not None:
                        found.setdefault(path, {})[text] = units
        except CodaluError as exc:
            await _failed(session, checkout, exc)
    return found


async def _uses(
    session: Session, files: Sequence[ReviewFile], plans: Mapping[str, UnitPlan]
) -> dict[tuple[str, str], UnitUses]:
    """Ask codalu what each unit to judge calls or reads, for the unit's review task.

    The question is put to a view with the text the review read of each planned file.
    `_outlines` outlines the same texts, so the names of the plan are the names of that view.

    Side effects: those of `_ledger` and `ViewLedger.present`; a failure is noted
    (`_failed`) and costs the units of that checkout this part of their tasks. Writes one
    line to the debug log at level INFO: how many units were asked about, how many
    definitions and unresolved expressions came back, and the time.

    Args:
        session: The session.
        files: The files of the review.
        plans: Path -> the plan of each file that is judged unit by unit (`_unit_plans`).

    Returns:
        (path, unit) -> what the unit uses, for each unit of `UnitPlan.judge` that uses
        something. A definition's file is named as the review names files. Empty where
        the session does not use codalu, and for a checkout after a failure.
    """
    by_checkout: dict[Path, tuple[Checkout, list[tuple[ReviewFile, str]]]] = {}
    for file in files:
        plan = plans.get(file.path)
        if plan is not None and plan.judge:
            checkout, local = dependents._checkout_path(session, file.path)
            by_checkout.setdefault(checkout.root, (checkout, []))[1].append((file, local))
    found: dict[tuple[str, str], UnitUses] = {}
    asked = 0
    started = time.monotonic()
    for checkout, entries in by_checkout.values():
        ledger = await _ledger(session, checkout)
        if ledger is None:
            continue
        try:
            async with ledger.lock:
                present = await ledger.present()
                texts: dict[str, str | None] = {local: _as_read(file) for file, local in entries}
                async with ledger.derived(present, texts) as view:
                    for file, local in entries:
                        # The review names files from the session's directory, codalu
                        # from the checkout's root.
                        above = file.path[: -len(local)] if file.path.endswith(local) else ""
                        module = await lookups.module_of(ledger, view, local)
                        for name in plans[file.path].judge:
                            asked += 1
                            answer = await lookups.uses(ledger, view, local, name, module)
                            if answer is None or not (answer.callees or answer.unresolved):
                                continue
                            found[file.path, name] = UnitUses(
                                tuple(
                                    Used(
                                        used.target,
                                        above + used.path,
                                        "\n".join(p for p in (used.signature, used.doc) if p),
                                    )
                                    for used in answer.callees
                                ),
                                answer.unresolved,
                            )
        except CodaluError as exc:
            await _failed(session, checkout, exc)
    if asked:
        session._debug.info(
            f"honesty: review: codalu named what {asked} unit(s) use: "
            f"{sum(len(uses.used) for uses in found.values())} definition(s) with their "
            f"contract, {sum(len(uses.unresolved) for uses in found.values())} expression(s) "
            "not resolved",
            took=time.monotonic() - started,
        )
    return found
