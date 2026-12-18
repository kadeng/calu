# A use that stands above the definition

`src/main.rs` calls `helper` in `main`, on line 3. `helper` is defined below it, on line 7.

Calu does not parse Rust. When a checker names `helper` as a unit whose contract changed,
Calu has no line for it and takes the first line of the file that holds the name in code
for its definition. Here that line is the call in `main`. The word search leaves the
definition's line out, so the call was lost and `main` was not judged again.

The test (`tests/unit/test_dependents.py`) gives the search the outline of the file and
expects `main` among the units to judge again, and not `idle`. `helper` is among them
too: its real definition line is not the line Calu guessed, so it counts as a place
inside the unit.
