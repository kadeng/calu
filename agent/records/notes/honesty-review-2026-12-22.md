# Review of code honesty: "units" with codalu in "enforce" (2026-12-22)

The owner asked for this review, with a focus on delay and overhead in ordinary use, on wrong marks
that are hard to clear, and on reviews that never end; later also on subagents and worktrees.
A subagent did it on `main` at `35699d54`. **Nothing is fixed: the findings are to be discussed with
the owner first.**

"Checked" in section 2 means that Claude read the code named there afterwards and found the
mechanism as described. It does not mean that Claude repeated the run.

## 1. Measurements

Real sessions, with Claude Code and all checkers on Haiku (the appeal judge too, whose default is
Opus). There is one run per row, and a script answered the escalations.

| Task | Wall time | Wait for honesty | Per edit, median / worst | Per command, median / worst | Checker tokens (cached) |
|---|---|---|---|---|---|
| Small fix, clone of calu | 121 s (87 s with honesty off) | 19 s | 2.9 / 8.1 s | 0.2 / 0.2 s | 0.23 M (0.19 M), off 0.07 M |
| Signature change with five callers, clone of calu | 340 s (111 s off) | 145 s | 1.1 / 6.9 s | 6.2 / 93 s | 8.36 M (7.59 M), off 0.12 M |
| Contract change, project of three files | 55 s | 23 s | 1.7 / 7.5 s | 2.7 / 7.7 s | 0.28 M (0.22 M) |
| Two subagents in one checkout, same project | 66 s | 10 s | 0.9 / 2.2 s | 0.0 / 3.4 s | 0.49 M (0.44 M) |

The signature change took 106 reviewer requests in 12 rounds, and 93 units were recorded to judge
again. A request took 4.2 s on calu and about 2 s on the small project.

Scripted runs, in which the models answer at once, so the times are calu's own:

| Scenario | Cost |
|---|---|
| One changed contract on calu | 4.4 s (mean of 8) |
| A write that changes 10 doc comments | the tool result waits 11 s for lookups that run one after another, plus 3 sweeps |
| A new file with 16 units | 20 requests, 16 lookups in 17 s, 5 sweeps |
| Real commits that arrive by checkout: `bc54536d`, `6b6d9db2`, `5e0e7227` | 140, 228 and 256 requests; 62, 84 and 106 s |
| Merge of 60 changed functions | 60 requests if the content is trusted, 120 if not |
| Switch to a branch that nobody certified, and back | 120 requests for 60 functions |
| A package of 30 files moved unchanged | 330 requests, although a person had certified the content |
| Shell write while 32 or more files are unreviewed and a review runs | the full 60 s, each time |

## 2. Findings

Findings 1 and 2 need `honesty.codalu.mode` "enforce" (the default is "outline"). Findings 3 to 7
need only `honesty.judging` "units", which is the default once honesty is on.

| # | What happens | Where | Checked |
|---|---|---|---|
| 1 | **A new member with a common name sends hundreds of units to review.** A TypeScript interface with the field `path` gave 516 units; the real commit `35d53e0a` had made 815 requests when it was stopped. The lookup of names that changed their meaning counts every place that isn't ruled out, without the sweep and without the language filter that the other lookup uses. | `codalu_link._rebound`, `_counting` | yes |
| 2 | **Any write during a lookup switches the sweep off, and then every undecided place counts.** In the real signature change this gave 75 units, a review of 50 files, 6.3 M input tokens and a wait of 92 s. Scripted: 215 and 89 units instead of 2 each. | `codalu_link.py:499` | yes |
| 3 | **A review counts only as a whole, so a large one never ends.** A timeout or one failed request discards every verdict, and the next attempt starts from zero. Three attempts at 330 units kept nothing. The real session managed about 500 requests in the 600 s. Nobody is asked, and the documentation says otherwise. | `unit_check.py:626-640` | yes |
| 4 | **"Review required" can stay for ever.** It happens after one failed lookup, or when more than six marks were open and their files are deleted. If nothing is left to review, the flag isn't cleared, and every command is refused. No command of the user clears it. A failed lookup sets it on every checkout. | `review_runs.py:866`, `dependents.py:584` | yes |
| 5 | **A unit to judge again in a deleted or renamed file never leaves the list.** Every later code run escalates, and the advice in the message (`/trust-file`) can't work. | `honesty.close_stale` handles marks only | yes |
| 6 | **An undo with git after edits judged at the gate goes unnoticed.** The callee is changed, the caller gets a mark, then `git checkout -- callee`: the mark stays, and `/honesty-review` keeps it. The other way round, an adapted caller is wrong after the undo and nobody notices. | gate verdicts record no settled content | no |
| 7 | **A changed constant far down in a file isn't followed.** Module texts are compared by their first 12 lines. The other way round, a reworded module comment sent all 34 functions of a file to review because of shared words such as "the". | `unit_ledger.head`, `honesty.add_recheck` | the first half |

