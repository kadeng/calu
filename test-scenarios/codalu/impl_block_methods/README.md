# A Rust type and the methods of its `impl` blocks

In Python a method is written inside its class, so the class's lines span it. In Rust
the methods of a type are written in `impl` blocks, outside the lines of the `struct`.
This scenario is for one rule of the per-unit review: a type is judged again when one of
its methods appears, disappears or changes its contract, because a type promises its
methods. For Rust, Calu takes the type from the method's name: Codalu names the method
`Basket.total`, and the file has a unit `Basket`.

`before/` is the project as Calu judged it. Each other folder holds `src/basket.rs` in a
changed form, and a test saves that file over the one of `before/`.

```text
before/src/
  lib.rs       the two modules
  basket.rs    struct Basket
               impl Basket             the method total
               trait Priced            the method price
               impl Priced for Basket  the method price, which calls total
               impl Receipt            the method heading, for the struct of receipt.rs
               fn count
  receipt.rs   struct Receipt
```

| Folder | The change | Judged, and why |
|---|---|---|
| `method_changed/` | `Basket.total` returns whole units and says so | `Basket.total`. `Basket`, the type it belongs to. `Basket.price`, which calls it. Not the top level, which holds the `impl` lines |
| `method_added/` | `impl Basket` gets the method `is_empty` | `Basket.is_empty` and `Basket` |
| `heading_changed/` | `Receipt.heading` returns capital letters and says so | `Receipt.heading` alone |

`heading_changed/` shows the limit. `Receipt` is defined in another file, and a unit's
parent is a unit of the same file. So the struct `Receipt` is not judged again for a
method that another file gives it. The code that calls the method is still found, by the
lookup of the method's users.

The tests are in `tests/unit/test_top_level_users.py`, and they run with Codalu only:
the stand-in outline of the other tests reads Python.
