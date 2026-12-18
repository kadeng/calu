"""Shadow mode: what codalu would have found, beside what calu's search did find.

With `honesty.codalu.mode` "shadow" calu's word search and its judge still decide which
units are judged again after a contract changed. codalu is asked the same question, and
one `ShadowRow` per changed unit records both answers. Nothing here changes what is
judged. The rows answer two questions before a project switches to "enforce"
(`lib/codalu/CALU_INTEGRATION_DESIGN.md`, section 6.8):

- **Would codalu have missed a user?** The answers are compared unit by unit, because a
  unit is what gets judged again:

      search_only   units the search found and codalu would not have sent to review.
                    Each one has to be explained: either the search's hit was no real
                    use, or it is a miss. `Missing.why` says what codalu held against it:
                    "ruled out" (codalu saw the place and decided it uses something
                    else), "defines the name" (the search hit the definition line of a
                    unit with the same bare name) or "no site" (codalu saw no use in
                    that unit at all; the kind to look at first).
      codalu_only   units only codalu found, such as a user through an alias or a base
                    class.

- **Would codalu have cost less?** The number of units each side sends to review, and how
  many of codalu's rest on "unknown" sites alone, which a sweep would have to triage.

Comparing places line by line would be noisier and say less: the search reports the line
of a name, codalu the line an expression starts on, and the search also reports import
lines, which calu drops later.

The module imports nothing that reads a file or asks a model.
"""

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Literal

from calu.codalu.lookups import Impact

type UnitName = tuple[str, str]
"""A unit as calu names it: (file relative to the checkout's root, dotted name in the file)."""

NUMBERED = re.compile(r"#\d+$")
"""The suffix codalu gives the second and later definitions of one name in a scope."""

Outcome = Literal["compared", "no answer", "failed"]
"""How a row came about: codalu answered; codalu has no answer for this unit (a file or a
language it does not read); or the request failed."""


@dataclass(frozen=True)
class Missing:
    """A unit the search found and codalu would not have sent to review."""

    unit: UnitName
    """The unit."""
    why: Literal["ruled out", "defines the name", "no site"]
    """What codalu held against it. "ruled out": codalu saw a site in the unit and decided
    it uses something else. "defines the name": the unit has the changed unit's bare name
    itself, so the search hit its definition line (another method of that name, or the
    changed unit). "no site": codalu has no site in the unit; this is the kind to look at
    first."""


@dataclass(frozen=True)
class ShadowRow:
    """Both answers about the users of one changed unit."""

    checkout: str
    """The checkout's root directory."""
    path: str
    """The changed unit's file, relative to the checkout's root."""
    qualname: str
    """Its dotted name in the file; "" for the file's top level."""
    outcome: Outcome
    """How the row came about."""
    problem: str = ""
    """For the outcome "failed": what went wrong. "" otherwise."""
    target: str = ""
    """codalu's id of the unit; "" unless the outcome is "compared"."""
    search_units: tuple[UnitName, ...] = ()
    """The units calu's search sent to review, sorted."""
    search_complete: bool = True
    """False if the search itself did not look at every file."""
    search_ms: float = 0.0
    """How long the search with its judge took, in milliseconds."""
    codalu_units: tuple[UnitName, ...] = ()
    """The units codalu would send to review, sorted: those with a site that reaches the
    unit, is covered, or is unknown."""
    codalu_unknown_only: tuple[UnitName, ...] = ()
    """Those of `codalu_units` whose sites are all unknown, sorted."""
    codalu_ms: float = 0.0
    """How long codalu's answer took, in milliseconds, as the caller measured it. A session
    counts the listing of the checkout's files, the refresh of its view and any wait for
    another request of the same session."""
    answers: Mapping[str, int] = field(default_factory=dict[str, int])
    """Answer -> number of sites with it."""
    unknown_causes: Mapping[str, int] = field(default_factory=dict[str, int])
    """Cause -> number of unknown sites with it."""
    gaps: tuple[tuple[str | None, str], ...] = ()
    """(file or None, cause) of each coverage gap of codalu's reply."""
    pending_matches: int = 0
    """How many unjudged structural protocol matches codalu's answer rests on."""
    search_only: tuple[Missing, ...] = ()
    """The units to explain (see the module docstring), sorted by unit."""
    codalu_only: tuple[UnitName, ...] = ()
    """The units only codalu found, sorted."""

    def details(self) -> dict[str, Any]:
        """Give the row's lists and counts as JSON data, for one database column.

        Returns:
            Everything except `checkout`, `path`, `qualname`, `outcome`, `problem`,
            `target` and the two durations, with lists for tuples.
        """
        return {
            "search_units": [list(unit) for unit in self.search_units],
            "search_complete": self.search_complete,
            "codalu_units": [list(unit) for unit in self.codalu_units],
            "codalu_unknown_only": [list(unit) for unit in self.codalu_unknown_only],
            "answers": dict(self.answers),
            "unknown_causes": dict(self.unknown_causes),
            "gaps": [list(gap) for gap in self.gaps],
            "pending_matches": self.pending_matches,
            "search_only": [[*missing.unit, missing.why] for missing in self.search_only],
            "codalu_only": [list(unit) for unit in self.codalu_only],
        }


