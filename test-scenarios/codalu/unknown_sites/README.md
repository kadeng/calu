# Places Codalu cannot decide

`Store.save` in `src/shop/store.py` is the changed unit. Every other call of a `save` here
is on a value without a type, so Codalu answers "unknown" for it. The tests of the sweep
(`tests/unit/test_codalu_sweep.py`) build the listing a model gets from this project.

| Place | Unit | What the listing shows of it |
|---|---|---|
| `jobs.py`, line 8 | `export` | One place with two lines either side |
| `jobs.py`, lines 13 and 14 | `backup` | Two places next to each other, in one run of lines |
| `jobs.py`, lines 20 and 26 | `report` | Two places far enough apart that a line between them is left out |
| `jobs.py`, line 32 | `both` | Not listed: line 31 of `both` calls `save` on a `Store`, so `both` is judged again anyway |
| `plugins.py`, line 4 | top level | A place outside every function |
