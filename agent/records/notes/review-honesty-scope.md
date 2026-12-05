# Review: honesty scope (F1, F2, F3, F6, F8.1, F8.3, F8.4) and one session per directory

2026-12-05. Reviewer model: Claude Opus 5.5 (`claude-opus-5-5`). An intermediate version of
this note went to the coordinator earlier the same day; this one replaces it.

What was reviewed: the uncommitted state of `feature/session-settings-and-honesty-scope`
(`git diff HEAD`, the migration `0013_trust_changed_payload.sql`, the tests
`tests/unit/test_honesty_scope.py` and `tests/unit/test_serve_one_per_directory.py`). Also
the user documentation as the coordinator updated it that day: `CODE_HONESTY_EXPLAINER.md`
and `DOCUMENTATION.md`. Line numbers are those of the working tree at the time of writing.

How findings were checked: repro tests in `/tmp`, run against the changed code and against a
`git archive` copy of HEAD's `src` placed on the path before the editable install. No file of
the repository was changed for them, and no database was used. The repro files are deleted.

## Blockers

### B1. A checker's mark on a file of an unused worktree is dropped, and so is the trust withdrawal

Where: `src/calu/session.py:5148-5151` (`_record_result`, `FOREIGN_MARK`).

A mark whose file lies in a worktree outside the honesty scope is ignored with a log line.
`_marked` does not run for it, so the stored trust of the marked content is not withdrawn.

Repro: worktree `old` exists and its HEAD is trusted. The content of `old/src/extra.py` also
has a stored `check` row. A checker of this session marks that file, as `_mark_at_once` does
for an honesty checker on the command route (mark on read). Then the agent runs `make test`
with `cwd` in `old`.

| | HEAD | change |
|---|---|---|
| mark | recorded in `old`'s state | ignored, log line |
| stored row of the content | withdrawn | kept |
| `make test` in `old` | DENY (open mark) | PASS, the reviewer never sees the file |

The finding is lost in this process and in every later one, because the row stays. This is
the weakening of G2 that section 8 of `honesty-worktree-misattribution.md` rejected as F8.2.
Here it applies to every finding on a file of an unused worktree. The owner's setup has mark
on read (section 7 of that note). The explainer's "Mark recorded, Claude is told" does not
hold for such a file.

Fix: a mark from a checker of this session's own step means the step touched that file. Put
the worktree into the scope for such marks (`_state_for_path`). The owner's complaint was the
background review of untouched worktrees, which F1 stops anyway. If marks must stay outside
the scope, still withdraw the stored trust of the content, and keep the mark pending for that
root until the worktree enters the scope.

### B2. An ignored file written into an unused worktree is no longer watched

Where: `src/calu/session.py:4484-4497`. `_watch_all` now uses `_known_state`. It is called by
`_ignored_at_gate` (`:4470`) and `_watch_named`.

Repro: worktree `old` (HEAD trusted) holds an ignored file `build/gen.py` from an earlier
build. From the main checkout the agent runs `printf ... > .claude/worktrees/old/build/gen.py`.
Then it runs `make test` with `cwd` in `old`.

| | HEAD | change |
|---|---|---|
| `gen.py` watched in `old`'s state | yes | no state, nothing watched |
| `make test` in `old` | the review judges `gen.py`; DENY with the finding | PASS, `gen.py` is ignored and not unreviewed |

This reopens the case of `agent/records/notes/cases/honesty-mark-on-read-ignored-file.md`
and change-review-design section 9: code written into an ignored file must count as
unreviewed until it is judged.

Fix: a file that a step of the session writes brings its worktree into the scope. Writing
there is working there. In `_watch_all`, use `_state_for_path` for written files.
Alternatively, keep pending watches per root and apply them in `_state_of`.

## Should fix

### S1. An auto-resume can stop the session a person just started

Where: `src/calu/serve.py:906-907` and `src/calu/session.py:6447-6458`, `:8106`.

- `_supersede` returns at once for a session that is "stopped" or "failed". It does not call
  `stop()`, so the old session's `_stops` stays as it was.
- `_run`'s `finally` sets the final state first. Then it ends the row, closes the traces and
  discards the write sets. Only then does it spawn `_resume_after_end`.

Scenario: session A's Claude Code ends by itself. While A is already "stopped" and its
auto-resume has not run yet, a person starts B in the same directory. `_supersede(A, B)`
returns. Then A's auto-resume starts A. A's "starting" gets the newest start number, and
`_starting` stops B.

