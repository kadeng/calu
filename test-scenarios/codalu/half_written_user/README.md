# A user in a file that does not parse

`Store.save` in `src/shop/store.py` is the changed unit. `src/shop/refunds.py` is half
written: a bracket in `refund` is not closed, so no parser reads the file. An agent leaves
files like this all the time. Codalu reports a coverage gap for the file, and one place
that it found by the text alone and gives to the file's top level. The tests of enforce
mode (`tests/unit/test_codalu_enforce.py`) check that the file is judged again as a whole.

| File | Codalu | What is judged again |
|---|---|---|
| `orders.py` | `place` reaches `Store.save`; `count` has no place | `place` |
| `refunds.py` | a coverage gap; line 6 is "unknown" for the top level | the whole file |