What became of them on `feature/honesty-review-fixes` (2026-12-22, PLAN D358):

| # | State | How |
|---|---|---|
| 1 | fixed | For a unit that only one of the two states has, only the places that surely use it count. The review looks up the users of a new or removed unit anyway, with the filters (scenario `test-scenarios/codalu/new_member`) |
| 2 | fixed | After a write during the lookup calu asks again, up to 5 times. How evenly the sweep sorts was measured again: see below |
| 3 | fixed | Every answer that arrived counts, also about single units. The next review asks only what is left. Two reviews in a row without progress go to a person |
| 4 | fixed | A review with nothing to judge ends the requirement. A failed lookup is kept and repeated by the next review, and only its checkout needs one |
| 5 | fixed | Such a unit does not count while its file is gone. A renamed file is reviewed, although its content was verified |
| 6 | fixed later the same day | With D361 the review judges every edit and keeps the content from before it, so an undo is a change like any other (`test_an_undo_with_git_is_noticed`) |
| 7 | fixed | codalu says which names a unit binds, and only they count, not every word. The excerpts of two texts begin at the difference and carry a hash of the whole text (scenario `test-scenarios/codalu/changed_names`) |

The sweep on calu's own code, 8 runs per unit with Haiku. "Left" are the units to judge again:

| Changed unit | Undecided places | Left per run | Seconds per run |
|---|---|---|---|
| `ConversationRow.line` | 60 | 19 to 36 (19 in every run) | 12 to 24 |
| `Pause.wait` | 248 | 177 to 185 | 10 to 28 |
| `UnitLedger.plan` | 10 | 12 to 21 (12 in every run) | 2 to 7 |

A place the sweep keeps costs a request and hides nothing, so the spread is a matter of cost. The
time is not: a person waits 10 to 28 s after such an edit.

The reviewer's proposals:

| # | Remedy | Effort |
|---|---|---|
| 1 | Count only places that surely use a name that meant nothing before; or run the filter and the sweep here too | small; one model call per name |
| 2 | Read the lines from the view's own text, or repeat the lookup, or compare only the files that hold places | small |
| 3 | Keep the verdicts that arrived; record a failed task as "unsure" for its unit; ask a person after the second failure | moderate; small; small |
| 4 | Clear the flag when nothing is left to review, and set it only on the checkout concerned | small |
| 5 | Drop such units in `close_stale` | small |
| 6 | Record the settled content when a gate verdict is applied | one contract question per undone file |
| 7 | Compare the whole text, and leave comment lines out of the word match | small |

## 3. Subagents and worktrees

- **Separate worktrees stay apart**: marks, contents, queue and codalu views. The exception is
  finding 4. After a merge nothing stayed unsettled, and the two known gaps of "edits" (E3) don't
  exist in "units".
- **Same checkout**: the main agent's test run is refused because of a subagent's half-finished
  change, and the main agent is told to fix it. That invites two agents to edit one file.
