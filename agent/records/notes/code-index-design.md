# The code index: a call graph per unit, kept in memory (design, 2026-12-12)

Status: planned, nothing is built. The owner asked for it on 2026-12-12 (requirement 112,
PLAN D343). The review that led here is `solidlsp-review.md`; its section 10 has the
decision to build on calu's own language-server client.

## 1. What it is for

The honesty checkers in unit mode judge one unit at a time. Today they read whole files
and walk call chains with file tools, which costs requests and tokens. In the review run
the owner started in December 2026, a request carried about 97,000 input tokens and a
search over all files took 6 to 10 s. The index answers the checkers' questions from
tables in memory:

| Question | Answer |
|---|---|
| `contract(unit)` | The unit's signature and doc comment |
| `unit_text(unit)` | The unit's own text, without the units inside it |
| `outline(file)` | The units of a file with their lines |
| `callees(unit)` | The units it calls or uses, each with its contract |
| `callers(unit)` | The units that call or use it, with the place of each use |
| `family(unit)` | The methods it overrides and the methods that override it |
| `blast_radius(units, depth)` | The callers of the units, their callers, and so on, with the path to each |
| `symbols(name)` | The units of that name or dotted name |

The graph's nodes are units, as the honesty rules define them: functions, methods,
classes, and the top level of a file. No answer needs a whole file.

Targets, to be checked by a benchmark in the test suite:

| Operation | Target |
|---|---|
| A table read: `contract`, `unit_text`, `outline`, `symbols`, `callees`, `callers`, `family` | under 1 ms |
| `blast_radius` to depth 3 on calu's code | under 10 ms |
| Update after an edit of one file | under 100 ms of calu's own work, plus the server's own time to read the change |
| First build for a checkout of calu's size | under a minute per language with call hierarchy |
| Start with the tables on disk | under a second |

## 2. Measurements behind the design (2026-12-12)

All on calu's own code, one run each, on the development machine. The scripts were in
`/tmp/calu-codeindex/` and are not kept.

| Measurement | Result |
|---|---|
| calu's Python | 521 files, 254,675 lines, 10,413 units with 7,942 different names |
| Outline of a file (`documentSymbol`) | 7.7 ms per Python file; 36 ms per TypeScript file; 60 ms per Kotlin file |
| Occurrences of a unit's name as a word in the Python files | 457,224; per name the median is 2, the 90th percentile 45, the largest 14,098 ("of") |
| `definition` at 500 of those places | median 2.8 ms, 90th percentile 17 ms; 298 answered nothing (words in comments and strings), 199 a unit of the project, 3 a library |
| Resolving every such place once | about 81 minutes |
| `prepareCallHierarchy` and `outgoingCalls` for every function and method of the Python files | 9,536 units in 6.3 s (2.1 s and 4.2 s); 62,128 call edges, 27,778 of them to the project; 654 units got no answer |
| The same for `extensions/vscode` (130 TypeScript files) | 3,241 units in 1.8 s; 4,579 edges, 2,592 to the project; 2,067 units got no answer |
| `semanticTokens/full` for every Python file | 33.1 s for 521 files; 125,966 function, method and type tokens |
| `incomingCalls` of one Python function | 2.5 s the first time, 0.2 s the second |
| `hover` | 5 ms (basedpyright), 15 ms (TypeScript), 96 ms (Kotlin), 1 ms (rust-analyzer) |

What the servers announce and answer:

| Server | Outline | Definition | Implementation | Call hierarchy | Semantic tokens | Type hierarchy |
|---|---|---|---|---|---|---|
| basedpyright 1.40.2 | yes | yes | yes | yes | yes | no |
| typescript-language-server | yes | yes | yes | yes | yes | no |
| rust-analyzer 1.100.1 | yes | yes | yes | yes | yes | no |
| JetBrains' Kotlin server | yes | yes | no | no | yes | no |

Not run: clangd, jdtls, gopls and a C# server. Their capabilities are read from the
`initialize` answer at run time, so the design does not depend on a guess.

The measurements support three conclusions:

1. `outgoingCalls` gives the callees of a unit in one request, already resolved. A whole
   call graph costs seconds, where resolving each place costs more than an hour.
2. The callers of a unit are the inverse of the callee edges. With all edges in memory,
   `callers` is a table read and needs no `references` request.
3. Not every server has call hierarchy, and the units without an answer have to be
   understood (TypeScript: 2,067 of 3,241, probably anonymous callbacks of tests). So
   the index needs a second way to get edges, and a count of what each way misses.

## 3. Where the facts come from: the language server, by capability

The core has no code for a language. It asks the server and chooses the method by what
the server announced in `initialize`:

