# Lines that start with a star

A line that starts with a star is a line of a block comment in most languages. In Rust and C it can
also be a statement that writes through a pointer or a reference.

- `rust/`: `add` calls `step` in `*total += step(3);`, and `clear` calls it in
  `**total = step(0);`. `noted` only mentions `step`, in a block comment inside its body.
- `c/`: `put` calls `step` in `*p = step(3);`. `noted` only mentions it in a block comment.

calu took every line with a star at its start for a comment. So `add`, `clear` and `put` were
not judged again after the contract of `step` changed.

The test is in `tests/unit/test_dependents.py`.