Repro (the serve unit harness, with A's `_resume_after_end` held on an event to fix the
order): B ends "stopped" and A "idle". The docs say "calu never resumes a stopped session by
itself".

Fix: call `old.session.stop()` for a stopped or failed occupant too. It then only increments
`_stops`, which cancels a pending auto-resume. Alternatively, mark the occupant as superseded
and let `_resume_after_end` check that.

### S2. `_creating` entries can outlive their call, and the scope then takes every new worktree

Where: `src/calu/session.py:1273` (a session-level dict), `:7305` (added in `_enter_scope`),
`:4930` (removed only in `_apply_honesty`), `:7225-7226` (`_refresh_checkouts` adopts while
any entry exists).

- A call whose check began but which never gets a tool result leaves its entry. Examples: the
  session is stopped during the check, the runner dies, the hook is cancelled.
- Nothing clears `_creating` at `start` or `stop`, and it has no bound.
- From then on, every `_refresh_checkouts` adopts every new worktree. That happens before
  every step and in every later run of the same session object. It includes worktrees that
  other sessions' subagents create, which brings back the defect of section 1 of the note.
- Even without a leak, a worktree subagent's `Agent` call stays open for the subagent's whole
  run. Every worktree any session creates meanwhile is adopted. The code says so; the user
  documentation does not.

Fix: clear `_creating` in `start` and `stop`, or keep it in `RunState`. Bound it. Where the
call names the worktree (`EnterWorktree` name, `git worktree add <path>`), adopt only that
one.

### S3. F1 misses some writes and schedules reviews for calls that wrote nothing

Where: `src/calu/session.py:4934`, `:4976-5002` (`_written_roots`), `:7290-7301`
(`_enter_scope`), `src/calu/honesty.py:3583-3621` (`contents()`).

- **A failed call schedules no review, even when it wrote.** Claude Code reports a non-zero
  exit as an error result, and the PostToolUse hook does not run then. So
  `review_write_set` and `_check_command_edits` are skipped as well. `sed -i ... && pytest`
  with a failing test is a common shape. At HEAD, the next successful call of any kind
  reviewed every checkout. Now the write waits for a later write in that checkout, or for the
  gate. The docstring of `_apply_honesty` counts "a failed call" among calls that "wrote to
  no checkout", which is wrong. The fake runner's `fails` writes nothing, so no test can show
  this.
- **A write outside the command's own checkouts schedules no review there.** The command's
  own checkouts are its `cwd` and its `cd` targets. Examples: `sed -i ... ../wt/x.py`, or a
  script that writes elsewhere. At HEAD the all-checkout review covered such writes.
- **Some tools always schedule a review.** Tools outside `READ_ONLY_TOOLS`, `EDIT_TOOLS` and
  `SHELL_TOOLS` get their own checkouts as write scope: `WebSearch`, `WebFetch`,
  `AskUserQuestion`, MCP tools, `ExitWorktree`. The docs say "a call that wrote nothing,
  such as a search, starts none".
- **calu's own output counts as a write.** `HonestyState.contents()` does not leave out
  `excluded`. With traces on, the trace file below the project changes during every command.
  Traces are committed by default (DOCUMENTATION.md:4276). Unless the project ignores them,
  every shell command, `ls` included, schedules a review.

None of these lets unreviewed code pass the gate, which reviews the step's checkouts itself.
They break F1's own rule and the user documentation.

Fix: compare contents also for a failed shell call; `_contents_before` still holds them.
Leave `excluded` and `left_out` files out of `contents()`. Treat `WebSearch` and `WebFetch`
as calls that write nothing. Name the remaining gaps in the documentation, or add the
checkouts of the paths a command writes (`written_paths`) to its write scope.

### S4. Claims in the documentation that the code does not hold

DOCUMENTATION.md:

