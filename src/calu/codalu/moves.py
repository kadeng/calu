"""What differs between two views of a checkout, and which units only moved.

A refactoring moves a function to another file and adapts the imports. For codalu the old
unit is gone, a new one is there, and every caller's import means another unit. Yet the code
that calls the function was judged against exactly this text, so it doesn't have to be judged
again (requirement 126).

    earlier view                      later view
      util.py   shorten    ──same──►    text.py   shorten      moved
      util.py   quote      ──other──►   text.py   quote        removed, and a new unit

A unit has moved when all of this holds (`Comparison.moved`):

- The outermost unit it is in has the same text at the new place, with everything inside it.
  A method whose text now stands in another class has not moved: both classes changed.
- Every class in it has the same base classes. The same text can inherit something else in
  another file.

That says nothing about who uses the unit. Code that called a local `open`, and calls the
builtin since the local one is in another file, has to be judged again. The caller compares
the users of both places for that (`calu.session.codalu_link._strays`).

The texts are cut by `calu.unit_texts` with codalu's outline, so nothing here knows a language.
"""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import anyio

from calu.codalu.lookups import MODULE, Outlines, outline_units
from calu.codalu.views import ViewLedger
from calu.codalu.worker import CodaluRefused
from calu.unit_texts import TOP, own_texts


@dataclass(frozen=True)
class Rebinding:
    """A name that meant one unit in an earlier view and means another in a later one.

    `from a import f` that became `from b import f` rebinds the name `f` of its module. A
    class that got another base class rebinds every method it inherits.
    """

    name: str
    """codalu's id of the name: its module and its dotted name there."""
    old: str
    """codalu's id of the unit the name meant; "" if it meant none."""
    new: str
    """codalu's id of the unit it means now; "" if it means none."""


@dataclass(frozen=True)
class Definition:
    """A function, method or class that only one of two views has."""

    id: str
    """codalu's id of the unit."""
    path: str
    """Its file, relative to the checkout's root."""
    name: str
    """Its dotted name in the file."""
    digest: str
    """codalu's hash of its own text. It leaves out some comments."""
    kind: str = ""
    """codalu's kind of the unit, such as "function", "method" or "class"."""


@dataclass(frozen=True)
class ViewChanges:
    """What differs between two views (codalu's `changes`)."""

    rebindings: tuple[Rebinding, ...]
    """The names with two different destinations, in codalu's order."""
    gone: tuple[Definition, ...]
    """The units only the earlier view has."""
    new: tuple[Definition, ...]
    """The units only the later view has."""


@dataclass(frozen=True)
class _Whole:
    """The outermost unit around a unit, or a whole file."""

    id: str
    """codalu's id of it."""
    below: str
    """What the unit's name has after it, such as ".run"; "" for the outermost unit itself."""
    texts: Mapping[str, str]
    """Name below it -> own text, for it ("") and every unit inside it."""


@dataclass
class _Side:
    """One of the two views, with what was read of it."""

    view: str
    """codalu's id of the view."""
    replaced: Mapping[str, str | None]
    """The files the view has another text of than the disk (`ViewLedger.derived`)."""
    outlines: Outlines
    """The outlines of the view."""
    units: dict[str, Mapping[str, str]] = field(default_factory=dict[str, Mapping[str, str]])
    """File -> the own text of each of its units, for the files asked for so far."""
    bases: Mapping[str, Sequence[str]] | None = None
    """Class -> its base classes, by codalu's ids; None before it was asked for."""


