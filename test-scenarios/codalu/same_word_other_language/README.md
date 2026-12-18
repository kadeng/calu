# The same word in another language

Calu's word search reads only files of the changed unit's own language. Codalu reads
every language and answers "unknown" for a member of the same name in any of them. This
project has both kinds of place: a word that only looks the same, and a use across
languages that Codalu models.

| File | What it holds |
|---|---|
| `src/shop/store.py` | The Python method `Store.is_empty` |
| `src/shop/client.py` | `none_kept`, which calls it on a `Store`, and `check`, which calls `is_empty` on a value without a type |
| `native/src/lib.rs` | `none_left`, which calls `is_empty` on a Rust `Vec`; and the class `Bin` with the method `drain`, exported to Python with PyO3 |
| `src/shop/clean.py` | `empty_the_bin`, which calls `Bin().drain()`, and `empty_any`, which calls `drain` on a value without a type |
| `web/list.ts` | `blank`, which calls `is_empty` on a TypeScript object, and `drainAll`, which calls `drain` on one |

What enforce mode judges again (`tests/unit/test_codalu_enforce.py`):

| Changed unit | Judged again | Not judged again |
|---|---|---|
| `Store.is_empty` (Python) | `none_kept`, `check` | `none_left` (Rust) and `blank` (TypeScript): code in another language, and nothing binds Python's method to it |
| `Bin.drain` (Rust) | `empty_the_bin`, `empty_any`: Python uses the exported class | `drainAll` (TypeScript) |

Codalu marks each place in another language (`foreign`) and says whether a binding it
models stands behind it (`bound`). Calu leaves out the undecided places that are
`foreign` and not `bound`.