- `:3162` "After a restart or a resume, the session starts again from the main checkout."
  Only a new session object does that: `calu run --resume`, or a resume request through
  `calu serve` (the editor's D280 resume). These reuse the `Session` object and keep its
  scope, marks, verified contents and settled entries: `/start` in a client of a stopped
  session, the D282 auto-resume, and the resume after an escalation timeout. `_states` is
  created only in `__init__` (`session.py:1266`).
- `:3184` "`/honesty-review` judges every checkout of the session's state." A worktree outside
  the project directory is not judged (`_review_plan`). Only a person's certification
  verifies its files.
- `:3183-3184` "a call that wrote nothing, such as a search, starts none": see S3.
- `:3186` "A shell command is held responsible only for files whose content it changed." The
  command is blamed for every file of its checkouts whose bytes changed while it ran: a
  subagent's edit, the user's save, another process. `_check_command_edits` says so itself
  ("That change counts as the command's"), and so does section 9 of the note.
- `:3188` "the session's log names the session that withdrew it". It does not after an
  operator's `calu honesty untrust <path>` that removes several rows, nor after `prune`. The
  payload has no hash then, and the line says the session is not known. Nor after a missed
  notification (a reconnect). It may also name the wrong session (N1).
- `:3405-3407` (serve) "calu never resumes a stopped session by itself": see S1.

CODE_HONESTY_EXPLAINER.md:

- `:107-108` "Only files whose content the command changed count as its change": as `:3186`
  above.
- `:107` "calu checks such a change right after the command". Not after a failing command,
  not for files outside its checkouts, and at most 8 files. The first two were partly covered
  at HEAD by the all-checkout background review.
- `:168-169` "A search or another call that only reads starts no review": see S3.
- `:171-172` "When another session finds that content dishonest, it is unverified for every
  session again." Not for a session that verified the content itself: `_verified_source`
  keeps its own `verified` record after the refresh. Not for a `user` row either, because
  only `check` and `review` rows are withdrawn. The behaviour predates the change; the
  sentence is new.
- `:172` "Your session then reviews it". A withdrawal schedules nothing, because nothing was
  written. The file is reviewed before a code run or commit in its checkout, after a later
  write there, or on request.
- `:173-174` "its log names the session that found it": as `:3188` above.
- The new "One session per folder" bullet ends "so two agents never answer for the same code
  at once". That is not so. Subagents of one session share its folder. Sessions of
  `calu run` and of other servers are not stopped, nor are sessions in a subfolder or in a
  worktree of the same repository.

DOCUMENTATION.md:3161 "Any other worktree is not reviewed and not marked" describes the code,
but see B1 and B2. While a worktree-creating call is open, worktrees that others create are
adopted as well (S2).

### S5. Cost of the content hashes, after every shell command and after every withdrawal

Where: `src/calu/session.py:2972-2974` (before the check), `:4994-5000` and `:5004-5025`
(after the command, in the PostToolUse hook, under `_honesty_lock`), `:4643-4647` and
`:4649-4699` (`_log_withdrawn`).

`contents()` runs `git ls-files` twice. Then it `lstat`s and opens each file:
`holds_no_text` reads the file's head even when its hash is cached. Measured on this
repository: 0.2 to 0.4 s for 1117 files, about 0.2 ms per file. That is about 10 s per pass
at 50,000 files.

- HEAD did one comparable pass before a command. The change adds one after it, and Claude
  waits for that one.
- `_log_withdrawn` hashes the whole scope whenever a row of `trusted_files` was deleted since
  the last read. `trusted_hashes` holds the whole table. So every withdrawal by any session of
  any project triggers it. It runs under `_honesty_lock`, so gate decisions wait.

Fix: in `contents()`, skip `holds_no_text` for a file whose stat matches the `_hashed`
cache. In `_log_withdrawn`, first intersect `lost` with the hashes the states know already
(`_hashed`, `verified`, `settled`), and hash nothing new.

### S6. Creating a state concurrently can make the trust refresh raise

Where: `src/calu/session.py:4612` and `:4617-4622`. Both are dict comprehensions over
`self._states` with an `await` in each step.

`_enter_scope` (`:7290`, in a worker thread) and `_adopt_created` (on the event loop) now
insert states without `_honesty_lock`. An insert while `_refresh_trust` waits raises
"dictionary changed size during iteration". `honesty_snapshot` then raises, and in "enforce"
the gate escalates the step to a person. The race existed at HEAD through `_ignored_at_gate`.
Now the first step in every new worktree inserts a state.

Fix: iterate over `list(self._states.items())` there, or create states under the lock.

### S7. `_supersede` shields a stop that has no time limit

Where: `src/calu/serve.py:901-930`.

`Session.stop()` waits for `run_done` without a limit. A runner that does not end blocks the
new session's start, which waits inside its own "starting" event. Because the scope is
shielded, it also blocks the server's shutdown.

Fix: bound the stop inside the shield (`move_on_after`), log it, and go on.

### S8. The records do not reflect the change

- D251 in `agent/records/PLAN.md:177` and `notes/plan-archive.md:168` still says there is
  one honesty state for every checkout. F2 changes that with the owner's approval, and no
  row records it.
- Section 8's "Built" paragraph of `honesty-worktree-misattribution.md` says `calu.run`
  still drops the payload. `run.py:1339` passes it on now.
- F2's "Tests:" paragraph names `tests/unit/test_worktrees.py`, which this change does not
  touch. The tests are in `tests/unit/test_honesty_scope.py`.

## Nits

- **N1.** `Session.trust_changed` (`session.py:4306-4331`) records hash -> session for every
  payload that has a hash. `calu_trust_file` with the method `user` sends the same shape for
  an addition. So after a person certifies a content in session S, a later removal by path is
  logged as "withdrawn (by session S)". The payload has no action key. Fix: add `action`
  ("add" or "remove") in 0013, and record removals only.
- **N2.** `Bridge._directory_taken` (`ide/bridge.py:848`, `:869-903`) counts every running
  session of this host and user in the directory, including `calu run` sessions and sessions
  of other servers. A resume through this server would not stop those. Yet the error says
  "because that would stop the other session". The behaviour may be what is wanted. The
  message and the docstring ("Say whether a resume ... would stop a session") should say what
  is checked.
- **N3.** Migration 0013 revokes `calu_trust_notice` from PUBLIC. The baseline's
  `ALTER DEFAULT PRIVILEGES ... GRANT ALL ON FUNCTIONS TO calu_admin` still grants it to the
  user login. That is harmless, because `pg_notify` is public anyway. But the REVOKE suggests
  a private helper, which it is not.
- **N4.** `_written_roots` (`session.py:4990`) calls `checkouts.of` for every written path on
  the event loop. That resolves paths and may run `git worktree list`. Elsewhere `of` runs in
  a worker thread.
- **N5.** `HonestyState._staged_source` (`honesty.py:2287`) does not hash a blob found in
  `_verified_blobs`. If that blob's source is below `sufficient_trust`, a sufficient stored
  row for the same content is never consulted, and a spurious restage denial follows.
- **N6.** The docstrings of `_used_checkouts` and `_state_of` say a worktree that a person
  named for a trust is in the scope. `/trust <worktree> <rev>` (`Session.trust`, commit
  branch) certifies the commit without creating a state. `/trust-file` and `honesty.mark` do
  create one.
- **N7.** Test gaps. No test covers the stored row after a dropped mark (B1), a watched file
  in a worktree outside the scope (B2), the clean-up of `_creating` (S2), the auto-resume
  race (S1), or a stop that hangs (S7). The fake runner cannot express a failed command that
  wrote (S3).

## Does the change invalidate the method of honesty-dependencies-design.md?

No. Two of the method's inputs are weakened (B1, B2), and there are two timing caveats and one
reach caveat.

The method: `verdict(u) = judge(text(u), contracts of refs(u))`. A contract change makes the
units that reference it stale. Under `enforce`, the review judges unreviewed files and stale
units before a step that runs code or commits.

- **F2 fits the method.** Units to judge again are recorded only in the changed unit's own
  checkout (`session.py:10512-10519`). Every worktree holds its own copy of every file, and
  an import from another checkout is a checker rule. So no `refs(u)` edge crosses a
  checkout, and leaving unused checkouts out cuts no edge.
- **F1 only changes when the background review runs.** The method's enforcement point is the
  gate's review. That review still covers the step's checkouts and follows contracts there:
  `_follow_command_changes` in "edits", `_follow_unit_contracts` in "units".
- **Timing caveat 1.** Writes that F1 does not see (S3) have their contracts followed at the
  next gate review in their checkout. That is what the method specifies under `enforce`.
  Under `track`, and for steps other than commits under `enforce-commit`, they now wait for a
  later trigger.
- **Timing caveat 2.** Open marks are now judged again only when a review runs. The marks
  denial tells Claude to write `#do-honesty-review` after a change elsewhere settled a mark,
  so this path stays open, but it is used more often.
- **B1 and B2 break inputs the method relies on.** A mark is part of the state the method
  carries; B1 loses it. A changed `text(u)` in an ignored file must count as unreviewed; B2
  stops tracking it. Both apply only to worktrees outside the scope.
- **Reach caveat: F8.4 extends content trust that ignores `refs(u)`.**
  - A stored row says that a content was judged honest somewhere. It says nothing about the
    contracts of the units that content calls in this checkout (open question 1 in section 8
    of the note).
  - Contract changes are followed only for files a review plans ("units") or for unreviewed
    files (`_follow_command_changes`, "edits"). A content counted as reviewed by its stored
    row is neither, so its contract changes are never followed.
  - At HEAD that held for the working file. F8.4 extends it to the index. The settled
    condition protects only files a review has planned.
  - Scratch test: README staged at a content that only the stored trust knows, with the
    working file back at the baseline's content. HEAD reports README unreviewed, asks to
    stage it again, and does not certify the commit. The change reports nothing unreviewed
    and certifies the commit, which can then become a baseline. The units that use README
    were judged against the baseline's contract.
  - This is no new class of gap: at HEAD a command could write the same content into the
    working file. It now needs no change of the working file.
  - A stricter rule would accept a staged content by SHA-256 only with a settled entry equal
    to it. That takes back part of what F8.4 was for (no restage denial after a restart),
    so the choice is the owner's.
- **F8.1 and F8.3** change who is blamed and add a log line. The refresh stays
  unconditional, so the method's inputs do not change.

## Checked and found sound

- `ChangeQueue`: each review takes the scope noted before it began, notes during a review go
  to the next one, and `drop` clears the scope.
- F8.1, the byte rule in `_check_command_edits`. The keys of `contents()` and
  `_unreviewed_now` agree. A trust change with unchanged bytes is not blamed.
- F8.4, `_staged_source` with the settled condition in `unreviewed` and `certification`. The
  working-file branch of `certification` now also requires the settled content, which closes
  the gap section 8 names. The `git cat-file --batch` parser handles `missing`.
- F3: every path matcher goes through `HonestyState.own_path` or `StepGate._own_path` (grep
  of `file_reason`, `generated.reason`, `excluded_files.reason`). Worktrees outside the
  project resolve the same way in the state and in the gate.
- F6: `_per_checkout` and `HonestySnapshot.checkout_of`, also for absolute labels.
- Units to judge again cannot pull a foreign worktree into the scope: `_judge_dependents`
  keeps them in the changed unit's checkout.
- `_judged_at_gate` matches the explainer ("An edit the honesty checker passes needs no
  later review"). Contracts that the checker names for other languages go into
  `pending.contracts`, so such an edit still gets its review.
- The checkout a commit is certified in is the step's first checkout, which `_enter_scope`
  put into the scope.
- Migration 0013, diffed against 0001 function by function: only the notification lines
  changed, and the collection of hashes in `calu_untrust_file`. Each keeps
  `SECURITY DEFINER`, `SET search_path`, its owner and its grants (`CREATE OR REPLACE`).
  Migrations run as the database owner, the owner of the replaced functions, so the new
  helper has the same owner. The payload stays far below 8000 bytes. Only
  `Session.trust_changed` reads it. The notifier hands it a dict or `{}` and catches handler
  errors.
- Serve start numbering: two starts at once stop only the earlier one. A start while another
  session is starting waits for it, at most 120 s.
- The bridge and the editor: an automatic reattach sends `automatic: true`. "Restart it" and
  choosing a session do not.
- The per-conversation settings paragraph (DOCUMENTATION.md, after "Certifying by hand"):
  the four keys, the audit entry, and the full-screen client storing `honesty.mode` match
  `calu.conversation_settings` and `tui/adminaccess.py`.
- Test runs on the change:
  - the unit layer: 3622 passed, 4 xfailed;
  - the extension's vitest suite: 559 passed, including `test/unit/pane.test.ts:79`, which
    checks that `pane.js` is the build of its sources;
  - `tsc --noEmit` of the extension: no errors.

## Not checked

- The database layer. It was run once, before the owner asked to leave it alone, at the same
  time as the owner's own run. Its failures were login and role errors of the shared database
  and were not judged. It was not run again. The changed database tests were read.
- The live cases AO1 to AO12 of `test-plan.md` (all "not run").
- `Session.stop` during an open escalation or a running turn when `_supersede` triggers it
  in a real `calu serve`. Only the code and the unit harness were read.
