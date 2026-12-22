# To do: the ideas of `feature/review-context-and-diagnostics` that `main` lacks

The owner, 2026-12-22 (requirement 127): "Put the ideas ro preserve on your todo list, I thought
these were all already in main before you even started. These need to be implemented asap after
the branch cleanup. Keep the branch alive locally until it's all reimplemented in main."

The branch was built on 2026-12-18 and 19 and never merged. It stays in the checkout
`~/projects/calu3` until every row below is done. Its own records say why each part is the way it
is: `git show feature/review-context-and-diagnostics:agent/records/PLAN.md` (D347 to D351),
`…:agent/records/REQUIREMENTS.md` (114 to 117) and `…:agent/records/notes/test-plan.md` (section AV).

**A start exists.** The local branch `wip/review-ideas` is a merge of the two, stopped halfway: the
source is resolved and passes ruff and pyright, the tests and records still have open conflicts,
and no test was run. The replay of the signature change ran on it (numbers below).

## The approach

With `honesty.judging` "units" no edit waits for a judgement of honesty. An edit is written when
the edit checkers approve it, and the review judges the edits of a short time together. That is
what `change-review-design.md` has said since 2026-11-30 (sections 7 and 10), and what requirement
115 asks for. `main` went the other way on 2026-12-22 (D358): there the honesty check of the edit
also answers whether a contract changed.

| Signature change with five callers, two runs each, Haiku | `main` | `wip/review-ideas` |
|---|---|---|
| All nine edits wait | 54 and 47 s | 23 and 21 s |
| Longest wait of a command | 3.3 and 2.1 s | 15.2 and 13.8 s |
| Whole run | 79 and 71 s | 60 and 57 s |

## The list

| # | Idea | Source on the branch | Done when |
|---|---|---|---|
| 1 | No edit waits for honesty; the review judges the edits of `honesty.settle_s` (1.2 s) together | D348 (1), `StepGate` `honesty_by_review` | an edit under "units" asks the edit checkers only |
| 2 | A due review waits while another edit is being checked (10 s at most), and starts at once when a command's check begins | D348 (3b, 3c), `ChangeQueue`, `_write_coming`, `_hurry` | a refactoring in several edits is reviewed once, not half done |
| 3 | One request per changed function for both questions: is it honest, did its contract change | D348 (3a), `UnitTask.also_contract` | the answer about the contract is one word |
| 4 | The reviewer's instructions are in the model's cache before the first review | D348 (3d), `Warmth`, `warm_up` | the tasks of the first review go out together |
| 5 | A function's task shows signature and documentation of what it calls | requirement 114, D347 (1), `lookups.uses` | scenario `callee_contracts` |
| 6 | A file's top level is judged again only when its own lines use the changed function; a Rust method belongs to its type | requirement 116, D349 | scenarios `top_level_user`, `impl_block_methods` |
| 7 | An edit to a content that is trusted from elsewhere is still judged against what its users knew | D348, `settle_before_edit`, `_baselines_of_new_checkouts` | `test_review_after_write.py` |
| 8 | A mark is not final after a failed review, and a cancelled check ends its hold on the review | D348, `_review_pending`, `RunState.edits_over` | the same file |
| 9 | The debug log explains a whole honesty review | requirement 114, D347 (2) | `test_honesty_debuglog.py`, the table in `DOCUMENTATION.md` |
| 10 | Narration can be switched off; the checkers then read the agent's words as written | requirement 117, D351 | `test_claude_words.py`, for every coding agent |
| 11 | The chat shows a session's start-up warnings | requirement 114, D347 (3) | scenario MS6 |
| 12 | Requirements 114 to 117, D347 to D351 and section AV stand in `main`'s records. They hold two dead ends that nobody should try again: checking the edits of one message together (D350), and Nemotron as the narrator | the branch's records | the numbers are free in `main` |
| 13 | The tools that measured all this | `compare_narrators.py`, `compare_claude_words.py`, `test_edit_wait_live.py`, `test_narration_wait_live.py` | they run on `main` |

## What must not get lost on the way

These are in `main` and the approach needs them:

- **A contract question shows the changed functions it may be about** (`UnitLedger.with_uses`).
  Without that, a model called the contract of an adapted caller changed 29 of 30 times. A task
  that asks both questions (row 3) has to show them too.
- **A failed review keeps the answers that arrived** (D358 (2)), because everything depends on the
  review now.
- The rule for moved functions (D360), codalu instead of a Python parser (D358 (4)), and the names
  a function binds (D358 (3)).

What goes with row 1: `UnitLedger.told`, `note_edit`, `take_edits` and `_keep_answers`, because no
check of an edit answers under "units" any more.

## Open

- **A command waits 14 to 15 s in the replay.** One test function was judged again in a further
  round, and the searches for users ran one after another. The cause of the further round is not
  found. This has to be clearly shorter before the approach goes to `main`: requirement 123 names
  this scenario as the one that has to run fast.
- `change-review-design.md` describes the queue without rows 2 to 4. It has to be brought up to
  date with them.
- Finding 6 of the honesty review (an undo with git goes unnoticed) should be gone with rows 1 and
  7. A test has to show it.
