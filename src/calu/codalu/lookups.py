"""Questions calu asks codalu, answered in calu's own terms.

A view ledger (`calu.codalu.views`) sends requests and returns codalu's replies as they
are. The functions here ask one question each and turn the reply into what the rest of
calu works with: the units of a file (`calu.unit_texts.OutlineUnit`), the unit around a
line, the places that may use a unit (`Impact`), what a unit uses (`Uses`), the classes
its class inherits from (`Lineage`), and its contract.

Two outcomes look alike and are kept apart:

    codalu has no facts for the file   ->  None. Not a failure: the file is in a language
                                           codalu does not read, it is outside the scope,
                                           or it does not parse. The caller treats the
                                           file as it did without codalu.
    codalu gave no reply               ->  `CodaluLost` is raised. The whole batch is
                                           incomplete.

`callees`, `definitions_in`, `contract_of` and `module_of` return an empty value where the
others return None.

If a view has no unit with the id it is asked for, codalu takes the id as the end of a
longer one: with one match, `text.quote` is answered for `pkg.text.quote`. It refuses the id
if no unit or several match. `definition_of`, `impact_of` and `contract_of` accept only the
unit with exactly the id. The other functions that take or build an id pass it on as it is.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from calu.codalu.views import ViewLedger
from calu.codalu.worker import CodaluRefused
from calu.refindex.model import Place, Referrers, Unit
from calu.unit_texts import NUMBERED, TOP, OutlineUnit

MODULE = "module"
"""The kind of an outline entry that is no unit of its own: the file's top level, and a
namespace, whose name only goes into the names of the units inside it."""

Answer = Literal["reaches", "covered", "unknown", "ruled_out"]
"""What codalu says about one site (`lib/codalu/DESIGN_FINAL.md`, section 2): the site
uses the target, it can dispatch to it through another declaration, codalu cannot tell,
or the site is proven to use something else."""


@dataclass(frozen=True)
class Site:
    """One place that may use a target, as codalu's `impact` reports it."""

    path: str
    """The file, relative to the checkout's root."""
    line: int
    """The line the site's expression starts on (1-based)."""
    unit: str
    """The unit that runs the site, by its dotted name in the file; `TOP` for the file's
    top level. The top level also runs a decorator line, the body of a class and a
    default value in a signature, since all of them run when the module is imported;
    `decorates` then names the unit whose text holds the site. `TOP` for every site that is
    "ruled_out": it uses something else, so nobody asks for its unit."""
    answer: Answer
    """What codalu says about the site."""
    kind: str
    """The site's syntax, such as "call", "construct", "reference", "decorate", "import"."""
    reason: str
    """The rule that gave the answer; for "unknown" its cause, such as "unresolved member
    on ?"."""
    decorates: str = ""
    """The unit on whose definition the site stands, by its dotted name in the file
    (codalu's `on_definition`): the decorated unit for a decorator, whose behaviour applies
    to every call of that unit; the class for a place in a class's body; the function for
    a default value in its signature. "" for a site inside a function body or at the top
    level."""
    signature: str = ""
    """The signature of `unit` as codalu read it, decorators included; "" for the top level
    and for a unit codalu's outline does not list."""
    column: int = 0
    """The column the site's expression starts in, as codalu counts it. It tells two sites
    on one line apart."""
    foreign: bool = False
    """True if the site stands in code of another programming language than the unit's,
    as codalu says it. Such a site is there because the name is the same."""
    bound: bool = False
    """For a `foreign` site: True if codalu models a binding between the two languages
    for this unit, such as a Rust function exported to Python, so that the code there
    can use the unit."""
    carried: Site | None = None
    """For a site calu added itself: the site of codalu it follows from. `unit` then reads
    a name that the line of `carried` binds, at the top level of the file or in a class
    body (`calu.dependents.users_of_bound_names`). Such a site has the answer of
    `carried`, shares its file and line, and stands or falls with it. None for a site of
    codalu."""


@dataclass(frozen=True)
class Lineage:
    """The class a unit belongs to, and the classes that class inherits from."""

    owner: str
    """codalu's id of the class: the unit itself if it is a class, else the class directly
    around it."""
    ancestors: tuple[str, ...]
    """codalu's id of every class `owner` inherits from, directly or through another, the
    nearest first."""
    undeclared: tuple[str, ...]
    """Those of `ancestors` whose declaration codalu has not read, such as a class of a
    library. What they inherit from is not known, so `ancestors` ends there."""


