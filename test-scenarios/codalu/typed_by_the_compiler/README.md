# Common names in TypeScript

`Database.get` of `src/store.ts` changes. `src/uses.ts` calls `get` on values codalu can't type itself. The TypeScript
compiler knows all of them but `anything`. Used by `tests/unit/test_codalu_oracle.py`.
