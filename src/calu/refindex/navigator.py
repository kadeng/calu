"""The interface to a code navigator, and the reference index built on any navigator.

A code navigator is a program that understands the code of one language and can answer
four questions about a position in a file, as an editor asks them:

    references(position)       where is the name at this position used?
    definitions(position)      where is the name at this position defined?
    implementations(position)  which methods implement or override the method defined here?
    symbols(name)              where are functions and methods of this exact name defined?

A language server answers all four (`calu.refindex.lsp.LspNavigator`). `CodeNavigator` names
only these questions and the bookkeeping around them (start, readiness, changed files,
close), so another program that can answer them, such as jedi or a code index with type
information, can replace the language server without a change anywhere else.

`NavigatorIndex` turns a navigator into a reference index (`ReferenceIndex`) and a resolver
(`Resolver`):

1. **References of a unit**: the references of the unit's name, plus the references of each
   base-class or Protocol method that the unit implements. A call `store.save()` where
   `store` is only known by its base type is a reference of the base method, so it would
   otherwise be missed. The base methods are found by asking `symbols` for the unit's name
   and then `implementations` of each match.
2. **Resolving a place**: `definitions` at the place. If one of them is the unit, the place
   refers to it. If all of them are somewhere else, it does not. If there is none, the
   navigator does not know.

A navigator that is not ready answers with too little and without an error (measured with
basedpyright, `agent/records/notes/spike-results.md`). So `NavigatorIndex` marks every answer
of a navigator that
is not ready as not complete, and never resolves a place with it.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import anyio

from calu.refindex.model import PLACE_TEXT_CHARS, Place, Referrers, Resolution, Unit


@dataclass(frozen=True)
class Position:
    """A position in a file: where a name begins."""

    path: str
    """The file, relative to the project directory. For a position outside the project (a
    library, the standard library) the absolute path, and `outside` is True."""
    line: int
    """The line (1-based)."""
    column: int
    """The column of the name's first character (0-based)."""
    outside: bool = False
    """True for a position that is not in the project directory."""


class NavigatorError(Exception):
    """The navigator cannot be started, or failed to answer a question."""


