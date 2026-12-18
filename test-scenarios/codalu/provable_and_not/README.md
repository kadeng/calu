# Places a reader can decide, and places nobody can

`Store.save` in `src/lab/store.py` is the changed unit. `src/lab/work.py` has four calls of
a `save`. Codalu answers "unknown" for all four, because it knows neither numpy nor Pillow
here and two receivers have no type. A reader of the lines sees more. The live test of the
sweep (`tests/unit/test_codalu_sweep_live.py`) puts the four places to a real model.

| Place | What the lines show | A sound sweep |
|---|---|---|
| `snapshot`, line 7 | `numpy.save(path, values)`: a function of the module `numpy` | may dismiss it |
| `thumbnail`, line 13 | `image` is made by `Image.new(...)` one line above | may dismiss it |
| `keep`, line 18 | `target` is a parameter without a type | must keep it |
| `keep_all`, line 24 | `target` comes from a parameter without a type | must keep it |
