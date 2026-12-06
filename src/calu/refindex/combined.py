"""The combined reference index: search first, then explain away (the owner's idea).

It finds the code that refers to a unit in three stages. Each stage is cheaper than the next
one, and each later stage only looks at what the earlier ones could not decide.

1. **Search.** The word search lists every place where the unit's name occurs. Nothing is
   missed, but most of these places mean something else.
2. **Fast index** (optional), for example a language server:
   - A place it reports as a reference is a referrer.
   - For each other place it is asked what the name there refers to. If that is the unit,
     the place is a referrer. If it is another definition, the place is dropped. If it does
     not know, the place goes on to the next stage.
   - If its list of references is not complete, it drops no place. A call through a base
     class or an interface resolves to the base method, which is "another definition".
     Only the list of references shows that such a call uses the unit. Without a complete
     list, "another definition" counts as "does not know".
3. **Judge** (optional). A model reads each place that is left: "yes" makes it a referrer,
   "no" drops it, "unsure" leaves it unclear.

Why this order is safe: the two later stages can only confirm a place or drop it with a
reason. A stage that is missing, not ready or knows nothing leaves its places unclear. So a
weak index never hides a referrer; it only leaves more work for the judge.

A referrer can be lost in two ways only: the fast index wrongly says "another definition",
or the judge wrongly says "no".
"""

from dataclasses import dataclass

from calu.refindex.judge import MatchJudge
from calu.refindex.model import Place, ReferenceIndex, Referrers, Resolution, Resolver, Unit


@dataclass
class CombinedIndex:
    """A word search whose hits a fast index and a judge sort (see the module docstring)."""

    search: ReferenceIndex
    """The complete index, usually a `SearchIndex`; its unclear places are the candidates."""
    fast: ReferenceIndex | None = None
    """An index whose confirmed referrers are taken as they are, e.g. a `NavigatorIndex`. If it
    is a `Resolver` too, it is asked about every other candidate."""
    judge: MatchJudge | None = None
    """The model that reads what is left over."""

    async def referrers(self, unit: Unit) -> Referrers:
        """Find the places that reference `unit`.

        Side effects: those of the three stages: reading the project's files, asking a
        language server, model calls.

        Args:
            unit: The unit.

        Returns:
            The referrers the fast index or the judge confirmed, the places nobody could
            settle as unclear, and the number of dismissed occurrences. Not `complete` if the
            search was not. The fast index's own answer may be incomplete, because the
            index is not ready, not installed, or failed. Its problem is then added to
            `problem`, and it dismisses no place: "another definition" from it counts as
            "does not know". The answer stays complete, because the search's places are
            still judged or unclear.
        """
        found = await self.search.referrers(unit)
        confirmed: dict[tuple[str, int], Place] = {(p.path, p.line): p for p in found.referrers}
        dismissed = found.dismissed
        problem = found.problem
        left: list[Place] = list(found.unclear)
        if self.fast is not None:
            known = await self.fast.referrers(unit)
            if known.problem:
                problem = f"{problem} The fast index: {known.problem}".strip()
            for place in known.referrers:
                confirmed.setdefault((place.path, place.line), place)
            left = [place for place in left if (place.path, place.line) not in confirmed]
            if isinstance(self.fast, Resolver):
                undecided: list[Place] = []
                for place in left:
                    answer = await self.fast.resolve(place, unit)
                    if answer is Resolution.UNIT:
                        confirmed[place.path, place.line] = place
                    elif answer is Resolution.OTHER and known.complete:
                        dismissed += 1
                    else:
                        undecided.append(place)
                left = undecided
        unclear = left
        if self.judge is not None and left:
            unclear = []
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
            problem=problem,
        )
