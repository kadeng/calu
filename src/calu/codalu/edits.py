"""What an edit does to the units of its file, asked of codalu before the edit is written.

calu parses no code (requirement 124). It has two texts, the file before and after an edit:

    before ──► codalu `parse` ──► units with their lines ─┐
                                                          ├─► `edited_units`: the units
    after  ──► codalu `parse` ──► units with their lines ─┘    whose own lines differ
    after  ──► codalu `callees`, in a view of the project ──► what they call now

The checkers see the names, the signatures and the documentation, and judge what the change
means. A session asks through `calu.session.codalu_link._edited_units`, and the evaluations of
the checkers through `edited_in`, so that both show a checker the same.
"""

from pathlib import Path

import anyio

from calu.codalu import lookups
from calu.codalu.binary import locate
from calu.codalu.scope import scope_of
from calu.codalu.service import CodaluService
from calu.codalu.views import ViewLedger
from calu.codalu.worker import CodaluError
from calu.refindex.launch import confined
from calu.refindex.search import checkout_files
from calu.unit_texts import TOP, EditedUnits, NewCall, OutlineUnit, edited_units

PARSE_TIMEOUT_S = 5.0
"""Longest an edit waits for the units of its file. After that the checkers judge the edit
without them, as they do for a file in a language codalu does not read."""

CALLS_TIMEOUT_S = 2.0
"""Time limit for finding the units an edit makes others call. A lookup of another task may hold
the views, and the checkers can read a called unit themselves. The wait can be longer: a
listing of the checkout's files and a request that makes or frees a view, such as the first
opening of the checkout, are waited for to their end (`CodaluService.call`)."""

CALLERS_ASKED = 12
"""For how many units of one edit codalu is asked what they call."""


async def touched(ledger: ViewLedger, local: str, before: str, after: str) -> EditedUnits | None:
    """Ask codalu which units of a file an edit touches.

    This needs no view of the project.

    Args:
        ledger: The checkout's ledger.
        local: The file, relative to the checkout's root.
        before: Its text before the edit; "" for a new file.
        after: Its text after the edit.

    Returns:
        The units, without the ones they call. None if codalu does not read the file or one
        of the texts has a syntax error.

    Raises:
        CodaluLost: No reply came.
        TimeoutError: codalu took longer than `PARSE_TIMEOUT_S`.
    """
    with anyio.fail_after(PARSE_TIMEOUT_S):
        was = await lookups.parse(ledger, local, before) if before else []
        now = await lookups.parse(ledger, local, after)
    return None if was is None or now is None else edited_units(before, after, was, now)


async def new_calls(
    ledger: ViewLedger, local: str, after: str, units: EditedUnits
) -> tuple[NewCall, ...]:
    """Ask codalu which units of the project the units of an edit call for the first time.

    A unit does what the units it calls do. The diff shows the new call and not what the
    called unit does, so the checkers get its signature and documentation.

    Side effects: those of `ViewLedger.present`; derives one view with the file as it will
    be. Holds the ledger's lock meanwhile.

    Args:
        ledger: The checkout's ledger.
        local: The file, relative to the checkout's root.
        after: Its text after the edit.
        units: The units the edit touches and adds; at most `CALLERS_ASKED` are asked about.

    Returns:
        The called units, in the order of their first call. Left out is a unit that the edit
        touches or adds itself. After `CALLS_TIMEOUT_S` only the ones found until then; a
        step that cannot be broken off can make it take longer (see there).

    Raises:
        CodaluError: A request to codalu failed.
    """
    old = [unit.name for unit in units.touched if unit.name != TOP]
    own = [*old, *(unit.name for unit in units.added)]
    called: dict[tuple[str, str], tuple[OutlineUnit, list[str]]] = {}
    if own:
        with anyio.move_on_after(CALLS_TIMEOUT_S):
            async with ledger.lock:
                present = await ledger.present(also=[local])
                async with ledger.derived(present, {local: after}) as view:
                    module = await lookups.module_of(ledger, view, local)
                    for name in own[:CALLERS_ASKED]:
                        target = f"{module}.{name}"
                        had = await lookups.callees(ledger, present, target) if name in old else {}
                        for key, unit in (await lookups.callees(ledger, view, target)).items():
                            if key not in had and not (key[0] == local and key[1] in own):
                                called.setdefault(key, (unit, []))[1].append(name)
    return tuple(
        NewCall(path, unit, tuple(callers)) for (path, _name), (unit, callers) in called.items()
    )


async def edited_in(
    root: Path, local: str, before: str, after: str, binary: str = ""
) -> EditedUnits | None:
    """Say what an edit does to the units of its file, for a project without a session.

    Side effects: starts a codalu worker for the directory, which reads its files, and stops
    it.

    Args:
        root: The project's directory.
        local: The file, relative to it.
        before: Its text before the edit; "" for a new file.
        after: Its text after the edit.
        binary: The path of the codalu program; "" for the one in calu's package.

    Returns:
        The units with the ones they call for the first time. None if there is no codalu
        program, codalu does not read the file, or it gave no answer.
    """
    program = locate(binary)
    if program is None:
        return None
    service = CodaluService(root, program, confined)
    ledger = ViewLedger(
        service, lambda also: scope_of([*checkout_files(root).names, *also], lambda _name: False)
    )
    try:
        units = await touched(ledger, local, before, after)
        if units is None:
            return None
        calls = await new_calls(ledger, local, after, units)
        return EditedUnits(units.touched, units.added, units.removed, calls)
    except CodaluError, TimeoutError:
        return None
    finally:
        await service.close()