CONVENTION = "convention"
"""The kind of witness codalu gives an obligation that a convention of the language makes:
the unit is one the language calls itself, such as Python's `__len__`."""

DEPENDENCIES = "@deps/"
"""How the path of a coverage gap begins that is about a dependency's declaration, which
lies outside the checkout."""

NESTED_CHECKOUT = "nested checkout skipped"
"""The cause of the coverage gap codalu reports for a submodule or another repository inside the
checkout, with its directory as the path."""


@dataclass(frozen=True)
class Gap:
    """Something codalu normally reads and could not: its answer is incomplete there."""

    path: str | None
    """The file the gap is about, relative to the checkout's root; a name below `@deps/`
    for a dependency's declaration; None for a gap about no single file."""
    cause: str
    """Why: a parse error, a read error, a budget that ran out."""


@dataclass(frozen=True)
class Impact:
    """What codalu says about the users of one unit in a view."""

    target: str
    """codalu's id of the unit: its module and its dotted name."""
    sites: tuple[Site, ...]
    """Every site codalu classified, the ruled-out ones included."""
    gaps: tuple[Gap, ...]
    """The coverage gaps of the reply. With a gap, a user may be missing from `sites`."""
    pending_matches: int
    """How many structural protocol matches that nobody judged yet the answer rests on."""
    unknown_causes: Mapping[str, int]
    """Cause -> number of "unknown" sites with it, as codalu groups them."""
    by_convention: bool = False
    """True if codalu says the language calls the unit without naming it, as Python calls
    `__len__` for `len(x)`. codalu reports no site for such a use, so `sites` does not
    say who uses the unit."""
    confined: bool = False
    """True for a function inside a function that is only ever called there, so that no code
    outside can reach it (codalu's `confined`)."""
    oracle: str = ""
    """What a type checker added, for a log line; "" if none was asked, or if it settled
    nothing and had no problem."""

    def units(self, *answers: Answer) -> set[tuple[str, str]]:
        """Name the units that own a site with one of some answers.

        Args:
            *answers: The answers that count.

        Returns:
            (file, unit) of each such site. For a site on a definition, such as a
            decorator or a default value, also (file, `Site.decorates`).
        """
        found: set[tuple[str, str]] = set()
        for site in self.sites:
            if site.answer in answers:
                found.add((site.path, site.unit))
                if site.decorates:
                    found.add((site.path, site.decorates))
        return found

    def undecided(self) -> list[Site]:
        """Choose the unknown sites that decide whether a unit is judged again.

        A unit with a site that reaches the changed unit, or is covered, is judged again
        anyway, so its unknown sites decide nothing.

        Returns:
            The "unknown" sites of codalu with a unit (the owner, or `Site.decorates` of
            a site on a definition) that has no "reaches" or "covered" site. In codalu's
            order. A site calu added (`Site.carried`) is not among them: it follows the
            site it was carried from.
        """
        decided = self.units("reaches", "covered")
        return [
            site
            for site in self.sites
            if site.answer == "unknown"
            and site.carried is None
            and not {(site.path, site.unit), (site.path, site.decorates or site.unit)} <= decided
        ]

    def remaining(self, dismissed: Collection[Site]) -> set[tuple[str, str]]:
        """Name the units to judge again once some unknown sites were dismissed.

        Args:
            dismissed: The dismissed sites (`calu.codalu.sweep`).

        Returns:
            (file, unit) of every site that reaches the changed unit, is covered, or is
            unknown and was not dismissed; for a site on a definition also
            (file, `Site.decorates`).
            A site calu added (`Site.carried`) counts while the site it was carried from
            does.
        """
        kept = [
            site
            for site in self.sites
            if site.answer != "ruled_out" and (site.carried or site) not in dismissed
        ]
        units = {(site.path, site.unit) for site in kept}
        return units | {(site.path, site.decorates) for site in kept if site.decorates}

    def unread(self) -> list[str] | None:
        """Name the files of the checkout that codalu's answer may be incomplete for.

        Returns:
            The files a coverage gap names, sorted. A gap below "@deps/" is about a
            dependency's declaration outside the checkout and names none. Neither does the gap
            of a submodule or another nested repository: its code is no code of the checkout.
            None if a gap
            names no file at all: then no search of single files makes up for it. Empty for
            a unit that can't be reached from another file (`confined`).
        """
        if self.confined:
            return []
        files: set[str] = set()
        for gap in self.gaps:
            if gap.path is None:
                return None
            if gap.cause != NESTED_CHECKOUT and not gap.path.startswith(DEPENDENCIES):
                files.add(gap.path)
        return sorted(files)

    def referrers(self) -> Referrers:
        """Give the answer in the form of a reference index, for a caller that wants places.

        Returns:
            The sites that reach the unit or are covered as confirmed places, the unknown
            ones as unclear places, and the ruled-out ones counted as dismissed. Each place
            has its file and line; its column is 0 and its text empty. With a coverage gap
            the answer is not complete and names the first gap.
        """

        def places(*answers: Answer) -> tuple[Place, ...]:
            """Turn the sites with some answers into places.

            Args:
                *answers: The answers that count.

            Returns:
                One place per such site, in codalu's order.
            """
            return tuple(Place(s.path, s.line, 0) for s in self.sites if s.answer in answers)

        problem = ""
        if self.gaps:
            first = self.gaps[0]
            problem = f"codalu has a coverage gap ({first.path or 'no file'}: {first.cause})."
        return Referrers(
            referrers=places("reaches", "covered"),
            unclear=places("unknown"),
            dismissed=sum(1 for site in self.sites if site.answer == "ruled_out"),
            complete=not self.gaps,
            problem=problem,
        )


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
        OutlineUnit(
            str(entry["name"]),
            int(entry["line"]),
            int(entry["end_line"]),
            str(entry.get("signature", "")),
            str(entry.get("doc", "")),
            frozenset(entry.get("binds", ())),
            frozenset(entry.get("imports", ())),
        )
        for entry in reply["units"]
        if entry["kind"] != MODULE
    ]