| Fact | First choice | Fallback |
|---|---|---|
| Units of a file | `textDocument/documentSymbol` | none: a file without an outline has only its top level |
| Call edges of a unit | `prepareCallHierarchy` and `outgoingCalls` | The name tokens inside the unit (next row), each resolved with `definition` |
| Name tokens of a file | `semanticTokens/full`: the tokens of type function, method, class, interface, struct and type | The occurrences of known unit names as whole words |
| Other uses: a function passed as a value, a class in an annotation, a decorator, a base class | The name tokens of the unit that are not inside a call range, each resolved with `definition` | none |
| Base classes of a class | The type tokens in the class's header lines, each resolved with `definition` | `textDocument/implementation`, in the other direction |
| Contract of a unit | The unit's lines from its first line to the start of its body, with the comment block above it, cut by a general rule; `hover` adds the server's rendering | A language module's extractor (section 8) |

Type hierarchy is never used: only two of the tested servers answer it
(`solidlsp-review.md`, section 9.1).

The fallback for call edges is slow where `definition` is slow (the Kotlin server: 80 to
130 ms per request). For such a server the index resolves a unit when a question
first needs it and fills the rest in the background, by priority (section 6).

"Other uses" decide whether the graph is complete enough to rule a place out. Their
number and cost are not measured yet. That measurement is step 0 of the build
(section 11).

### Overridden methods

A call on a value typed as a base class is an edge to the base method, in every server
tested. The index therefore keeps the family of each method:

    family(m) = the methods of the same name in the classes above and below m's class

    callers of m that count for a blast radius =
        callers(m)  ∪  callers(b) for every b in family(m) that m overrides

The classes above come from the base classes (table above). A class that fits a Python
Protocol or a TypeScript interface by structure only has no header to read. For those
the index asks `implementation` of the same-named methods of interfaces and Protocols
only, which bounds the cost. `NavigatorIndex._bases` asks it of every same-named symbol
today, which took 33.7 s for one `__init__`.

A constructor call resolves to the class in Python, Kotlin and TypeScript. So a use of a
class also counts as a use of its constructor. Which member is the constructor comes
from the outline's symbol kind where the server gives one, else from a language module.

## 4. The tables

    FileFacts (by content hash, the same for every checkout)
        units        name, kind, first and last line, own-text lines
        contracts    per unit: signature and doc comment
        tokens       name tokens: line, column, name, the unit around them
    Edges (per checkout)
        out[unit]    -> [(target unit, kind: call | use | base | config, places)]
        in[unit]     -> [(source unit, kind, places)]        the inverse of out
        family[unit] -> the methods above and below
        state[unit]  -> fresh | pending | unknown
    Names
        by bare name and by dotted name -> units

A unit's id is its file and its dotted name in the file (`calu.refindex.model.Unit`). An
edge names units, not lines, so moving a unit inside its file changes no edge.

File facts depend on one file's text only. Edges depend on the other files of the
checkout too, so they belong to a checkout.

Every answer says whether it is complete. It is not when a unit it rests on is `pending`
or `unknown`, when the server was not ready (`LspNavigator.ready`) while the facts were
read, or when a language has no way to find "other uses". The rule of
`calu.refindex.combined` stays: an incomplete answer confirms a use and rules nothing
out. The word search and the reference judge remain behind the index for those cases.

## 5. Updates after an edit

Only what an edit can change is asked again. For an edit of file F:

1. Outline F and cut the own texts (`calu.unit_texts`). Compare with the old facts unit
   by unit (`differing`). The units whose own text changed are *changed*; there may be
   new and removed units.
2. Ask the edges of the changed and new units again. Update `in` by the difference.
3. Removed or renamed units: every source of an edge to them is asked again.
4. New units: every unit that has a name token with the new unit's name is asked again,
   because a call that led elsewhere or nowhere may now lead to the new unit.
5. Units whose contract changed: every caller is asked again, because the type of what
   the changed unit returns can change where the caller's later calls lead. If a
   caller's edges changed, its callers follow, until nothing changes.
6. A unit that waits for its turn is `pending`. A question that needs it either asks it
   at once, before the others, or gets an answer marked not complete.

Steps 2 to 5 cost two requests of 1 to 5 ms per unit where the server has call
hierarchy. The server itself needs time to read a changed file: basedpyright answered
without a new file for about two seconds (`calu.refindex.lsp.SETTLE_S`). The index does
not hide that time. It marks the units and answers "not complete" until the server has
caught up.

The rules in steps 4 and 5 are not proven complete: an inferred type can travel through
more than one unit. The index checks this in two ways:

- A sweep in idle time asks every unit again and compares (seconds for a language with
  call hierarchy). Each difference is logged with the edit that caused it, so the rules'
  misses become a number.
- A sweep runs before the index is used to certify a commit.

