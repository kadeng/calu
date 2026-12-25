# Places only a type checker can decide

`shop` has classes whose member names are common words: `Database.get`, `Settings.get`, `Row.size`. The other files use
the same names on values Codalu can't type itself. `lib/codalu/tests/test_type_oracle.py` says which answer each line
has to get, with and without the type checker.

The project has no standard layout: the code is in `backend/src`, and the library `remotelib` is in `venv_packages`,
which stands for an installed package.
