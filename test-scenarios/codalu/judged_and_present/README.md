# A checkout as Calu judged it last, and as it is now

Calu's tests of its Codalu integration (`tests/unit/test_codalu_real.py`) open this
project.

- `after/` is the checkout on disk now. The tests copy it into a temporary directory.
- `before/` is the state Calu judged last. The tests never write it to disk: they hand
  the files that differ to Codalu as an overlay, the way a session builds its judged view.

What differs:

| File | `before/` (judged) | `after/` (present) |
|---|---|---|
| `src/app/store.py` | `save` keeps the data on this machine | `save` also sends a copy to a server: its contract changed |
| `src/app/removed.py` | calls `save` | deleted |
| `src/app/client.py`, `generated/bundle.py` | call `save` | unchanged |

`src` is the import root, which Calu has to detect from `src/app/__init__.py`. The tests
leave `generated/` out of the judged files, as a project would with
`honesty.excluded_paths`: Codalu still reads it and reports no caller there.
