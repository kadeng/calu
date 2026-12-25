# Users of a function in Rust, TypeScript and Scala

Calu parses Python itself. In any other language it needs someone to say which unit a line
belongs to. `tests/unit/test_codalu_lookups.py` asks Codalu for that on this project.

| File | What it holds |
|---|---|
| `src/c.rs` | `print_something_c`, and `twice`, which calls it |
| `src/b.rs` | Two more callers, a function and a method of an `impl` block, and `idle`, which doesn't call it |
| `web/store.ts` | `save` |
| `web/client.ts` | Callers of `save` at the top level, in an arrow function inside a method, and in a setter |
| `app/Main.scala` | A caller in Scala, which Codalu doesn't read |
