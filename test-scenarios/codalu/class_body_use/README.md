# Uses outside a function body

`src/pkg/limits.py` defines `default_limit`. `src/pkg/settings.py` uses it in five places,
and four of them are not inside the body of a function:

| Line of `settings.py` | Where the use stands | The unit to judge again |
|---|---|---|
| `limit: int = field(default_factory=lambda: default_limit())` | the body of the class `Settings` | `Settings` |
| `retries: int = default_limit()` | the body of the class `Settings` | `Settings` |
| `self.limit = default_limit()` | the method `Settings.reset` | `Settings.reset` |
| `def padded(size=default_limit()):` | a default value in the signature of `padded` | `padded` |
| `TOTAL = default_limit()` | the top level of the file | the top level |

Two things are tested on it (`tests/unit/test_codalu_enforce.py`).

**The unit of a use is the one whose text holds it.** Codalu names the top level of the
file as the owner of the first, the second and the fourth place, because that code runs
when the module is imported. The per-unit review cuts a file by lines: the body of a class
belongs to the class, and a signature to its function. So Calu takes the innermost unit
around the line when Codalu's owner is the top level.

**A name bound outside a function body carries the use one step.** The class attribute
`limit` and the module's `TOTAL` get their values from `default_limit`:

| Unit | Reads | Judged again |
|---|---|---|
| `Settings.describe` | `self.limit` | yes |
| `budget` | `TOTAL` | yes |
| `Settings.name`, `unrelated` | neither | no |

The word search has followed such a name since before Codalu; with Codalu deciding, Calu
adds the same units to Codalu's answer.
