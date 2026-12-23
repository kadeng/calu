# A module starts to do something when it is imported

In `after/` the module `settings.py` prints the environment as soon as something imports it, and its
documentation says so. No function changed. The code that imports the module has that effect now
too, so it has to be judged again.

| File | What it does with `settings` | To judge again |
|---|---|---|
| `report.py` | imports it at the top of the file | the top level of the file |
| `check.py` | imports it inside `within_limit` | `within_limit` |
| `notes.py` | has a variable of that name and imports nothing | nothing |
