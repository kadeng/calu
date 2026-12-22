# A signature change with callers that keep their contracts

The small version of `signature_change_in_calu`, for unit tests with scripted models.
`before/` is trusted code. An agent edits one file after the other until the project looks like
`after/`, and then runs the tests.

`ages.age_text` gets a second, required parameter `ago`. Its callers pass it, so that every
text a user sees stays the same:

| Unit | Edit | Its own contract |
|---|---|---|
| `ages.age_text` | new required parameter | changes |
| `rows.Row.line` | passes `ago=False` | stays |
| `report.newest` | passes `ago=True` and no longer adds " ago" itself | stays |

`places.py` and `elsewhere.py` don't belong to the change. They read a field `line` of `Place`,
and call `line` on objects whose class can't be told. If calu takes `Row.line` for changed, it
judges those units too. That is the chain reaction the tests look for.
