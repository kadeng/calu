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
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import anyio

from calu.checkers.unit_check import UnitUses, Used
from calu.checkouts import Checkout
from calu.codalu import lookups
from calu.codalu.binary import SHIPPED, locate
from calu.codalu.lookups import Impact, Site
from calu.codalu.scope import Scope, scope_of
from calu.codalu.service import SHARED
from calu.codalu.shadow import ShadowRow, compare
from calu.codalu.sweep import Sweep, Swept, Target
from calu.codalu.views import ViewLedger
from calu.codalu.worker import CodaluError, CodaluUnusable
from calu.config import default_model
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
from calu.session import dependents, events
from calu.session.shared import log
from calu.unit_ledger import UnitPlan
from calu.unit_texts import OutlineUnit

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
            SHARED.acquire(root, binary, confined), partial(_scope, session, checkout)
        )
        session._codalu[root] = ledger
    return None if ledger.given_up else ledger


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

    return scope_of([*found.names, *also], left_out)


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

    The graph is a view and blocks nothing, so this index asks codalu also in shadow mode.
    It brings the present view up to date before each question: another task of the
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
        or default_model(cfg.claude.use_bedrock)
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


def _with_carried(root: Path, impact: Impact) -> Impact:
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

    readers = users_of_bound_names(root, [place(site) for site in sources])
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