async def parse(ledger: ViewLedger, path: str, text: str) -> list[OutlineUnit] | None:
    """Ask codalu for the units of a text, such as a file as an edit will leave it.

    This needs no view, so it does not wait for the ledger's lock and links nothing. It
    takes a few milliseconds once the worker is free. The worker answers one request at a
    time, so this waits for a request that is already running.

    Args:
        ledger: The checkout's ledger.
        path: The file the text is for; its name selects the language.
        text: The text.

    Returns:
        The units (`outline_units`), and first an entry `TOP` that has only the names the
        top level binds. The code of a namespace or an inline module counts as top level,
        because calu has no unit for it. None if codalu has no units for the text: the
        file is in no language it reads, or the text has a syntax error.

    Raises:
        CodaluLost: No reply came.
    """
    try:
        reply = await ledger.parse(path, text)
    except CodaluRefused:
        return None
    if reply["gaps"]:
        return None
    modules = [entry for entry in reply["units"] if entry["kind"] == MODULE]
    binds = frozenset(name for entry in modules for name in entry["binds"])
    imports = frozenset(
        name for entry in modules if entry["name"] == TOP for name in entry["imports"]
    )
    return [OutlineUnit(TOP, 0, 0, binds=binds, imports=imports), *outline_units(reply)]