class Comparison:
    """An earlier and a later view of a checkout, compared name by name and unit by unit.

    Everything is asked for once, so a comparison is for one round only. The caller holds the
    ledger's lock.
    """

    def __init__(
        self,
        ledger: ViewLedger,
        before: tuple[str, Mapping[str, str | None]],
        now: tuple[str, Mapping[str, str | None]],
    ) -> None:
        """Ask nothing yet.

        Args:
            ledger: The checkout's ledger.
            before: The earlier view, and the files it was derived with
                (`ViewLedger.derived`).
            now: The same for the later view.
        """
        self._ledger = ledger
        self._before = _Side(*before, Outlines(ledger, before[0]))
        self._now = _Side(*now, Outlines(ledger, now[0]))
        self._known: dict[tuple[str, str], bool] = {}

    async def changes(self) -> ViewChanges:
        """Ask codalu what differs between the views.

        Returns:
            The answer.

        Raises:
            CodaluLost: No reply came.
            CodaluRefused: codalu refused the request.
        """
        reply = await self._ledger.ask("changes", old=self._before.view, new=self._now.view)
        rows = [
            Rebinding(str(row["name"]), str(row.get("old") or ""), str(row.get("new") or ""))
            for row in reply["bindings"]
        ]

        def only(side: str, other: str) -> tuple[Definition, ...]:
            """Choose the units one view has and the other lacks.

            Args:
                side: "old" or "new".
                other: The other one.

            Returns:
                The units, without the files' top levels.
            """
            return tuple(
                Definition(
                    str(row["id"]),
                    str(at["path"]),
                    str(at["unit"]["name"]),
                    str(at["unit"]["hash"]),
                    str(at["unit"]["kind"]),
                )
                for row in reply["units"]
                if not row[other] and (at := row[side]) and at["unit"]["kind"] != MODULE
            )

        return ViewChanges(
            tuple(row for row in rows if row.old != row.new),
            only("old", "new"),
            only("new", "old"),
        )

    async def moved(self, old: str, new: str) -> bool:
        """Say whether something of the earlier view only stands at another place now.

        Args:
            old: codalu's id of a unit, of a file's module or of something else in a file,
                such as a constant, in the earlier view.
            new: The same for the later view.

        Returns:
            For two units or two modules: whether the rule of this module holds. For
            something else in a file: whether it has the same name in two files with the same
            text. False for an empty id and for one codalu does not know.

        Raises:
            CodaluLost: No reply came.
        """
        if (old, new) not in self._known:
            # Classes that inherit from each other in a circle end here: they count as changed.
            self._known[old, new] = False
            self._known[old, new] = await self._moved(old, new)
        return self._known[old, new]

    async def edited(self, path: str, unit: str) -> bool:
        """Say whether a unit has another own text than in the earlier view, or is new or gone.

        Args:
            path: Its file, relative to the checkout's root.
            unit: Its dotted name there.

        Returns:
            True if so.

        Raises:
            CodaluLost: No reply came.
        """
        was = (await self._texts(self._before, path)).get(unit)
        return was is None or was != (await self._texts(self._now, path)).get(unit)

    async def _moved(self, old: str, new: str) -> bool:
        """Decide `moved` for a pair that was not asked for yet.

        Args:
            old: As for `moved`.
            new: As for `moved`.

        Returns:
            The answer.

        Raises:
            CodaluLost: No reply came.
        """
        was, now = await self._whole(self._before, old), await self._whole(self._now, new)
        if was is None and now is None:
            (file, _, name), (new_file, _, new_name) = old.rpartition("."), new.rpartition(".")
            if not file or not new_file or name != new_name:
                return False
            was, now = await self._whole(self._before, file), await self._whole(self._now, new_file)
        if was is None or now is None or was.below != now.below or was.texts != now.texts:
            return False
        return await self._same_bases(was.id, now.id)

    async def _same_bases(self, old: str, new: str) -> bool:
        """Say whether the classes of a unit inherit from the same classes at both places.

        Args:
            old: codalu's id of a unit or a module in the earlier view.
            new: The id of the one with the same text in the later view.

        Returns:
            True if every class at or inside `old` has as many base classes as its
            counterpart, and each is the same class, the counterpart of one inside `old`, or
            one that moved.

        Raises:
            CodaluLost: No reply came.
        """
        was, now = await self._bases(self._before), await self._bases(self._now)
        for name, bases in was.items():
            if name != old and not name.startswith(f"{old}."):
                continue
            others = now.get(new + name.removeprefix(old), ())
            if len(others) != len(bases):
                return False
            for base, other in zip(bases, others, strict=True):
                inside = base.startswith(f"{old}.") and other == new + base.removeprefix(old)
                if base != other and not inside and not await self.moved(base, other):
                    return False
        return True

    async def _bases(self, side: _Side) -> Mapping[str, Sequence[str]]:
        """Return the base classes of every class of a view.

        Args:
            side: The view.

        Returns:
            Class -> its base classes, by codalu's ids.

        Raises:
            CodaluLost: No reply came.
        """
        if side.bases is None:
            side.bases = (await self._ledger.ask("types", view=side.view))["types"]
        return side.bases or {}

    async def _whole(self, side: _Side, target: str) -> _Whole | None:
        """Find the outermost unit around a unit.

        Args:
            side: The view.
            target: codalu's id of a unit or of a file's module.

        Returns:
            The outermost unit with its texts; the whole file for a module. None for an empty
            id, for one the view has no unit for, and for a file without a readable text.

        Raises:
            CodaluLost: No reply came.
        """
        if not target:
            return None
        try:
            asked = await self._ledger.ask("unit", view=side.view, target=target)
        except CodaluRefused:
            return None
        described = asked["definition"]
        if not described:
            return None
        name = str(described["unit"]["name"])
        texts = await self._texts(side, str(described["path"]))
        if name not in texts or not target.endswith(name):
            return None
        parts = name.split(".")
        heads = (".".join(parts[:count]) for count in range(1, len(parts) + 1))
        outer = next(head for head in heads if head in texts)
        below = name.removeprefix(outer)
        # "#" stands before the number of a second definition of the name.
        inside = {
            unit.removeprefix(outer): text
            for unit, text in texts.items()
            if outer == TOP or unit == outer or unit.startswith((f"{outer}.", f"{outer}#"))
        }
        return _Whole(target.removesuffix(below), below, inside)

    async def _texts(self, side: _Side, path: str) -> Mapping[str, str]:
        """Cut a file of a view into the own texts of its units.

        Side effects: reads the file from the disk if the view has the text that is there.

        Args:
            side: The view.
            path: The file, relative to the checkout's root.

        Returns:
            Unit -> its own text. Empty for a file the view does not have or that cannot be
            read as UTF-8 text.

        Raises:
            CodaluLost: No reply came.
        """
        if path not in side.units:
            reply = await side.outlines.reply(path)
            text = side.replaced.get(path)
            if path not in side.replaced:
                text = await anyio.to_thread.run_sync(_read, self._ledger.root / path)
            units = own_texts(text, outline_units(reply)) if reply and text is not None else {}
            side.units[path] = {name: unit.text for name, unit in units.items()}
        return side.units[path]


def _read(path: Path) -> str | None:
    """Read a text file.

    Args:
        path: The file.

    Returns:
        Its text with its line ends; None if it is no regular file or no UTF-8 text.
    """
    try:
        if not os.path.isfile(path):
            return None
        return path.read_bytes().decode("utf-8")
    except OSError, UnicodeDecodeError:
        return None
