# A rebound name with users the comparison of places cannot see

As in `rebound_names`, `src/pkg/__init__.py` imports `fetch` from another module in
`after/` than in `before/`, and no contract changed. Two files use the re-exported name.
For neither does the comparison of places between the judged state and the present one
give an answer:

| File | Why places cannot be compared | What Calu does |
|---|---|---|
| `src/app/use.py` | It is in the same review for another edit: `after/` adds `tidy` above `load`, so every later line moved. | Every unit of the file that now uses the unit the name means is judged again. |
| `src/app/starred.py` | It gets `fetch` through `from pkg import *`, which Codalu does not resolve. Codalu reports a coverage gap for the file and has no place in it. | Calu's word search reads the file for the name. |

The test (`tests/unit/test_codalu_enforce.py`) expects exactly these units:

| Unit | Uses | Found |
|---|---|---|
| `use.py`: `load` | `fetch` from `pkg`: it was `network.fetch`, it is `cache.fetch` | yes |
| `use.py`: `raw` | `fetch` from `pkg.network` directly | no: it means what it meant |
| `use.py`: `tidy`, `idle` | nothing of these | no |
| `starred.py`: `pull` | `fetch` through the wildcard import | yes |
| `starred.py`: `spare` | nothing of these | no |
