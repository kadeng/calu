# Code honesty: architecture and why it works this way

This note explains the big picture and load-bearing invariants behind Calu's code honesty system.
The implementation lives in `src/calu/honesty.py`, `src/calu/unit_ledger.py`,
`src/calu/unit_texts.py`, `src/calu/change_queue.py`, `src/calu/codalu/`,
`src/calu/dependents.py`, `src/calu/honesty_graph.py`, `src/calu/write_log.py`, and
`src/calu/session/{honesty_states,honesty_gate,review_runs,codalu_link,dependents,found_changes}.py`.
For the end-user mental model see `CODE_HONESTY_EXPLAINER.md`; for Codalu's internals see
`lib/codalu/CALU_INTEGRATION_DESIGN.md`.

## 1. The problem and the threat model

In auto mode, Calu's checkers and human reviewers judge call sites and shell commands by reading
names and docstrings instead of auditing the entire call graph every time. That only holds if the
code underneath actually matches its names and docs. A function named `format_greeting()` that
quietly posts environment variables breaks every check built on top of it.

Our threat model is an agent that drifts, cuts corners, or half-heartedly routes around a
restriction—not a covert attacker who has already bypassed auto mode, the command checker, and
edit checks. We optimize for making drift fast to catch and hard to hide, without paying huge
latency on every edit.

## 2. The core invariant: unit graph and two pointers

A unit (a function, method, class, or a file's top level) is judged alone on the assumption that
everything it calls is honest. Its verdict therefore depends on only two things: its own text,
and the contracts (name, signature, doc comment) of the units it uses.

When a checkout's honesty state is clean, two invariants hold for every non-excluded unit `v`:

1. `v`'s current own text was judged honest or came from a trusted baseline commit / verified content.
2. `v` was judged against the contracts that the units it uses have *now*.

Keeping (2) true across arbitrary sequences of saves, failed reviews, and partial fixes is where
naive "diff since last edit" schemes fail: if a save breaks a contract while the function is
dishonest, and a second save makes it honest without changing the contract back, diffing only the
second save misses the contract change completely.

To close that class of bugs, per-unit mode (`honesty.judging = "units"`, the default) tracks a
**settled content** per file plus two in-memory pointers per changed unit in `UnitLedger`:

| Concept | What it holds | When it advances |
|---|---|---|
| Settled content (`HonestyState.settled`) | Last file content where every unit was honest and had its contract changes followed | When all units of the file are honest, followed, unmarked, and have no pending rechecks |
| `honest(u)` | Own text `u` was last judged honest at | When `u` is judged honest, or its mark is closed by a human or appeal judge |
| `followed(u)` | Own text `u`'s callers were last judged against | Only when `u` is honest *and* either its contract didn't change or all its users are queued for recheck |

Notice why `followed(u)` never moves while `u` is dishonest (nor when a human closes a mark): the
contract question always spans the full delta from what callers last relied on to what `u` is now,
no matter how many dishonest edits happened in between.

### Own text and edges

`calu.unit_texts.own_texts` partitions a file's lines across codalu's outline so every line belongs
to exactly one unit. Inner units are replaced by `[unit NAME]` placeholders in their parent class
or function (so editing a method body doesn't re-judge the enclosing class). The file's top level
does *not* get `[unit NAME]` lines: adding or renaming a function shouldn't force the whole module
top level to be re-judged unless top-level code actually uses it. Doc comments and attributes
directly above a definition attach to that definition.

Three edge types send a unit `v` back for re-judgement (`recheck`) when `u` changes:

1. **Reference edge (`v` uses `u`):** found by `codalu` in `enforce` mode (with a single LLM sweep
   over `unknown` sites, plus word-search fallback in files named by coverage gaps).
2. **Enclosing edge (`v` contains `u`):** a class is re-judged when a method's contract changes.
3. **Bound-name edge (`v` is inside `u` and mentions a name bound on a changed line of `u`):**
   catches top-level re-imports or constant rebindings without needing a model call.

Common-name explosions (a new helper named `shown` or `kept` causing hundreds of undecided sites)
are pruned in `codalu_link._came_and_went`:

| Change kind | Which caller sites trigger recheck |
|---|---|
| New unit | Only sites that definitely reach it (existing ambiguous calls already resolved elsewhere) |
| Removed unit | Definite old users + sweep-retained unknown sites (could now fall through to a base class) |
| Changed contract | Definite users + sweep-retained unknown sites |
| Local function (`confined`) | Only inside its enclosing parent |
| Pure move (`moves.Comparison.moved`) | None, except "stray" sites that gained or lost reachability to it |

## 3. When reviews run (background queue, no wait on edits)

Earlier versions asked the honesty checker synchronously on every `Edit`, adding 3–11 seconds per
edit even though honesty marks never block an edit and mid-refactor states aren't meant to last.
In `"units"` mode, edits skip the synchronous honesty gate entirely and feed `ChangeQueue`:

```
 Edit a.py          Edit b.py                      Bash "pytest"
 ├ edit checkers ┤  ├ edit checkers ┤              ├ command checker ┤─── waits ───┐ runs
        written ▲          written ▲               ▲                               ▼
                │                  │               │
                due in 1.2 s ··· held ··· due ···  hurried: starts now
                                                   ├ per-unit tasks (shared batch) ┤
                                                   ├ codalu name-change diff       ┤
```

- **Debounced start:** a review becomes due `honesty.settle_s` (1.2 s) after the last write and
  holds up to 10 s while another edit in the same checkout is being checked (`more_coming`), so
  multi-file refactors are judged once.
- **Hurried on commands:** as soon as a shell command enters the gate, `ChangeQueue.hurry` starts
  the due review immediately so it runs in parallel with the command checker. Under `enforce`,
  commands and commits wait for a clean checkout; under `track` or `enforce-commit`, commands don't
  wait.
- **One task, two questions:** when a unit needs both an honesty verdict and a contract check,
  `UnitTask.also_contract` asks both in one call, supplying callee signatures/docs (`UnitUses`),
  changed-dependency contracts, and the unit's `followed` text so Haiku doesn't burn tool calls
  reading files or misclassify adapted callers as contract changes.
- **Cache warmth:** the first write warms the reviewer's prompt cache (`UnitReviewer.warm_up`),
  and small batches (`<= SMALL_SHARED_CHARS`) fan out all tasks at once instead of serializing the
  first task.
- **Files without an outline / large files:** unparsed files fall back to whole-file diff tasks
  against their settled content. Files over the inline size limit are judged by a read-only
  search-and-excerpt agent (`calu.checkers.large_file`) unless matched by `honesty.generated_paths`.
- **Appeals (`#honesty-appeal`):** because small models sometimes mark honest code, an agent can appeal open marks to a stronger model (`calu.checkers.appeal`), bounded by a
  per-session ledger of already-judged contents.

## 4. Per-checkout isolation and the merge gap

Early worktree support shared one review queue and baseline across the session, which caused a
dirty worktree to block commands in the main checkout and caused leftover worktrees to stall
unrelated sessions. The per-checkout rules (D338, `src/calu/session/honesty_states.py`) fix that:

1. **A checkout is the unit of honesty.** The main checkout and every git worktree (nested or
   outside the project) have independent `HonestyState`, `ChangeQueue`, review locks, and failure
   backoffs. Checkouts enter the session's scope lazily on first use—leftover worktrees aren't
   judged.
2. **Isolation of checks:** a checkout's caller lookup never scans outside that checkout (and
   skips nested worktrees). Commands that run another checkout's code by path (e.g.
   `pytest .claude/worktrees/b/tests`) require *that* checkout to be clean too.
