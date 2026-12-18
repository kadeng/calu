"""Questions calu asks codalu, answered in calu's own terms.

A view ledger (`calu.codalu.views`) sends requests and returns codalu's replies as they
are. The functions here ask one question each and turn the reply into what the rest of
calu works with: the units of a file (`calu.unit_texts.OutlineUnit`) and the unit around a
line.

Two outcomes look alike and are kept apart:

    codalu has no facts for the file   ->  None. Not a failure: the file is in a language
                                           codalu does not read, it is outside the scope,
                                           or it does not parse. The caller treats the
                                           file as it did without codalu.
    codalu gave no reply               ->  `CodaluLost` is raised. The whole batch is
                                           incomplete.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from calu.codalu.views import ViewLedger
from calu.codalu.worker import CodaluRefused
from calu.unit_texts import TOP, OutlineUnit

MODULE = "module"
"""The kind of an outline entry that is no unit of its own: the file's top level, and a
namespace, whose name only goes into the names of the units inside it."""


def outline_units(reply: Mapping[str, Any]) -> list[OutlineUnit]:
    """Read the units of a file from the reply to codalu's `outline` request.

    Args:
        reply: The reply.

    Returns:
        One unit per entry that is not of the kind `MODULE`, in codalu's order (by
        position in the file), with codalu's dotted name and the lines it spans. A second
        definition of a name in one scope, such as a property's setter, has codalu's
        suffix "#2".
    """
    return [
        OutlineUnit(str(entry["name"]), int(entry["line"]), int(entry["end_line"]))
        for entry in reply["units"]
        if entry["kind"] != MODULE
    ]


async def outline(ledger: ViewLedger, view: str, path: str) -> list[OutlineUnit] | None:
    """Ask codalu for the units of one file in a view.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        path: The file, relative to the checkout's root.

    Returns:
        The units (`outline_units`). None if codalu has no facts for the file: it refused
        the request, or the reply has a coverage gap that names the file, as for a file
        that does not parse.

    Raises:
        CodaluLost: No reply came.
    """
    try:
        reply = await ledger.ask("outline", view=view, path=path)
    except CodaluRefused:
        return None
    if any(gap.get("path") == path for gap in reply["coverage_gaps"]):
        return None
    return outline_units(reply)


def unit_around(units: Sequence[OutlineUnit], line: int) -> str:
    """Name the innermost unit of an outline that spans a line.

    Args:
        units: The units of a file.
        line: The 1-based line.

    Returns:
        The dotted name of the unit with the latest first line among those that span the
        line; `TOP` if none does.
    """
    inside = [unit for unit in units if unit.first_line <= line <= unit.last_line]
    return max(inside, key=lambda unit: unit.first_line).name if inside else TOP


async def units_around(
    ledger: ViewLedger, view: str, places: Sequence[tuple[str, int]]
) -> list[str | None]:
    """Name the unit around each of some lines, from codalu's outlines.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        places: (file relative to the checkout's root, 1-based line) per place.

    Returns:
        Per place the dotted name of the unit around it, `TOP` for the file's top level,
        and None if codalu has no facts for the file. Each file is asked for once.

    Raises:
        CodaluLost: No reply came.
    """
    outlines: dict[str, list[OutlineUnit] | None] = {}
    found: list[str | None] = []
    for path, line in places:
        if path not in outlines:
            outlines[path] = await outline(ledger, view, path)
        units = outlines[path]
        found.append(None if units is None else unit_around(units, line))
    return found
