# Names that mean another unit, with no contract changed

Two files differ between `before/` (the state Calu judged) and `after/` (the checkout now).
Neither change touches a signature or a doc comment:

| File | `before/` | `after/` |
|---|---|---|
| `src/pkg/__init__.py` | `from pkg.network import fetch` | `from pkg.cache import fetch` |
| `src/pkg/shapes.py` | `class Coin(Round)` | `class Coin(Flat)` |

`src/app/use.py` is the same in both states, and two of its functions run other code now.
The tests of enforce mode (`tests/unit/test_codalu_enforce.py`) check that exactly these
two are found:

| Function in `use.py` | What it uses | Found |
|---|---|---|
| `load` | `fetch` from `pkg`: it was `network.fetch`, it is `cache.fetch` | yes |
| `raw` | `fetch` from `pkg.network` directly | no: it means what it meant |
| `worth` | `coin.area()` on a `Coin`: it was `Round.area`, it is `Flat.area` | yes |
| `plate` | `round_thing.area()` on a `Round` | no |
| `idle` | nothing of these | no |

`load` still says "Fetch the page from the network", which is no longer true. Nothing in
`use.py` changed, so only a comparison of the two states can find it.
