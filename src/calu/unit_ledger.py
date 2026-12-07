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
followed at that own text, or absent there. One review round uses the ledger like this:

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
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field

from calu.unit_texts import UnitText, differing

WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
"""A name in code, for the comparison of changed lines with the units inside a unit: at
least three characters, so that `i` and `x` connect nothing."""

HEAD_LINES = 12
"""How many lines of a unit's own text stand for its contract where no model worded one: a
new or a removed unit."""


@dataclass(frozen=True)
class ContractQuestion:
    """One question to the model: did the contract of a unit change between two own texts?"""

    name: str
    before: str
    """The own text against which the users of the unit were judged."""
    now: str
    """Its own text now."""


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

    def plan(
        self,
        path: str,
        settled_sha256: str,
        earlier: Mapping[str, UnitText],
        now: Mapping[str, UnitText],
        held: Collection[str] = (),
        known_honest: bool = False,
    ) -> UnitPlan:
        """Say what a review round has to do for one file.

        Side effects: forgets the entries of the path if they belong to another settled
        content. With `known_honest`, records every present unit as honest.

        Args:
            path: The file.
            settled_sha256: The SHA-256 of its settled content.
            earlier: The units of the settled content; empty for a file without one.
            now: The units of the present content.
            held: The units with an open mark or to judge again.
            known_honest: True if the present content is honest as a whole: a trusted
                content, or one whose marks a person closed.

        Returns:
            The plan. A unit of `held` is always judged, also with `known_honest`.
        """
        if self.base.get(path) != settled_sha256:
            self.forget(path)
            self.base[path] = settled_sha256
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
