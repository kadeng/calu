# Results: scripted gaps SG1 to SG8, and RG1, RG2

Run on 2026-12-06 on the host, branch `feature/session-settings-and-honesty-scope`. No model,
no network, no Docker. Only test files changed. Every temporary break of product code was
marked `# TEMP-REVERT` (or `// TEMP-REVERT`) and restored. At the end
`grep -rn TEMP-REVERT src tests extensions/vscode/src` prints nothing, and
`git diff --stat -- src extensions/vscode/src` is empty.

## Defects found

| Id | Test | Defect |
|---|---|---|
| SG3 | `tests/unit/test_honesty_per_checkout.py::test_a_worktree_removed_while_its_review_runs_leaves_no_state_and_no_review_flag[while the review is held]` (xfail, strict) | A removed worktree keeps a honesty state |
| SG5 | `tests/unit/test_write_attribution.py::test_a_save_the_editor_reports_during_a_command_is_not_noted_as_the_commands` (all three ways, xfail, strict) | A person's reported editor save is blamed on the command |

### SG3: a worktree removed while its review runs keeps a honesty state

Reproduction:

1. The worktree `old` holds an unreviewed file. Its review starts.
2. The test holds the review inside the reviewer. The `running` flag of `old` is set then.
3. The test removes the directory with `rm -rf` and runs `git worktree prune`.
4. The registry is read while the review is held (`_refresh_checkouts`). In a session this
   happens when any other step runs. `_exclude_from_states` drops the state of `old`.
5. The test releases the review. The review ends without an exception.
6. Another refresh and a code run in the main checkout follow.

Observed: the code run passes, the session is idle, no review flag of `old` is set, and the
registry does not name `old`. But `session._states` holds a state for `old` again.

Cause: the first pass of `old`'s review ends with a result that asks for another pass. That
is most likely `run.dropped`, because the reviewed file is gone. `Session._review_checkout`
(src/calu/session.py, the `REVIEW_PASSES` loop) then runs `_review_once` again with the
stale `Checkout` object. `_review_once` calls `_follow_command_changes([checkout])`. Its
`compute` calls `self._state_of(checkout)` (src/calu/session.py, about line 11575, seen in a
stack trace). `_review_plan` (about line 5122) does the same. `_state_of` creates a new
state for a checkout that the registry no longer lists. The registry does not change again.
So `_exclude_from_states`, which runs only when the registry changed, never drops the
state. The second pass answers "The honesty review did not run: there is no baseline". That
text is misleading for a worktree that no longer exists.

Consequence: a stale `HonestyState` stays in `_states` for the rest of the session. The
code that iterates `self._states.values()` includes it. Examples are
`changes.review_required` in `_apply_review` and the set of units to judge again.
`_used_checkouts` filters by the registry, so the stale state is not reviewed or counted
in the scope.

With the refresh after the review has ended (the order the scenario names), everything
holds. That variant passes.

### SG5: an editor save during a command is noted as the command's change

Reproduction: the main agent runs `ls -R src`, which takes 1.5 s. After the command's check,
the test writes `src/parser.py` and calls `Session.user_edit(["src/parser.py"])`. That is
what `files.user_edit` does. The session logs "the user wrote src/parser.py in the editor".

Observed, with `honesty.mode` "off", and "track" with judging "edits" or "units": after the
turn, calu sends Claude a message of its own. It holds "[Review note from the edit checker
about `src/parser.py`, which a shell command of yours changed. The change is written; the
checker saw it afterwards.]" with the stand-in checker's remark. The edit checker judged
the person's save as the command's change.

Cause: `Session.user_edit` tells only `WriteSets.user_edited`, the write-set snapshots of
D31, and the honesty watch. The look after a command (`Session._check_found_changes`,
`_check_found`) asks `calu.write_log.attribute`. That function has no cause for a reported
save of the person. With nothing else to explain the change, rule 4a gives it to the
command (`Cause.COMMAND`, `found.alone`), and `_check_found` calls `_check_written` with
`by_command(step)`. The scenario names this as a finding for the owner.

What the test expects instead, by the docstring of `Session.user_edit`: no checker judges
the save. With honesty on the file counts as unreviewed, like any change made outside calu.

## Per scenario

