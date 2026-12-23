# Who uses a private method of a JavaScript class

JavaScript writes a private method with a `#` before its name, and codalu's name for it is
`Basket.#sum`. The same sign begins the number of a second definition of a name
(`Basket.size#2`). calu leaves that number out when it looks for the code that uses a unit,
and must not cut off the name of a private method.

`before/` is the project as Calu judged it. `private_changed/` has `basket.ts` with another
contract of `#sum`: it rounds and says so.

| Unit | Judged after the change | Why |
|---|---|---|
| `Basket.#sum` | yes | its text changed |
| `Basket.total` | yes | it calls `this.#sum()` |
| `Basket` | yes | a class promises its methods |
| `Basket.add`, `Basket.count` | no | they use the field `#prices` only |
| `sum` and `average` of `rows.ts` | no | another function called `sum` |

The test is in `tests/unit/test_changed_ts_units.py`.
