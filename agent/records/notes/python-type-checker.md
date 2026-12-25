# Which type checker for calu's Python code (2026-12-25)

basedpyright's maintainer put it into maintenance mode on 2026-11-24
([announcement](https://detachhead.codeberg.page/workproperly/blog/2026/11/24/the-state-of-python-type-checking-and-the-future-of-basedpyright/)):
no new features, no more merges from pyright, simple and critical fixes only. He recommends pyrefly.
He also calls recent pyright releases slower and less stable. That matters here, because CI used pyright.

## What relied on it

| Where | Use | Effect if basedpyright stops |
|---|---|---|
| Editor on this repository (`.vscode/`, a development dependency) | language server | no fixes for new Python versions |
| CI and `scripts/wsl-test.sh` | pyright, not basedpyright | none, but see above |
| A calu session | nothing since 2026-12-18; codalu answers instead | none |
| `calu.refindex.lsp`, `servers.py` | the default Python server of a client that nothing calls | none today |
| codalu | names it in design documents as one possible type oracle | none |

## Measured

The code was calu's `src` and `tests` on the development machine, with pyright 1.1.414, basedpyright 1.40.2,
pyrefly 1.5.3 and ty 1.5.0.

To see what each tool misses, 549 type errors were planted in a copy of `src/calu`, at most two per file and one
per function: a misspelt attribute, an argument replaced by `object()`, a missing argument, a wrong return value.
Only errors a tool did not report before count.

| | pyright | pyrefly | ty |
|---|---|---|---|
| Time for `src` and `tests` | 87 s | 1.5 s | 0.7 s |
| Planted errors found | 502 | 502, the same ones | 493 |
| Errors on the unchanged code | 0 | 71, in 39 places | about 570 |

The planted errors are simple ones. The numbers say little about hard generic code.

basedpyright took as long as pyright. It reported 5 errors in `filelocks.py` that pyright does not, so editor and
CI disagreed.

As a language server, asked for the 97 to 100 references of one function right after the start:

| | basedpyright | pyrefly | ty |
|---|---|---|---|
| References at once | 100 | 5 | 100 |
| References 12 s later | 100 | 97 | 100 |
| Says when it has read the project | yes, a log message | no | no |

## Plan

1. **pyrefly for the editor and for CI**, pyright and basedpyright removed (this branch, D371).
2. **The unused client stays.** The owner keeps it for point lookups by a type oracle (requirement 113, Q29 part 5;
   `lib/codalu/CALU_INTEGRATION_DESIGN.md`, section 7). The next section measures what such lookups would give.
3. **Look again when pyrefly 1.6 is out**, or if an update brings many new errors. ty is the alternative.

The way back is small: the changes to the code are valid for pyright too (checked), so only the configuration would change.

## Point lookups at the places codalu can't decide

The table of references above says nothing about the type oracle, which would never ask for references. So each
server was asked for the receiver's type and for the definition of the called name, at the places codalu answers
"unknown" on calu's own code. The servers had 15 s to start. "Resolved" means that the definition is somewhere else
than the changed unit.

| Changed unit | Undecided places | ty | pyrefly | basedpyright |
|---|---|---|---|---|
| `Pause.wait` | 268 | 256 resolved, 4.8 s | 264, 6.1 s | 264, 15.3 s |
| `LspNavigator.close` | 487 | 480, 2.4 s | 482, 4.7 s | 482, 4.6 s |
| `ConversationRow.line` | 56 | 55, 0.6 s | 44, 1.4 s | 53, 1.1 s |
| 300 random units | 14,146 (8,193 distinct) | 13,156, 21.9 s | 13,279, 79.4 s | 13,496, 27.5 s |

For comparison, the sweep on Haiku took 10 to 28 s for `Pause.wait` and left 177 to 185 units
(`honesty-review-2026-12-22.md`, section 2).

These numbers are an upper bound. A definition in a base class or a protocol can still run the changed unit, so a
lookup alone proves nothing; codalu's rules have to decide with the type. Not measured: memory, the start of a server
in a session, and whether a lookup would dismiss a call that really happens.

The oracle was built the same day (D372). Its measurements are in `test-plan.md`, section BQ. In bulk and from a cold
start, with all files opened first, ty answered the 268 places of `Pause.wait` in 1.4 s and pyrefly in 2.8 s. For the
8,175 places of the 300 units ty needed 2.8 s and 521 MB, pyrefly 46 s and 1.7 GB.

## What the change leaves

- pyrefly's 64 warnings are not shown (`min-severity`). Most are style (`str()` of a string). One is worth
  acting on: pydantic-ai removes `RetryPromptPart` in version 3 (`src/calu/models.py`).
- The 160 comments `# pyright: ignore` still count (`enabled-ignores`) and stay where they are.
