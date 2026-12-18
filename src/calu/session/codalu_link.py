"""A session's use of codalu: one view ledger per checkout, and the outlines of files.

The functions take the session as their first argument. `honesty.codalu.mode` decides
whether a session uses codalu at all. With "shadow" or "enforce" it does: `_ledger` gives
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

from collections.abc import Sequence
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from calu.checkouts import Checkout
from calu.codalu import lookups
from calu.codalu.binary import SHIPPED, locate
from calu.codalu.scope import Scope, scope_of
from calu.codalu.service import SHARED
from calu.codalu.views import ViewLedger
from calu.codalu.worker import CodaluError, CodaluUnusable
from calu.dependents import UnitsAround
from calu.honesty import ReviewFile
from calu.protocol.messages import Log
from calu.refindex.launch import confined
from calu.refindex.search import checkout_files
from calu.session import dependents, events
from calu.unit_texts import OutlineUnit

if TYPE_CHECKING:
    from calu.session.core import Session


CODALU_OFF = (
    "honesty: codalu is not used in this session ({why}). calu's word search finds the code "
    "that uses a changed unit, and files are outlined without codalu"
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

    def left_out(name: str) -> bool:
        """Say whether the honesty checks leave a file of the checkout out.

        Args:
            name: The file, relative to the checkout's root.

        Returns:
            What the checkout's honesty state says; False without a state.
        """
        if state is None:
            return False
        return state.left_out(state.key(root / name), found.by_git and name in listed)

    return scope_of([*found.names, *also], left_out)


async def _failed(session: Session, checkout: Checkout, exc: CodaluError) -> None:
    """Take note of a request to codalu that gave no usable answer. Never raises.

    Side effects: an unusable program switches codalu off for the session, with one
    warning (`_switch_off`). When the checkout's ledger has given up, one warning says so.
    Every failure is written to the session's debug log.

    Args:
        session: The session.
        checkout: The checkout the request was about.
        exc: What the request raised.
    """
    session._debug.info(f"honesty: codalu: {checkout.root}: {type(exc).__name__}: {exc}")
    if isinstance(exc, CodaluUnusable):
        await _switch_off(session, str(exc))
        return
    ledger = session._codalu.get(checkout.root)
    if ledger is not None and ledger.given_up and checkout.root not in session._codalu_gave_up:
        session._codalu_gave_up.add(checkout.root)
        await events._emit_safely(
            session,
            Log(level="warning", message=CODALU_GAVE_UP.format(root=checkout.root, why=exc)),
        )


async def _switch_off(session: Session, why: str) -> None:
    """Stop using codalu in this session and say so once.

    Side effects: sets `Session._codalu_off`, gives the ledgers back and emits one `log`
    event of level "warning".

    Args:
        session: The session.
        why: The reason, for the warning.
    """
    if session._codalu_off:
        return
    session._codalu_off = why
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
        not use codalu in its checkout, when codalu has no facts for one of the two texts
        (another language, a text that does not parse, a file outside the scope), and
        after a failure.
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
                read = [(file, local) for file, local in entries if ledger.reads(local)]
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
