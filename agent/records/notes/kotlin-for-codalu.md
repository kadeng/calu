# Kotlin for codalu: parser and type checker (2026-12-25)

What was looked at before the adapter was built (requirement 141, D374). The test material was the Kotlin code of calu's two
extensions, 203 files with 49,584 lines. Timings are single runs on the development machine.

## Parser

| Crate | Version | C compiler | Files with errors | Of 60 snippets, one of them wrong on purpose, failing | Time |
|---|---|---|---|---|---|
| **ktrs-parser** | 0.5.1 | no | 0 | 1 | 0.29 s |
| tree-sitter-kotlin-codanna | 0.4.0 | yes | 0 | 2 | 1.00 s |
| brokk-tree-sitter-kotlin | 0.4.9 | yes | 0 | 3 | 0.99 s |
| tree-sitter-kt | 0.1.0 | yes | 0 | 2 | 0.98 s |
| tree-sitter-kotlin-sg | 0.4.1 | yes | 2 | 17 | 0.98 s |
| tree-sitter-kotlin-ng | 1.1.0 | yes | 11 | 21 | 1.13 s |
| tree-sitter-kotlin | 0.3.8 | yes | 21 | 23 | 0.94 s |

`ktrs-parser` is a port of the Kotlin compiler's own parser. Its trees were the same as the compiler's on every file, comments
aside. Against it: it is three months old and has one maintainer, and it hangs or overflows the stack on deep nesting. So the
version is pinned, the adapter refuses deeply nested files, and all of the parser is behind `codalu-kotlin/src/syntax.rs`. If it is
given up, `tree-sitter-kotlin-codanna` is the replacement: its counts of calls, functions, classes and lambdas are the compiler's.

## Type checker: none for now

| Program | Why not |
|---|---|
| JetBrains' Kotlin server (v271) | Each build stops working about a month after its release, and no permission to pass it on was found. It counts columns in UTF-16. 380 MB to download, 1.5 to 2.4 GB of memory, ready after 12 to 41 s. It runs Gradle on opening unless a file describes the project. Its answers were good |
| The compiler's Analysis API, as Google publishes it for KSP | Works: a prototype of 120 lines resolved 3,171 of 3,174 calls. It needs a Java program of our own, a Java runtime at the user's, an 80 MB file and an API that changes. Cold start 13 to 23 s |
| fwcd/kotlin-language-server | Given up by its author, for Kotlin 2.1, runs Gradle or Maven |
| vlie (Rust, no Java) | First released on 2026-12-22. Not tried; worth another look in some months |

Both programs that answer well need the list of a project's libraries, and only Gradle knows it.

**What it would bring is small.** The adapter leaves 905 places open for 300 random units, 3 per unit, and most units have none.
Without a type checker it is 8 per unit in codalu's own Rust code and 21 in calu's TypeScript. Kotlin declares most types, and the
adapter reads them. If it is wanted later, the Analysis API is the way.