def from_stored(
    checkout: str,
    path: str,
    qualname: str,
    outcome: Outcome,
    problem: str,
    target: str,
    search_ms: float,
    codalu_ms: float,
    details: Mapping[str, Any],
) -> ShadowRow:
    """Build a row from the columns of the table `codalu_shadow`.

    Args:
        checkout: The column `checkout`.
        path: The column `path`.
        qualname: The column `qualname`.
        outcome: The column `outcome`.
        problem: The column `problem`.
        target: The column `target`.
        search_ms: The column `search_ms`.
        codalu_ms: The column `codalu_ms`.
        details: The column `details`, as `ShadowRow.details` wrote it. A key it lacks
            counts as empty, so a row "no answer" or "failed" reads back as it was written.

    Returns:
        The row.
    """

    def units(key: str) -> tuple[UnitName, ...]:
        """Read a list of units.

        Args:
            key: The key in `details`.

        Returns:
            The units, in the stored order.
        """
        return tuple((str(file), str(name)) for file, name in details.get(key, ()))

    return ShadowRow(
        checkout=checkout,
        path=path,
        qualname=qualname,
        outcome=outcome,
        problem=problem,
        target=target,
        search_units=units("search_units"),
        search_complete=bool(details.get("search_complete", True)),
        search_ms=search_ms,
        codalu_units=units("codalu_units"),
        codalu_unknown_only=units("codalu_unknown_only"),
        codalu_ms=codalu_ms,
        answers=dict(details.get("answers", {})),
        unknown_causes=dict(details.get("unknown_causes", {})),
        gaps=tuple((file, str(cause)) for file, cause in details.get("gaps", ())),
        pending_matches=int(details.get("pending_matches", 0)),
        search_only=tuple(
            Missing((str(file), str(name)), why)
            for file, name, why in details.get("search_only", ())
        ),
        codalu_only=units("codalu_only"),
    )


def to_explain(rows: Sequence[ShadowRow]) -> list[str]:
    """List the units that only the search found, row by row, for a person to explain.

    Args:
        rows: The rows.

    Returns:
        For each row with such units, in the given order: a line with the changed unit
        (file, a colon and its dotted name) and its checkout, then one indented line per
        unit with what codalu held against it. The units without a site come first, then
        the ruled-out ones, then those that define the name. Empty if no row has any.
    """
    order = {"no site": 0, "ruled out": 1, "defines the name": 2}
    lines: list[str] = []
    for row in rows:
        if not row.search_only:
            continue
        lines.append(f"{row.path}:{row.qualname}  ({row.checkout})")
        for missing in sorted(row.search_only, key=lambda miss: (order[miss.why], miss.unit)):
            file, name = missing.unit
            lines.append(f"    {missing.why}: {file}:{name or '(top level)'}")
    return lines


def _plain(units: Iterable[UnitName]) -> set[UnitName]:
    """Drop the number codalu gives a second definition of a name, for a comparison.

    codalu names a property's setter `Box.size#2`. calu's own parser of Python names both
    the getter and the setter `Box.size`, so the two sides are compared without the number.

    Args:
        units: Units as either side names them.

    Returns:
        The units with a trailing "#" and digits removed from the name.
    """
    return {(path, NUMBERED.sub("", name)) for path, name in units}


