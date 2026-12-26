# forgotten_caller

One small shop per language. `PriceFormatter.format` gets a new promise, and its caller in another file is not
adapted. `DayStamp.format` has the same name and is not related.

| Language | To judge again | Not to judge again |
|---|---|---|
| C# | `Invoice.Line` | `Log.Entry` |
| Java | `Invoice.line` | `Log.entry` |
| Kotlin | `Invoice.line` | `Log.entry` |
| TypeScript | `line` | `entry` |
| Rust | `line` | `entry` |
| C++ | `line`, `entry` | |

codalu reads C++ without the types of values. Only `clangd` tells the two `format` apart, and it needs a
`compile_commands.json`, which this project doesn't have. So both callers are judged. The Kotlin shop has a package of its
own, because Java and Kotlin files of one package see each other.