3. **No cross-checkout code loading:** importing, symlinking, or setting `PYTHONPATH` to run code
   from another checkout is denied by the checkers even when honesty is off, and obscure shell
   indirections are denied with a request to reformulate plainly (`system/checkouts.md`).
4. **Exclusions:** hidden paths (`honesty.exclude_hidden`) and gitignored files
   (`honesty.exclude_ignored`) are excluded by default. When `exclude_ignored` is off, Calu watches
   ignored files only when a command *writes* or *runs* them—never on a read-only command (a lesson
   from an earlier bug where reading a gitignored test file opened spurious marks).
5. **Trust and commits:** trust lives in `trusted_commits` (keyed by commit id and tree id) and
   `trusted_contents`, tagged with who established it (`user`, `review`, `session`). Clean commits
   carry trust forward; a staged blob counts via stored content trust only if it matches the
   working file.
6. **Closing the merge gap (`_settle_moves`):** when a checkout's `HEAD` moves via merge, rebase,
   or pull (anything other than plain commits/amends, checked via reflog), each file that changed
   between old and new `HEAD` gets its old-`HEAD` content recorded as `settled`. The next review in
   `"units"` mode then checks contract changes across the merge and re-judges callers that only
   existed on the target branch.

## 5. Attributing post-command file changes (`WriteLog`)

When a background subagent edits a file while the main agent runs a harmless `grep`, a naive
before/after snapshot blames the main agent's `grep` for the edit—triggering duplicate edit checks
and confusing remarks. `src/calu/write_log.py` resolves changes found after a shell command in
strict precedence order:

1. **Already checked (or explained by a chain of already-judged edits/commands):** skip.
2. **Recorded `Edit`/`Write` calls explain the exact bytes:** already checked by the edit path; skip.
3. **An edit to the file is still open:** defer until it closes.
4. **Matches a recent human IDE save (`human_diffs.add`):** `Cause.USER_SAVE`; skip checks and
   remarks.
5. **No other agent ran a command in that checkout meanwhile:** attribute to the command's agent.
6. **Otherwise:** attribute to the agent that last edited or ran a command in that worktree, or
   fall back to `"the cause is not known"` to the main agent.

Remarks for a running subagent attach to that subagent's next tool call; remarks for an ended
subagent go to the main agent naming the subagent. (Note: subagent context delivery also taught us
that the narrator and chat summary must preserve user constraints verbatim enough that subagents
don't lose explicit "never edit X" rules.)

## 6. Honesty graph view

`src/calu/honesty_graph.py` builds the client graph (`honesty.graph`) from non-clean units
(dishonest, changed, pending recheck, callers of dishonest units) plus up to 12 clean neighbour
callers/callees per node (via `calu.codalu` / `calu.callees`), collapsing to one node per file when
the graph grows large.

## 7. Accepted limits

- A worktree sharing the main checkout's editable virtualenv can import main's code without Calu
  noticing.
- In `"edits"` mode (legacy fallback), there are no settled contents, so the merge gap remains.
- A move that deletes a file doesn't trigger rechecks on callers of the deleted file.
- A certified commit trusts its tree globally even if some paths were excluded when it was
  certified.
- Two agents concurrently editing the same file in the same worktree with overlapping shell
  commands still fall back to last-active-agent / unknown attribution.