An import graph, which the owner asked about, has two uses here. It gives the order of
the background work (the files that import a changed file come first). It can also
replace steps 4 and 5 by an exact rule: a unit's edges can change only if a file in the
import closure of its file changed. The import graph is derived without language code
from the edges themselves: file A depends on file B if a unit of A has an edge to a unit
of B. A language module may give the import lines directly (section 8). Whether the
derived graph is complete enough to rule on is part of step 0.

## 6. Background work and priorities

One worker per checkout and language asks the server, one request at a time, as
`LspNavigator` requires. Its queue has three levels:

    1. what a waiting question needs
    2. units made pending by an edit, and the units around the session's changed files
    3. the rest of the checkout, then the idle sweep

A question never waits for level 3. The first build of a checkout is level 3 work that
starts with the files the session touched and their importers.

## 7. Checkouts and worktrees

A checkout is the unit of honesty (D338) and of the index. The session already keeps one
navigator per checkout and language (`Session._navigators`).

- File facts are stored once per content hash and shared by all checkouts of a
  repository, in memory and on disk. A new worktree needs no outline of a file it shares
  with the main checkout.
- Edges are per checkout. A new worktree starts with a copy of the main checkout's edges
  for the files with the same content, with the state `unknown`. The files that differ
  from the main checkout and their callers are asked first. Until a unit was asked in
  its own checkout, answers that rest on it are not complete.
- An edge whose target the server placed in another checkout is not taken
  (`NavigatorIndex._in_other_checkout` has the reason).
- A language server costs 1 to 3 GB (`solidlsp-review.md`, section 9.2). The server of
  an idle worktree is retired as today (`NavigatorIndex.retire`). The tables stay and
  remain valid while the files' hashes are unchanged; a changed hash is found at the
  next question.
- The tables on disk are below calu's state directory, per repository and checkout,
  never in the project directory: the supervised agent must not be able to write them.

      <state>/codeindex/<repository>/files/<content hash>     file facts
      <state>/codeindex/<repository>/<checkout>/edges         edges, family, states

  What is read from disk is checked against the files' present hashes before use.

## 8. Languages: one module each, all of it optional

The owner's list is Python, TypeScript, Rust, C and C++, Java, Kotlin, C# and Go. A
language works with no module of its own if its server answers the requests of
section 3. A module refines; the core never asks "which language".

    class LanguageSupport(Protocol):          # every member has a default
        suffixes                              # the file endings
        servers                               # ServerKind entries: command, readiness rule, options
        def contract(self, lines, unit)       # signature and doc comment, if the general rule fails
        def constructor(self, class_unit)     # the member a use of the class also uses
        def imports(self, text)               # the files or modules a file depends on
        def resolve_dotted(self, name)        # "pkg.mod.Class" -> a unit, for reference providers

Each language is one file, `src/calu/codeindex/languages/<language>.py`, found by
listing the package. Adding a language adds a file and a folder of test cases and
changes no shared file, so two people adding languages do not edit the same lines. The
table `calu.refindex.servers.KNOWN` is one tuple in one file today; its entries move
into the language modules.

Test cases are one folder per language with the same shape as the constructed examples
of `solidlsp-review.md`, section 9.1: source files in which a comment marks each call
with the unit it must lead to, and a file that lists the expected callers, callees and
family. One test function runs every folder whose server is installed.

Per language, what is known and what is missing:

| Language | Server | Call hierarchy | Readiness rule in calu | To do |
|---|---|---|---|---|
| Python | basedpyright | yes | yes | Protocols through `implementation` |
| TypeScript | typescript-language-server, tsgo | yes | yes | the units without an answer |
| Rust | rust-analyzer | yes | yes, not run in calu | run it |
| Kotlin | JetBrains' server | no | no: "progress" never saw it ready | the fork's signal for the end of indexing; the slow fallback |
| C and C++ | clangd | not run | "progress", not measured | run it; declarations apart from definitions |
| Java | jdtls | not run | "jdtls", not run | run it |
| Go | gopls | not run | none | run it, find a readiness rule |
| C# | csharp-ls or another | not run | "progress", not measured | choose a server, run it |

## 9. References that are not code: Hydra and OmegaConf

A YAML file of a Hydra configuration names Python units as text:

    model:
      _target_: mylib.models.Encoder        # a class or a function
      _partial_: true
      width: 256                            # a keyword argument of the target

Changing `Encoder.__init__` can break this file, and no language server sees it. The
index takes such references from a *reference provider*, a second kind of plug-in beside
the language modules:

    class ReferenceProvider(Protocol):
        def covers(self, path) -> bool
        def units(self, path, text) -> list[OutlineUnit]      # the file's own units
        def references(self, path, text) -> list[TextReference]
            # TextReference: place, the unit around it, the dotted name it means, kind

