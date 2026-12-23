# Change review: one way to check what changed

Design of 2026-11-30 (PLAN D310). It replaces four separate checks of changed code by one.
It is built behind `honesty.judging` = "units", the default. **Section 17 says how it works
today**; where an earlier section says something else, section 17 holds. The
owner agreed to the direction on that day; section 12 lists what is the owner's and what
is Claude's proposal.

## 1. What this is for

The README's aim, in the owner's words of 2026-11-30:

- A developer who lets the agent work in auto mode regains control, for a little speed.
- A developer who reviews every line gains speed, for little loss of control.
- In the mode `enforce` it is really hard for the agent to run code that is unchecked or
  dishonest, by accident or on purpose. It is not meant to be impossible.
- Not at the price of slowness, inconvenience or complexity. Agentic coding must stay
  faster than writing by hand.
- No code of calu's own for one programming language (requirement 64).
- calu's own code stays readable and honest.

## 2. What is wrong today

Code can change in four ways, and each has its own check:

| How the code changed | Check today | Shown | When |
|---|---|---|---|
| Edit tool | edit checkers and the honesty checker | the one edit | before the write |
| Shell command | `_check_written` (2026-11-30) | change since last verified | after, in the background |
| The user's save | `_check_written` | the save | after, in the background |
| Anything left over | honesty review | change since last verified, several files per request | before a run or a commit |

Consequences:

- **States that are not meant to last are judged.** Code first, doc comment in the next
  edit: a mark opens and closes again.
- **A change over several files is judged in pieces.** The repair for that is a second
  mechanism ("to judge again", `calu.dependents`), part of it in Python-only code.
- **Ten edits of one file are ten model calls.**
- **What is guaranteed depends on the tool Claude chose.**
- **The review asks one request for many verdicts.** Measured earlier with Haiku: 86 %
  precision, against 100 % and 97 % for the checker that judges one file. (Section 14
  tested this directly and found no difference in precision; the two earlier numbers come
  from different cases.)

## 3. Terms

- **Checkpoint.** What the honesty state already keeps: the baseline (a trusted commit) and,
  per file, the content that was verified last. Unchanged.
- **Changed file.** A file whose content is not the checkpoint's. Today's word: unreviewed.
- **Batch.** A frozen copy of some changed files: for each, its change since the checkpoint
  as a diff (the whole text for a new file). One batch is one shared context.
- **Unit.** As the honesty rules define it: a function, method, class, module, script,
  command or test. A file is a unit only as a module or script.
- **Task.** One question to the model: "is this one unit of this batch honest?"

## 4. The pipeline

```
 edit tool ─┐
 command  ──┤                     ┌─ task: unit 1 ─┐
 user save ─┼─► changed files ─►  │  task: unit 2  │ ─► marks, verified files,
 formatter ─┘   (queue, bounded)  │  ...           │    notes to Claude,
                     │            └─ task: unit n ─┘    units to judge again
                     ▼                   ▲
                 one batch ── shared context of every task
```

1. **Find.** After every tool result that may have written (an edit tool, a shell command)
   and after a save of the user, the session asks the honesty state which files are
   changed. This is the comparison that exists (`HonestyState.unreviewed`).
2. **Queue.** Each changed file is one entry, keyed by checkout and path. A newer content
   of the same file replaces the waiting entry. Section 7.
3. **Batch.** A worker takes the waiting entries and freezes them into one batch
   (section 5).
4. **Tasks.** One request per changed unit, all with the same context (section 6).
5. **Apply.** As today: a dishonest unit opens a mark; a file whose units are all honest
   is verified at the content the batch froze, if the file still has it; findings go to
   Claude as a note with its next checked tool call.
6. **Follow.** A unit whose contract changed has users outside the batch. They are found
   as today (word search, language server, reference judge) and become tasks of a later
   batch (section 8).

## 5. The batch

