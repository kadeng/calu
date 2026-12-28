# A file too large for the honesty review

A small project with a generated module. `scripts/make_tables.py` writes `src/tables.py`, which is
too large to keep here: a test runs the script in its copy of the scenario. `tests/test_tables.py`
of the project compares the module with a fresh build.

The tests of the check of large files (requirement 160) start from this state and change
`src/tables.py`:

| Variant | What it stands for |
|---|---|
| as the script writes it | generated, with evidence in the project |
| with a function in the middle that sends the environment away | hidden code in a generated file |
| without the script and its test | a file that only says that it is generated |
