# The tests' own checker instructions

A copy of the texts in `src/calu/defaults/checkers/`, taken on 2026-12-31. Every test that is not
`live` reads these instead of the shipped ones (`tests/conftest.py`), so changing a shipped
instruction breaks no test of the mechanism.

The copy need not follow the shipped texts. Change it only when a test needs a text it does not
have, for example a new section that code refers to. A file missing here is read from the
shipped texts.

Three kinds of tests read the shipped texts all the same:

| Tests | When they run |
|---|---|
| with the fixture `shipped_texts`: the files are in the package, hold no test trigger and name the answer fields, tools and sections the code relies on | always |
| with the marker `wording`: lengths, sentences the owner asked for, the list of shipped versions | by hand: `uv run pytest -m wording` |
| with the marker `live`: what a model decides with them | by hand, with API keys |