The index resolves each dotted name to a unit with the language module's
`resolve_dotted` (Python: the module path, then the name in the file) and stores an edge
of kind `config`. The provider for Hydra is `src/calu/codeindex/providers/hydra.py`:

| In the YAML or the Python file | Edge |
|---|---|
| `_target_: a.b.C` | from the configuration node to `C`, and to its constructor |
| The node's other keys | kept with the edge as the keyword arguments, so a checker sees which parameters the file sets |
| An entry of a `defaults` list | from the file to the configuration file it includes |
| `hydra.utils.instantiate`, `get_class`, `get_method`, `call` in Python | reported by the language server as ordinary calls of Hydra; the provider adds nothing |
| `@hydra.main(config_path=..., config_name=...)` | from the function to the configuration file |

A configuration node is a unit of its file: the mapping that holds `_target_`, named by
its key path. Structured configs (dataclasses registered with `ConfigStore`) and
interpolations (`${...}`) are left for later. The provider reads YAML with a parser that
keeps line numbers; which library that is has to be chosen.

## 10. Where the index plugs in

The package is `src/calu/codeindex/`:

| Module | Content |
|---|---|
| `model.py` | Units, edges, file facts, answers with their completeness. No import from calu beyond `calu.refindex.model` |
| `graph.py` | The tables and the questions of section 1. In memory, no file access, no server: testable alone |
| `extract.py` | Reads the facts of a file and the edges of a unit from a navigator, by capability (section 3) |
| `update.py` | Section 5: what to ask again after an edit |
| `store.py` | The tables on disk and their check against the files' hashes |
| `checkouts.py` | Section 7: shared file facts, the start of a worktree's tables |
| `service.py` | What a session holds: the questions as async calls, the worker and its queue |
| `languages/` | Section 8 |
| `providers/` | Section 9 |

`calu.refindex.navigator.CodeNavigator` gets the questions the index needs beyond the
four it has: the callees of a position, the name tokens of a file, the hover text, and
what the server offers. `LspNavigator` answers them; the scripted navigators of the
tests answer them from data.

Users:

- `calu.refindex.combined.CombinedIndex`: the index is its fast stage. It implements
  `ReferenceIndex` and `Resolver`.
- `calu.dependents.find_dependents` and `calu.session.dependents`: the users of a
  changed unit come from `blast_radius`.
- `calu.honesty_graph.add_neighbours`: callers and callees for every language, where
  `calu.callees` covers Python only.
- `calu.session.review_runs`: the outlines of the per-unit review.
- The honesty reviewer in unit mode: new tools `contract_of`, `unit_text`, `outline`,
  `callers_of` and `callees_of`, and a task text that carries the contracts of the
  unit's callees. The owner agreed to these tools and to that task text before this
  design, as the next steps for the honesty reviewer.

## 11. Build order

Each step ends with tests and a number from the benchmark.

0. **Measure what is open.** The "other uses" per language: how many there are, what
   resolving them costs, and how many callers a pure call graph misses against
   `references` on a sample. The units without a call hierarchy answer. Whether the
   import graph derived from edges is complete. The settle time of each server after a
   change.
1. **File facts and names.** `model`, `graph`, `extract` for outlines, own texts and
   contracts; `store`; the questions `outline`, `unit_text`, `contract`, `symbols`. The
   reviewer's tools `contract_of`, `unit_text` and `outline`.
2. **Call edges.** `outgoingCalls`, the inverse table, `callees`, `callers`; the adapter
   to `ReferenceIndex`. Acceptance: on a sample of calu's units, `callers` equals the
   server's `references` grouped by unit, or every difference is explained.
3. **Family and other uses.** Base classes, overrides, constructors; the name tokens
   outside calls. `blast_radius`. `NavigatorIndex._bases` goes.
4. **Updates.** Section 5 with the idle sweep and its log. Acceptance: after each of a
   set of scripted edits the tables equal a fresh build.
5. **Worktrees and the disk.** Section 7.
6. **Language modules.** The move of `KNOWN`; Kotlin's readiness and fallback; then
   Rust, C and C++, Java, Go, C#, each with its test folder.
7. **Hydra.** Section 9.
8. **The reviewer in unit mode on the index.** Callee contracts in the task text, with
   evaluation cases run before and after the change.

## 12. Open questions

- Is a call graph with "other uses" complete enough to rule a place out, or does the
  index only confirm and order, with `references` as the last word? Step 0 decides.
- The first build is background work. Should a session wait for it before the first
  honesty review, or review with incomplete answers?
- Which YAML parser, and is Hydra's own resolution of `defaults` needed or is the text
  enough?
- Does the Kotlin server's slow `definition` make its fallback usable for a project of
  several hundred files?
- The servers for C# and Go have no readiness rule in calu.