async def callees(ledger: ViewLedger, view: str, target: str) -> dict[tuple[str, str], OutlineUnit]:
    """Ask codalu which units of the project a unit uses.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        target: codalu's id of the unit.

    Returns:
        (file, dotted name) -> the used unit, in the order of its first use, each once and
        without `target`. A file's top level, a declaration outside the checkout and a use
        codalu could not resolve are left out. Empty if codalu refused `target` (see the
        module docstring).

    Raises:
        CodaluLost: No reply came.
    """
    try:
        reply = await ledger.ask("callees", view=view, target=target)
    except CodaluRefused:
        return {}
    found: dict[tuple[str, str], OutlineUnit] = {}
    for use in reply["callees"]:
        for definition in use["definitions"]:
            unit, path = definition["unit"], str(definition["path"])
            if definition["id"] == target or unit["kind"] == MODULE or path.startswith("@deps/"):
                continue
            name = str(unit["name"])
            found.setdefault(
                (path, name), OutlineUnit(name, 0, 0, str(unit["signature"]), str(unit["doc"]))
            )
    return found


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
        line; `TOP` if none does. Of several that begin on the same line it is the one that
        ends first, and of those with the same lines, such as a class written on one line
        with its method, the last one in `units`: codalu lists an outer unit before the
        units inside it.
    """
    inside = [unit for unit in reversed(units) if unit.first_line <= line <= unit.last_line]
    if not inside:
        return TOP
    return max(inside, key=lambda unit: (unit.first_line, -unit.last_line)).name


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


class Outlines:
    """The outline replies of one view, each file asked for once."""

    def __init__(self, ledger: ViewLedger, view: str) -> None:
        """Start with no reply.

        Args:
            ledger: The checkout's ledger.
            view: A view of the ledger.
        """
        self._ledger = ledger
        self._view = view
        self._replies: dict[str, Mapping[str, Any] | None] = {}

    async def reply(self, path: str) -> Mapping[str, Any] | None:
        """Return codalu's outline reply for a file.

        Args:
            path: The file, relative to the checkout's root.

        Returns:
            The reply, also for a file with a coverage gap; None if codalu refused the
            request, which it does for a file it does not know.

        Raises:
            CodaluLost: No reply came.
        """
        if path not in self._replies:
            try:
                self._replies[path] = await self._ledger.ask("outline", view=self._view, path=path)
            except CodaluRefused:
                self._replies[path] = None
        return self._replies[path]

    async def local(self, path: str, unit_id: str) -> str:
        """Turn codalu's id of a unit into the unit's dotted name in its file.

        Args:
            path: The unit's file, relative to the checkout's root.
            unit_id: codalu's id: the file's module name, a dot and the dotted name; the
                module name alone for the file's top level.

        Returns:
            The dotted name; `TOP` for the top level, for an id that does not begin with
            the file's module name (the owner of a place in a configuration file), and
            for a file codalu does not know.

        Raises:
            CodaluLost: No reply came.
        """
        reply = await self.reply(path)
        module = "" if reply is None else str(reply["module"])
        if module and unit_id.startswith(module + "."):
            return unit_id[len(module) + 1 :]
        return TOP

    async def signature(self, path: str, name: str) -> str:
        """Return the signature of a unit as codalu read it.

        Args:
            path: The unit's file, relative to the checkout's root.
            name: The unit's dotted name in the file, as `local` returns it.

        Returns:
            The signature, decorators included; "" for the top level, for a unit the
            outline does not list, and for a file codalu does not know.

        Raises:
            CodaluLost: No reply came.
        """
        reply = await self.reply(path)
        if reply is None or name == TOP:
            return ""
        for unit in reply["units"]:
            if unit["name"] == name:
                return str(unit.get("signature", ""))
        return ""


async def target_of(outlines: Outlines, unit: Unit) -> str | None:
    """Find codalu's id of a unit that calu names by file, dotted name and line.

    Args:
        outlines: The outlines of the view.
        unit: The unit. A name with one of codalu's numbers, such as "print#2", means that
            definition, if the file still has it. Without a number and with several
            definitions of the name in the file (overloads, a property's getter and setter, a
            definition per branch, a function inside each of these), the one that begins nearest to
            `unit.line` is meant, and the first one if the line is not known.

    Returns:
        The id; None if codalu does not know the file or the file has no such unit.

    Raises:
        CodaluLost: No reply came.
    """
    reply = await outlines.reply(unit.path)
    if reply is None or not reply["module"]:
        return None
    module = str(reply["module"])
    if not unit.qualname:
        return module
    entries = [entry for entry in reply["units"] if entry["kind"] != MODULE]
    plain = NUMBERED.sub("", unit.qualname)
    named = [entry for entry in entries if NUMBERED.sub("", str(entry["name"])) == plain]
    if plain != unit.qualname:
        named = [entry for entry in named if entry["name"] == unit.qualname] or named
    if not named:
        return None
    chosen = (
        min(named, key=lambda entry: abs(int(entry["line"]) - unit.line)) if unit.line else named[0]
    )
    return f"{module}.{chosen['name']}"


def _oracle_note(rounds: Sequence[Mapping[str, Any]]) -> str:
    """Say in a few words what a type checker added to an answer, for a log line.

    Args:
        rounds: codalu's report about each target it asked for: how many places it asked
            about and settled, the microseconds this took, and a problem or "".

    Returns:
        The note; "" if it settled nothing and had no problem.
    """
    asked = sum(int(one["asked"]) for one in rounds)
    settled = sum(int(one["settled"]) for one in rounds)
    seconds = sum(int(one["us"]) for one in rounds) / 1e6
    problems = dict.fromkeys(str(one["problem"]) for one in rounds if one["problem"])
    if not settled and not problems:
        return ""
    note = f"the type checker settled {settled} of {asked} undecided place(s) in {seconds:.1f} s"
    return "; ".join((note, *problems))


async def impact(
    ledger: ViewLedger, view: str, unit: Unit, oracles: Mapping[str, Any] | None = None
) -> Impact | None:
    """Ask codalu which places of a view may use a unit.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        unit: The unit, as calu names it.
        oracles: As `impact_of`.

    Returns:
        codalu's answer. None if codalu has no answer for this unit: it does not know the
        file, the file has no such unit, or it refused the target.

    Raises:
        CodaluLost: No reply came.
    """
    target = await target_of(Outlines(ledger, view), unit)
    return None if target is None else await impact_of(ledger, view, target, oracles)


async def definition_of(ledger: ViewLedger, view: str, target: str) -> Mapping[str, Any] | None:
    """Ask codalu for the definition with exactly the given id.

    codalu itself also takes the end of an id: asked for `text.quote`, it answers for
    `pkg.text.quote` if the view has no `text.quote` and no second such unit. For calu
    that is another unit.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        target: codalu's id of the unit.

    Returns:
        The definition of codalu's reply to `unit`; None if the view has no unit with this
        id, or codalu refused the request.

    Raises:
        CodaluLost: No reply came.
    """
    try:
        found = (await ledger.ask("unit", view=view, target=target))["definition"]
    except CodaluRefused:
        return None
    return found if found and found["id"] == target else None


async def impact_of(
    ledger: ViewLedger, view: str, target: str, oracles: Mapping[str, Any] | None = None
) -> Impact | None:
    """Ask codalu which places of a view may use the unit with a given id.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        target: codalu's id of the unit: its module and its dotted name.
        oracles: The type checkers codalu may ask about the places it cannot decide
            (`calu.codalu.oracle.oracles`); None for none. Only for the present view, whose
            files are the ones on disk.

    Returns:
        codalu's answer. None if the view has no unit with exactly this id, or codalu
        refused the target.

    Raises:
        CodaluLost: No reply came.
    """
    if await definition_of(ledger, view, target) is None:
        return None
    outlines = Outlines(ledger, view)
    try:
        asked = {"type_oracles": oracles} if oracles else {}
        reply = await ledger.ask("impact", view=view, targets=[target], **asked)
    except CodaluRefused:
        return None
    sites: list[Site] = []
    for raw in reply["sites"]:
        path = str(raw["path"])
        # Naming a unit takes the outline of its file. A common name has places in hundreds
        # of files, most of them ruled out.
        out = raw["answer"] == "ruled_out"
        decorated = None if out else raw.get("on_definition")
        owner = TOP if out else await outlines.local(path, str(raw["owner"]))
        sites.append(
            Site(
                path=path,
                line=int(raw["line"]),
                unit=owner,
                answer=raw["answer"],
                kind=str(raw["kind"]),
                reason=str(raw["reason"]),
                decorates=await outlines.local(path, str(decorated)) if decorated else "",
                signature="" if out else await outlines.signature(path, owner),
                column=int(raw.get("column") or 0),
                foreign=bool(raw.get("foreign")),
                bound=bool(raw.get("bound")),
            )
        )
    gaps = tuple(
        Gap(gap.get("path"), str(gap.get("cause") or gap.get("io") or ""))
        for gap in reply["coverage_gaps"]
    )
    return Impact(
        target=target,
        sites=tuple(sites),
        gaps=gaps,
        pending_matches=len(reply["protocol_matches"]),
        unknown_causes=dict(reply["unknown_causes"]),
        by_convention=any(
            witness.get("kind") == CONVENTION
            for obligation in reply["obligations"]
            if obligation.get("implementation") == target
            for witness in obligation.get("witnesses", ())
        ),
        confined=target in reply.get("confined", {}),
        oracle=_oracle_note(reply.get("type_oracle") or ()),
    )


async def lineage(ledger: ViewLedger, view: str, target: str) -> Lineage | None:
    """Ask codalu which class a unit belongs to and what that class inherits from.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        target: codalu's id of the unit (`Impact.target`).

    Returns:
        The class and its ancestors. None if the unit is neither a class nor directly
        inside one, and if codalu refused a request.

    Raises:
        CodaluLost: No reply came.
    """
    try:
        described = (await ledger.ask("unit", view=view, target=target))["definition"]
        bases: Mapping[str, Sequence[str]] = (await ledger.ask("types", view=view))["types"]
    except CodaluRefused:
        return None
    owner = target
    if owner not in bases:
        # A member: the class around it has the unit's id with its own name at the end.
        name = str(described["unit"]["name"]) if described else ""
        around = described.get("enclosing_class") if described else None
        if not around or not name or not target.endswith(name):
            return None
        owner = target[: len(target) - len(name)] + str(around["name"])
        if owner not in bases:
            return None
    ancestors: list[str] = []
    waiting = list(bases[owner])
    while waiting:
        base = waiting.pop(0)
        if base not in ancestors:
            ancestors.append(base)
            waiting.extend(bases.get(base, ()))
    return Lineage(owner, tuple(ancestors), tuple(a for a in ancestors if a not in bases))


async def definitions_in(ledger: ViewLedger, view: str, path: str) -> list[tuple[str, str, str]]:
    """List the functions, methods and classes of one file of a view.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        path: The file, relative to the checkout's root.

    Returns:
        (codalu's id, dotted name in the file, codalu's hash of the own text) of each. Empty
        for a file codalu does not know.

    Raises:
        CodaluLost: No reply came.
    """
    reply = await Outlines(ledger, view).reply(path)
    if reply is None:
        return []
    return [
        (f"{reply['module']}.{unit['name']}", str(unit["name"]), str(unit["hash"]))
        for unit in reply["units"]
        if unit["kind"] != MODULE
    ]


async def contract_of(ledger: ViewLedger, view: str, target: str) -> str:
    """Ask codalu for the contract of a unit: its signature and its doc comment.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        target: codalu's id of the unit.

    Returns:
        The signature, and the doc comment on the lines after it if there is one. "" for
        an empty id, an id that no unit of the view has exactly, and a refused request.

    Raises:
        CodaluLost: No reply came.
    """
    if not target:
        return ""
    described = await definition_of(ledger, view, target)
    if described is None:
        return ""
    unit = described["unit"]
    return "\n".join(part for part in (str(unit["signature"]), str(unit["doc"])) if part)


@dataclass(frozen=True)
class Callee:
    """A definition that a unit calls or reads, with its contract as codalu read it."""

    target: str
    """codalu's id of the definition, e.g. "shop.store.Store.save"."""
    path: str
    """The definition's file, relative to the checkout's root."""
    signature: str
    doc: str
    """The doc comment's text; "" if the definition has none."""


