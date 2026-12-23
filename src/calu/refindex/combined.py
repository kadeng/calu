"""The combined reference index: search first, then explain away (the owner's idea).

It finds the code that refers to a unit in two stages. The second stage only looks at what
the first could not decide.

1. **Search.** The word search lists the places where the unit's name occurs, in the files
   it reads and without the hits its rules leave out (`calu.refindex.search`). Most of these
   places mean something else.
2. **Judge** (optional). A model reads each place: "yes" makes it a referrer, "no" drops
   it, "unsure" leaves it unclear.

Why this order is safe: the judge can only confirm a place or drop it with a reason.
Without a judge every place stays unclear. A referrer can be lost in two ways:

- The judge wrongly says "no".
- The search does not report the place: the file is in another language than the unit
  (`SearchIndex.same_language`), is left out or is over a limit, or a rule drops the hit. Only
  a limit or a file that could not be read or listed shows in the answer (`complete`,
  `problem`).

A third stage stood between the two until 2026-12-18: a language server that confirmed or
dismissed places. codalu took its role, and a session asks codalu before this index
(`calu.session.codalu_link`, `lib/codalu/CALU_INTEGRATION_DESIGN.md` section 4).
"""

from dataclasses import dataclass

from calu.refindex.judge import MatchJudge
from calu.refindex.model import Place, ReferenceIndex, Referrers, Unit


@dataclass
class CombinedIndex:
    """A word search whose hits a judge sorts (see the module docstring)."""

    search: ReferenceIndex
    """The complete index, usually a `SearchIndex`; its unclear places are the candidates."""
    judge: MatchJudge | None = None
    """The model that reads the candidates."""

    async def referrers(self, unit: Unit) -> Referrers:
        """Find the places that reference `unit`.

        Side effects: those of the two stages: reading the project's files, model calls.

        Args:
            unit: The unit.

        Returns:
            The referrers the search or the judge confirmed, the places the judge could
            not settle as unclear, and the number of dismissed occurrences. `complete` and
            `problem` are the search's.
        """
        found = await self.search.referrers(unit)
        confirmed: dict[tuple[str, int], Place] = {(p.path, p.line): p for p in found.referrers}
        dismissed = found.dismissed
        unclear: list[Place] = list(found.unclear)
        if self.judge is not None and unclear:
            left, unclear = unclear, []
            answers = await self.judge.judge(unit, left)
            for place in left:
                # A place the judge's answer leaves out counts as "unsure".
                answer = answers.get(place, "unsure")
                if answer == "yes":
                    confirmed.setdefault((place.path, place.line), place)
                elif answer == "no":
                    dismissed += 1
                else:
                    unclear.append(place)
        return Referrers(
            referrers=tuple(confirmed[key] for key in sorted(confirmed)),
            unclear=tuple(unclear),
            dismissed=dismissed,
            complete=found.complete,
            problem=found.problem,
        )
