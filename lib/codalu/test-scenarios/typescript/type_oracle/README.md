# TypeScript places only a type checker can decide

`app/src/store.ts` has classes, interfaces and functions with common names. `uses.ts` and `legacy.js` use the same
names on values Codalu can't type itself. `lib/codalu/tests/test_typescript_oracle.py` says which answer each use has
to get, with and without the TypeScript compiler. A use is named by the text in quotes on its line.

`installed` stands for `node_modules`; the test renames it.
