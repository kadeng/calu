# One edit in three languages

calu asks codalu which units an edit touches, and shows them to the checkers
(`calu.codalu.edits`). The same edit is made here in Python, TypeScript and Rust, and calu
has to get the same answer for each.

| Unit | What the edit does |
|---|---|
| top level | the constant `LIMIT` gets another value |
| `Price.text` | only its body changes; it now also calls `send` in the file `mail` |
| `Price.rounded` | only its documentation changes |
| `discount` | gets a second parameter |
| `Price.label` | stays as it is, but moves to other lines |
| `tax` | is new |
| `Old` with its method `Old.text` | is removed; calu names `Old` alone |

`notes.txt` is in no language codalu reads.
