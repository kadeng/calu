# A unit moves with the same text, and some code does something else afterwards

[`moved_functions`](../moved_functions/README.md) shows the rule: code keeps its verdict when a
function it calls only moves (requirement 126). This project has the cases where "the text is the
same" isn't enough. None of the functions in the last column has a changed text, none of them
fails, and each one does something else in `after/` than in `before/`.

| What happens | What goes wrong | To judge again |
|---|---|---|
| `Receipt.text` in `papers.py` moves to the class `Invoice` | `Receipt` inherits `Paper.text` now | `show.py`: `show` |
| `open` moves from `files.py` to `names.py` | `files.py` calls the builtin `open` now, which really opens the file | `files.py`: `first` |
| the same | `names.py` called the builtin, and calls the moved function now | `names.py`: `listing` |
| `Form` moves from `forms.py` to `letters.py`, where `Base` is another class | `Form.title` is inherited from the other `Base` | `letters.py` and `forms.py` are judged anyway; `press.py`: `head`, which calls `title` |

`Receipt.text` hasn't moved in Calu's sense, because a method moves only with its whole class. The
same goes for `Form`: its text is the same and its base class isn't. `open` has moved, and Calu
compares who uses it at both places.
