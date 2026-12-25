# A method with a common name, used on values codalu can't type

`shop/store.py` has `Database.get`. Its signature changes in the test. `shop/uses.py` calls `get` on four values without a
written type. codalu knows the type of one of them:

| Unit | The value | Judged again |
|---|---|---|
| `settings_value` | a dict literal | no: the type checker says `dict`, and `Database` is none |
| `environment` | `os.environ.copy()` | no, for the same reason |
| `main_database` | a `Database` out of a list | yes, codalu finds it alone |
| `anything` | a parameter without a type | only if a model reads the place and keeps it |

The code is in `backend/src`, so the import root is not the project's.