async def _users(
    session: Session, checkout: Checkout, ledger: ViewLedger, change: ContractChange
) -> tuple[Impact | None, Swept | None]:
    """Ask codalu for the users of a changed unit, and the sweep about its unknown sites.

    The answer is without the undecided places in code of another language
    (`_within_language`), and has calu's own sites for names bound outside function
    bodies added (`_with_carried`).

    The sweep's model is asked only with `honesty.dependents_judge` on, which is the
    setting that allows model calls for this lookup, and only if an unknown site decides
    whether a unit is judged again (`Impact.undecided`). It is not asked about a unit the
    language calls by convention (`_by_convention`): codalu's answer is not used for it.

    The model is shown lines read from disk. To know that these are the lines codalu
    reported the sites on, the present view is brought up to date a second time after the
    read: another view means the disk changed in between, and then the model is not asked.

    Side effects: those of `ViewLedger.present`, twice when a sweep is due; reads the
    files of the unknown sites; model calls (`Sweep.triage`), made without the ledger's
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
    async with ledger.lock:
        present = await ledger.present()
        unit = Unit(change.path, change.qualname, change.line)
        impact = await lookups.impact(ledger, present, unit)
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
        # The model has to know what the unit's class inherits from: a place whose object
        # is declared as one of those classes may well use the unit.
        lineage = await lookups.lineage(ledger, present, impact.target)
        paths = {site.path for site in undecided}
        lines = await anyio.to_thread.run_sync(_read_lines, checkout.root, paths)
        if await ledger.present() != present:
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
    notes = ["from codalu", _sweep_note(swept)]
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


async def _counting(
    ledger: ViewLedger, view: str, target: str
) -> tuple[dict[tuple[str, int, int], str], list[str] | None]:
    """Find the places of a view that count as uses of a unit.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        target: codalu's id of the unit; "" for none.

    Returns:
        (file, line, column) -> the unit around the place, for every site codalu did not
        rule out; and the files codalu could not read fully for this answer
        (`Impact.unread`), None if its answer is incomplete without naming a file. Both
        are empty for no unit and for a unit the view does not have.

    Raises:
        CodaluLost: No reply came.
    """
    impact = await lookups.impact_of(ledger, view, target) if target else None
    if impact is None:
        return {}, []
    places = {
        (site.path, site.line, site.column): site.unit
        for site in impact.sites
        if site.answer != "ruled_out"
    }
    return places, impact.unread()


def _as_read(file: ReviewFile) -> str:
    """Return the text of a review's file as the review read it.

    Args:
        file: The file of the review.

    Returns:
        The whole text: `text` for a file shown whole, `content` for one shown as a diff.
    """
    return file.text if file.whole else file.content


async def _rebound(session: Session, files: Sequence[ReviewFile]) -> tuple[list[Rebound], set[str]]:
    """Find the unchanged code whose names mean another unit since the files were judged.

    Only with `honesty.codalu.mode` "enforce". A file can change what a name means without
    changing any contract: `from a import f` becomes `from b import f`, or a class gets
    another base class. Code elsewhere that uses the name now runs something else, and its
    own text is the same as before (`lib/codalu/CALU_INTEGRATION_DESIGN.md`, section 6.3).

    For each checkout, two views are derived from the present one: the files as the review
    read them, and as they were at their settled content (a file without one is absent).
    codalu names the names that mean another unit in the later view
    (`lookups.rebindings`). For the unit a name meant and the unit it means now, the
    places that count as a use are compared between the two views:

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

    A file of the review can hold such code without having changed the name itself: it
    is in the review for another edit, and its unit that uses the name has the text it
    had.

    A checkout is not asked about when each of its files in the review has the text of its
    settled content, as the files have that are in a review only because a unit of
    theirs is judged again. The two views would hold the same texts, so no name could
    mean another unit.

    Side effects: those of `_ledger` and `ViewLedger.present`; for a coverage gap those
    of `_searched`, while the ledger's lock is held; a failure of codalu is noted
    (`_failed`). In "enforce" mode one line of the debug log at level INFO says how many
    such names were found, for how many files the lookup failed, and the time.

    Args:
        session: The session.
        files: The files of the review, from a plan made with `from_settled`.

    Returns:
        One entry per pair of old and new unit that has code to judge again; and the
        files, as the review names them, of each checkout where the lookup failed. Those
        files must not settle: the next review asks again. Both are empty without
        "enforce" and for a checkout where the session does not use codalu.
    """
    if session.config.honesty.codalu.mode != "enforce":
        return [], set()
    started = time.monotonic()
    by_checkout: dict[Path, tuple[Checkout, list[tuple[ReviewFile, str]]]] = {}
    for file in files:
        checkout, local = dependents._checkout_path(session, file.path)
        by_checkout.setdefault(checkout.root, (checkout, []))[1].append((file, local))
    found: list[Rebound] = []
    failed: set[str] = set()
    for checkout, entries in by_checkout.values():
        if all(_as_read(file) == file.earlier for file, _local in entries):
            continue
        ledger = await _ledger(session, checkout)
        if ledger is None:
            continue
        try:
            async with ledger.lock:
                present = await ledger.present()
                read = [
                    (file, local)
                    for file, local in entries
                    if ledger.reads(local)
                    and await lookups.outline(ledger, present, local) is not None
                ]
                texts: dict[str, str | None] = {local: _as_read(file) for file, local in read}
                earlier: dict[str, str | None] = {local: file.earlier for file, local in read}
                async with (
                    ledger.derived(present, texts) as now,
                    ledger.derived(present, earlier) as before,
                ):
                    modules = {
                        await lookups.module_of(ledger, now, local): local for local in texts
                    }
                    pairs: dict[tuple[str, str], str] = {}
                    for row in await lookups.rebindings(ledger, before, now):
                        # The name of a changed file names the pair, if there is one.
                        mine = any(row.name.startswith(f"{module}.") for module in modules)
                        if (row.old, row.new) not in pairs or mine:
                            pairs[row.old, row.new] = row.name
                    for (old, new), name in pairs.items():
                        units: set[tuple[str, str]] = set()
                        unread: set[str] | None = set()
                        for target in (old, new):
                            was, _gaps = await _counting(ledger, before, target)
                            is_now, gaps = await _counting(ledger, now, target)
                            units |= {
                                (place[0], was.get(place, is_now.get(place, "")))
                                for place in was.keys() ^ is_now.keys()
                                if place[0] not in texts
                            }
                            if target == (new or old):
                                units |= {
                                    (place[0], unit)
                                    for place, unit in is_now.items()
                                    if place[0] in texts
                                }
                            unread = None if unread is None or gaps is None else unread | set(gaps)
                        module = max(
                            (m for m in modules if m and name.startswith(f"{m}.")),
                            key=len,
                            default="",
                        )
                        path = modules.get(module, "") if module else ""
                        local_name = name[len(module) + 1 :] if module else name
                        was_contract = await lookups.contract_of(ledger, before, old)
                        contract = await lookups.contract_of(ledger, now, new)
                        if unread is None or unread:
                            named = ContractChange(path, local_name, 0, was_contract, contract)
                            units |= await _searched(session, checkout, named, unread)
                        if units:
                            found.append(
                                Rebound(
                                    checkout,
                                    path,
                                    local_name,
                                    was_contract,
                                    contract,
                                    tuple(sorted(units)),
                                )
                            )
        except CodaluError as exc:
            await _failed(session, checkout, exc)
            failed.update(file.path for file, _local in entries)
    first = ", ".join(f"{entry.path}:{entry.name}" for entry in found[:5])
    session._debug.info(
        "honesty: review: names that mean another unit than in the judged state: "
        f"{len(found)} with code to judge again"
        + (f" (the first: {first})" if found else "")
        + (f"; the lookup failed for {len(failed)} file(s), which do not settle" if failed else ""),
        time.monotonic() - started,
    )
    return found, failed


async def _shadow(
    session: Session,
    checkout: Checkout,
    change: ContractChange,
    found: Dependents,
    search_ms: float,
) -> None:
    """Record what codalu would have found for a changed unit, beside what the search found.

    Only with `honesty.codalu.mode` "shadow", and only for a function, method or class: a
    change of a file's top level is looked up through its importers, which the search
    reads from the import statements themselves. Nothing here changes which units are
    judged again. Never raises.

    Side effects: those of `_ledger` and `_users`; stores one row
    (`SessionStore.add_codalu_shadow`), also when codalu has no answer or failed. A
    failure of codalu is noted (`_failed`). A row that cannot be stored is written to
    calu's log and does not count as a failure of the session's store. A stored row gets
    a line in the debug log at level DEBUG, with codalu's outcome and the time.

    Args:
        session: The session.
        checkout: The changed unit's checkout.
        change: The changed unit, with its file relative to the checkout's root.
        found: What calu's search found for it.
        search_ms: How long that took, in milliseconds.
    """
    if session.config.honesty.codalu.mode != "shadow" or not change.qualname:
        return
    try:
        ledger = await _ledger(session, checkout)
        if ledger is None:
            return
        row = ShadowRow(str(checkout.root), change.path, change.qualname, "no answer")
        started = anyio.current_time()
        try:
            impact, swept = await _users(session, checkout, ledger, change)
        except CodaluError as exc:
            await _failed(session, checkout, exc)
            row = replace(row, outcome="failed", problem=f"{type(exc).__name__}: {exc}")
        else:
            # A unit the language calls by convention stays "no answer": codalu's sites
            # do not say who uses it, so there is nothing to compare.
            if impact is not None and not _by_convention(change, impact):
                row = compare(
                    row.checkout,
                    row.path,
                    row.qualname,
                    found.units,
                    found.complete,
                    search_ms,
                    impact,
                    (anyio.current_time() - started) * 1000,
                    swept,
                )
        # Not through the recorder: a failed write there counts towards stopping the
        # session, and shadow mode must not be able to do that.
        await session.store.add_codalu_shadow(row)
        session._debug.debug(
            f"honesty: shadow: users of {change.cause}: row stored, codalu's outcome: "
            f"{row.outcome}",
            anyio.current_time() - started,
        )
    except Exception:
        log.exception("comparing codalu with the search failed")


async def _outlines(
    session: Session, files: Sequence[ReviewFile]
) -> dict[str, tuple[list[OutlineUnit], list[OutlineUnit]]]:
    """Outline the files of an honesty review with codalu, as they are read and as they were.

    For each checkout, two views are derived from the present one: one with the text the
    review read of each file, one with each file's earlier text. So an outline is of
    exactly the text the review cuts into own texts, whatever the disk holds meanwhile.

    Side effects: those of `_ledger` and `ViewLedger.present`; a failure is noted
    (`_failed`) and costs the files of that checkout their outlines.

    Args:
        session: The session.
        files: The files of the review, from a plan made with `from_settled`.

    Returns:
        Path -> (the units of the text read, the units of the earlier text; the latter is
        empty for a file without an earlier text). A file is missing when the session does
        not use codalu in its checkout, when codalu has no facts for the file on disk or
        for one of the two texts (another language, a text that does not parse, a file
        outside the scope), and after a failure.
    """
    by_checkout: dict[Path, tuple[Checkout, list[tuple[ReviewFile, str]]]] = {}
    for file in files:
        checkout, local = dependents._checkout_path(session, file.path)
        by_checkout.setdefault(checkout.root, (checkout, []))[1].append((file, local))
    found: dict[str, tuple[list[OutlineUnit], list[OutlineUnit]]] = {}
    for checkout, entries in by_checkout.values():
        ledger = await _ledger(session, checkout)
        if ledger is None:
            continue
        now: dict[str, list[OutlineUnit] | None] = {}
        before: dict[str, list[OutlineUnit] | None] = {}
        try:
            async with ledger.lock:
                present = await ledger.present()
                # codalu refuses a whole view when one replaced file is outside its scope
                # or in a language it does not read. So only the files it outlines in
                # the present view are replaced.
                read = [
                    (file, local)
                    for file, local in entries
                    if ledger.reads(local)
                    and await lookups.outline(ledger, present, local) is not None
                ]
                texts: dict[str, str | None] = {
                    local: file.text if file.whole else file.content for file, local in read
                }
                async with ledger.derived(present, texts) as view:
                    for local in texts:
                        now[local] = await lookups.outline(ledger, view, local)
                earlier: dict[str, str | None] = {
                    local: file.earlier for file, local in read if file.earlier is not None
                }
                async with ledger.derived(present, earlier) as view:
                    for local in earlier:
                        before[local] = await lookups.outline(ledger, view, local)
        except CodaluError as exc:
            await _failed(session, checkout, exc)
            continue
        for file, local in entries:
            units = now.get(local)
            were = [] if file.earlier is None else before.get(local)
            if units is not None and were is not None:
                found[file.path] = (units, were)
    return found


async def _uses(
    session: Session, files: Sequence[ReviewFile], plans: Mapping[str, UnitPlan]
) -> dict[tuple[str, str], UnitUses]:
    """Ask codalu what each unit to judge calls or reads, for the unit's review task.

    The question is put to a view with the text the review read of each planned file, as
    `_outlines` does, so the names of the plan are the names of that view.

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