@dataclass(frozen=True)
class Uses:
    """What one unit calls or reads (codalu's `callees`)."""

    callees: tuple[Callee, ...] = ()
    """The definitions of the project that the unit's calls, reads and decorators resolve
    to. Each is listed once, in the order of its first use. The unit itself is left out."""
    unresolved: tuple[str, ...] = ()
    """The expressions codalu resolved to no definition of the project, each once, in the
    order of first use: code from outside the project, or a value whose type the code does
    not show."""


async def uses(
    ledger: ViewLedger, view: str, path: str, name: str, module: str | None = None
) -> Uses | None:
    """Ask codalu what a unit of a view calls or reads.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        path: The unit's file, relative to the checkout's root.
        name: The unit's name in codalu's outline of the file (`OutlineUnit.name`, with a
            suffix like "#2" for a second definition); "" for the file's top level.
        module: The id of the file's module in this view, as `module_of` returns it, for
            a caller that asks about several units of one file. None asks codalu for it.

    Returns:
        What the unit uses; an empty `Uses` for a unit without such a place. None if
        codalu has no facts for the file, and if it refused the request, as it does for a
        name the file does not have, unless the id fits the end of another unit's id (see
        the module docstring).

    Raises:
        CodaluLost: No reply came.
    """
    if module is None:
        module = await module_of(ledger, view, path)
    if not module:
        return None
    target = f"{module}.{name}" if name else module
    try:
        rows = (await ledger.ask("callees", view=view, target=target))["callees"]
    except CodaluRefused:
        return None
    callees: dict[str, Callee] = {}
    unresolved: dict[str, None] = {}
    for row in rows:
        definitions = row["definitions"]
        if not definitions:
            unresolved.setdefault(str(row["expression"]))
        for found in definitions:
            unit = found["unit"]
            key = str(found["id"])
            if key != target:
                callees.setdefault(
                    key,
                    Callee(key, str(found["path"]), str(unit["signature"]), str(unit["doc"] or "")),
                )
    return Uses(tuple(callees.values()), tuple(unresolved))


async def module_of(ledger: ViewLedger, view: str, path: str) -> str:
    """Ask codalu for the id of a file's module.

    Args:
        ledger: The checkout's ledger.
        view: A view of the ledger.
        path: The file, relative to the checkout's root.

    Returns:
        The id that every unit and name of the file begins with; "" for a file codalu
        does not know.

    Raises:
        CodaluLost: No reply came.
    """
    reply = await Outlines(ledger, view).reply(path)
    return "" if reply is None else str(reply["module"])
