# What a unit calls, with the contracts

The honesty review of one unit gets the signature and doc comment of what the unit calls
or reads, so that the reviewer does not have to open the files (`calu.codalu.lookups.uses`,
`calu.session.codalu_link._uses`). The units of `src/shop/jobs.py` are the judged ones.

| Unit | What Codalu resolves | What stays unresolved |
|---|---|---|
| `keep` | `Store.save` (called twice, listed once) and `Store.size`, through the parameter's type `Store` | `other.save`: `other` has no type |
| `nightly` | `keep` in the same file, and `open_store` under its imported name `opened` | `json.loads`: code from outside the project |
| `countdown` | nothing: it calls only itself, and a unit is not listed as its own use | nothing |
| `idle` | nothing | nothing |

The tests are in `tests/unit/test_codalu_lookups.py` (the lookup), in
`tests/unit/test_unit_check.py` (the task's text, with definitions built by hand) and in
`tests/unit/test_codalu_session.py` (a session that asks for the units of a review).
