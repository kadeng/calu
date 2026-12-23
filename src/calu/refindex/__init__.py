"""The reference index: which places in a project refer to a given function, method or class.

Why calu needs it: when the documented behaviour of a unit changes, the code that uses the
unit relied on the old description and has to be checked again for honesty
(`agent/records/notes/honesty-dependencies-design.md`).

The implementations answer the same question through one interface, `ReferenceIndex`, so
that one can be exchanged for another (the owner's requirement 52):

- `SearchIndex` (`search.py`): a word search over the project's files, by default only those
  in the unit's own language. It is slow. It leaves out the occurrences that its rules take
  for something else, such as prose and Python comments. It cannot tell which of the others
  really mean the unit, so it reports them all as "unclear". `Referrers.complete` is False if
  a limit or an unreadable file kept it from searching everything.
- `CombinedIndex` (`combined.py`): the word search first, then a model (`judge.py`) for the
  places it found.

Both follow one rule: they never answer "nothing refers to this" merely because they know
nothing. What they cannot decide is reported as unclear, and a checker reads those places.

This index is what a session asks where codalu has no answer (`calu.session.codalu_link`).
The package also holds the client for a language server (`lsp.py`, `servers.py`), which no
session uses at present, and the way a helper program is started in a sandbox (`launch.py`),
which codalu uses too.

Importing this package does not load a model library. `judge` and `combined` use Pydantic
AI; import them by their module names.
"""

from calu.refindex.model import Place, ReferenceIndex, Referrers, Unit
from calu.refindex.search import SearchIndex

__all__ = ["Place", "ReferenceIndex", "Referrers", "SearchIndex", "Unit"]