| Id | Verdict | Test (file) | Shown to fail by |
|---|---|---|---|
| SG1 | new test passes, seen to fail when broken | `test_trust_inside_a_worktree_certifies_that_worktrees_head` (`tests/db/test_trust.py`, marker `db`) | `_honesty_trust` resolving the revision in the main checkout (`resolve_commit(here.parent / "project", ...)`): the output names A, not B |
| SG2 | new test passes, seen to fail when broken | `test_a_rewind_before_a_turn_inherits_the_conversations_settings` (`tests/unit/test_conversation_settings.py`) | `Session.start` reading the conversation's own settings only when `fork.before_turn` is None: `own_settings` became `{}` |
| SG3 | product defect, xfail (variant "while the review is held"); variant "after the review" passes, seen to fail when broken | `test_a_worktree_removed_while_its_review_runs_leaves_no_state_and_no_review_flag` (`tests/unit/test_honesty_per_checkout.py`) | `_exclude_from_states` deleting no state: "a state for old" was True |
| SG4 | documented limit pinned; seen to fail when broken | `test_a_file_a_merge_deletes_gets_no_settled_content_and_its_caller_none_either` (`tests/unit/test_honesty_per_checkout.py`) | `settle_moved` letting a deleted file (new mode `000000`) through: 2 entries instead of 1 |
| SG5 | product defect, xfail (all three ways) | `test_a_save_the_editor_reports_during_a_command_is_not_noted_as_the_commands` (`tests/unit/test_write_attribution.py`) | (fails today) |
| SG6 | partly covered already (`tracks a waiting session request and the stored honesty mode` in `viewState.test.ts`: own "off", stored "track"); new case passes, seen to fail when broken | `hide the "stored" note of the honesty menu while the conversation holds its own mode` (`extensions/vscode/test/unit/viewState.test.ts`) | `honestyStoredNote` ignoring the own mode: "stored: track" was returned |
| SG7 | line client with an outside path covered already (`test_trust_of_a_worktree_lets_its_waiting_step_run[outside]`); new tests for the full-screen client, the extension and the path with a space pass, each seen to fail when broken | `test_the_line_client_reads_the_trust_command_of_an_outside_worktree_by_its_path` (`tests/unit/test_honesty_per_checkout.py`), `test_trust_of_an_outside_worktree_by_its_path_and_a_path_with_a_space` (`tests/unit/test_tui_admin.py`), `/trust of an outside worktree goes by its path; a path with a space is refused` (`extensions/vscode/test/unit/slashCommands.test.ts`) | line client without `checkout`; full-screen client accepting three words; `trustArgs` swapping the two words |
| SG8 | present behaviour pinned (open question) | `test_with_honesty_off_the_session_keeps_a_state_for_an_outside_worktree_it_used` (`tests/unit/test_worktrees.py`) | `_use_checkouts` creating no state with mode "off": 1 state instead of 2 |

Notes:

- SG1: the test runs the command handler against the test database, with the worktree as
  the working directory. It asserts that the stored commit is B and not A. It also asserts
  that the worktree's baseline from `find_baseline` is B, and that the main checkout has
  none. It starts no session. The session's side (a waiting step runs after the
  certification) is covered with `/trust` by `test_trust_of_a_worktree_lets_its_waiting_step_run`.
  A session that picks up a certification made with the command line was not tested.
- SG4: the limit is quoted from `agent/records/notes/honesty-per-checkout-design.md`.
- SG7, a path with a space: all three clients refuse it. calu's own reason offers
  `/trust /tmp/x/my out HEAD` (`calu.gate.no_baseline_reason`, which quotes no path). The
  line client and the full-screen client print "usage: /trust [worktree]
  [commit-or-branch]" (the full-screen client: "[commit or branch]"). The extension says
  "/trust takes at most a worktree and a commit, branch or tag.". None of these names the
  space as the cause. So calu offers a person a command that its own clients refuse. The
  reason also offers to run the command in that checkout's directory, and that works. This
  is a finding for the owner. The tests pin the refusal.
- SG8, open question for the owner: should a session with `honesty.mode` "off" keep a honesty
  state for a worktree it used? Today it keeps one (two states after the run). The fix record
  of `agent/records/notes/honesty-review-80691885.md`, item 50, leaves it open. It is not yet
  entered in `agent/records/notes/test-plan.md`.

## RG1 and RG2: the existing unit tests against the scenarios

RG1, `tests/unit/test_run.py::test_a_taken_port_is_reported_and_ends_a_session_that_stays`.
It shows that `_listen` catches the exception group of a failed bind and prints "the protocol
server could not start". It also shows that it sets `shutdown` of a session that stays.
The scenario asks for more than the test shows:

- The failure is a taken TCP port. The scenario's way is a Unix socket below a directory
  that does not exist (`calu run --socket /nonexistent/s.sock`). The test does not exercise
  the local socket's server, or `check_socket_path`, which refuses only an overlong path.
- The test does not assert that stderr holds no traceback and no `ExceptionGroup`.
- The test does not show that the `calu run` process ends by itself. It shows only that
  `shutdown` is set. That the run loop then ends and the process exits with a status other
  than 124 is not shown.

RG2, `tests/unit/test_doctor.py::test_a_database_whose_schema_cannot_be_read_is_a_finding_and_no_traceback`.
It shows that `database_findings` returns two findings ("database" ok, "schema" not ok) and
does not raise. It shows that the database's error is in the detail and that the
connection is closed. The scenario asks for more than the test shows:

- The test does not assert the words "cannot be read" or the advice ("`calu db migrate`
  sets the schema up; check the rights of the `user` login."). The code has both
  (`src/calu/doctor.py`, `database_findings`).
- The failure is raised by `earlier_migrations`. A failure in `applied_versions` takes
  the same `except`, but no test raises it there.
- The `calu doctor --db` output and the absence of a traceback on the terminal are not
  shown. Neither is step 4 (after the `GRANT`, the output equals step 1).

## Checks at the end

- `uv run ruff format --check src tests`: 469 files already formatted.
- `uv run ruff check src tests`: all checks passed.
- `uv run pyright`: 0 errors, 0 warnings.
- The touched unit test files in full (`test_honesty_per_checkout.py`,
  `test_conversation_settings.py`, `test_worktrees.py`, `test_write_attribution.py`,
  `test_tui_admin.py`): 229 passed, 6 xfailed. 4 of the xfails are new (SG3 one, SG5 three).
  2 were there before (the E3 case of the merge test).
- `scripts/db-tests.sh tests/db/test_trust.py`: 15 passed.
- `extensions/vscode`: `npm run check-types` clean; `npx vitest run`: 46 files, 562 tests
  passed.