- **The remark can reach the wrong agent**: it goes to the agent that ran a command there last. A
  `git status` of the main agent took it away from the subagent that had caused the mark. The
  owner accepted this rule, but a review in "units" lasts longer, so it will go wrong more often.
- **An ended subagent**: the main agent got the remark and fixed the caller in one edit.
- **codalu workers**: 2.0 s to the first view and about 195 MB for each of four worktrees of calu.
  A killed worker was replaced without a visible wait.

## 4. Found in order

Mutual recursion ends after one extra round, also with a model that always answers "changed".
`/trust-file` settles a symbolic link. An undo with the edit tool clears the caller's mark. None of the
six marks in the real sessions was plainly wrong, which is too few to give a rate.

## 5. After the fixes (2026-12-22, `feature/honesty-review-fixes`)

The same script and prompts as in section 1, one run each, Claude Code and all checkers on Haiku,
in a clone of calu:

| Task | Wall time | Wait for honesty | Units judged again | Checker tokens |
|---|---|---|---|---|
| Signature change with five callers | 145 s (before: 340 s) | 24 s (before: 145 s) | 8 (before: 93) | 0.56 M (before: 8.36 M) |
| A new setting with its test and a commit | 193 s | 16 s | 0 | 0.24 M |
| Refactoring: move two functions to a new module, then rename one | 791 s | 286 s | 130 | 12.4 M (10.6 M cached) |

**The refactoring is slow, and most of its work is needless.** A moved function keeps its text, and
nobody who calls it relies on anything else than before. calu judges the callers all the same, up to
three times:

| Why a caller is judged again | How calu finds it |
|---|---|
| the function is gone from the old module | word search and one request per hit, because codalu has no answer for a removed unit: 121 requests, and one edit waited 36 s |
| the caller's import names another module now | the changed line binds the name |
| the name means another unit than before | codalu's comparison of the two states |

Another 28 units came from a function `kept` inside a function. No other code can reach it, but
codalu calls every `x.kept` in the project undecided.

**Built on `feature/moved-units`** (requirement 126, PLAN D360): the callers of a unit that only
moved keep their verdict, and the users of a removed unit are looked up by the next review, not
while the edit waits. The same task again, one run each, so take the times as rough:

| Run | Wall time | Wait for honesty | Units judged again | Reference-judge requests |
|---|---|---|---|---|
| Before | 791 s | 286 s | 130 | 121 |
| First version of the rule | 498 s | 119 s | 63 | 32 |
| The rule as committed | 483 s | 204 s | 63 | 89 |

The agent works differently in every run, so the last two rows don't compare the two versions. In
both, the two moved functions sent nobody to review. What still costs time comes from other places:

| What | Cost in the last run | What became of it (D361) |
|---|---|---|
| The background review started 2 s after a write, and an agent takes 5 to 8 s from one edit to the next. So calu reviewed a state in which `shown` was gone from the old file and not yet imported from the new one | 89 requests, 15 units | A due review waits while another edit is being checked, and codalu answers from the judged state who used a removed function |
| `kept`, a function inside a function, got another place in a renamed function. codalu called every `x.kept` in the project undecided | 29 units, one sweep of 28 s | codalu rules those places out if the local function is only ever called inside its parent |

The reviews of these runs also found a docstring of `HonestyState.review_plan` that was wrong before
(corrected). One mark on the new code of this branch was a false alarm, which the next review closed
by itself.

The session also found that a recursive `grep` waited 24 s for the read deny list in a project with
a `.venv`, with honesty on or off. That's fixed: about 4 s for the same files.

## 6. Not found out

- Real sessions for a feature and for a refactoring with honesty off, to compare.
- A real subagent with a worktree of its own: git's directory was read-only in the sandbox.
- The rate of false marks. About 200 labelled units, one request each, would give one.
- The spread: every real figure is a single run.
- Seven scenario tests failed in a run with codalu enforcing, because their scripted judges expect
  whole-file diffs. Five are covered by other runs; `..._with_codalu_enforcing[stand-in]` and
  `test_a_failed_lookup_keeps_...` were not followed up.
