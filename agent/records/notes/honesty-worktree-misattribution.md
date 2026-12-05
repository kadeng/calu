# Honesty state blocked by a foreign worktree and by spurious "to judge again" units

Diagnosis of 2026-12-05. Nothing is fixed yet; this note proposes the fixes.

## 1. What happened

A calu session supervised Claude in the main checkout of this repository (branch `main`,
`honesty.mode` "enforce", `honesty.judging` "units", the default). Claude edited files of the
main checkout only. The session's honesty state still listed:

- open marks on two files of the worktree `.claude/worktrees/agent-a7a2bf14b33c2abb3`
  (`src/calu/web/static/live.js:onEvent`, `extensions/vscode/src/shared/messages.ts:parseWebviewMessage`).
  A subagent of an earlier session made that worktree. It is clean, at 6522b456 on
  `worktree-agent-a7a2bf14b33c2abb3`. 6522b456 is an ancestor of `main`, 34 commits behind it;
- 27 units "to judge again". Some were in that worktree, all of them caused by
  `<worktree>/src/calu/web/static/pane/pane.js:decide`. Others were in the main checkout:
  `chatHost.ts` and `items.ts` because of `webview/main.ts:decide`, `pane/webHost.ts` because of
  `ChatHost.handle`, `test/unit/slashCommands.test.ts` because of `ChatHost.setHonestyMode`
  (a private method that was removed; the test names only the message type `'setHonestyMode'`).

Every step that ran project code was denied with "Not verified: 7 unit(s) to judge again ...
The honesty review ran and did not verify all of it". Later reviews recorded the same worktree
marks again.

The local logs (`~/.local/state/calu/log/run.log`) do not mention the worktree, and the session
database needs a password, so this note does not rest on the session's own records. It rests
on the code paths below and on a reproduction of the search part (section 3).

## 2. Causes

### A. Every background review judges every checkout, including foreign worktrees

1. The registry takes every worktree `git worktree list` names. It does not ask who made the
   worktree or whether a step of this session ever touched it (`src/calu/checkouts.py:272`,
   the list at `:311-312`). D251 and `worktree-design.md` section 2 intend this on purpose:
   "A new session and worktrees an earlier one left ... the next code run **in that worktree**
   waits for an honesty review". So the design expected a review only for a step in that
   worktree.
2. Each worktree gets its own `HonestyState` and its own baseline: the nearest trusted
   ancestor of its own HEAD (`src/calu/session.py:4413`, `honesty.py:879`). 6522b456 is old
   `main`. If 6522b456 itself was not trusted at `honesty.sufficient_trust`, the baseline is an
   older commit. Then every file that differs between that commit and 6522b456, and whose blob
   no one verified, is "unreviewed" there (`honesty.py:3265`ff.). The file is committed, clean,
   and was never touched. This is inferred, because the trusted commits could not be read. The
   marks show that the worktree's state had unreviewed files.
3. With `honesty.judging` "units", `_apply_honesty` calls `_note_change` after **every**
   successful checked tool call, also a read-only one (`session.py:4665`). `_note_change` takes
   no list of written files. It schedules the background review whatever the call did
   (`change_queue.py:56`).
4. That background review is `_review_changes` → `_run_review(asked=False)` **without a
   scope** (`session.py:2653`). `None` means every known checkout (`_review_plan`,
   `session.py:3989`; `_scope_states`, `session.py:1795`). So the foreign worktree's
   unreviewed files go to the reviewer, its findings become marks, and the main agent is told
   about them (`CHANGE_REVIEW_FOUND`, `session.py:2662`ff.).
5. Nobody edits the worktree, so its marks never close. A marked file is a review candidate
   every time (`honesty.py:2528`). So every later background review sends the same old files to
   the model again and records the same marks again.

Effect on the main checkout: the gate's own snapshot and review are scoped to the step's
checkouts (`_gate_honesty`, `session.py:4344`; `_gate_review`, `session.py:3337`). So a worktree
mark does not deny a main step directly. But only one review runs at a time. A gate review that
finds the all-checkout background review running waits for it (`_run_review`, the `joined`
path). While the queue is busy, every step gets `review_due` (`session.py:4356`). The main
agent's steps therefore wait behind reviews of a worktree it never used. Under the gate's time
limit they end as "The honesty review is still running", or with what the last round left.

### B. The owner's hypothesis: read-only commands and change attribution

The hypothesis holds in part, and the part that holds is important. A read-only command
**adds no file** of another checkout to the unreviewed set, the review plan or the recheck
list. I checked each path that runs after a shell command:

| Path | Adds a foreign worktree file without a write? |
|---|---|
| write sets (`write_sets.py:469`ff., `measure`) | No. Only measured differences of the step's own checkouts. `git -C` is not a `cd` target, so `git -C <worktree> log` belongs to the main checkout only (`checkouts.py` `step_checkouts`; `shell.py:354`) |
| `ignored_files.ignored_named` (`ignored_files.py:79`) | No for these commands. It takes only the files a command names (`files.py:77`), and `is_ignored` asks git in the file's own directory, so a worktree file is "not ignored" there even though the main checkout ignores `.claude/worktrees/`. It watches only for a command that writes or needs a clean state (`session.py:3333`, `:4262`) |
| `dirty_files.py` | No. Used only while `honesty.mode` is "off" |
| `Checkouts.refresh` after `git worktree ...` and in `of` | No. It only registers the worktree, and the worktree was registered already at the session's start (`session.py:5954`, `:6941`) |
| `_note_change` after the result | **Yes, indirectly.** Every successful call, `grep`, `ls` and `git log` included, schedules a background review of **every** checkout (cause A3 and A4) |

So the commands do not make the session responsible for the worktree's files. They trigger the
session-wide review that judges them. Before the first successful checked call no such review
had run, which explains why the marks appeared right after those `grep`, `git add` and
`git -C ... log` commands. The underlying fault is that the scope of the change review is
"every checkout" instead of "what was written". The trigger "after every call" makes it run
constantly.

