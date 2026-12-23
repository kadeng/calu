# A form feed above the code that uses a unit

A form feed is white space inside a line. codalu, Python's lexer and editors do not count it as
the end of a line. Python's `str.splitlines` does, so a list made with it has every later line
at another number.

- `python/`: `report.py` has a form feed on line 3, and `export` calls `save` on line 8. With
  the lines counted by `splitlines`, the reference judge was shown the docstring of line 7
  marked as line 8, and said that the place does not refer to `save`. So `export` was not
  judged again after the contract of `save` changed (test run of 2026-12-22, case RG5).
- `rust/`: both files have a form feed, and `export` and `idle` are one line each, on the lines
  5 and 6 of `report.rs`. With the lines counted by `splitlines`, the call on line 5 got the
  number 6, which is `idle` in codalu's outline. The definition of `save` on line 4 of
  `store.rs` got the number 5, which is `close`, and counted as a use of `save`.

The test is in `tests/unit/test_dependents.py`.
