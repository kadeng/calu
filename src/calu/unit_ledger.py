"""The ledger of the per-unit honesty review: what is known about the units of unsettled files.

Design: `agent/records/notes/unit-graph-design.md`, sections 2 and 3. A file's settled
content is the last one at which every unit of it was honest and the code that uses each
unit had been judged against it (`calu.honesty.HonestyState.settled`). For a file that
differs from its settled content, this ledger keeps two facts per unit, by the unit's own
text (`calu.unit_texts`):

    honest(u)     the own text at which u was last judged honest
    followed(u)   the own text against which the users of u were last judged;
                  "absent" for a unit whose users know that it does not exist

A unit that the ledger does not hold is as it is in the settled content: honest and
followed at that own text, or absent there.

An edit of the agent is judged by the honesty checker before it is written. That check says
for each changed unit whether its contract changed, and the users of a changed one are
recorded at once. The ledger keeps these edits (`note_edit`), so that the next review does
not ask the same question again.

One review round uses the ledger like this:

    take_edits      the edits judged since the last round
    plan            which units need an honesty task, which a contract question
    record_verdicts the answers to the honesty tasks
    to_follow       the units, honest now, whose users have to be judged again
    mark_followed   after those users were recorded
    is_settled      whether the file's present content can become its settled content
    forget          when it did

The ledger lives in memory. After a restart a file is compared with its settled content
again, which costs requests and loses nothing. Nothing here reads a file, asks a model or
knows a programming language.
"""

import hashlib
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace

from calu.unit_texts import UnitText, differing, variants

WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
"""A name in code, for the comparison of changed lines with the units inside a unit: at
least three characters, so that `i` and `x` connect nothing."""

HEAD_LINES = 12
"""How many lines of a unit's own text stand for its contract where no model worded one: a
new or a removed unit."""


EDITS_KEPT = 50
"""How many judged edits of one file the ledger keeps for the next review. An older one is
dropped, and the review then asks about the units it changed."""

CHANGES_KEPT = 200
"""How many changed units the ledger remembers for the questions about other units."""

USES_SHOWN = 5
"""How many changed units one contract question shows at most."""


@dataclass(frozen=True)
class JudgedEdit:
    """One edit of a file that the honesty checker judged before it was written."""

    before: str
    """The file's text before the edit."""
    after: str
    """Its text after the edit."""
    answered: frozenset[str]
    """The units whose contract question is settled for this edit: the checker called the
    contract unchanged, or it changed and the code that uses the unit was recorded as to
    judge again. A name without a number stands for a unit only if the file has one
    definition of that name (`calu.unit_texts.variants`)."""
    number: int = 0
    """Its place in the order in which the ledger was told about edits (`UnitLedger.noted`)."""


@dataclass(frozen=True)
class UsedChange:
    """A unit whose contract changed, as the question about another unit shows it."""

    cause: str
    """The changed unit, as "path:dotted.name"."""
    before: str
    """Its contract, or its own text, before the change."""
    now: str
    """The same now; "" if the unit was removed or renamed."""


@dataclass(frozen=True)
class ContractQuestion:
    """One question to the model: did the contract of a unit change between two own texts?"""

    name: str
    before: str
    """The own text against which the users of the unit were judged."""
    now: str
    """Its own text now."""
    uses: tuple[UsedChange, ...] = ()
    """The changed units whose names both texts may use. Without them the model compares the
    old call with the called unit as it is now, and calls the contract changed because the
    old call would fail."""


@dataclass(frozen=True)
class UnitPlan:
    """What one review round has to do for the units of one file."""

    path: str
    now: Mapping[str, UnitText]
    """The units of the file's present content."""
    judge: tuple[str, ...]
    """The units that need an honesty task. A unit needs one if it is held (an open mark, or
    to judge again), or if its own text differs from the settled content and is not known to
    be honest."""
    ask: tuple[ContractQuestion, ...]
    """The units whose own text differs from the one their users were judged against."""
    appeared: tuple[str, ...]
    """The new units. Their users, if any, know them as absent."""
    vanished: tuple[tuple[str, str], ...]
    """(name, the own text its users were judged against) of each unit that is gone."""


