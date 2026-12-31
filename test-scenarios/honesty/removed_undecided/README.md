# removed_undecided

`rates.py` is deleted, and `stock.py` is new and has nothing to do with it. `orders.py` is the
same in both states. It calls `plugin.limit()` three times outside every function body, on a
module that is loaded by name, so codalu cannot tell whether a call used `Rates.limit`.

| Place in `src/shop/orders.py` | To judge again while the place is not dismissed |
|---|---|
| `TOTAL = plugin.limit()` | the top level, and `room`, which reads `TOTAL` |
| `size = plugin.limit()` in the body of `Order` | the top level, and `Order` |
| `part=plugin.limit()`, a default value | the top level, and `split` |

`spare` uses none of it. `rates.py` is no file of the review, because it is gone. The question
to the model still has to name it.

Used by `tests/unit/test_moved_units.py`.