### C. Units to judge again found by a plain word match

The review's model names changed contracts for files calu does not parse: TS and JS here
(`_follow_unit_contracts`, `session.py:3696`; requirement 58). `_judge_dependents` then
searches for the bare name:

1. **In a nested worktree: word search alone, no judge, every hit counts**
   (`session.py:10003`, docstring `:9967`). `pane.js:decide` is a line in a 336 KB build
   bundle. Every JS or TS file of the worktree that contains the word `decide` became a unit to
   judge again: `chatHost.ts`, `protocol.generated.ts`, `levels.ts`, `messages.ts`, tests,
   `items.ts`, `main.ts`, `live.js`.
2. **Outside Python, the search reads strings and comments as code** (`refindex/search.py`
   module docstring, lines 42-44; only Python files are tokenized). `'decide'` and
   `'setHonestyMode'` as message types match. The method rule ("only `.name` counts in another
   file") is applied to Python only (`search.py:230`), so every bare `handle` in a TS file
   counts for `ChatHost.handle`.
3. **Scope is ignored.** `webview/main.ts` exports nothing. Its `decide` is module-local and no
   other file can reference it. `ChatHost.setHonestyMode` was `private`. The search does not
   know either fact.
4. **Unclear counts as a use.** `find_dependents` takes referrers and unclear places alike
   (`dependents.py:459`). The judge drops only what it answers "no" (`combined.py:84-90`). A
   timeout or failure falls back to the word search alone, and then every hit counts
   (`session.py:10018`ff.).
5. **Without a TS language server the unit is the whole file** (`dependents.py:481-488`),
   which is why the entries read `chatHost.ts (uses ...)` with no symbol. `typescript-language-server`
   is neither on the path nor in `<project>/node_modules/.bin` here (`refindex/servers.py:57`).

Two smaller findings belong here:

- **Nested-worktree keys defeat anchored path settings.** A worktree's state names its files
  relative to the session directory (`.claude/worktrees/<n>/src/...`, `honesty.py:1951`).
  `honesty.generated_paths` and `honesty.excluded_paths` are documented as relative to the
  project directory and are usually anchored with `^` (`config.py:937`, `:960`). So
  `^src/calu/web/static/pane/` (open question Q26) would exempt the main checkout's `pane.js`
  but not the worktree's copy. Reproduced, section 3.
- **Stale text:** `honesty.dependents` says "Python files only" (`config.py:1001`), and the
  AGENTS.md row for `dependents.py` says the same. For other languages, contracts named by the
  checker or the review's model are followed too.

### D. Why the units to judge again never clear

1. **Ids are replaced before the verdicts are applied.** In one review round
   `_follow_unit_contracts` runs before `_apply_review` (`session.py:3623` before `:3632`). If
   the round names cause `C` again, `add_recheck` drops all units of `C` and creates them again
   with **new ids** (`honesty.py:3418-3436`). The verdict for a file that holds such a unit
   settles only the ids that the reviewer was shown (`honesty.py:2423-2424`; `unit_check.py:361`).
   So the file was judged, and its unit to judge again stays anyway. `C` is named again whenever
   its file is not settled. That happens while Claude keeps editing it (the main checkout's
   `main.ts` and `chatHost.ts`), when it has a finding, or when its users could not be looked up
   (`waiting`). This is a loop that does not need a model error.
2. **A file with a finding settles none of its units** (`unit_check.py:306`, `:361`). The
   worktree's `messages.ts` and `live.js` have marks that nobody will fix, so their units stay
   forever.
3. **Rounds are bounded.** `REVIEW_ROUNDS` = 3 (`session.py:826`). Spurious users of common
   names make a cascade: `decide` leads to `chatHost.ts`, whose `handle` leads to `webHost.ts`,
   and so on. The cascade is still going after round 3, and "What is still to judge again after
   the last round stays so" (`_review_job`).
4. The gate then denies with the units left over (`gate.py:1468`, `_unverified` at `:1975`ff.).
   The next review starts the same cycle.

## 3. Reproduction (search and keys, no model)

A temporary repository with `web/main.ts` (a module-local `function decide`, `post({type:
'decide'})`), `src/chatHost.ts` (`case 'decide'`, `case 'setHonestyMode'`, a private `decide`
method) and `src/slash.test.ts` (`{ type: 'setHonestyMode' }`). The script was kept in `/tmp`:

```
find_dependents(SearchIndex(root), root, ContractChange("web/main.ts", "decide", 2, ...))
  -> (('src/chatHost.ts', ''),)
find_dependents(SearchIndex(root), root, ContractChange("src/chatHost.ts", "ChatHost.setHonestyMode", 0, ...))
  -> (('src/slash.test.ts', ''),)
GeneratedRules.of(["^src/calu/web/static/pane/"], []).reason("src/calu/web/static/pane/pane.js")
  -> 'honesty.generated_paths `^src/calu/web/static/pane/`'
... .reason(".claude/worktrees/agent-x/src/calu/web/static/pane/pane.js")
  -> ''
ExcludedFiles.of([], ["^agent/records/"]).reason(..., ".claude/worktrees/agent-x/agent/records/x.py")
  -> ''
```

Causes A and D were not reproduced end to end. They follow from the code paths cited.

## 4. Proposed fixes

### F1. Review in the background only the checkouts that changed (causes A and B)

- `_note_change` takes the checkouts of the call: those of its measured write set, of the edited
  file, or of the step (`step_checkouts`). The `ChangeQueue` keeps the union of them, and
  `_review_changes` calls `_run_review(asked=False, checkouts=<that union>)`. This is a small set
  of checkout roots, not a list of files. It keeps the queue's rule "the review computes the
  changed files itself".
- Do not schedule a review for a call that wrote nothing. That covers a Bash call whose write
  set was measured empty, a Read, Grep or Glob, and a failed call. Keep scheduling it after an
  edit, after a command whose write set is not known (`Measured.error`), and after a save of the
  user.
- Trade-off: a file changed outside calu in an untouched worktree is no longer judged in the
  background. The gate still judges it before a step in that worktree runs code or commits.
  That is what D251 already decided.

Built (2026-12-05): `Session._enter_scope`, `_apply_honesty`, `_written_roots`,
`_changed_roots`, `_judged_at_gate`; `ChangeQueue` keeps a set of checkout roots. Without a
measured write set, a command's checkouts are compared by content hash before and after it
(`HonestyState.contents`). An edit the gate's honesty checker judged in full schedules no
review. Tests: `tests/unit/test_honesty_scope.py`.

Tests: in `tests/unit/test_honesty_session.py`, a session with a nested worktree that has an
unreviewed committed file, then a Grep and an Edit in the main checkout. The fake reviewer must
not be shown the worktree's file, and the snapshot of the main checkout must be clean. A second
case: a Bash call with an empty write set schedules no review (`tests/unit/test_change_queue.py`
for the queue's scope union).

### F2. Leave foreign worktrees out of the session's state until a step uses them (cause A)

- The session keeps the set of checkouts that one of its steps belonged to, or that it created
  (`asks_for_worktree`, a `git worktree add` it ran), plus the main checkout. `_scope_states(None)`,
  the overview sent to the clients and `/honesty-review` without arguments cover only that
  set. Every other worktree stays in the registry for locking, write sets and checker notes. It
  gets a state when a step first belongs to it, and then the D251 rule applies: its first code
  run waits for a review.
- An alternative is to let the person dismiss a worktree with `/trust <worktree> HEAD`. That
  exists already, but it puts the burden on the person.
- Trade-off: the overview no longer shows dishonest code in worktrees the session never used.
  That is intended. Such a worktree is not this session's work.

Built (2026-12-05), with the owner's change of D251: the keys of `Session._states` are the
honesty scope (`_used_checkouts`, `_use_checkouts`, `_known_state`, `_adopt_created`). A call
that may create a worktree (`calu.checkouts.creates_worktree`: `EnterWorktree`, a worktree
subagent, a shell line with `git ... worktree add`) adopts every worktree that appears while it
is open; a worktree another session creates at the same moment is adopted too. A mark on a
file of a worktree outside the scope is ignored with a log line (`FOREIGN_MARK`).

Tests: `tests/unit/test_worktrees.py` and `test_honesty_session.py`. A worktree that exists at
the start is not in the `honesty.update` overview. After `cd <worktree> && pytest` it is in the
overview, and the step waits for its review.

### F3. Apply the path settings relative to the checkout's root (cause C, smaller finding)

`left_out_reason` and `GeneratedRules.file_reason` match patterns against the path relative to
the state's **root** (`HonestyState.root`), not against its key relative to the session
directory. Keys and the paths shown stay as they are.

Tests: `tests/unit/test_honesty.py`, one case for `generated_paths` and one for
`excluded_paths` on a nested worktree's state.

Built (2026-12-05): `HonestyState.own_path`, `generated_reason`; `StepGate._own_path`.

### F4. Find fewer spurious users (cause C)

In order of value against effort:

1. **Nested worktree: use the same index as the main checkout**, with the judge, not "every hit
   counts" (`session.py:10003`). Or, with F2, do not follow contracts in a worktree no step of
   the session used.
2. **Do not follow a unit that cannot be referenced from other files.** A TS or JS function
   that is not exported, a `private` or `#` member, and a file without `export` or `module.exports`
   (a webview script) can have users only in their own file. The model already names the
   contract, so the review can ask it for the unit's visibility too, without a parser. A cheap
   textual check of `export` before the name in the line that defines it also works.
3. **Comments and string literals in C-like languages.** A small lexer for `//`, `/* */` and
   `'…'`, `"…"` and `` `…` `` is enough to treat them as the Python search does, keeping a
   string that is exactly the name (dispatch tables). The lexer only has to find comments and
   strings, so it is not the language parser that the owner ruled out in D294.
4. **Method rule for TS/JS too:** in another file, only `.name` or `name:` (an object literal
   implementing an interface) counts for a method (`search.py:230`).
5. **A removed unit** (after = "") has users only where code calls it. A string that matches
   is not a call. Rule 3 covers that.

Trade-off: each rule can lose a real referrer through reflection or dynamic dispatch. The
search docstring accepts the same loss for Python. Rule 2 is safe for TS/JS module scope.

Tests: `tests/unit/test_refindex.py` (TS comments and strings, method rule) and
`tests/unit/test_dependents.py` (a non-exported TS function has no users in other files; the
reproduction above as cases).

### F5. Do not lose verdicts when a cause is named again (cause D1)

- In `add_recheck`, keep the existing `RecheckUnit` (and its id) for a `(path, symbol)` that is
  recorded again for the same cause. Update only its `after`. Or apply the round's verdicts
  before following its contracts, and record units for a re-named cause only if the contract
  differs from the one the unit was just judged against (`RecheckUnit.after`).
- A unit that the same round judged honest **with the new contract in view** is not recorded
  again. `judged_units` already carries that for the unit path. Extend it to the file path
  (`_follow_unit_contracts`).
- Trade-off: none of substance. A unit is still judged again whenever the contract it was judged
  against differs from the present one.

Tests: `tests/unit/test_honesty.py` (`add_recheck` keeps ids for the same cause and unit) and
`test_honesty_session.py`. A cause file that stays unsettled for two rounds must not keep its
users unsettled after they were judged honest against its present contract.

### F6. Smaller items

- Name in the gate's denial which checkout the units to judge again are in. It already lists
  them by path, but "7 unit(s)" next to a worktree's 27 confused the reading.
- Update `config.py:1001` and the AGENTS.md row for `dependents.py`: dependents are followed for
  every language whose contract changes are named, and are parsed by calu for Python only.

Built (2026-12-05): `calu.gate._unverified` and `_per_checkout`; the `honesty.dependents`
docstring and the AGENTS.md row.

## 5. Open points

- It is not confirmed which commit was the worktree's baseline, or whether 6522b456 is trusted.
  `calu honesty` or the `trusted_commits` table would show it.
- It is not confirmed which of D1 to D3 kept the main checkout's 7 units in this session. All
  three are possible from the code. D1 alone is enough while Claude edits the cause files.
- F2 changes D251's documented behaviour for leftover worktrees in the session overview. That
  needs the owner's decision. F1, F3, F4 and F5 do not change a decision.

## 6. Follow-up 1: do background findings wake an idle session?

Yes. Nothing limits what wakes the session to findings about its own steps or writes.

### How a finding reaches the wake-up

- `_tell_late` (`session.py:2689`) starts a turn when the session is idle and a note waits
  (`_marker_note`, `_appeal_note`, `_notice_due` or `_command_remarks`). It sends `LATE_NOTE`
  (`session.py:735`), which ends with "Do now what these notes ask for". Up to `LATE_NOTE_TURNS`
  = 3 turns start in a row (`:746`). Only a message of the user starts the count again.
- The background review of changed files fills `_command_remarks`. `_review_changes`
  (`session.py:2639`) takes **every** open mark of the whole session's snapshot that Claude was
  not told about (`:2656-2661`), and adds them as one `CHANGE_REVIEW_FOUND` note. Then it calls
  `_tell_late` (`:2676`). The only filter is `_marks_told`, which removes marks Claude was
  already told about. It does not ask which checkout the mark is in, who wrote the file, or
  whether a step of this session touched it.
- That review covers every checkout (cause A). In each checkout it covers every file that
  differs from the baseline and is not verified (`HonestyState.unreviewed`, `honesty.py:3265`).
  That is a property of the file on disk, not of this session's writes.
- The other callers of `_tell_late` are the same in this respect. The notice after
  `honesty.notify_after_dishonest_edits` (`_honesty_notice`, `:4868`) is counted from this
  session's own dishonest steps, but it lists **all** open marks (`_honesty_sent.marks`). The
  review an agent asks for (`_marker_review`, `:4946`) and the checks of files changed after the
  fact (`_check_tool_edit`, `:3208`; `_check_command_edits`, `:3285`) also wake the session.
- Units to judge again do not wake the session by themselves. They are not a note. They come
  in through `MARKER_OPEN` (the whole state, `snapshot.note`) and through gate denials.

### The owner's scenario: two sessions in one directory

Sessions A (active) and B (idle) work in the same directory. Each has its own honesty state in
memory, built from the same files. B's background review is due `honesty.settle_s` after B's
last call or after a save of B's editor client. It reads whatever A has written by then: half
finished code that B never saw. The reviewer marks it, the marks are new to B, B is idle, and
`_tell_late` starts a turn that tells B to fix them. B then edits A's files while A works on
them.

Two side effects make it worse. B withdraws the stored trust of A's content
(`distrust_file`, `session.py:3638`). That fires `trust_changed` in A (section 7). And while
B's review runs, the shared single-review lock does not exist across sessions, so both
sessions may review the same files at the same time.

What wakes this session, and what does not:

| Source of a late note | Restricted to this session's own work? |
|---|---|
| `_review_changes` marks | No: every new mark of every checkout |
| `_honesty_notice` | Counted from own steps; the list is all marks |
| `_marker_review` (`#do-honesty-review`) | No: the whole state, but an agent of this session asked |
| `_check_tool_edit` | Yes: the session's own edit |
| `_check_command_edits` | No: any file that became unreviewed while the command ran (section 7) |
| appeal note | Yes: the agent's own appeal |

### Proposed fix (F7)

1. **Own work only.** The session keeps the set of files its own steps wrote: edit tools,
   measured write sets, and the saves of its own clients. That is what
   `HonestyState.watched` and `_written` almost are already. A late note names only marks on
   those files, and units to judge again whose cause is in those files. Marks on other files
   stay in the state and in the clients' view, and they still block a step that needs a clean
   state in that checkout. They do not start a turn.
2. **Never wake for another checkout.** A mark in a checkout that no step of the session used
   does not reach a note at all (with F2 such a checkout has no state).
3. **No wake for code another live session is changing.** Sessions register as running in the
   database already (`sessions`, `servers`). A session can see that another running session of
   the same project has the same directory, or a directory in the same checkout. While that is
   so, findings on files the other session wrote since this one's last step are held back until
   the user writes. This needs a cheap "who wrote this file last" record per running session.
   The simplest form is the paths of each session's measured write sets, which the `steps` rows
   hold already (`record_changes`).
4. **The words of the note.** A late note says which files the session's own steps wrote and
   which it did not. It never asks Claude to fix code it did not write: "Do now what these
   notes ask for" becomes "Report these findings to the user; change only code you wrote in
   this conversation".

Trade-off: a session learns later about dishonest code someone else wrote. The gate still
judges that code before this session runs it or commits it. That is the case that matters.

Tests, `tests/unit/test_honesty_session.py`:
- An idle session whose background review marks a file it never wrote starts no turn.
- A file that the session's own edit wrote starts one turn, as today.
- A mark in another worktree starts none.
- A unit test for the note's wording.

## 7. Follow-up 2: state that crosses from one clone to another

`~/projects/calu2` and `~/projects/calu3` are separate clones. Both are at 1c6ce37 and both use
one database. In calu2, `slashCommands.ts`, `main.ts` and `chatHost.test.ts` are at HEAD's
content. `tests/unit/test_session.py` is staged-modified in calu2, so that file is calu2's own
change (`git -C calu2 status`).

### What the database shares, and by which key

| Kept where | Key | Read by another clone's session? |
|---|---|---|
| `trusted_files` (`store/trust.py:264`, `:294`, `:315`) | SHA-256 of a content; **no project, no path** (`path` is only a hint) | **Yes, all of it**, at every `_refresh_trust` after `trust_changed` |
| `trusted_commits` (`store/trust.py:139`, `:170`) | commit id and tree id | Yes. Both clones have the same commits |
| `trust_changed` notification (`0001_baseline.sql:433` and others; `run.py:1327`; `session.py:4133`) | global | Every session marks its trust stale on every change by any session |
| marks, verified paths, settled contents, units to judge again, unit ledger, review memory | in memory per session (D180) | No |
| `steps`, `checker_runs`, escalations | session id | No (the session's own history only) |
| temporary rules (`temp_rules.py`) | session, project or global scope | Yes for project and global scope, by design; they hold no file state |

So the only path for file state between the clones is the global trust of contents and of
commits. Sharing trust by content is decision D180 and is right in itself: a content verified
in one place is verified everywhere. The defects are in how a session **reacts** when that trust
changes under it.

### (a) "Your shell command changed X" for files the command did not touch

`_check_command_edits` (`session.py:3210`) decides that a command changed a file as follows. The
file is unreviewed after the command, and it was not unreviewed with the same content before the
command (`_note_unreviewed_before`, `:2776`). "Unreviewed" depends on the stored trust. Both
looks call `_refresh_trust` first (`:2811`, `:3269`), so a `trust_changed` that arrives while the
command runs reloads `trusted_hashes` between the two looks (`session.py:4419`, `:4439`).

So the following sequence makes the note without a write:

1. calu2's baseline is a trusted commit older than HEAD. That depends on whether 1c6ce37 is
   trusted, which is not confirmed. calu2's `slashCommands.ts` at HEAD's content differs from
   the baseline. It counts as reviewed only because its SHA-256 has a row in `trusted_files`,
   written by an earlier review or check in either clone.
2. A checker of the calu3 session opens a mark on calu3's `slashCommands.ts` while calu3's file
   still has HEAD's content. A command checker can mark a file the command only reads
   (mark on read). `_marked` (`honesty.py:2175`) withdraws that content.
   `distrust_file` deletes the row globally (`session.py:4716`, `:3638`, `:1951`;
   `0001_baseline.sql:409-434`) and notifies every session.
3. calu2 reloads its trust during its next command. The file is now unreviewed with a hash that
   was not in `before`, and `_check_written(..., by_command(step))` reports that calu2's command
   changed it (`session.py:3284`). The note's wording comes from `written_by.py`.

These are exactly the files whose content the calu3 session found dishonest. They are not
calu3's new content, which calu2 does not have. They are the content both clones shared before
calu3 changed it. The mechanism does not need two clones: in one clone, a trust withdrawal by
any session (or `calu honesty untrust`, or `prune`) while a command runs has the same effect.
The docstring already concedes that "Another call may change an unreviewed file while the
command runs. That change counts as the command's" (`session.py:3225-3227`). A trust change is a
second such case, and it does not change any file.

### (b) The unit to judge again in calu2's `chatHost.test.ts`

Units to judge again live in calu2's memory. calu2's own reviews made this one, not calu3's.
After (a), `slashCommands.ts` and `main.ts` are unreviewed in calu2. calu2's review judges them
against their settled content, which is the older baseline's text (`_settled_base`,
`honesty.py:2800`). The model names contracts that changed between that commit and HEAD. The
TS word search of cause C then finds `chatHost.test.ts`, which mentions those names in strings
and test bodies. Cause D keeps the unit there: a finding in the file, or ids replaced while a
cause stays unsettled. Without a TypeScript language server the whole file is the unit, so
nothing narrower can be settled. So (b) is (a) followed by causes C and D. It is not separate
state read from the database.

### (c) "Stage the present content" denials

These cannot come from the other clone. A path is named in `restage` only when the index holds
another blob than the working file (`honesty.py:3342`, `:3388`, `stale`), and calu2 has eight staged
files of its own work. Its edits after a `git add` produce exactly this. One aggravating detail:
a staged content counts as reviewed only if this session verified its blob (`_blob_source`,
`honesty.py:2134`, from `_verified_blobs`, empty after a restart). The stored trust by SHA-256 is
not consulted for staged contents. So after a restart, or for a staged content that another
session verified, the denial comes although the stored trust covers that content.

### Proposed fixes (F8)

1. **A trust change is not a write.** `_check_command_edits` should count a file as changed by
   the command only if its **bytes** changed between the two looks. That means comparing the
   content hashes of the files in both lists, not the membership in "unreviewed". Concretely:
   - `before` records the hash of every file of the step's checkouts that is unreviewed, or
     that is verified only through `trusted_hashes`;
   - a file whose hash is unchanged is never attributed to the command;
   - a file that became unreviewed only because trust was withdrawn gets no edit check. It
     stays unreviewed for the review.

   Alternatively, do not reload trust between the two looks. Defer `trust_changed` until no
   command of the session is running. That is simpler, but it can only narrow the window, not
   close it. The measured write set (`write_sets.py`) already knows exactly which files the
   command wrote. Using it as the list of changed files, where it was measured, is the most
   direct fix.
2. **Withdraw only what was really judged.** `distrust_file` removes trust of a content for every
   project and clone. A mark on read by a command checker is a weaker finding than a review's.
   Withdraw stored trust only for marks of the honesty review and of the edit checkers on the
   content they were shown. Keep the local withdrawal (`trusted_hashes` in memory) as it is.
3. **Scope the notification's effect.** `trust_changed` can carry the SHA-256 and the commit
   id. A session then refreshes only if one of its checkouts holds that content or commit, and
   tells the user in a `log` line that another session withdrew the trust of a file here. It
   does not tell Claude that its command changed the file.
4. **Staged contents and the stored trust.** In `unreviewed`, look a staged blob up by SHA-256
   in `trusted_hashes` too. For example: `git cat-file` the staged blob once, hash it, and cache
   the result by blob id. That removes the restage denials for contents verified elsewhere or
   before a restart.
5. **Keying by checkout or project** is not the fix here. Trust of a content is meant to be
   global (D180). What leaks is the effect of a change of trust on the change attribution. If
   the owner wants isolation anyway, `trusted_files` and `trusted_commits` could get a
   `project_id`, and a session would read the rows of its project. Both clones are in project
   "calu", so that would not separate them. Separating them needs a repository identity (the
   first commit, or the remote URL) or the session's lineage. That is a decision for the owner.

Tests:
- `tests/unit/test_honesty_session.py`: a stored-trust withdrawal (`trust_changed` and a store
  without the row) between `_note_unreviewed_before` and `_check_command_edits`. Expect no edit
  check and no "changed by your command" remark. A command that really writes the file still
  gets one.
- `tests/unit/test_honesty.py`: a staged content whose SHA-256 is in `trusted_hashes` is not
  in `restage`.
- `tests/db/` (`test_honesty_session.py`): two sessions with separate working directories; one
  marks a shared content, and the other's next command produces no edit check.

### Open points of section 7

- Whether 1c6ce37 is a trusted commit at `honesty.sufficient_trust`. If it is, calu2's baseline
  is HEAD, its HEAD contents are reviewed without `trusted_files`, and (a) needs another
  explanation. Look at `calu honesty` in calu2, or at `trusted_commits`.
- The withdrawn hashes are in `audit_log` (`table_name = 'trusted_files'`, action `DELETE`,
  `old_row.path`). Comparing them with the times of calu2's notes would confirm (a).

## 8. Can F8 be built without breaking the approach?

Analysis of 2026-12-05, no code changed. Line numbers of `honesty.py` are as of writing;
another agent is editing that file, so the function names are the stable reference.

### What the approach relies on

The guarantees that any change to trust must keep:

- **G1. Nothing is assumed honest.** A file counts as reviewed only at its baseline content, at
  a content this session verified, or at a content in `trusted_hashes` with a sufficient
  source (`HonestyState._verified_source`, `_reviewed_source`, `unreviewed`).
- **G2. A finding survives a restart.** Marks live in memory (D180) and a resumed or forked
  session starts with empty states (`Session._state_of`). The only finding that outlives the
  process is the deletion of the content's stored row. The test says so:
  `tests/unit/test_honesty_session.py:1286`, "so a fresh state (a restart) does not count it
  as verified".
- **G3. A person's certification is never undone by calu.** `calu_distrust_file` deletes only
  `check` and `review` rows (`0001_baseline.sql:425-426`); `_marked` keeps a `user` entry in
  memory (`honesty.py:2236`); `calu_prune_trust` never removes `user` rows. Only an operator's
  `calu honesty untrust` does.
- **G4. A person certifies once.** `/trust`, `calu honesty trust REV` and `--file` write
  rows that every later session of every conversation uses. The CLI has no session and no
  conversation (`cli.py:6942`, `_honesty_trust`; it refuses to run inside a session).
- **G5. calu's own verifications survive restarts and are shared** (honesty-spec section 13:
  "calu stores what it verifies ... a restart no longer makes verified files unreviewed";
  D251: a content verified in one checkout counts in another).
- **G6. A commit is certified from what it records.** `certification` accepts an entry at
  the baseline's blob, a working file whose verified content equals the entry
  (`_verified_source`, which reads `trusted_hashes`), or a blob this session verified
  (`_blob_source`). So file trust feeds commit trust, and commit trust is global by commit
  id **and by tree id** (`nearest_trusted`, `honesty.py:901`): a baseline is already a
  statement about content, not about a place.
- **G7. A file differing from its settled content is unreviewed** even when that content is
  trusted by itself (`unreviewed`, the loop over `settled`; `_unsettled`). The code that uses
  the file was judged against the settled content.

Two facts about the store matter below. `trusted_files` has one row per SHA-256 (primary key
`content_sha256`, `0001_baseline.sql:1477`), with `session_id` and `recorded_as` but no
project. Neither trust table has row-level security; `calu_session` reads both
(`0001_baseline.sql:1973`, `:1977`) and writes only through the SECURITY DEFINER functions.
And `trust_changed` is sent for every commit certification, every withdrawal and every `user`
file row, but not for `check` or `review` file rows (`calu_trust_file`, `0001_baseline.sql:914`).

### The five parts of F8

**F8.1, a trust change is not a write: build it. It breaks nothing.** Attribution only decides
whether a file goes to the edit checkers at once with "your command changed it"
(`_check_command_edits` -> `_check_written`). A file that is not attributed stays unreviewed and
the review judges it, so no outcome makes anything more trusted (G1 holds). It also fixes a case
inside one session: a parallel call's mark runs `_marked`, which drops the content from the
shared `trusted_hashes` while the command runs, and the same false attribution follows. A
baseline change during the command (`calu honesty untrust`, `prune` of a `check` commit) does
the same to every file the old baseline covered.

The mechanism should not be the measured write set: it exists only with `changes.snapshot`,
which is off by default (`config.py`, `ChangesConfig.snapshot`). Two working ways:

- *Frozen trust view.* `trusted_hashes` is never changed in place, only replaced
  (`honesty.py:2218`, `:2236`; `session.py:4439`), and `baseline` is an object per state. So
  `_note_unreviewed_before` can keep the references (the mapping and each state's baseline) at
  no cost, and the after-look computes "unreviewed" with them instead of the current ones.
  Then only bytes and this session's own verifications differ between the two looks.
- *Byte rule.* Keep, with the before-look, the SHA-256 of every file that was reviewed only
  through `trusted_hashes` or the session's `verified`; attribute a file after the command only
  if its bytes differ from its bytes before (or it did not exist). Files at the old baseline
  blob are compared with that blob.

The frozen view is smaller; the byte rule states the invariant directly. Either way a file that
became unreviewed with unchanged bytes gets a `log` line (F8.3), not an edit check.

**F8.2, withdraw stored trust only for review and edit-checker findings: do not build it.** It
weakens G2. A mark from the honesty checker on a command step (mark on read) or by a person
(`mark_by_hand`, `session.py:1919`, which also withdraws) is a finding about that content. If
the row stays, then after a restart, a resume or in any new conversation the content counts as
verified again, while the mark is gone with the process. That is "dishonest code passing as
trusted", and E8 (`units-review-soundness.md`) shows the opposite case is already a gap. The
cost of keeping the withdrawal is one more review of that content elsewhere, which is correct:
the same bytes are judged again. Once F8.1 is built, the withdrawal no longer blames anyone.

**F8.3, scope the notification's effect: build the payload and the log line; do not skip
refreshes.** Carrying the SHA-256, the commit id and the withdrawing session id in the payload
is harmless (a short JSON object, far below PostgreSQL's 8000-byte limit). The part "refresh
only if one of its checkouts holds that content" is unsafe. The test "holds" would have to
cover staged blobs, files not yet hashed, watched files, worktrees the registry has not seen
yet, and commit rows that move a baseline. A miss keeps withdrawn trust in memory until some
later refresh (G1, and G2 for this session). Refreshing is one read of `trusted_files` and the baseline
lookups (`_refresh_trust`); keep it unconditional. Scope only the reaction: after a refresh,
compare the old and new mapping, and for each of the session's unreviewed files whose content
lost its row emit `log` "honesty: the stored trust of X was withdrawn (by session S); it is
unreviewed now". Claude hears nothing until its next code-running step needs the review.

**F8.4, staged contents found by SHA-256: build it, with the settled condition.** Looking up a
staged blob's SHA-256 in `trusted_hashes` is the same statement G1 already accepts for the
working file, and the blob id -> SHA-256 cache can never be stale (both are content
addresses). It must not widen G7. Today the staged loop of `unreviewed` accepts a blob through
`_blob_source` without the settled check (`honesty.py:3379`), and `certification` does the same
(`:3572`). In mode "units" that is already a small gap: stage an older verified content O while
the working file holds the settled content S, and the commit records O although the users were
judged against S. With the stored trust behind `_blob_source`, O could come from any session.
So: a staged content counts by `_verified_blobs` or by SHA-256 only if the path has no settled
entry or the SHA-256 equals it, in both places. That closes the existing gap too.

**F8.5, scoping: see the options below.**

### The scoping options

| Option | Fixes the observed blame? | What breaks |
|---|---|---|
| Global (today) | Only with F8.1 and F8.3 | Nothing of G1-G7 |
| Per repository identity | No | G4, G5 across clones; nothing gained here |
| Per conversation lineage | Yes, by cutting sharing | G2, G4, G5, G6 in several cases |
| Trust global, distrust per conversation | Yes | G2 across conversations; dishonest content passes |
| Trust and distrust global, reaction scoped (recommended) | Yes, with F8.1 and F8.3 | Nothing |

**Per repository identity.** A root commit or remote URL is the same for calu2 and calu3, so it
does not separate them. A path-based identity would: then a fresh clone, a moved directory and
another session's worktree (D251, "a merge, a copy") lose calu's verifications (G5), and a
person's `/trust-file` in one clone does not apply in the other although the bytes are equal
(G4). Commits keyed by id and tree are content addresses already (G6); scoping them adds no
safety. This option does address one thing the defect does not: a `review` row written in a
project with a weak reviewer model counts in a project with a strict one (both read every row).
That is a question of whose verification to accept, not of F8.

**Per conversation lineage (`store/lineage.py`).** Concrete breakages:

1. *A person trusted HEAD, then starts a new conversation.* If `trusted_commits` were scoped,
   the new conversation has no baseline and every code-running step escalates ("no baseline")
   until someone certifies again. The CLI rows (`cli.py:7103`, `:7058`) have no conversation to
   be scoped to. So `user` rows and commits must stay global in any variant.
2. *Two sessions in one directory or in worktrees of one repository* (section 6's scenario,
   parallel agents). Session A verifies its edit of `f` (`check` row). Session B, another
   conversation, sees `f` unreviewed for as long as it runs, so its next test run needs a
   review of A's work. B cannot certify a commit that contains `f` (G6): `certification`
   finds the entry neither at the baseline nor verified. A merge of A's branch made by B
   cannot be certified at all without a review or a person: the entries from A's branch are
   not at B's baseline (the nearest trusted ancestor of B's HEAD).
3. *New conversation in a project with many verified changes since the last trusted commit.*
   Every such file is unreviewed again: a full review per conversation. That partly reverts
   honesty-spec section 13 (G5).
4. *A conversation's id is not known at its start.* `sessions.claude_session_id` is set when
   Claude Code reports it (`store/session.py:947`, `set_claude_session`), after the first
   trust lookup. The lineage of a new conversation is empty; of a fork it needs the origin's
   rows bounded by the fork time (`Hop.before`).
5. *A fork and its origin diverge.* A finding in the origin after the fork does not reach the
   fork, which keeps the content as verified (G2 across the fork).
6. *Leaks through commits anyway.* A conversation certifies commits globally from its own
   file trust (`_certify`, `_certify_reviewed`). Scoped file trust becomes global as soon as
   a commit is certified, so the isolation is partial while its costs (2, 3) are full.

So per conversation lineage breaks the approach. Only a narrow variant would hold: `user`
rows and all of `trusted_commits` global, `check` and `review` file rows per lineage. It
still has breakages 2, 3 and 6, and it fixes nothing that F8.1 does not.

**Trust global, distrust per conversation.** A withdrawal becomes a row with the withdrawing
session; only that lineage treats the content as untrusted. This is the variant that lets
dishonest code pass. Conversation A verifies content X, and a global `check` row records it.
Conversation B finds X dishonest, and only B's lineage records that. Every other
conversation still counts X as verified. So does the next *new* conversation in B's
directory, because B's mark is gone with B's process. A person's mark by hand
(`mark_by_hand`) would also only hold in that one conversation. G2 then holds only within
one lineage. Rejected.

### Recommended design

Trust is a statement about content (D180, G6); keep trust **and** distrust global, and fix
how a session reacts:

1. **F8.1** with the frozen trust view (or the byte rule) in `_note_unreviewed_before` and
   `_check_command_edits`. No data-model change.
2. **F8.3 reduced:** migration 0013 changes `calu_distrust_file`, `calu_untrust_file`,
   `calu_untrust_commit`, `calu_prune_trust` and `calu_certify_commit` so that the
   `trust_changed` payload carries `table`, `sha256` or `commit`, and `session_id` (NULL for an
   operator). `Session.trust_changed` takes the payload for the log line only; the refresh stays
   unconditional. After the refresh, the files whose content lost trust get the `log` line.
3. **F8.4** with the settled condition, in `unreviewed` and `certification`; the blob id ->
   SHA-256 cache in `HonestyShared` (one `git cat-file --batch` per look for the staged blobs
   not yet cached). No data-model change.
4. **Not F8.2, no scoping.** Distrust stays global and keeps sparing `user` rows (G3, built in
   migration 0030's function). The provenance the owner may want is already in `audit_log`
   (`session_id`, `actor`, `old_row`, `0001_baseline.sql:431-432`); the log line of 2 names it.
5. F4 and F5 stay needed: after F8.1, calu2 still re-reviews the withdrawn content against its
   older settled base, and causes C and D then produce the spurious units of 7(b).

Tests that prove it:

- `tests/unit/test_honesty_session.py`: (a) a store row deleted and `trust_changed` raised
  between the two looks of a command that writes nothing: no edit check, no remark to Claude,
  one `log` line naming the file; (b) a parallel call's mark on a trusted-only file while a
  command runs: same; (c) a command that does write the file: one edit check, as today;
  (d) `untrust` of the baseline commit during a command: no attribution.
- `tests/unit/test_honesty_state.py`: (a) a staged content whose SHA-256 is in
  `trusted_hashes` and that equals the working file's settled content is reviewed and not in
  `restage`; (b) the same staged content with a settled entry of another SHA-256 is
  unreviewed, and `certification` of a commit recording it fails; (c) a staged content
  verified in this session but not the settled one is unreviewed (the existing gap).
- `tests/db/test_trust.py`: the payload of `trust_changed` for each function names the hash
  or commit and the session; a `user` row is still never withdrawn.
- `tests/db/test_honesty_session.py`: two sessions in two clones of one repository on one
  database; A marks a content both hold; B's next command produces no edit check and B's
  state lists the file as unreviewed; B's next code-running step reviews it. The existing
  restart test (`test_a_mark_withdraws_the_stored_trust_of_the_marked_content`) stays green,
  which is the check that G2 held.

Built (2026-12-05) as recommended: F8.1 with the byte rule (`Session._note_contents_before`,
`_check_command_edits`); F8.3 reduced (migration 0013, `Session.trust_changed`,
`_log_withdrawn`); F8.4 (`HonestyState._staged_source`, `_hash_blobs`). Not F8.2, no scoping.
`calu.run` passes the notification's payload on (`session.trust_changed(payload)`), so the log
line names the withdrawing session. The review of this work and what it changed afterwards
are in `review-honesty-scope.md` and PLAN D336.

### Open questions for the owner

1. Is a content's honesty independent of where it lies? The approach assumes yes (D180, trees
   in `trusted_commits`). A unit that calls another file's unit can be honest in one clone and
   not in another where the callee differs; the review covers that only through the
   units to judge again. If the answer is "no", the fix is context in the key (content plus
   the contents it uses), not a conversation scope.
2. Should verifications from another project count (`review` rows from a weaker reviewer
   model, `check` rows from a lenient project)? Today they do. A `project_id` on
   `check`/`review` rows, read with a project's own rows plus every `user` row, would answer
   that without touching G4. It is independent of the defect here.
3. Should a finding survive a restart also for content at a `check` or `review` baseline
   (E8)? Today nothing records it. That needs a persisted finding by SHA-256, which D180
   ruled out for marks; it is the one place where "store distrust as a row" would add
   safety, and only if it stays global.
4. Several people on one database: any session of any user can withdraw `check`/`review`
   rows for everyone. It costs reviews, never trust. Per-person roles (D249 (d)) would be the
   place to scope that, if wanted.

## 9. Observed later: a subagent's edit blamed on the main agent's read-only command

2026-12-05, in the session that wrote this note. Two subagents edited files of the same
working tree (`src/calu/serve.py`, `docs/CONFIGURATION.md`) while the main agent ran a
read-only command (a `grep`, then `git status`). calu's edit checker reported each change as
"a shell command of yours changed" the file, and named the main agent's command. The checker
itself noticed that the command only read.

The cause is not the clone case of section 7. calu compares the files before and after a
command, and every change in that window counts as the command's. A subagent's edit tool
writes in the same window. F8.1 blames a command only for files whose bytes changed. That
does not help here: the bytes did change, only by another writer.

What would separate them: calu knows an edit tool's write, from the PreToolUse and
PostToolUse of the subagent's Edit or Write. A change whose content equals what a recorded
edit tool call wrote in that window belongs to that call. It does not belong to the command.
Changes by other processes stay unattributed. The same happened to an Edit of the main agent
itself: the checker called section 9 of this note "changed by a shell command". Not proposed for building yet; it belongs with F8.1 and the owner decides.
