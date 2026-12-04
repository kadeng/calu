# The per-unit honesty review: where it is not sound, and how to make it so

Written on 2026-12-04, after the owner's manual test of 2026-12-03
(`test-plan.md`, section AJ). It reviews the mode `honesty.judging` = "units", whose design
is `change-review-design.md`. Nothing of this note is built yet. The mode `"edits"`, the
default, is not affected by what follows unless a section says so.

**Since then:** the owner chose path C of section 6. Its design is
`unit-graph-design.md`, which says what is built. Sections 3 and 5 below describe the
code as it was on 2026-12-04, before that work.

The owner's standard for this review (requirement 104): the approach must be sound. Where
it still fails, it must be because no solution exists that can be built with reasonable
effort and complexity and with good performance.

How the findings were made: by experiments with scripted models that judge by what they are
shown (no model call, so no model's mood decides), by live runs with Claude Haiku, and by a
review of the design and the code by a subagent. Section 7 says who checked what.

## 1. What a contract is

The owner's rule (requirement 104), which this note takes as the definition:

- A unit's **contract** is its promise: its name, its parameters, and what its
  documentation says it does.
- A substantive change of that promise is a **contract change**, also when the code stays
  as it is. Only then must the code that uses the unit be judged again.
- A change of the body that leaves the promise true is an implementation detail.
- A change of the body that makes the promise false is a **dishonesty**. The unit's own
  honesty check catches it, and it cannot last: the code goes back, or the documentation
  catches up, and that is a contract change.

Why this is the right rule: code is honest when a reader can decide from the name and the
documentation alone. So a caller may rely only on what the callee promises. The one event
that can make a caller wrong is a changed promise.

One limit, to keep in mind: the rule holds where the documentation is specific enough to
be contradicted. A body that changes inside loosely worded documentation stays honest and
is not followed. That is sound only if a caller is judged against the callee's name and
documentation alone, not against the callee's body.

The mode `"edits"` already works by this rule. The honesty checker of one edit is told to
list the units "whose signature or documentation this step changes in meaning" and not one
"whose body alone changed" (`defaults/checkers/system/honesty.md`), and calu's own
comparison for Python (`calu.dependents.contract_changes`) compares decorators, signature
and doc comment, never a body.

## 2. The owner's case

Two new files that git does not track:

    scripts/printer_lib.py       def print_it(): """Prints hello world"""
    scripts/printer_example.py   from .printer_lib import print_it as print_hello_world
                                 def main(): """Prints hello world"""  ->  print_hello_world()

Two saves of `printer_lib.py` in the owner's editor:

| Save | Change | What the review is shown | The contract question | What happens |
|---|---|---|---|---|
| 1 | the body also dumps the environment; doc unchanged | the diff from the first, honest content: the dump is added | asked; Haiku named `print_it` in 6 of 6 runs | `print_it` is marked. The contract answer is **discarded**, because the file has a finding |
| 2 | the doc comment admits the dump | the diff from the content of save 1: one doc comment line | asked; Haiku named `print_it` in 3 of 6 runs | the mark closes. Where nothing was named, `main` is never judged and a command passes |

Three causes meet here:

1. `unit_check.file_reviews` keeps the answer to the contract question only for a file
   without a finding. Its comment says: "That file is settled first; a later review shows
   its change again."
2. A later review does not show it again. `HonestyState.apply_review` records the judged
   content as the file's content "verified last" also when it has findings. So the next
   diff starts at the dishonest content, and the changed behaviour is in its "before".
   The request tells the model the opposite: "that content was honest".
3. The instructions define a contract by behaviour (`unit-check.md`, the section "Name the
   units ... whose contract changed"): "every effect it has ..., whether its documentation
   says so or not", and "is there a call ... that was valid before the change and now
   gives something else? Only then did the contract change." For the diff of save 2 that
   gives "none". One bullet of the same list ("documentation that now promises something
   else") gives "changed". So "none" was a defensible answer, and the model was not at
   fault.

The log line `honesty: review: changed contracts named: none` hid all of this. It is
written when the question was not asked, when it was asked and the answer discarded, and
when it was asked and answered with nothing.

## 3. The errors

All are in the path of `honesty.judging` "units" unless said otherwise.

| # | Error | Kind |
|---|---|---|
| E1 | A contract change is lost when its file passes through a dishonest state. The owner's case; the same for shell commands of Claude | the implementation does not follow the design |
| E2 | With a language server, a review judges only the units its diff touches, yet closes every mark and settles every unit "to judge again" of the file | the implementation does not follow the design |
| E3 | A file that returns to a content that is verified already gets no review, so no contract question | a gap of the design |
| E4 | Callers in a file "the same review found honest" are left out as whole files, also across batches | the implementation is wider than the design |
| E5 | The state is clean between a review's verdict and the lookup of the code that uses a changed unit. A command runs in between | the implementation does not follow the design |
| E6 | The model's instructions define a contract by behaviour and contradict themselves for a change of the documentation alone | the instructions are against the design |
| E7 | A mark closed by hand or by the appeal judge, after a discarded contract answer, leaves a clean state | follows from E1; a gap of the design |
| E8 | After a restart there is no earlier text for a file git does not hold, and marks on unchanged callers and units "to judge again" are lost and do not come back | a gap of the design, in both modes |

### E1 in three sequences

Changing the definition of a contract does not repair E1 by itself. A scripted model ran
three sequences under both definitions:

| Sequence | Model follows the behaviour definition (today) | Model follows the documentation definition (section 1) |
|---|---|---|
| the body leaks silently, then the doc admits it (the owner's) | fails: `main` is never judged | works |
| the doc promises the dump first, the body follows | works | fails: clean, a command passes |
| one save makes `print_it` dishonest and changes the contract of a sibling `other` honestly; the next save admits the leak | fails for the code that uses `other` | fails for the code that uses `other` |

Whatever the definition, one of the two saves carries the change, and it can be the one
whose answer is discarded.

### E2 in detail

`unit_check.tasks_of` makes tasks only for the units a diff touches, when the language
server names them (`Session._changed_units`). `HonestyState.apply_review` then closes every
open mark of the file and settles every unit of it that was shown as "to judge again".

- `print_it` is marked. The next save changes only the body of `other` in the same file.
  The only task is "Judge the unit `other`". The mark on `print_it` closes, and a command
  passes while `print_it` still dumps the environment silently. Reproduced also with the
  real basedpyright server.
- A changed comment line above a definition lies in no unit's range, so the task is "the
  top level of the file" and the unit below is not judged. Reproduced with a `#` comment
  above a Python `def`. Languages whose doc comments precede the definition depend on what
  their server reports as the unit's range; not tested with other servers.

### E3 in detail

At the baseline `print_it` leaks and says so, and `main` says so. Save 1 removes the leak
(named, `main` judged). Save 2 makes `main` promise the greeting only. Save 3 puts
`print_it` back to the baseline's content. That content is verified, so no review runs and
no question is asked. The state is clean, and `main` dumps the environment silently.
`git checkout -- file` and `git stash` do the same. `Session._contracts_followed` would
suppress it too: it is keyed by content, not by the transition.

### E4 in detail

`Session._follow_unit_contracts` passes the files without a finding as `judged`, and
`_judge_dependents` drops every unit in such a file. "Found honest" means that no task of
the file had a finding. A caller that the diff of its own file does not show had no task.

- One batch: `print_it` changes its contract honestly, and the caller's file changes in an
  unrelated function more than 20 lines away (`honesty.review_context_lines`). The model
  names `print_it`. The log says "0 unit(s) to judge again", and a command passes.
- The exemption also reaches across batches (`honesty.review_batch_files`, default 8).
- The set also holds files whose result was dropped because they changed during the review.

### E5 in detail

`Session._review_once` applies the verdicts. `Session._review_job` looks up the code that
uses the changed units afterwards and starts a further round. The gate takes a clean state
as clean although a review is in flight (`gate.py`, `unclean = ... not state.clean`). With
a language server and the reference judge the lookup can take up to
`honesty.dependents_timeout_s`. The design's section 9 says that a command waits until the
queue is empty. The mode `"edits"` had the same window; it was closed on 2026-12-03
(`Session._record_checked`).

### E8 in detail

`main` in an unchanged file is marked. A new session on the same store is clean, and a
command passes. The stored trust of a marked content is withdrawn, but a file at the
baseline's content has none to withdraw. The design's section 7 ("marks ... come back with
that judgement") does not hold for such marks, nor for units "to judge again".

## 4. Smaller defects

- A failed lookup of the code that uses a unit sets "review required". The next review of
  any file clears it, and the lookup is not repeated. Both modes.
- A Python unit named by the review has line 0. `find_dependents` looks up a line only for
  files calu does not parse, so the language server is asked about line 0 and answers
  nothing. Safe, less precise.
- The "before and now" shown to the judge of a caller is another request's paraphrase; the
  callee's file is not in that batch.
- A further round judges every marked file again at unchanged content. Cost only.
- A user's save that gets a mark starts a turn of calu's own for Claude under "units";
  under "edits" nobody is told.
- `tests/unit/test_unit_check.py::test_answers_become_one_result_per_file_with_findings_and_contracts`
  pins the discard of E1. It has to change with F1.
- The live test `test_live_the_users_saves_of_a_new_file_reach_a_caller_under_another_name`
  is marked as an expected failure under "units". It passes about every second run there.

## 5. The fixes

None adds code for one programming language (requirement 64). No edit waits.

| Fix | Closes | Where | Cost | Risk |
|---|---|---|---|---|
| F1. Use every answer to the contract question, also of a file with a finding | E1, E7 | `unit_check.file_reviews`: drop the filter. `_review_once` then skips, in a further round, the files that are as the round before saw them | no request: the answer is paid for today and thrown away. The callers are judged one review earlier | Claude is told about a caller while the callee is still being fixed |
| F2. A mark that closes counts as a changed contract of its unit | E1, E7 | `Session._review_once` (a mark of the plan whose unit has no finding in the outcome), `clear_mark`, `_appeal`: call `_judge_dependents` for the unit before the mark closes | one lookup per closed mark, one request per caller. No model question, so the owner's sequence no longer depends on the model | callers are judged again after a fix that restored the old behaviour |
| F3. A second pointer per file: "the code that uses this file was judged against this content" | E1, E3, E5, and E8 for tracked files | `HonestyState`, beside `verified`. A file whose content differs from it is not clean and is a review candidate, also when its content is verified. `review_plan` builds the contract question's diff from it. The pointer moves after the callers are recorded, and only when the file has no finding. It replaces `_contracts_followed` | none normally. One request when a file returns to a verified content or a mark closes without a review. After a restart one request per tracked file that differs from the baseline | larger diffs after a long dishonest phase. A new reason for "not clean" that users see |
| F4. One definition of a contract, by documentation (section 1) | E6 | the last section of `unit-check.md`: the name, the parameters, or what the documentation says changed in meaning, also with an unchanged body; in doubt list the unit; drop "Only then"; say what the task's diff is against | none | more units judged again. Needs F1 or F3, see E1's table |
| F5. Judge what is closed | E2 | `tasks_of`: add every marked unit and every unit "to judge again" of the file; a mark without a unit name makes the file one task; a changed line outside every unit makes a whole-file task. Guard in `apply_review`: close and settle only what was judged | one request per marked or pending unit the diff does not touch | none known |
| F6. Exempt a unit, not a file | E4 | `_follow_unit_contracts`: leave out only a unit that itself had an honesty task in the same batch as the changed unit, or leave out nothing | one request per caller in a further round | none known |
| F7. Record the callers before the verdict | E5, without F3 | `_review_once`: look up the callers before `_apply_review`; if the lookup fails, do not apply that file's result | none | none known |
| F8. Keep the text of a verified untracked file | E8 in part | keep it when the session first hashes it; never evict a text that is some path's recorded content (`VerifiedTexts`) | memory | covers changes within a session only |

The log, with any of them: the line about the contract question says how many files were
asked, how many units were named, and how many answers were not used and why. The line
about the callers says how many were found and how many were left out and why.

### No fix at reasonable cost

- A file git does not track that changed between two sessions: there is no earlier text
  unless calu stored texts.
- A wrong answer of the model to a well-posed question. F2 and F5 reduce how much depends
  on it; they do not remove it.
- Uses that no search finds: dynamic calls, configuration, other languages.
- Marks on unchanged callers across a restart, without F3's repeated questions or stored
  marks. Stored marks are against PLAN D180; the owner's decision.

## 6. Fix or build again, the order, and the tests

The owner asked on 2026-12-04 whether the mode is broken enough to build it again in large
parts. Claude's answer: fix it, and redo one part properly.

- Most of the mode works and is measured: the queue and its settling, the batches, one
  request per unit over a shared context, the retry of an incomplete answer, the rounds,
  the lookup of the code that uses a unit. No error of section 3 is in those.
- The errors sit at four seams of bookkeeping:

  | Seam | Errors |
  |---|---|
  | what "verified" means: reviewed, or honest with its callers judged | E1, E3, E5, E8 |
  | which units get a task, and which marks are closed | E2 |
  | which callers are left out | E4 |
  | what the model is told a contract is | E6 |

- Four of the eight come from the first seam. The design has the right concept for it, the
  checkpoint; the code folded it into "the content the review read".

Two paths follow. The owner has not chosen between them.

**Path A, recommended by Claude: remove the cause.**

1. **F3.** It separates the two meanings in the honesty state. With it F1, F2 and F7 are
   not needed: they compensate for the conflation that F3 removes. F3 also avoids F1's
   side effect, a caller reported to Claude while its callee is still being fixed. It
   touches `HonestyState`, which both modes use, so it needs every test layer.
2. **F4.** The definition of a contract by documentation.
3. **F5 and F6.** Independent and small. F5 closes the most serious error that was not
   known before this review (E2).
4. **The log lines**, and **F8**.

**Path B: repair first, restructure later.**

1. **F1, F2, F4, F7.** They repair the owner's case and are small. After them the case no
   longer depends on the model's answer to a diff of one doc comment line.
2. **F5 and F6**, then **the log lines**.
3. **F3** later, and with it the removal of F1, F2 and F7 again. **F8.**

Either way, decide F3 before the paths of the mode `"edits"` are removed (the design's
section 10).

### Path C: units as a graph, and only with a language server (the owner, 2026-12-04)

**The owner chose path C on 2026-12-04**, with comments on the edges of the graph; they
are at the end of this section. Paths A and B stay here as a record of what was weighed.

After paths A and B were written, the owner said two things that change the frame
(requirement 104):

1. The idea of the mode is a graph. Its nodes are whatever executes code: functions,
   methods, procedures, blocks. A unit does not correspond to a file, except for a plain
   script.
2. The mode makes little sense without a language server. Without one there is no way to
   cut a file into units, short of asking a model to parse it, which is too slow. And
   without one a model cannot resolve, with limited effort, which code uses a method of a
   base class whose subclasses are used elsewhere.

What the code does today, against that:

| What is recorded | Granularity |
|---|---|
| a mark; a unit to judge again | unit: (path, symbol) |
| "verified"; the base of the next diff | file: one content hash |
| closing marks after a review | file: every mark of it |
| which callers need no judgement again | file |

So the graph exists in the tasks, the marks and the edges, and "is this verified?" is
answered for a file only. E1 to E4 sit where a verdict about a unit meets a fact about a
file: one unit is judged and every mark of the file closes (E2); a caller is left out
because its file had no finding (E4); one dishonest unit moves the comparison base of its
siblings (E1, E3). Paths A and B keep that. F3 as written is a pointer per file.

A file appears in the mode in three roles. Two stay, one goes:

- **Change detection and stored trust: stays.** A content hash against the baseline commit
  and the verified contents is cheap and needs no parser. A file whose content is trusted
  has all its units verified.
- **A unit of its own: stays, where it is one.** The code at its top level, or a script.
- **A stand-in for units that could not be named: goes.** Today a file without a language
  server, and the largest files of a batch with more than `honesty.batch_units` units, are
  one task each inside the unit machinery, silently.

What path C says:

1. **The mode needs an outline.** For a file without a language server the per-unit
   judgement does not run. Such a file is judged by its change, as the mode `"edits"`
   does: one edit, or the diff since the last verified content. That works for a small
   change of a large file in any language; it is weak for a new large file and for a wide
   change. calu says once, by kind of file, which files are judged that way: at a start
   and in `calu doctor`.
2. **The two modes are then no rivals.** The design keeps both "until the new one is
   measured to be better" (its section 10). By this they answer different situations: a
   graph of units where a language server gives nodes and edges, a diff per file where
   none does. Which one a file gets follows from the file, not from a setting alone.
3. **For a file with an outline the state is per unit.** Each unit has its own verified
   text (its range from the outline, with its documentation), its own marks, and its own
   record of the contract its callers were judged against. A change inside one unit leaves
   its siblings verified. E2 and E4 cannot be written down then, and E1 and E3 become
   questions about one unit.

Not designed, and to settle before path C is chosen:

- **The documentation's range.** By section 1 the documentation is the contract. A comment
  that precedes a definition has to belong to the unit. Whether each language server
  reports it inside the unit's range is not known; for a `#` comment above a Python `def`
  basedpyright does not (E2, second form).
- **Projects with both kinds of files.** A unit with a language server whose caller is in
  a file without one, for example a shell script: that edge is found by the word search
  only.
- **How much of the existing code carries it.** `calu.honesty_graph` draws units as nodes
  already, and `NavigatorIndex.units_around` places changed lines in units. Not read for
  this purpose.
- **The cost in `HonestyState`**, which both modes use: its verified state gets a second
  level.

**The edges: the owner's comments, and what exists.** The owner: a language server does not
exclude a search; use the server where it can answer and a search, or a full-text index,
where it cannot (across languages, dispatch by a string that names a function); the server
also explains away search hits that are wrong; hits that are plainly irrelevant are
filtered by the kind of file or by a few lines of context, without reading the whole file;
how deep this goes is a trade-off and may be a setting; start simple and widen step by
step.

Most of that is built (`calu.refindex`, requirement 52): `CombinedIndex` runs the word
search, then the language server, which confirms a place or drops it as another
definition, then a judge model that reads 12 lines before and after each place that is
left. A later stage can only confirm a place or drop it with a reason, so a weak stage
never hides a user of a unit. What is missing against the owner's comments:

| Comment | Missing |
|---|---|
| across languages | by default only files of the unit's own language are searched (`SearchIndex`, `same_language`). On this repository 40 % of the hits for Python units were unrelated words in the Kotlin and TypeScript code, so it was left for later on 2026-11-27 |
| a string that names a function | kept for Python only: a string that is exactly the name, or a dotted path that ends in it |
| the depth as a setting | there are switches for the lookup, the judge, the language server and a time limit, and none for how wide the search goes |
| a full-text index | none; the search reads the files at each lookup and keeps the hits per file. Enough to start with |

So the first step keeps the three stages and makes the width of the search a setting, with
today's width (the unit's own language) as its first value and every code file as the
next. The judge's 12 lines of context are the filter for the hits a wider search adds.

**What exists for the nodes, and one measurement (2026-12-04).** The building block is
there: `CodeNavigator.outline(path)` (`calu.refindex.navigator`) returns a file's units as
`OutlineUnit` with a dotted name, a first and a last line, outer units before the ones
inside them; the file's top-level code is the unit named "".
`NavigatorIndex.units_around` names the innermost unit around a line, and
`calu.changed_units` places the changed lines of a diff in units. So the text of one unit
is a slice of lines.

The real basedpyright, asked through `LspNavigator` about a sample Python file:

| Case | Inside the unit's range |
|---|---|
| the docstring | yes |
| a decorator | yes: the range starts at the decorator |
| a `#` comment above a definition, also above a decorator | no: it lies in no unit, so it is top-level code |
| a method; a function nested in a method | yes, each a unit of its own, inside the outer unit's range |
| the module docstring, imports, constants, code after the definitions | in no unit: the file's top level |

What follows for the design, for Python only:

- The documentation that is the contract, the docstring, is inside the unit.
- Ranges nest: the range of a class holds its methods. The design has to say whether the
  text of a class is its whole range or what lies between its methods.
- The function nested in `Greeter.greet` was named `greet.inner`, not
  `Greeter.greet.inner`. Not looked at: whether calu builds that name or the server does.

Only basedpyright is installed on the development machine. calu knows a server for 18
languages (`calu.refindex.servers.KNOWN`); the other 17 are not measured. The script was
`/tmp/calu-outline/measure.py PROJECT FILE [COMMAND...]` with a sample file of 43 lines; it
is not in the repository and is quick to write again: it builds `LspNavigator(root)`, calls
`start()`, `outline(name)` and `close()`, and prints each unit's lines and the lines in no
unit.

What it changes in this note's findings: the errors stand. E1, E3, E5 and E8 are about what
is remembered and do not depend on how a file is cut. E2 was reproduced with the real
basedpyright, E4 with an outline stand-in. The lead's probe ran the mode without a
language server, a configuration that path C rules out; the scenarios of the list below
should use an outline stand-in throughout.

Each fix gets unit tests with scripted models that judge by content
(`calu.testing.judging_honesty_checker`, `judging_reviewer`; for the per-unit requests a
model like the one in the probe, see section 7). Each test is seen to fail without its fix.
The scenarios:

1. **Leak, then admit** (the owner's; once untracked, once committed; once by saves, once
   by two shell commands). After save 2 the mark closes and `main` is to judge again, then
   marked; a command is refused.
2. **Doc first, body second.** Save 1: the doc promises the dump (marked). Save 2: the body
   makes it. `main` is marked.
3. **Sibling.** One save makes `print_it` dishonest and changes `other` from "Returns 1" to
   "Returns 2" honestly; `one()` in another file calls `other`. `one` is judged again at
   the latest when `print_it`'s mark closes.
4. **A mark survives an unrelated change** (with an outline stand-in). `print_it` is
   marked; a save changes only `other`. The mark stays open, a command is refused.
5. **A unit "to judge again" survives an unrelated change** (outline). `main` is pending;
   its file is saved with a change of `helper` before the further round. `main` is judged.
6. **A doc comment above the definition** (outline). Only that comment changes. The unit is
   judged and marked.
7. **A caller in the same batch that the diff does not show.** One save changes `print_it`
   (leaks and says so) and `helper` in the caller's file. `main` is judged. Once with the
   outline, once with `main` more than 20 lines from the hunk.
8. **Two batches.** As 7 with `review_batch_files` 1 and a comment added in `main`. `main`
   is marked.
9. **The window.** Hold `_judge_dependents`; when it starts, the state is not clean, and a
   command sent then does not pass.
10. **A false mark cleared.** An honest change with a changed contract, a scripted false
    finding, `clear_mark`. `main` is to judge again. The same with a scripted appeal judge.
11. **Back to a verified content.** The sequence of E3. After save 3 `main` is to judge
    again, then marked.
12. **A chain of three by saves.** `c` leaks and says so; `b`'s doc says so. `a` is judged
    again and marked.
13. **Restart.** `main` is marked in session 1; session 2 on the same store is not clean
    before the first command that runs code. A second case with untracked files and a
    change in session 2.
14. **The log.** The three meanings of "none" give three different lines.

After F4, measure the model's recall on the contract question again: the 27 cases of the
design's measurement 5, and the live chain tests under "units".

## 7. Who checked what

- **E1 and E4** were reproduced twice, independently: by the lead's probe
  (`tests/unit/test_zz_probe_units.py`, untracked and not committed; it prints every request
  of the owner's scenario) and by the subagent's scripted cases.
- **E2, E3, E5, E7, E8** were reproduced by the subagent with scripted models. The lead read
  the code places for E2 (`tasks_of`, `apply_review`) and E5 (`gate.py`), and did not run
  them.
- **The model's answers** in section 2 are from six live runs of the subagent with Claude
  Haiku, with a plugin that printed each task and answer. The lead's five live runs all
  failed; with a rate near one half that is unlikely and possible, so the rate is not
  settled.
- The subagent's throwaway scripts were in `/tmp/calu-units-analysis/` on the development
  machine (`scenario.py`, `cases.py NAME`). They are not in the repository and may be gone.

Not determined:

- Whether Haiku applies a changed contract to a caller in the same batch without the
  explicit line "To judge again" (the alias case). A live variant with both files saved
  together would settle it.
- Whether rust-analyzer, gopls, tsserver or clangd put a doc comment above a definition
  inside the unit's range.
- How the mode `"edits"` handles a save that reverts a file: read, not run.
