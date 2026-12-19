"""The own text of each unit of a file, from the file's text and its outline.

Part of the per-unit honesty review (`agent/records/notes/unit-graph-design.md`, section 2).
A file's units are its functions, methods and classes as codalu outlines them
(`OutlineUnit`, from `calu.codalu.lookups.outline`), and its top level, named "". The own text of a
unit is the lines of its range without the lines of the units inside it. The comment and
attribute lines directly above a unit belong to it too (`ABOVE_STARTS`).

    1  import os                       ""
    2  class Greeter:                  Greeter
    3      '''Greets.'''               Greeter
    4      def greet(self):            Greeter.greet
    5          return "hello"          Greeter.greet
    6  print(Greeter().greet())        ""

So every line of the file belongs to exactly one unit. The own text of a class or function
changes when one of its own lines changes, or when a unit directly inside it appears,
disappears or gets another name: a class promises its methods. A method that is written
outside the lines of its type counts as inside it, by its name: `Basket.total` of a Rust
`impl` block belongs to `struct Basket` of the same file. The own text of the top
level changes only when one of its own lines changes (requirement 116). A function that
is added to a file, removed from it or renamed leaves the top level as it was, unless a
line of the top level uses that function, and the lookup of the function's users finds
such a line (`calu.session.review_runs._follow_unit`). Two contents of a file are compared
unit by unit, by name and own text (`differing`); no line numbers are compared, so a unit
that only moved is unchanged.

Nothing here reads a file, asks codalu or knows a programming language, and the module
imports nothing from calu.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

TOP = ""
"""The name of the unit that is a file's top level: its lines outside every other unit."""

NUMBERED = re.compile(r"#\d+(?=\.|$)")
"""The number an outline gives the second and later definitions of one name in a scope: a
property's setter is `Box.size#2`, a function inside it `Box.size#2.check`."""


def variants(names: Iterable[str], name: str) -> set[str]:
    """Choose the units of an outline that a unit's name stands for.

    calu's own parser of Python and the word search name a property's getter and its
    setter alike, `Box.size`, without saying which of the two they mean. An outline names
    the setter `Box.size#2`. So a name without a number stands for every definition of
    it.

    Args:
        names: The names of an outline's units.
        name: A unit's name, with numbers or without.

    Returns:
        `name` if the outline has it. For a name without a number also every unit of the
        outline that has this name once its numbers are removed. Empty if the outline has
        none of them.
    """
    plain = NUMBERED.sub("", name) == name
    return {unit for unit in names if unit == name or (plain and NUMBERED.sub("", unit) == name)}


@dataclass(frozen=True)
class OutlineUnit:
    """One unit of a file as its outline names it.

    A unit is what the honesty rules call one: something that can be executed and has a
    name and documentation of its own. Inside a file these are its functions, methods and
    classes (or the language's other types). The file's own top-level code is the module or
    script; it has no entry here and is named "".
    """

    name: str
    """Its dotted name in the file, by nesting: "Parser.parse"."""
    first_line: int
    """The first line it spans (1-based)."""
    last_line: int
    """The last line it spans."""


ABOVE_STARTS = ("//", "/*", "*", "#", "--", "@")
"""The line starts that belong to the definition below them when they stand directly above it.

They are the starts of a line comment and of a line of a block comment in most languages,
which covers a doc comment. They are also the starts of an attribute or annotation
(`#[derive(...)]`, `@Override`). An outline may leave such lines out of the unit's range.
A docstring's quotes are not in the list: a class's docstring can stand directly above its
first method."""


@dataclass(frozen=True)
class UnitText:
    """One unit of a file with its own text."""

    name: str
    """Its dotted name in the file; `TOP` for the top level. A second unit of the same name
    in the file is `name#2`, a third `name#3`, in the order of their first lines."""
    text: str
    """Its own lines, joined by line feeds. Where a unit begins whose parent it is, one
    line `[unit NAME]` stands for that unit. The top level's text has no such lines."""
    parent: str | None
    """The name of the unit directly around it; `TOP` for a unit at the top level; None for
    the top level itself. A unit at the top level whose dotted name puts it into another
    unit of the file has that unit as its parent: `Basket.total` of a Rust `impl` block
    has `Basket`."""


