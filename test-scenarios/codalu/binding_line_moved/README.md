# binding_line_moved

`limit` leaves `rates.py`. Two files bind its result at their top level, and the line of that
binding has moved between the two states. codalu answers for the judged state (`before/`), so
its line numbers count there. In the present files (`after/`) another line has that number.

| File | Line 3 in `before/` | Line 3 in `after/` | To judge again |
|---|---|---|---|
| `src/shop/orders.py` | `TOTAL = limit()` | empty, because an import was added above | `room`, which reads `TOTAL` |
| `src/shop/stock.py` | `TOTAL = limit()` | `SPARE = 1` | `room`, which reads `TOTAL`; not `spare`, which reads `SPARE` |

Both files are in the review. The texts of `room` and `spare` are the same in both states.

Read in the other direction, `limit` is new: `before/` is what the review read, `after/` is the
judged state, and the files on disk have changed again since the review read them.

Used by `tests/unit/test_codalu_enforce.py`.
