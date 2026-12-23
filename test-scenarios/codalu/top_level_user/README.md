# Who judges a file's top level again

The top level of a file is its code outside every function and class. This scenario is
for one rule of the per-unit review (requirement 116): a file's top level is judged again
because of a function or class only when one of its own lines uses that unit. The lookup
of a changed unit's users finds such a line, as it finds every other user. A file's top
level is not judged because a function was added to the file, removed from it, or
changed its contract there.

`before/` is the project as Calu judged it. Each other folder holds one file in a changed
form, and a test saves that file over the one of `before/`.

```text
before/src/shop/
  rates.py     defines rate and fee; its top level uses neither
  report.py    top level: STANDARD = rate("standard") and BASE_FEE = fee(100.0);
               total reads STANDARD
  table.py     top level: BY_NAME = {"tax": rate}, a reference without a call;
               names reads BY_NAME
  notes.py     top level: a variable of its own called rate, and a string with the word;
               exchanged reads the variable. Nothing here uses shop.rates
  sizes.py     defines scale; its own top level calls it: LARGE = scale(20); fits reads LARGE
  basket.py    the class Basket with the method total
```

| Folder | The change | Judged, and why |
|---|---|---|
| `rate_changed/` | `rate` returns percent and says so | `rate`. The top levels of `report.py` and `table.py`, which use it. `total` and `names`, which read what those lines bind. Not the top level of `rates.py` |
| `function_added/` | `rates.py` gets the function `deposit` | `deposit` alone |
| `function_removed/` | `fee` is gone from `rates.py` | The top level of `report.py`, which calls it. No unit of `rates.py` |
| `scale_changed/` | `scale` triples and says so | `scale`. The top level of `sizes.py`, because it calls `scale`. `fits`, which reads `LARGE` |
| `behaviour_changed/` | `fee` rounds to cents. Its signature and its doc comment are the same | `fee`, and the top level of `report.py`, which calls it, if the model says that the contract changed |
| `constant_changed/` | `LARGE = scale(25)` in `sizes.py` | The top level of `sizes.py`, and `fits`, which reads `LARGE` |
| `method_changed/` | `Basket.total` rounds and says so | `Basket.total`, and the class `Basket` around it: a class promises its methods, so that rule stays |

`notes.py` is the confounder of `rate_changed/`. Codalu resolves its `rate` to the
variable of that file, so with `honesty.codalu.mode` "enforce" nothing of `notes.py` is
judged. The word search cannot tell the two apart: with it, the top level of `notes.py`
and `exchanged` are judged as well. The string that only mentions the word counts in
neither.

The tests are in `tests/unit/test_top_level_users.py`.

The log line of a lookup says what is known about the change. Only the texts can show that a
signature or a doc comment changed. In `behaviour_changed/` neither did, and the line once said
so all the same.