def own_texts(text: str, outline: Sequence[OutlineUnit]) -> dict[str, UnitText]:
    """Cut a file's text into the own texts of its units.

    Args:
        text: The file's text.
        outline: Its units with the lines each one spans (1-based, inclusive). A unit
            whose lines are not in the text is cut to the text's lines, and left out if
            nothing is left.

    Returns:
        Name -> the unit, the top level first, then the units by first line, an outer one
        before the ones inside it. The top level is always there, also with no line. A
        line that several units span belongs to the innermost; of two units with the same
        lines, the later one of `outline` counts as the inner one. The lines directly
        above a unit's first line that begin with one of `ABOVE_STARTS` belong to the
        unit too, unless a unit other than the enclosing one spans them. A unit's parent
        is the unit around its lines, or, for a unit at the top level, the unit of the
        file that its dotted name puts it into (`UnitText.parent`).
    """
    lines = text.splitlines()
    spans: list[tuple[str, int, int]] = []
    counts: dict[str, int] = {}
    ordered = sorted(
        enumerate(outline), key=lambda item: (item[1].first_line, -item[1].last_line, item[0])
    )
    for _index, unit in ordered:
        first, last = max(unit.first_line, 1), min(unit.last_line, len(lines))
        if first > last:
            continue
        counts[unit.name] = counts.get(unit.name, 0) + 1
        number = counts[unit.name]
        spans.append((unit.name if number == 1 else f"{unit.name}#{number}", first, last))
    owner = [TOP] * len(lines)
    parents: dict[str, str] = {}
    for name, first, last in spans:
        # Outer units come first, so the owner of the first line so far is the parent.
        parents[name] = owner[first - 1]
        owner[first - 1 : last] = [name] * (last - first + 1)
    starts: dict[int, list[str]] = {}
    for name, first, _last in spans:
        # The comment and attribute lines directly above a unit are its documentation.
        begin = first
        while (
            begin > 1
            and owner[begin - 2] == parents[name]
            and lines[begin - 2].lstrip().startswith(ABOVE_STARTS)
        ):
            begin -= 1
            owner[begin - 1] = name
        starts.setdefault(begin, []).append(name)
    parts: dict[str, list[str]] = {TOP: [], **{name: [] for name, _first, _last in spans}}
    for name, around in parents.items():
        # A unit can be written outside the unit its name puts it into: a method in a
        # Rust `impl` block is `Basket.total`, and the lines of `struct Basket` do not
        # span it. The type promises that method like a class promises one in its body.
        named = name.rpartition(".")[0]
        if around == TOP and named in parts:
            parents[name] = named
    for number, line in enumerate(lines, start=1):
        for name in starts.get(number, ()):
            # The top level names no unit of the file: it does not depend on which units
            # the file defines, only on the ones its own lines use.
            if parents[name] != TOP:
                parts[parents[name]].append(f"[unit {name}]")
        parts[owner[number - 1]].append(line)
    return {
        name: UnitText(name, "\n".join(own), None if name == TOP else parents[name])
        for name, own in parts.items()
    }


def differing(
    earlier: Mapping[str, UnitText], now: Mapping[str, UnitText]
) -> tuple[list[str], list[str]]:
    """Compare the units of two contents of one file by name and own text.

    Args:
        earlier: The units of the earlier content (`own_texts`).
        now: The units of the present content.

    Returns:
        (the names of `now` that `earlier` does not have or has with another own text, in
        the order of `now`; the names of `earlier` that `now` does not have, in the order
        of `earlier`). Own texts are compared without the trailing white space of their
        lines and without empty lines; indentation counts.
    """
    changed = [
        name
        for name, unit in now.items()
        if name not in earlier or _essence(earlier[name].text) != _essence(unit.text)
    ]
    removed = [name for name in earlier if name not in now]
    return changed, removed


def _essence(text: str) -> list[str]:
    """Reduce an own text to what a comparison looks at.

    Args:
        text: The own text.

    Returns:
        Its lines without trailing white space, the empty ones left out.
    """
    return [line.rstrip() for line in text.splitlines() if line.strip()]
