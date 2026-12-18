# Methods the language calls without naming them

`Bag` in `src/pkg/model.py` has special methods. No caller writes `__len__` or `__eq__`:
`len(bag)` and `first == second` call them. Codalu reports places for some special methods
and none for others. For those it says that the method is used "by convention". The tests
of enforce mode (`tests/unit/test_codalu_enforce.py`) check that Calu then searches for the
class's name, as it does without Codalu, so that `count` and `same` are judged again.

| Changed method | Codalu's places | Who decides | Judged again |
|---|---|---|---|
| `Bag.__init__` | `make` constructs a `Bag` | Codalu | `make` |
| `Bag.__enter__` | the `with` statement in `within` | Codalu | `within` |
| `Bag.__len__` | none: used by convention | the search for `Bag` | every function that names `Bag`: `make`, `count`, `same`, `within` |
| `Bag.__eq__` | none: used by convention | the search for `Bag` | the same four |

`nothing` calls `len` on something else and names no `Bag`. It is never judged again.