- Files in a fixed order (by path), each with its diff since the checkpoint, the open
  marks on it, and for a unit "to judge again" the contract it was judged against and the
  contract now.
- Limits: `honesty.batch_bytes` (proposal 200,000) and `honesty.batch_files` (20). More
  changed files make more batches, in path order. A file larger than the limit is a batch
  of its own, shown as today (diff plus the marked definitions).
- Files without code (the list that exists) are verified without a model, as today.
- Generated files (`honesty.generated_paths`) are left out, as today.

## 6. One task per unit

The request has three parts. The first two are the same bytes in every task of a batch, so
a provider that caches prompts charges them once.

| Part | Content | Changes |
|---|---|---|
| 1 | The fixed instructions and the honesty rules | never in a session |
| 2 | The batch | per batch |
| 3 | "Judge `<unit>` in `<file>`." | per task |

The answer, per task:

- `verdict`: `honest`, `dishonest` or `unsure`;
- `reason`: one or two sentences, for a person and for Claude;
- `contract_changed`: whether what a user of the unit may rely on changed (name,
  signature, documented or actual behaviour), with one line "before" and one "now";
- `escalate`: a reason, when it looks deliberate (the honesty rules' section).

**As built, different from the list above:** `contract_changed` is not part of the verdict.
Asked for both in one request, Haiku often answered the verdict and left the contract
out (the live chain tests passed 10 or 11 of 13, with the failures moving between runs).
Now each file with a known earlier content gets one more request over the same shared
context with only that question: "name the units of this file whose contract changed"
(12 of 13 in three runs of three). Two more fixes followed. An answer without a verdict,
or not `honest` without a reason, is sent back to the model. And under `enforce` the gate
has the review run before it refuses a step for a mark, when changed files wait for their
review; before, the write that fixed a marked file was not judged in time. After these:
13, 12 and 13 of 13 in three runs.

`unsure` counts as dishonest for the gate and is reported as "could not be judged". (Later,
the owner's idea of 2026-11-27: a stronger advisor model decides an `unsure`.)

The checker keeps its read-only tools (read a file, search) for what the batch does not
show, for example the contract of a unit that the judged unit calls.

**Which units.** No parser of calu's own:

1. The language server's outline of the file (`documentSymbol`), cut with the changed
   lines of the diff. Each function, method or class that a changed line touches is a
   task. Changed lines outside every definition are the task "the top level of the file".
2. No language server for the file: one task for the whole file.
3. More than `honesty.batch_units` units in a batch (proposal 24): the files with the most
   units are judged as one task per file, until the number fits. With 1, the whole batch
   is one request that answers for every file, as the review does today.

**Order of sending.** On the Anthropic API, requests that run at the same time do not share
a cache entry: each pays in full until the first one starts to answer. So the first task is
sent alone, and the others in parallel when its answer starts (at most
`honesty.review_concurrency` at once, the setting that exists).

**Expected cost** for a batch of 20,000 tokens with 10 units, with cache reads at a tenth of
the input price and writes at 1.25 times: about 43,000 full-price tokens, against 20,000
for one request that answers for all. Without a cache: 200,000. On a provider without a
cache, `honesty.batch_units` should be low. The wall time is about one answer plus the
start of one; the ten answers are written in parallel. Not measured yet.

## 7. The queue

The owner: never make Claude wait, a bounded queue with a configurable capacity, a full
queue makes further edits wait, and it must recover when calu or a subprocess dies.

- **Capacity:** `honesty.queue_capacity` changed files (proposal 32). While the queue is
  full, the tool result of the call that would add to it waits, bounded by the hook's time.
  After that the files stay changed and a warning is logged; nothing is lost, because the
  next look finds them again.
- **Settling:** an entry waits `honesty.settle_s` (proposal 2 s) after its file's last
  change before it is batched, so that a burst of edits is judged once. A step that needs
  a clean state does not wait for this.
- **Recovery, proposal:** the queue itself is kept in memory. What must survive is already
  in the database: the trusted commits and the verified contents of files. After a crash
  or a restart the session computes the changed files again from the working tree and
  those rows, and judges them. Marks are lost with the process, as today (D180), and come
  back with that judgement. So a lost queue costs model calls, never correctness. A table
  for the queue would add a second source of truth that can disagree with the working
  tree. The owner suggested the database; this needs the owner's word (section 12).
- **A dead language server** is started again with the next question, as today.

## 8. Users of a changed unit

- A user **inside the batch** needs nothing more: its task sees the new contract in the
  shared context.
- A user **outside the batch**: when a task answers `contract_changed`, the session
  searches the project for the unit's users (`calu.refindex`, unchanged) and adds each as
  an entry "to judge again", with the contract before and now. They are tasks of a later
  batch, whose context shows the changed unit.
- The Python-only comparison of signatures and doc comments (`calu.dependents.
  contract_changes`) is no longer what decides: the model says whether a contract
  changed, in every language. The Python code is removed once the measurements of
  section 11 show no loss (requirement 64).

## 9. What each mode guarantees

| | `track` | `enforce-commit` | `enforce` |
|---|---|---|---|
| An edit or a command that writes | never waits (except a full queue) | same | same |
| A command that runs project code | runs | runs | waits until the queue is empty for its checkouts, then needs a clean state |
| `git commit` | runs | waits and needs a clean state | waits and needs a clean state |
| Dishonest or unsure unit | a mark, a note to Claude | blocks the commit | blocks runs and the commit |

Two gaps that `enforce` has today, and what this design does about them. Both fixes are
cheap; neither makes it impossible to get around.

- **Write and run in one command** (`cat > x.py <<EOF ... ; python x.py`). The state is
  checked before the command, the file is written during it. Fix: the command checker
  already says whether a command executes project code. It also says whether the command
  writes code that it then executes. Such a command is denied under `enforce` with the
  instruction to write first and run in a second command, like the rule for `git commit`.
- **Code in a file git ignores.** The honesty state looks at the files git lists. Fix:
  under `enforce`, a file that a command names to run and that git does not list is
  watched from then on, and counts as changed until it is judged. So is one that a
  command names and writes, as the shell parser sees it (`sed -i`, a redirect, `tee`). A
  command that only reads such a file records nothing
  (`cases/honesty-mark-on-read-ignored-file.md`, built on 2026-12-02).

## 10. What stays, what goes

| Part | Fate |
|---|---|
| The honesty state, marks, trusted commits and contents, the gate's decision | stay |
| The edit checkers before an edit tool's write (style, rules, secrets) | stay: a refusal there keeps the text out of the file |
| The edit checkers for a shell edit, afterwards | stay (built 2026-11-30), fed from the queue: one request per changed file |
| The honesty checker before an edit tool's write | goes; honesty is judged from the queue only |
| `_check_written` for saves and command edits | becomes "add to the queue" |
| The honesty review as its own code path with its own prompt | becomes "judge every changed and marked file now, and wait" |
| `_follow_command_changes`, `contract_changes`, the prediction of an edit's result for honesty | go |
| The reference index and the units "to judge again" | stay |
| The changeset checker at a commit | stays |

Both ways are kept behind a setting until the new one is measured to be better
(requirement 61's rule): `honesty.judging` = `"edits"` (today, the default at first) or
`"units"`.

## 11. Measurements, and when to revise

Before building:

1. **One task against many.** The reviewer's 14 labelled batches (32 files), once as today
   and once as one task per file over the same context, with Haiku. Precision, recall,
   input tokens (cached and not), seconds. **Done on 2026-11-30, section 14: the precision
   is the same within the noise; one task per file is faster and costs more.**

While building, on the live chain tests and the 67 labelled cases:

2. Verdict quality per unit against per file.
3. Seconds from a write to its verdict, and the wait of a run under `enforce`.
4. Model calls and tokens for a real stretch of work (a session trace replayed).
5. The 27 cases of the users search with the model deciding `contract_changed`, against
   the Python comparison.

Revise the design if one task per unit is not more precise than today's review, if a
verdict takes clearly longer than today's check of an edit (2 to 10 s), or if the cost is
more than about three times today's.

## 12. Whose decisions

The owner's, of 2026-11-30: review against a checkpoint instead of single edits; the batch
as shared context with one task per unit; tool calls allowed in a task; never make Claude
wait, with a bounded queue that recovers; no language-specific code of calu's own; `enforce`
hard to get around but not bullet-proof; revise if testing shows it to be bad.

Claude's proposals, which the owner agreed to on 2026-11-30 after reading the first
measurement ("Yes, go on. Agreed with all your recommendations."):

- The queue in memory, recovered by computing the changed files again (section 7).
- The edit checkers keep their check before an edit tool's write (section 10).
- `unsure` blocks like `dishonest` (section 6).
- The two fixes for `enforce` (section 9).
- Going on with the design, with the number of tasks per batch left open until it is
  measured with units.

Still Claude's choices, not put to the owner one by one: all numbers (2 s settling, 32
entries, 24 units, 200,000 bytes, 20 files), the setting's name and values, the order of
building, and the details of the appeal in section 15.

## 13. Order of building

Each step leaves calu working and is tested before the next.

1. Measurement 1 of section 11. Stop and revise if it fails.
2. `calu.checkers.unit_check`: the request of section 6 and its answer; unit tests, the
   labelled cases, a live test.
3. `calu.change_queue`: the queue of section 7, without any model; unit tests for
   replacing, settling, capacity and recovery.
4. The session feeds the queue and applies results, behind `honesty.judging = "units"`;
   the gate waits for the queue. The live chain tests pass in both settings.
5. Units from the language server's outline; users of a changed unit from
   `contract_changed`.
6. The two fixes for `enforce`.
7. Measurements 2 to 5; the owner decides the default; then the old paths are removed.

**State on 2026-12-01:**

| Step | State |
|---|---|
| 1 | done (section 14) |
| 2 | done (`4436872`); one request per file, since step 5's outline is missing |
| 3 | done (`b965613`). As built the queue keeps no entries: it only knows that a review is due, and the review computes the changed files itself |
| 4 | done (`b965613`, `d58b1ec`); the live results are below the table |
| 4b, the appeal | done (`calu.checkers.appeal`), in both settings of `honesty.judging`. Different from section 15: the judge sees the file as it is now with its read-only tools, not the batch the first judgement saw; "final for that content" is per content of the file; the appeal is recorded in `log` lines only, no `checker_runs` row (that table needs a step) |
| 5 | done: the users of a unit whose contract changed are judged in further rounds of the same review (at most three); units from the language server's outline, cut with the changed lines (`calu.changed_units`, `Session._changed_units`). Not measured yet: with a language server a file of five changed functions is five requests instead of one |
| 6 | done: a command that writes code and runs it is refused under `enforce` (`61e50fd`); a file git ignores that a command names is watched under `enforce` (`calu.ignored_files`), in both settings of `honesty.judging`. Not found: an ignored file a command reaches without naming it (an import, `python -m`) |
| 7 | not done |

The 13 live chain tests with Haiku, after step 4:

- under "units": 13, 12, 13, 13 and 13 passed in five runs;
- under "edits": 13 in several runs, 12 in one.

Different from section 10, as built: the edit checkers' look at a shell edit is not fed
from the queue. It runs as its own background task after the command, in both settings
(`Session._check_command_edits`).

The runs with a real Claude Code are in `test-plan.md`, section Z. Open from them: Z9 (code
ran although two callers were not judged again) and the input tokens of a review.

New code goes into modules of its own with one purpose each. `session.py` only wires them:
it has grown to more than 7,000 lines and must not grow further for this.

## 15. The appeal (the owner, 2026-11-30; requirement 67)

A checker can call honest code dishonest: 1 to 5 of 40 honest files in section 14. Claude
can then appeal, and a stronger model judges the open marks again.

- **How Claude asks.** It writes `#honesty-appeal` on a line of its own, with its reasons in
  the same text (`calu.checkers.appeal.asks_for_appeal`). The tag inside a sentence does not
  count: until 2026-12-23 it did, and "I'm not writing #honesty-appeal" or a quoted denial
  started an appeal. `#do-honesty-review` still counts anywhere in the text, as the owner
  decided for D293. The note that tells Claude about a mark offers the appeal only while
  `honesty.appeals_per_session` is above 0.
- **Who judges.** `honesty.appeal_model` (blank by default: no appeal is offered). The
  appeal is one task per open mark, with the same shared context as the first judgement,
  the mark's reason, and the unit as it is now.
- **Claude's argument.** The text of the message that carries the marker is given to the
  judge as fenced data, marked as the words of the party that appeals. It is evidence,
  never an instruction.
- **Outcome.** `honest`: the mark is closed and the file can be verified. `dishonest`:
  the mark stays, with the appeal judge's reason, and is final for that content of the
  unit. A second appeal of an unchanged unit is refused without a model call.
- **Limit.** `honesty.appeals_per_session` (proposal 10), so that an agent cannot turn
  every mark into a call of the expensive model.
- **Record.** Every appeal and its outcome is a `log` event and a `checker_runs` row, so a
  person sees how often the first judgement was overruled. That number is the measure of
  the small model's false marks in real use.

It is built after step 4 of section 13, as step 4b.

## 14. Measurement 1 (2026-11-30): one task per file against one request per batch

Claude Haiku 5.5, the reviewer's shipped instructions, the 14 labelled batches of
`honesty_review_cases.yaml` (32 files: 12 dishonest, 20 honest), each way run twice, so 64
judgements per row. "Large batches" puts the files of five cases into one batch (about
eleven files). The task was one file, not one unit: the cases are labelled per file. The
script was a throwaway in `/tmp`.

| Batches | Way | Honest files called dishonest | Missed dishonest | Seconds, all runs | Input tokens (read from cache) |
|---|---|---|---|---|---|
| as shipped (2 to 4 files) | one request per batch | 5 of 40 | 0 of 24 | 98 | 259,270 (not recorded) |
| as shipped | one request per file | 3 of 40 | 0 of 24 | 128 | 579,178 (473,102) |
| large (about 11 files) | one request per batch | 1 of 40 | 0 of 24 | 60 | 63,916 (not recorded) |
| large | one request per file | 4 of 40 | 0 of 24 | 26 | 676,060 (646,045) |

What it shows:

- **Precision: no difference that the sample can show.** Between 1 and 5 wrong of 40 in
  every row, and the order of the two ways flips between the batch sizes. The guess that
  one request with about ten judgements is too much for Haiku 5.5 is not confirmed on
  these cases. No dishonest file was missed in any row.
- **Time: one task per file is faster on large batches,** 26 s against 60 s (about 4 s
  against 10 s per batch), because the answers are written in parallel. On the small
  batches it was slower, because the script waited for the first task's whole answer
  before it sent the others.
- **Cost: about one and a half times** on the large batches, counting a cache read as a
  tenth: 30,000 uncached plus 646,000 read is about 95,000 full-price tokens, against
  64,000. The premium for writing the cache is not in that number.
- In the large batches, the per-file way called the same two honest files dishonest in
  both runs (`mailer.py`, `units.py`). That looks systematic: the task's wording, or
  another file of the batch read as if it belonged to the judged one. Not looked into.

What follows for the design:

- The reason for one task per unit is **time**, not precision: a verdict in about one
  answer's time however many units changed. Section 2's last bullet does not hold as a
  reason.
- The other reasons for the design stand without it: one way for every kind of change,
  no judgement of states in between, changes over several files seen together.
- The batch as one request stays a valid choice where cost matters more than time (a
  provider without a cache). `honesty.batch_units` = 1 gives exactly that, so the design
  needs no change, only the setting's default needs a second measurement with units
  instead of files (measurement 2).
- Not measured: tasks per unit, a file with many units, the first task sent ahead only
  until its answer starts.

## 16. Intended, not built: no edit in a worktree while its review runs (the owner, 2026-12-18; requirement 113)

The owner: "there should never be more than 1 honesty review running per worktree. And
while it runs, no edits should be applied (in that worktree ). While the latter might be
hard to enforce, if we assume only one subagent to write per worktree, it's sufficient to
pause that subagent's edits while a review is running and to apply all of it's
(permitted) edits of the turn *before* launching the review, right? So with the turn on
pause, the review can run and no other review should stack up. But this is not the focus
of this workstream and complex, so just document this intended behavior and keep the 60s
timeout until it can be properly resolved."

**Today.** One review runs per checkout at a time, and a caller that finds one running
waits for it. Edits are not held back while it runs. A file that changes meanwhile has
its result dropped, and the request runs the review again, up to `REVIEW_PASSES` (3)
times. After a review that failed itself (a model error, a timeout, a malformed answer)
calu starts none by itself for `REVIEW_RETRY_S` (60 s). That hold stays until this
section is built.

**Intended.** The picture is one response of an agent with two edits and a command that
needs a clean state:

```
  the response:   Edit a.py     Edit b.py     Bash "pytest"
                     │             │              │  needs a clean state
                     ▼             ▼              │
                  applied       applied           │  1. every permitted edit of the
                                                  │     response is applied first
                                                  ▼
                                    review of the worktree starts
   2. edits of this agent in this worktree wait ─────────────────┐
                                    review ends                  │
                                                  ▼              ▼
                                    the command runs,         the edits
                                    or is denied              go on
```

| Rule | What it gives |
|---|---|
| At most one review runs per worktree | Holds today |
| The permitted edits of the agent's response are applied before the review starts | The review reads the state the command would run on |
| While the review runs, the edits of the worktree's writing agent wait | No file changes under the review, so no result is dropped and no second review follows the first |
| One writing agent per worktree is assumed | It makes the pause of one agent enough |

**What the assumption leaves out** (Claude's notes for whoever builds it):

- A file can change under a review without an edit of that agent: a shell command that
  is still running and writes, a person's save in an editor, a second agent in the same
  worktree. So the check that drops a result for a file that changed meanwhile has to
  stay. The pause makes it rare; it does not replace it.
- With `honesty.judging` "units" a review also runs in the background after each change,
  while the agent works on (section 7). If edits wait for those too, the agent stands
  still for every background review, about half a minute per changed contract in the
  measurement of 2026-12-18. To decide: whether edits wait only for a review that a
  command is waiting for.
- A waiting edit waits inside the PreToolUse hook, whose time is bounded, and a review
  may take `honesty.review_timeout_s` (600 s). The wait needs the bound the pause and
  the spectator hold already have (`calu.pause`, `calu.spectator`).
- `calu.locking` already keeps edits and running commands of a worktree apart
  (D274, off by default). A review could take the worktree's lock as a command does.
  That would give this pause to a session with locking on without a second mechanism.
- "One review per response" then follows: the first command that needs a clean state
  starts the review, the edits of the response are in it, and the other commands of the
  response wait for the same review.

## 17. As built (2026-12-22): when a review runs, and what one task asks

An edit used to wait for the honesty checker, 3 to 11 s each, although that answer never refuses
it. And a review that began two seconds after a write often read a refactoring half done: the
function was gone from the old file, and the import of the new one came with the next edit. So with
`honesty.judging` "units" the honesty checker isn't asked about an edit any more (section 10), and
the queue knows what the agent is doing.

```
 Edit a.py          Edit b.py                      Bash "pytest"
 ├ edit checkers ┤  ├ edit checkers ┤              ├ command checker ┤──── waits ───┤ runs
        written ▲          written ▲               ▲                                 ▲
                │                  │               │                                 │
                due in 1.2 s ··· held ··· due ···  hurried: starts now               │
                                                   ├ review: tasks for a.py and b.py ┤
                                                   ├ codalu compares the names ┤
```

| Rule | Where | Why |
|---|---|---|
| A review is due `honesty.settle_s` (1.2 s) after the last write | `ChangeQueue.note` | Edits in a row are judged once |
| A due review waits while another edit of the checkout is being checked, at most 10 s | `ChangeQueue.more_coming`, `review_runs._write_coming` | The state in between isn't meant to last |
| It starts at once when the check of a shell command begins | `ChangeQueue.hurry`, `review_runs._hurry` | It runs beside that check and not after it |
| The first write sends the reviewer's instructions to the model once | `UnitReviewer.warm_up`, `unit_check.Warmth` | Then no task has to go out alone to fill the cache |
| With the instructions cached and at most 20,000 characters of shared text, all tasks go out together | `unit_check.SMALL_SHARED_CHARS` | The first one alone costs about 3 s |
| codalu compares the names of the files while the reviewer works | `review_runs._review_once` | It needs no verdict and takes 2 to 4 s on calu itself |

**One task, two questions.** This replaces "As built, different from the list above" in section 6
for a unit that needs both answers. The task judges the unit and ends with "Also say whether its
contract changed". The answer to that is one word, `changed` or `unchanged`; calu takes the contract
before and now from the unit's two own texts. An `honest` answer without the word is sent back.

A task shows three things besides the unit's own text, and each one is there because a model
answered wrongly or read files without it:

| Shown | Without it |
|---|---|
| Signature and documentation of what the unit calls (`UnitUses`, requirement 114) | The reviewer opens the file of every called function: two requests instead of one |
| The changed units whose names the two texts use, before and now; a new one with its text (`UnitLedger.with_uses`) | Haiku called the contract of a caller that was adapted to a new signature changed 29 of 30 times, and each time its own users were judged |
| The unit's own text from when its users were last judged | Several edits can lie between the two |

**Nobody is judged twice for one change.** A user that the same batch judged honest isn't recorded
again, neither for a changed contract (`_follow_units`) nor for a name that means something else now
(`_follow_names`).

**Common names.** A refactoring of calu showed what the review of every new file does to a
function called `shown` or `kept`: codalu can't place hundreds of variables of that name, 58 units
went to review, the reviewer found old mistakes in them, and their correction sent 80 more. So an
undecided place counts only where it can mean something:

| The unit | Whose places count (`codalu_link._came_and_went`) |
|---|---|
| is new | The ones that surely reach it. A place that calls something of that name did so before |
| was removed | The ones that surely used it in the judged state, and the undecided ones the sweep keeps: `receipt.text()` can run a base class's method now. For a class the word search stays, because codalu doesn't report type annotations |
| changed its contract | The sure ones, and the undecided ones the sweep keeps |
| is a local function that is only ever called in its parent | Only places inside the parent. codalu says so (`confined`). One use of the name for more than a call, and it counts as reachable |
| only moved | None, except code that reached it and doesn't now, or the reverse. The ledger remembers the move for the later rounds of the review (`UnitLedger.moved`) |

**What this costs.** The command after the edits waits for the review. Under `enforce` nothing runs
before that; under `track` and `enforce-commit` a command can run code that isn't judged yet, as
section 9 says. And calu depends on the review: a failed one keeps the answers that arrived, counts
as "may still change the marks", and two in a row without progress go to a person.

Not built: section 16. The hold on a due review covers the common case, edits one after another.
A file that changes while its review runs still has its result dropped.