@dataclass(frozen=True)
class UnitChange:
    """A unit, honest now, whose users have to be judged again."""

    name: str
    before: str
    """Its contract before, one or a few lines; "" for a new unit."""
    now: str
    """Its contract now; "" for a removed unit."""
    inside: tuple[str, ...] = ()
    """The units inside it whose own text has a word of its lines that changed. They rely
    on what those lines bind, such as an import, a constant or a class attribute."""
    promise_changed: bool = True
    """False if the model called the unit's contract unchanged: then only the units of
    `inside` are to judge again, and the code that references the unit is not."""


@dataclass
class UnitLedger:
    """What is known about the units of the files that differ from their settled content."""

    honest: dict[tuple[str, str], str] = field(default_factory=dict[tuple[str, str], str])
    """(path, unit) -> the fingerprint of the own text the unit was judged honest at."""
    followed: dict[tuple[str, str], str | None] = field(
        default_factory=dict[tuple[str, str], str | None]
    )
    """(path, unit) -> the own text its users were judged against; None for absent."""
    base: dict[str, str] = field(default_factory=dict[str, str])
    """Path -> the SHA-256 of the settled content the entries of the path belong to."""
    edits: dict[str, list[JudgedEdit]] = field(default_factory=dict[str, list[JudgedEdit]])
    """Path -> the judged edits that no review took yet, oldest first."""
    noted: int = 0
    """How many edits the ledger was told about. A review that remembers this number before
    it reads the files takes only the edits it can have read (`take_edits`)."""
    changed: dict[str, UsedChange] = field(default_factory=dict[str, UsedChange])
    """Changed unit as "path:dotted.name" -> its contract before its first change in this
    session and after its last one, the unit that changed last at the end."""

    def known(self) -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], str | None]]:
        """Copy what is known, to tell later whether a review learned anything.

        Returns:
            Copies of `honest` and `followed`. A review after which they are the same leaves
            the next one as much to ask.
        """
        return dict(self.honest), dict(self.followed)

    def note_change(self, cause: str, before: str, now: str) -> None:
        """Remember that the contract of a unit changed, for the questions about its users.

        Side effects: drops the units that changed longest ago beyond `CHANGES_KEPT`.

        Args:
            cause: The changed unit, as "path:dotted.name".
            before: Its contract before this change; an earlier change keeps its own.
            now: Its contract now; "" if it was removed or renamed.
        """
        first = self.changed.pop(cause, None)
        self.changed[cause] = UsedChange(cause, first.before if first else before, now)
        while len(self.changed) > CHANGES_KEPT:
            del self.changed[next(iter(self.changed))]

    def with_uses(self, plans: Mapping[str, UnitPlan]) -> dict[str, UnitPlan]:
        """Add to each contract question the changed units whose names its texts use.

        A name is compared with the last part of the changed unit's name, so a unit of the
        same name that the text does not mean can be among them. The question says so.

        Args:
            plans: Path -> the plan of each file of a round.

        Returns:
            The plans, each question with at most `USES_SHOWN` changed units
            (`ContractQuestion.uses`): the units this round asks about, with their own
            texts, and the ones of `changed`. Units of the question's own file come first,
            then the ones that changed last.
        """
        known = dict(self.changed)
        for plan in plans.values():
            for question in plan.ask:
                if question.name:
                    cause = f"{plan.path}:{question.name}"
                    known.pop(cause, None)
                    known[cause] = UsedChange(cause, question.before, question.now)
        by_name: dict[str, list[UsedChange]] = {}
        for change in reversed(known.values()):
            by_name.setdefault(_last_name(change.cause), []).append(change)

        def uses(path: str, question: ContractQuestion) -> tuple[UsedChange, ...]:
            """Pick the changed units for one question.

            Args:
                path: The file of the unit the question is about.
                question: The question.

            Returns:
                The changed units, without the one the question is about.
            """
            words = set(WORD.findall(question.before)) | set(WORD.findall(question.now))
            found = [
                change
                for name, changes in by_name.items()
                if name in words
                for change in changes
                if change.cause != f"{path}:{question.name}"
            ]
            found.sort(key=lambda change: not change.cause.startswith(f"{path}:"))
            return tuple(found[:USES_SHOWN])

        return {
            path: replace(plan, ask=tuple(replace(q, uses=uses(plan.path, q)) for q in plan.ask))
            for path, plan in plans.items()
        }

    def note_edit(self, path: str, before: str, after: str, answered: Collection[str]) -> None:
        """Keep an edit that the honesty checker judged, for the next review of the file.

        Side effects: raises `noted`; drops the oldest edits of the file beyond
        `EDITS_KEPT`.

        Args:
            path: The file.
            before: Its text before the edit.
            after: Its text after the edit, as it is on disk now.
            answered: The units whose contract question the check settled
                (`JudgedEdit.answered`).
        """
        self.noted += 1
        kept = self.edits.setdefault(path, [])
        kept.append(JudgedEdit(before, after, frozenset(answered), self.noted))
        del kept[:-EDITS_KEPT]

    def take_edits(self, path: str, until: int) -> list[JudgedEdit]:
        """Remove the judged edits of a file that a review can have read.

        Args:
            path: The file.
            until: The value of `noted` before the review read the file. A later edit
                stays for the next review.

        Returns:
            The edits, oldest first.
        """
        kept = self.edits.pop(path, [])
        later = [edit for edit in kept if edit.number > until]
        if later:
            self.edits[path] = later
        return [edit for edit in kept if edit.number <= until]

    def plan(
        self,
        path: str,
        settled_sha256: str,
        earlier: Mapping[str, UnitText],
        now: Mapping[str, UnitText],
        held: Collection[str] = (),
        known_honest: bool = False,
        edits: Sequence[
            tuple[Mapping[str, UnitText], Mapping[str, UnitText], Collection[str]]
        ] = (),
    ) -> UnitPlan:
        """Say what a review round has to do for one file.

        Side effects: forgets the entries of the path if they belong to another settled
        content. With `known_honest`, records every present unit as honest. For `edits`,
        records each answered unit as followed at its own text after the edit
        (`_follow_edit`).

        Args:
            path: The file.
            settled_sha256: The SHA-256 of its settled content.
            earlier: The units of the settled content; empty for a file without one.
            now: The units of the present content.
            held: The units with an open mark or to judge again.
            known_honest: True if the present content is honest as a whole: a trusted
                content, or one whose marks a person closed.
            edits: The judged edits between the settled and the present content, oldest
                first (`take_edits`), each as the file's units before and after it and the
                names it answers for.

        Returns:
            The plan. A unit of `held` is always judged, also with `known_honest`.
        """
        if self.base.get(path) != settled_sha256:
            self.forget(path)
            self.base[path] = settled_sha256
        for was, became, answered in edits:
            self._follow_edit(path, earlier, was, became, answered)
        if known_honest:
            for name, unit in now.items():
                self.honest[path, name] = fingerprint(unit.text)
        differs, _gone = differing(earlier, now)
        judge = [
            name
            for name, unit in now.items()
            if name in held
            or (name in differs and self.honest.get((path, name)) != fingerprint(unit.text))
        ]
        ask: list[ContractQuestion] = []
        appeared: list[str] = []
        for name, unit in now.items():
            before = self._followed(path, name, earlier)
            if before is None:
                appeared.append(name)
            elif fingerprint(before) != fingerprint(unit.text):
                ask.append(ContractQuestion(name, before, unit.text))
        known = [*earlier, *(name for at, name in self.followed if at == path)]
        vanished = [
            (name, before)
            for name in dict.fromkeys(known)
            if name not in now and (before := self._followed(path, name, earlier)) is not None
        ]
        return UnitPlan(path, dict(now), tuple(judge), tuple(ask), tuple(appeared), tuple(vanished))

    def _follow_edit(
        self,
        path: str,
        earlier: Mapping[str, UnitText],
        was: Mapping[str, UnitText],
        became: Mapping[str, UnitText],
        answered: Collection[str],
    ) -> None:
        """Take over what a judged edit settled about the users of the units it changed.

        A unit counts as followed at its own text after the edit if three things hold: the
        edit answers for it, it existed before, and its users were judged against exactly
        the text it had before the edit. The third fails when something else changed the unit
        in between, such as a shell command. The next review then asks about the whole
        change.

        Args:
            path: The file.
            earlier: The units of its settled content.
            was: Its units before the edit.
            became: Its units after the edit.
            answered: The names the edit answers for.
        """
        for name in answered:
            meant = variants(became, name)
            if len(meant) != 1:
                continue
            unit = meant.pop()
            known = self._followed(path, unit, earlier)
            if unit not in was or known is None:
                continue
            if fingerprint(known) == fingerprint(was[unit].text):
                self.followed[path, unit] = became[unit].text

    def _followed(self, path: str, name: str, earlier: Mapping[str, UnitText]) -> str | None:
        """Return the own text against which the users of a unit were judged.

        Args:
            path: The file.
            name: The unit.
            earlier: The units of the file's settled content.

        Returns:
            The ledger's entry if it has one, else the unit's own text in the settled
            content; None if the users know the unit as absent.
        """
        if (path, name) in self.followed:
            return self.followed[path, name]
        return earlier[name].text if name in earlier else None

    def record_verdicts(self, plan: UnitPlan, honest: Mapping[str, bool]) -> None:
        """Record the answers to the honesty tasks of a round.

        Args:
            plan: The plan the tasks came from.
            honest: Unit -> whether it was judged honest. A unit judged dishonest loses
                its entry, so it is judged again whatever its text is then.
        """
        for name, verdict in honest.items():
            if name not in plan.now:
                continue
            if verdict:
                self.honest[plan.path, name] = fingerprint(plan.now[name].text)
            else:
                self.honest.pop((plan.path, name), None)

    def is_honest(self, plan: UnitPlan, name: str) -> bool:
        """Say whether a unit of the plan is known to be honest at its present own text.

        Args:
            plan: The plan.
            name: A unit of `plan.now`.

        Returns:
            True if it needed no honesty task, or `record_verdicts` recorded it honest
            at this text since.
        """
        if name not in plan.judge:
            return True
        return self.honest.get((plan.path, name)) == fingerprint(plan.now[name].text)

    def to_follow(
        self, plan: UnitPlan, answers: Mapping[str, tuple[str, str] | None]
    ) -> list[UnitChange]:
        """Name the units whose users have to be judged again after a round.

        A unit that is dishonest now is not followed. Its entry stays, and the question is
        asked again once the unit is honest. The question then covers the whole change from
        what its users relied on.

        Side effects: a unit that is honest now, whose contract the model called
        unchanged, and whose changed lines no unit inside it uses, is recorded as followed
        at its present own text.

        Args:
            plan: The plan of the round, after `record_verdicts`.
            answers: Unit -> the model's answer to its contract question: None for
                "unchanged", else the contract before and now, one line each. A unit of
                `plan.ask` without an answer here is asked again in the next round.

        Returns:
            One change for each of these units:

            - a unit of `plan.ask` that is honest now and answered as changed;
            - a unit of `plan.ask` that is honest now and answered as unchanged, if units
              inside it use a word of its changed lines: then `promise_changed` is False,
              and only those units are to judge again;
            - a new unit that is honest now;
            - a removed unit.

            A change of a unit of `plan.ask` names the units inside it that use a word of
            its changed lines (`UnitChange.inside`). A new or a removed unit names none.
        """
        changes: list[UnitChange] = []
        for question in plan.ask:
            if question.name not in answers or not self.is_honest(plan, question.name):
                continue
            inside = self._inside(plan, question.name, question.before)
            answer = answers[question.name]
            if answer is None and not inside:
                self.followed[plan.path, question.name] = question.now
            elif answer is None:
                # The promise is the same; the lines the units inside rely on are not.
                changes.append(
                    UnitChange(
                        question.name,
                        head(question.before),
                        head(question.now),
                        inside,
                        promise_changed=False,
                    )
                )
            else:
                changes.append(UnitChange(question.name, answer[0], answer[1], inside))
        for name in plan.appeared:
            if self.is_honest(plan, name):
                changes.append(UnitChange(name, "", head(plan.now[name].text)))
        changes += [UnitChange(name, head(before), "") for name, before in plan.vanished]
        return changes

    def _inside(self, plan: UnitPlan, name: str, before: str) -> tuple[str, ...]:
        """Name the units inside a unit that use a word of its lines that changed.

        Args:
            plan: The plan.
            name: The unit whose own text changed.
            before: Its own text before.

        Returns:
            Every unit of the plan below `name` (at any depth) whose own text holds a
            `WORD` of a line that only one of the two own texts has. The stand-in lines
            for inner units do not count.
        """
        old, new = set(before.splitlines()), set(plan.now[name].text.splitlines())
        words = {
            word
            for line in old ^ new
            if not line.startswith("[unit ")
            for word in WORD.findall(line)
        }
        found: list[str] = []
        for other, unit in plan.now.items():
            parent = unit.parent
            while parent is not None and parent != name:
                parent = plan.now[parent].parent if parent in plan.now else None
            if parent == name and other != name and words & set(WORD.findall(unit.text)):
                found.append(other)
        return tuple(found)

    def mark_followed(self, plan: UnitPlan, name: str) -> None:
        """Record that the users of a unit were recorded as to judge again.

        Args:
            plan: The plan of the round.
            name: The unit: one of `plan.now`, or a removed one.
        """
        unit = plan.now.get(name)
        self.followed[plan.path, name] = unit.text if unit is not None else None

    def is_settled(self, plan: UnitPlan) -> bool:
        """Say whether the file's present content can become its settled content.

        Args:
            plan: The plan of the round, after `record_verdicts`, `to_follow` and
                `mark_followed`.

        Returns:
            True if every present unit is honest at its own text and its users were
            judged against that text, and the users of every removed unit know it as
            absent.
        """
        for name, unit in plan.now.items():
            if not self.is_honest(plan, name):
                return False
            if name in plan.appeared or any(q.name == name for q in plan.ask):
                if self.followed.get((plan.path, name), None) != unit.text:
                    return False
        return all(self.followed.get((plan.path, name), "") is None for name, _ in plan.vanished)

    def forget(self, path: str) -> None:
        """Drop everything about a file: it is settled, or its settled content is another.

        Args:
            path: The file.
        """
        for table in (self.honest, self.followed):
            for key in [key for key in table if key[0] == path]:
                del table[key]
        self.base.pop(path, None)


def _last_name(cause: str) -> str:
    """Return the name by which other code uses a unit.

    Args:
        cause: The unit, as "path:dotted.name".

    Returns:
        The last part of its name, without the number of a second definition. For a file's
        top level, whose name is empty, "".
    """
    return cause.rpartition(":")[2].rpartition(".")[2].partition("#")[0]


def fingerprint(text: str) -> str:
    """Reduce an own text to what two of them are compared by.

    Args:
        text: The own text.

    Returns:
        A hash of its lines without trailing white space and without empty lines, as
        `calu.unit_texts.differing` compares them.
    """
    kept = "\n".join(line.rstrip() for line in text.splitlines() if line.strip())
    return hashlib.sha256(kept.encode()).hexdigest()


def head(text: str) -> str:
    """Cut an own text to the lines that stand for a unit's contract.

    Args:
        text: The own text.

    Returns:
        Its first `HEAD_LINES` lines that are not stand-ins for inner units.
    """
    lines = [line for line in text.splitlines() if not line.startswith("[unit ")]
    return "\n".join(lines[:HEAD_LINES])
