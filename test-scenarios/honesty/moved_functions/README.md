# Two functions move to a new file, and one of them changes on the way

In `before/`, `src/shop/util.py` holds `shorten` and `quote`. In `after/`, both are in the new
file `src/shop/text.py`, and every import is adapted.

| Function | What happened | Code that uses it | To judge again |
|---|---|---|---|
| `shorten`, with `fits` inside it | moved, the text is the same | `util.label`, `orders.row` | no |
| `quote` | moved, and it uses single quotes now | `orders.title` | yes: `title` still says "double quotes" |

`mails.subject` is judged again too, without need. It calls `tools.shorten`, and `tools` is another
file now. Calu knows that the function is the same, but not whether everything else that code
could take from the two files is, such as a constant.

A function that only moved promises what it promised before, so nobody who calls it has to be
judged again (requirement 126). In a real session on Calu's own code, moving two functions
once made Calu judge 130 functions, and the agent waited almost five minutes.

`LIMIT` stays in `util.py`. In `orders.py` its import stands on a new line, and it means the same as
before, so that's no reason either.

A second use of the project: `src/shop/util.py` is renamed as a whole. The test makes that state
itself, because only the file's name and the imports change.