def compare(
    checkout: str,
    path: str,
    qualname: str,
    search_units: Collection[UnitName],
    search_complete: bool,
    search_ms: float,
    impact: Impact,
    codalu_ms: float,
) -> ShadowRow:
    """Put the search's units and codalu's answer for one changed unit side by side.

    Args:
        checkout: The checkout's root directory.
        path: The changed unit's file, relative to it.
        qualname: The changed unit's dotted name.
        search_units: The units calu's search sent to review.
        search_complete: Whether the search looked at every file.
        search_ms: How long the search took, in milliseconds.
        impact: codalu's answer.
        codalu_ms: How long that took, in milliseconds.

    Returns:
        The row, with the outcome "compared".
    """
    to_review = _plain(impact.units("reaches", "covered", "unknown"))
    decided = _plain(impact.units("reaches", "covered"))
    ruled_out = _plain(impact.units("ruled_out"))
    found = _plain(search_units)
    bare = qualname.rpartition(".")[2]
    answers: dict[str, int] = {}
    for site in impact.sites:
        answers[site.answer] = answers.get(site.answer, 0) + 1

    def why(unit: UnitName) -> Literal["ruled out", "defines the name", "no site"]:
        """Say what codalu held against a unit only the search found.

        Args:
            unit: The unit.

        Returns:
            The kind (`Missing.why`).
        """
        if unit in ruled_out:
            return "ruled out"
        return "defines the name" if unit[1].rpartition(".")[2] == bare else "no site"

    return ShadowRow(
        checkout=checkout,
        path=path,
        qualname=qualname,
        outcome="compared",
        target=impact.target,
        search_units=tuple(sorted(found)),
        search_complete=search_complete,
        search_ms=search_ms,
        codalu_units=tuple(sorted(to_review)),
        codalu_unknown_only=tuple(sorted(to_review - decided)),
        codalu_ms=codalu_ms,
        answers=answers,
        unknown_causes=dict(impact.unknown_causes),
        gaps=tuple((gap.path, gap.cause) for gap in impact.gaps),
        pending_matches=impact.pending_matches,
        search_only=tuple(Missing(unit, why(unit)) for unit in sorted(found - to_review)),
        codalu_only=tuple(sorted(to_review - found)),
    )


def _middle(values: Iterable[float]) -> str:
    """Render the median of some numbers.

    Args:
        values: The numbers.

    Returns:
        The median with one decimal; "-" for no number.
    """
    numbers = list(values)
    return f"{median(numbers):.1f}" if numbers else "-"


def summary(rows: Sequence[ShadowRow]) -> list[str]:
    """Say what a set of shadow rows shows, for `calu codalu shadow`.

    Args:
        rows: The rows.

    Returns:
        Lines of text: how many rows there are by outcome; for the compared ones the units
        to explain, by what codalu held against them; the units only codalu found; the
        units sent to review per changed unit by each side, as mean and median, and how
        many of codalu's rest on unknown sites alone; the median durations; the unknown
        sites by cause, the five most frequent; and how many rows have a coverage gap or
        a pending protocol match. One line only if there is no row.
    """
    if not rows:
        return ["No shadow rows yet."]
    compared = [row for row in rows if row.outcome == "compared"]
    lines = [
        f"{len(rows)} changed unit(s): {len(compared)} compared, "
        f"{sum(1 for row in rows if row.outcome == 'no answer')} without an answer of codalu, "
        f"{sum(1 for row in rows if row.outcome == 'failed')} failed"
    ]
    if not compared:
        return lines
    missing = [miss for row in compared for miss in row.search_only]
    with_missing = sum(1 for row in compared if row.search_only)
    lines.append(
        f"Units to explain (found by the search, not sent to review by codalu): "
        f"{len(missing)} in {with_missing} row(s): "
        f"{sum(1 for miss in missing if miss.why == 'no site')} without a site, "
        f"{sum(1 for miss in missing if miss.why == 'ruled out')} ruled out by codalu, "
        f"{sum(1 for miss in missing if miss.why == 'defines the name')} that define the name"
    )
    lines.append(
        f"Units only codalu found: {sum(len(row.codalu_only) for row in compared)} "
        f"in {sum(1 for row in compared if row.codalu_only)} row(s)"
    )
    count = len(compared)
    searched = [len(row.search_units) for row in compared]
    asked = [len(row.codalu_units) for row in compared]
    unknown = [len(row.codalu_unknown_only) for row in compared]
    lines.append(
        f"Units to review per changed unit: search {sum(searched) / count:.1f} mean, "
        f"{_middle(searched)} median; codalu {sum(asked) / count:.1f} mean, "
        f"{_middle(asked)} median, of which {sum(unknown) / count:.1f} mean rest on "
        "unknown sites alone"
    )
    lines.append(
        f"Median time: search {_middle(row.search_ms for row in compared)} ms, "
        f"codalu {_middle(row.codalu_ms for row in compared)} ms"
    )
    causes: dict[str, int] = {}
    for row in compared:
        for cause, sites in row.unknown_causes.items():
            causes[cause] = causes.get(cause, 0) + sites
    if causes:
        top = sorted(causes.items(), key=lambda item: (-item[1], item[0]))[:5]
        lines.append("Unknown sites by cause: " + "; ".join(f"{n} x {cause}" for cause, n in top))
    lines.append(
        f"Rows with a coverage gap: {sum(1 for row in compared if row.gaps)}; "
        f"with a pending protocol match: {sum(1 for row in compared if row.pending_matches)}"
    )
    return lines
