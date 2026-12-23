# A test added above the others

Each test of `store.test.ts` has a `createStore` and a `Counter` of its own inside its
callback. An agent adds a test at the top. The units in the callbacks below it have the text
they had, so nothing about them has to be judged again.

codalu once named them by the number of anonymous functions before them. All were removed and
new units then, and calu judged each again and looked for code that uses a `createStore`. In
pmndrs/zustand one added test cost 2.3 million input tokens and five minutes.

`before/` is the project as Calu judged it. `test_added/` has `store.test.ts` with a test
`counts from zero` above the others.

| Unit | Judged after the change | Why |
|---|---|---|
| the top level of `store.test.ts` | yes | the added lines are in it |
| `createStore` and `Counter` of `counts from zero` | yes | they are new |
| `createStore` and `Counter` of the two tests below | no | same text, same name |
| `setup` of `shared.test.ts` | no | its `createStore` is the one of `src/store.ts` |

That is the result with `honesty.codalu.mode` "enforce". With "outline" the word search names
the users of the new `createStore`, and every unit with that word is judged as well.

The test is in `tests/unit/test_changed_ts_units.py`.