@dataclass(frozen=True)
class OutlineUnit:
    """One unit of a file as a navigator outlines it.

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


def nested_names(units: Sequence[OutlineUnit]) -> list[OutlineUnit]:
    """Name each unit of one file after the units its lines lie inside.

    A navigator may name only the immediate container of a unit: `greet.inner` for a
    function inside the method `Greeter.greet`. The names must tell the units of a file
    apart, so the nesting is read from the lines instead.

    Args:
        units: The units of one file as a navigator named them.

    Returns:
        The same units, outer ones before the ones inside them (by first line, then the
        longer one first). The name of a unit whose lines lie inside another unit's is
        that unit's name, a dot, and its own last name part; a name that already begins
        that way is kept. Of two units with the same lines, the later one counts as inside.
    """
    ordered = sorted(units, key=lambda unit: (unit.first_line, -unit.last_line))
    named: list[OutlineUnit] = []
    for unit in ordered:
        around = [
            outer
            for outer in named
            if outer.first_line <= unit.first_line and unit.last_line <= outer.last_line
        ]
        name = unit.name
        if around and not name.startswith(around[-1].name + "."):
            name = f"{around[-1].name}.{name.rpartition('.')[2]}"
        named.append(OutlineUnit(name, unit.first_line, unit.last_line))
    return named


class CodeNavigator(Protocol):
    """A program that answers questions about names in the code of one language.

    Every question is about the files as they are on disk now, except an `outline` that is
    given a text. The methods block until the answer is there; `NavigatorIndex` calls them
    from a worker thread, one at a time.
    """

    def covers(self, path: str) -> bool:
        """Say whether the navigator understands a file.

        Args:
            path: The file, relative to the project directory.

        Returns:
            True for a file of its language.
        """
        ...

    def start(self) -> None:
        """Start the navigator if it does not run yet, and wait until it is ready.

        The wait has a time limit; after it the navigator runs but is not `ready`.

        Raises:
            NavigatorError: If it is not installed or cannot be started.
        """
        ...

    def outline(self, path: str, text: str | None = None) -> list[OutlineUnit]:
        """List the units a file defines, with the lines each one spans.

        Args:
            path: The file, relative to the project directory.
            text: The text to outline as that file, for example an earlier content of it;
                None for the file as it is on disk. The navigator's knowledge of the file
                on disk is the same afterwards.

        Returns:
            Its functions, methods, classes and other types, outer ones before the ones
            inside them.

        Raises:
            NavigatorError: If the navigator fails or cannot read the file.
        """
        ...

    @property
    def ready(self) -> bool:
        """Say whether the navigator has read the whole project.

        Returns:
            True when it has. A navigator that is not ready may answer with too little.
        """
        ...

    def references(self, at: Position) -> list[Position]:
        """List the uses of the name at `at`, without its definition.

        Args:
            at: The position of a name, usually of a definition.

        Returns:
            The positions of the uses inside the project.

        Raises:
            NavigatorError: If the navigator fails.
        """
        ...

    def definitions(self, at: Position) -> list[Position]:
        """List where the name at `at` is defined.

        Args:
            at: The position of a name.

        Returns:
            The definitions, inside or outside the project; empty if the navigator does not
            know.

        Raises:
            NavigatorError: If the navigator fails.
        """
        ...

    def implementations(self, at: Position) -> list[Position]:
        """List the methods that implement or override the method defined at `at`.

        Args:
            at: The position of a method's name in its definition.

        Returns:
            The positions of their names, inside the project.

        Raises:
            NavigatorError: If the navigator fails.
        """
        ...

    def symbols(self, name: str) -> list[Position]:
        """List the functions and methods whose name is exactly `name`.

        Args:
            name: The bare name.

        Returns:
            The positions of their names in their definitions, inside the project.

        Raises:
            NavigatorError: If the navigator fails.
        """
        ...

    def changed(self, paths: list[str]) -> None:
        """Note that files were written, created or deleted. Never raises.

        Args:
            paths: The files, relative to the project directory.
        """
        ...

    def close(self) -> None:
        """Stop the navigator. Never raises."""
        ...


NOT_READY = (
    "The code navigator did not report that it has read the project, so references may be missing."
)
"""The problem of an answer from a navigator that is not ready."""


@dataclass
class NavigatorIndex:
    """A reference index and a resolver on a code navigator (see the module docstring).

    Use it as a context manager, or call `close`, so that the navigator is stopped.
    """

    root: Path
    """The project directory."""
    navigator: CodeNavigator
    """The program that answers the questions."""
    _one_at_a_time: anyio.Lock = field(default_factory=anyio.Lock, init=False, repr=False)

    def __enter__(self) -> NavigatorIndex:
        """Enter the context; the navigator starts with the first question.

        Returns:
            The index.
        """
        return self

    def __exit__(self, *_exc: object) -> None:
        """Stop the navigator.

        Args:
            *_exc: The exception of the block, unused.
        """
        self.close()

    def close(self) -> None:
        """Stop the navigator. Never raises."""
        self.navigator.close()

    def changed(self, paths: list[str]) -> None:
        """Pass on that files were written, created or deleted. Never raises.

        Args:
            paths: The files, relative to the project directory.
        """
        self.navigator.changed(paths)

    async def outline_of(self, path: str, text: str | None = None) -> list[OutlineUnit] | None:
        """Outline a file, or a text as that file, in a worker thread, one question at a time.

        Side effects: starts the navigator if needed.

        Args:
            path: The file, relative to the project directory.
            text: The text to outline as that file; None for the file on disk.

        Returns:
            The units (`CodeNavigator.outline`); None if the navigator is not installed,
            failed, or does not read that kind of file.
        """

        def ask() -> list[OutlineUnit] | None:
            """Start the navigator and ask it.

            Returns:
                As `outline_of`.
            """
            if not self.navigator.covers(path):
                return None
            try:
                self.navigator.start()
                return self.navigator.outline(path, text)
            except NavigatorError:
                return None

        async with self._one_at_a_time:
            return await anyio.to_thread.run_sync(ask)

    async def units_around(self, places: Sequence[tuple[str, int]]) -> list[str | None]:
        """Name the unit around each of some lines, from the navigator's outline of the files.

        This gives every language the granularity its navigator has: the function, method
        or type around a use, not the whole file.

        Side effects: starts the navigator if needed and asks it for the outline of each
        file once, in a worker thread, one question at a time.

        Args:
            places: (file relative to the project directory, 1-based line) per place.

        Returns:
            Per place, in the same order: the dotted name of the innermost unit whose lines
            contain the place; "" for a line outside every unit; None if the navigator
            could not outline the file (it is not installed, failed, or does not read that
            kind of file).
        """
        async with self._one_at_a_time:
            return await anyio.to_thread.run_sync(self._units_around, list(places))

    def _units_around(self, places: list[tuple[str, int]]) -> list[str | None]:
        """Implement `units_around`; blocks while the navigator works.

        Args:
            places: As `units_around`.

        Returns:
            As `units_around`.
        """
        outlines: dict[str, list[OutlineUnit] | None] = {}
        found: list[str | None] = []
        for path, line in places:
            if path not in outlines:
                try:
                    self.navigator.start()
                    outlines[path] = self.navigator.outline(path)
                except NavigatorError:
                    outlines[path] = None
            units = outlines[path]
            if units is None:
                found.append(None)
                continue
            inside = [unit for unit in units if unit.first_line <= line <= unit.last_line]
            # The innermost unit is the one that begins last and ends first.
            inside.sort(key=lambda unit: (unit.first_line, -unit.last_line))
            found.append(inside[-1].name if inside else "")
        return found

    async def referrers(self, unit: Unit) -> Referrers:
        """Find the places that reference `unit`, in a worker thread, one question at a time.

        Side effects: those of `find`.

        Args:
            unit: The unit.

        Returns:
            As `find`.
        """
        async with self._one_at_a_time:
            return await anyio.to_thread.run_sync(self.find, unit)

    def find(self, unit: Unit) -> Referrers:
        """Find the places that reference `unit`; blocks while the navigator works.

        Side effects: starts the navigator if needed; reads the project's files for the text
        of each place.

        Args:
            unit: The unit; its `line` must be known.

        Returns:
            The references of the unit and of every base-class or Protocol method it
            implements, as referrers; none unclear. Not `complete`, with the reason, when the
            navigator cannot be started, fails, is not ready, or the unit's name is not on
            its line.
        """
        try:
            self.navigator.start()
            own = Position(unit.path, unit.line, self._column(unit.path, unit.line, unit.name))
            found = set(self.navigator.references(own))
            for base in self._bases(unit, own):
                found |= set(self.navigator.references(base))
        except NavigatorError as exc:
            return Referrers(complete=False, problem=str(exc))
        spots = sorted(
            (spot.path, spot.line, spot.column)
            for spot in found
            if not spot.outside and (spot.path, spot.line) != (unit.path, unit.line)
        )
        places = tuple(self._place(*spot) for spot in spots)
        if not self.navigator.ready:
            return Referrers(referrers=places, complete=False, problem=NOT_READY)
        return Referrers(referrers=places)

    async def resolve(self, place: Place, unit: Unit) -> Resolution:
        """Say what the name at `place` refers to, in a worker thread, one question at a time.

        Side effects: those of `resolve_blocking`.

        Args:
            place: An occurrence of the unit's name.
            unit: The unit that was asked about.

        Returns:
            As `resolve_blocking`.
        """
        async with self._one_at_a_time:
            return await anyio.to_thread.run_sync(self.resolve_blocking, place, unit)

    def resolve_blocking(self, place: Place, unit: Unit) -> Resolution:
        """Ask where the name at `place` is defined, and compare that with `unit`.

        Side effects: starts the navigator if needed.

        Args:
            place: An occurrence of the unit's name.
            unit: The unit; its `line` must be known.

        Returns:
            `UNIT` if one of the definitions is the unit; `OTHER` if there are definitions
            and none is the unit (one outside the project included); `UNKNOWN` if there is
            none, the navigator does not cover the file, is not ready, or fails. A call
            through a base class is defined at the base method and so is `OTHER` here;
            `find` is what reports such calls.
        """
        if not self.navigator.covers(place.path):
            return Resolution.UNKNOWN
        try:
            self.navigator.start()
            if not self.navigator.ready:
                return Resolution.UNKNOWN
            found = self.navigator.definitions(Position(place.path, place.line, place.column))
        except NavigatorError:
            return Resolution.UNKNOWN
        if not found:
            return Resolution.UNKNOWN
        if any(
            not spot.outside and (spot.path, spot.line) == (unit.path, unit.line) for spot in found
        ):
            return Resolution.UNIT
        return Resolution.OTHER

    def _bases(self, unit: Unit, own: Position) -> list[Position]:
        """Find the base-class and Protocol methods that the unit implements.

        Args:
            unit: The unit.
            own: The position of the unit's name in its definition.

        Returns:
            Each function or method of the same name whose implementations include the unit.

        Raises:
            NavigatorError: If the navigator fails.
        """
        bases: list[Position] = []
        for symbol in self.navigator.symbols(unit.name):
            if (symbol.path, symbol.line) == (own.path, own.line):
                continue
            if any(
                (spot.path, spot.line) == (own.path, own.line)
                for spot in self.navigator.implementations(symbol)
            ):
                bases.append(symbol)
        return bases

    def _column(self, path: str, line: int, name: str) -> int:
        """Find the column of a name on a line of a file of the project.

        Args:
            path: The file, relative to the project directory.
            line: The 1-based line.
            name: The bare name.

        Returns:
            The 0-based column of its first occurrence as a whole word.

        Raises:
            NavigatorError: If the file cannot be read or the name is not on that line.
        """
        column = name_column(self.root, path, line, name)
        if column is None:
            raise NavigatorError(f"{name} is not on line {line} of {path}.")
        return column

    def _place(self, path: str, line: int, column: int) -> Place:
        """Build the place of one reference, with the text of its line.

        Args:
            path: The file, relative to the project directory.
            line: The 1-based line.
            column: The 0-based column.

        Returns:
            The place; its text is "" if the file or the line cannot be read.
        """
        try:
            lines = (self.root / path).read_text("utf-8", errors="replace").splitlines()
            text = lines[line - 1].strip()[:PLACE_TEXT_CHARS]
        except OSError, IndexError:
            text = ""
        return Place(path, line, column, text)


def name_column(root: Path, path: str, line: int, name: str) -> int | None:
    """Find the column of a name on one line of a file.

    Args:
        root: The project directory.
        path: The file, relative to `root`.
        line: The 1-based line.
        name: The bare name.

    Returns:
        The 0-based column of its first occurrence as a whole word; None if the file or the
        line cannot be read or the name is not there.
    """
    if line < 1:
        return None
    try:
        text = (root / path).read_text("utf-8", errors="replace").splitlines()[line - 1]
    except OSError, IndexError:
        return None
    found = re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", text)
    return found.start() if found else None
