# Changed lines at the top of a file or a class

A function relies on the constants and imports of its file, and a method on the attributes of
its class. When such a line changes, the units that use its name have to be judged again,
although their own text is the same. codalu says which names a file and a class bind
(`binds`), and Calu says which of them the changed lines lead to.

| File | What changed | Units inside that are to judge again |
|---|---|---|
| `src/limits.py` | a value inside the dictionary `LIMITS`; also the module's documentation and a comment | `fits` |
| `src/words.py` | the module's documentation and a comment, with words that `greet` holds too | none |
| `src/query.py` | a line without indentation inside the text `ORDERS`, below an empty line | `orders` |
| `src/rates.py` | the import behind the name `rate`, and a value inside the attribute `columns` | `gross` for the file; `Table.head` for the class |
| `src/limits.rs` | the import behind the name `rate`; also the file's documentation | `gross` |
| `web/limits.ts` | a value inside the object `limits`; also two comments | `fits` |

`line` in `web/limits.ts` doesn't use the object. Its documentation comment holds the word "limits".
Calu compares words, but leaves the documentation comment out, which codalu gives it.

Calu once compared all words of the changed lines. A reworded comment then sent every function
of a file to review that held a word such as "the".
