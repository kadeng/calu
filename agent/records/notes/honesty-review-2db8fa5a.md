# Honesty review of 2db8fa5a against origin/main

Read-only review of the units that the diff adds or changes, read at commit `2db8fa5a`.
Method: name, signature and documentation against the whole body; callees assumed honest.

## 1. Dishonest units

Few findings. Each is small. Ordered by file.

1. `src/calu/honesty.py:2990`, `HonestyState.certified_by_person`
   - Documentation: "Returns: ... False if the file changed meanwhile or cannot be read: nothing
     is recorded then."
   - Body: the first statement is `key = self.watch(path)`, which adds the file to `self.watched`
     before the content is compared. With a changed or unreadable file the method returns
     `False` after the file was recorded as watched.
   - Change: the documentation (say that the file is watched in every case), or move the
     `watch` call after the hash check. Its effect is small, because `Session.trust` has watched
     the file already.

2. `src/calu/session.py:1971`, `Session._state_for_path`
   - Documentation: "Return the honesty state that judges a file (D251)." The `Returns` text
     names only which state it is.
   - Body: `self._state_of(checkout)` creates the state of a worktree on first use. A state in
     `_states` is the session's honesty scope (`_used_checkouts`): from then on the worktree is
     reviewed, marked and counted. `_known_state` documents that it differs from this method by
     creating no state; `_state_of` documents the scope change. This method hides it behind a
     name and a text that read like a lookup.
   - Change: the documentation. Say that the call can bring the checkout into the scope, and
     name `_known_state` as the lookup without that effect.

3. `src/calu/checkouts.py:153`, `DATA_PROGRAMS` (low)
   - Documentation: "Programs whose path arguments are data to read, compare or copy, and git."
   - Body: the set also holds programs that write, remove or change files (`rm`, `rmdir`,
     `mkdir`, `touch`, `chmod`, `chown`, `tee`, `dd`, `ln`, `mv`, `sed`). The comments inside the
     set group them as "copying and moving", but `rm`, `chmod`, `tee` and `dd` are neither.
   - Change: the documentation: "data a program reads or changes, not code it runs".

Nothing else found as dishonest. Points looked at and found honest, because they were close:

- `ChangeQueue.note` / `work` / `drop`: scope handling matches the text, also the empty scope.
- `Checker.agent_for`: "the one built first goes first" is true (a rebuilt entry is moved last).
- `CodeTools.own_name`, `confine`, `_confine_own`, `_denied`, `_read`: the Raises lists match.
- `ExcludedFiles.reason`, `prepare`, `_checkout_root`; `IgnoredFiles.ignored`, `_ask`,
  `_sources_of`.
- `HonestyState.add_recheck`, `_note_judged`, `_judged_honest`, `_staged_source`,
  `contents`, `judged`, `holding`.
- `Session._apply_honesty`, `_written_roots`, `_enter_scope`, `_note_contents_before`,
  `_check_command_edits`, `_run_review`, `_review_checkout`, `trust_changed`,
  `_log_withdrawn`, `_navigator_for`, `_server_for`, `_judge_dependents`.
- `Server._starting`, `_supersede`, `_say_superseded`, `_abandon_stops`.
- `Bridge._dormant`, `_directory_taken`.
- `language_server_findings`, `server_start_problem`, `language_server_warnings`.
- `FakeRunner._tool`: the text "an allowed call with 'fails' ... without writing anything" is
  followed by the sentence that "after-writes" writes first; together they are true.
- `HonestyState.contents`: the doc says what it leaves out and the body does.
- `test_the_contents_leave_out_what_no_review_judges` (tests/unit/test_honesty_scope.py:866):
  the docstring adds "and schedules no review"; the body checks only that the contents do not
  change. A consequence, not a claim of the test. Not listed as dishonest.

## 2. Verdicts that rest on a changed callee

Each verdict assumed that the callee does what its own (changed) documentation says.

| Unit | Callee (changed in the diff) | Assumed |
|---|---|---|
| `Session._apply_honesty` | `_written_roots`, `_judged_at_gate`, `_note_change`, `HonestyState.judged` | the roots are those named in the table of the docstring; `judged` is True only for a file that needs no review |
| `Session._written_roots` | `_changed_roots`, `_contents_now`, `_use_checkouts`, `HonestyState.contents` | contents are complete for the checkout, so "differs" means a changed file |
| `Session._enter_scope` | `_edit_checkout`, `_written_checkouts`, `_use_checkouts`, `run_paths` | the checkouts named are those of the paths written or edited |
| `Session._gate_honesty` | `_review_pending`, `_used_checkouts`, `_watches_ignored`, `_ignored_at_gate` | the review_due flag covers only the step's checkouts |
| `Session._run_review` | `_review_checkout`, `_combined_result`, `_used_checkouts` | one record per checkout; the combined answer follows its docstring |
| `Session._review_once` | `_review_plan`, `_follow_unit_contracts`, `_follow_units`, `_certify_reviewed`, `_reviewer` | each works for one checkout, as documented |
| `Session._judge_dependents` | `_dependents_index`, `_checkout_path`, `_search_index`, `HonestyState.add_recheck` | index and search are those of the unit's checkout; names come back relative to its root |
| `Session._navigator_for` | `_server_for`, `_checkout_path`, `kind_index`, `find_server`, `LspNavigator.retire` | one server per (checkout root, language); retire stops it for good |
| `Session._server_for` | `kinds_for`, `find_server`, `unusable` | order and skip reasons as documented |
| `Session.trust` | `_trusted_place`, `HonestyState.certified_by_person` | see finding 1 |
| `Session._log_withdrawn` | `HonestyState.holding`, `content_sha256`, `is_reviewed` | `holding` names only files hashed earlier |
| `HonestyState.left_out_reason` | `ExcludedFiles.reason`, `own_path`, `_checkout_root`, `IgnoredFiles.ignored` | as documented |
| `HonestyState.unreviewed`, `review_plan`-related `files` | `_counted`, `prepare_left_out`, `_staged_source`, `_hash_blobs` | `_counted` drops exactly the left-out files |
| `StepGate._unverified`, `_marks_denial` | `_per_checkout`, `HonestySnapshot.checkout_of` | grouping and the "at most five" rule as documented |
| `StepGate._honesty_decision` (no baseline) | `no_baseline_reason`, `checkout_name`, `worktree_name` | text as documented |
| `StepGate._run_checkers` | `Checker.run(root=...)`, `Checker.agent_for` | tools rooted at the step's checkout |
| `Checker.run` | `agent_for`, `CodeTools.own_name` | as documented |
| `doctor.language_server_findings` | `find_server`, `project_languages`, `server_start_problem`, `sandbox_problem` | as documented |
| `preflight.language_server_warnings` | `language_server_lines`, `missing_servers` | as documented |
| `Bridge._dormant` | `_directory_taken`, `herd.sessions` | `_directory_taken` returns the newest session id of the directory or None |
| `Server._starting` | `_supersede`, `Occupant.start` | numbers grow with each start |
| `NavigatorIndex.resolve` | `_lines_of`, `in_import`, `LspNavigator.ready`, `declarations` | as documented |
| `LspNavigator.start` | `_await_ready`, `LspClient.wait_until`, `progress_*`, `logged`, `seen`, `last` | as documented |
| `SearchIndex._files` | `left_out` and `nested` given by the session (`Session._search_index`) | the callback is the state's `left_out` |

## 3. Coverage

Python, whole diff read hunk by hunk at 2db8fa5a:

| File | Changed units judged (approx.) |
|---|---|
| `src/calu/session.py` | about 120: all hunks of the diff read (reviews per checkout, scope, `_apply_honesty`, `_enter_scope`, `_note_*`, `_refresh_trust`, `_log_withdrawn`, `trust`, `trust_changed`, appeal judges, navigators, `_judge_dependents`, `_combined_result`, constants and the `__init__` attribute docs) |
| `src/calu/honesty.py` | about 55: `mark_place`, `checked_marks`, `IgnoredFiles` (all methods), `ExcludedFiles`, `_checkout_root`, `_signature`, `_settled`, `GeneratedRules`, `HonestyShared`, `combine_snapshots`, `HonestyState` (left_out*, own_path, contents, holding, judged, `_staged_source`, `_hash_blobs`, add_recheck, `_note_judged`, `certified_by_person`, apply_review, record_edit, unreviewed, certification, label, `_content`, `snapshot`) |
| `src/calu/gate.py` | about 14 (`no_baseline_reason`, `_plain_name`, `_per_checkout`, `_unverified`, `_marks_denial`, `_left_out_edit`, `_own_path`, `_generated_edit`, `generated_named`, `__init__`, `_run_checkers`, `_honesty_decision`) |
| `src/calu/refindex/servers.py` | about 14 (all new functions, `kinds_for`, `kind_for`, `locate`, `find_server`, `unusable`, `nested_tool_folders`, `_not_ignored`, `tool_folders`, `project_languages`, `missing_servers`, constants) |
| `src/calu/refindex/lsp.py` | about 20 (`LspClient` new methods, `_note`, `_read`, `close`, `request`, `LspNavigator.ready/start/_await_ready/declarations/retire/_initialize/_id_of`, `lsp_index`, `kind_index`) |
| `src/calu/refindex/navigator.py` | about 6 (`NavigatorIndex.retire/changed/resolve/_lines_of`, `in_import`, `KEPT_UNITS`) |
| `src/calu/refindex/search.py` | 3 (`SearchIndex` fields, `_files`) |
| `src/calu/checkouts.py` | 7 (`describe`, `run_paths`, `DATA_PROGRAMS`, `step_checkouts`, `header`, constants) |
| `src/calu/checkers/tools.py` | 9 (`CodeTools` fields, `own_name`, `find_files`, `grep_files`, `confine`, `_confine_own`, `_denied`, `_check_resolved`, `read_lines`, `_read`, `_walk`, `_collect`) |
| `src/calu/checkers/checker.py` | 6 (`agent`, `agent_for`, `check`, `run`, fields) |
| `src/calu/checkers/{appeal,honesty_review,unit_check}.py` | 3 fields and 3 bodies |
| `src/calu/serve.py` | 8 (`Occupant`, `_starting`, `_supersede`, `_say_superseded`, `_abandon_stops`, `created`/`watch` closures, `Server.__init__`/`_serve`) |
| `src/calu/ide/bridge.py` | 4 (`_attach_request`-area, `_dormant`, `work`, `_directory_taken`) |
| `src/calu/doctor.py`, `src/calu/preflight.py` | 7 (`server_start_problem`, `language_server_findings`, `workspace_findings`, `SERVER_ADVICE`, `language_server_lines`, `language_server_warnings`, `warnings`) |
| `src/calu/change_queue.py`, `write_sets.py`, `run_state.py`, `run.py`, `config.py`, `defaults/instructions.py`, `claude/fake_runner.py`, `ignored_files.py`, `protocol/messages.py`, `db/notify.py` | about 25 in all (docs and bodies read) |

TypeScript: `bridgeProtocol.ts`, `host/chatHost.ts`, `host/sessions.ts`, `humanDiffs.ts`,
`shared/humanDiffs.ts` (`HumanDiffGate`), `paneGroup.ts`, `shared/settingsView.ts`: all changed
units read (about 12). Tests `chatHost.test.ts`, `humanDiffs.test.ts`: read.

Tests (Python):

- Read in full, name against body: `test_change_queue.py`, `fake_lsp_server.py`,
  `test_honesty_review.py`, `test_honesty_state.py`, `test_ide_user_edit.py`,
  `test_refindex_launch.py`, `test_unit_review_sound.py`, `tests/db/test_serve.py` (diffs),
  `test_honesty_exclusions.py` (all 22 tests), `tests/db/test_honesty_session.py`
  (`test_a_mark_in_one_clone_blames_no_command_in_another`),
  `test_instructions.py` (the new tests).
- Read in part (name and docstring of every test, body of about 20 of them):
  `test_honesty_per_checkout.py` (bodies of 10 of 26), `test_honesty_scope.py` (bodies of 14
  of 36), `test_serve_one_per_directory.py` (3 of 9), `test_refindex_per_checkout.py` (names
  and docstrings only).
- Names and changed-line headers only: `tests/db/test_trust.py`, `tests/db/test_ide_bridge_db.py`,
  `tests/unit/test_honesty_session.py`, `tests/unit/test_worktrees.py`. No test there
  claimed something its visible part did not check, but their bodies were not read in full.

Skipped, as the task said: generated files, Markdown, JSON, YAML, SQL (`0013_*.sql` was not
read; the documentation of `calu.db.notify` about the payload keys was not compared with it).
`web/static/pane/pane.js` is generated.

## 4. Second pass

Read at commit `2db8fa5a` (clean worktree, removed afterwards). Method: every use of the three
units found in section 1 (`git grep` at the commit), each caller read with its whole
documentation and body, judged without the assumption that the callee does only what its name
and text say. Then the test bodies the first pass did not read.

### 4.1 Callers judged again

Callers of `Session._state_for_path` (all 14 call sites, 13 units):

| Caller | Verdict |
|---|---|
| `_watch_all` (session.py:4781) | Honest. "Side effects: with `wrote`, may create honesty states" and the table "True: the session wrote the file, so its worktree enters the scope". |
| `_record_result` (5469) | Honest. "A dirty mark ... Its file's worktree enters the honesty scope if it was outside" and "Side effects: may create honesty states". |
| `_review_plan` (4421), `_settled_snapshot` (4665), `_ignored_at_gate` (4739) | Honest. Each says "A file in a worktree outside the honesty scope brings that worktree into the scope (`_watch_all` with `wrote`)". |
| `mark_by_hand` (2189) | Honest. "opens a mark in the honesty state of the file's checkout": the state of that checkout is the evident purpose of a mark. |
| `_check_written` (2571) | Honest. "changes the honesty state", records marks and verifications there; the state of the file's checkout is the evident target. |
| `_check_tool_edit` (3500) | Honest. "the file is watched"; the edit's checkout is already in the scope (`_enter_scope` ran in the same hook). |
| `_check_command_edits` (3553) | Honest. Reads `earlier_text` only, for files of the checkouts hashed before the command (all in the scope). |
| `_contract_read_from` (4110), `_unit_plans` (4184), `_apply_review` (4448) | Honest. They work on files of a running review, whose checkouts are in the scope. "sets the entry of `cause` in the state of the file's checkout" / "changes the ledger" state what they change. |
| `_judge_dependents` (10969) | Honest. "recorded in the checkout's honesty state (`HonestyState.add_recheck`)"; "changes the honesty state". |
| `_expect_edit` (10515) | **Dishonest (low).** Doc: "Compute, before an edit is judged, the hash of the content it will produce." Body: `await anyio.to_thread.run_sync(self._state_for_path, path)`. For an edit of a file in a worktree outside the scope, this call creates the worktree's state, so the worktree is reviewed, marked and counted from then on. Name and text read like a pure computation. In `pre_tool_use` the checkout is in the scope already (`_enter_scope` ran first), so the effect does not occur there; the unit says nothing of it. Change: add "Side effects: may bring the file's worktree into the honesty scope (`_state_for_path`)", or call `_known_state` and return None for a worktree outside the scope. |
| `trust` (2321) | **Dishonest (low).** Doc: "the file is watched from now on. In the file's honesty state that content becomes the verified one". Body: `state = ... run_sync(self._state_for_path, place)`. A file of a worktree outside the scope creates that worktree's state, so after `/trust-file PATH` the whole worktree is reviewed, marked and counted. `_used_checkouts` lists it ("A person named a file there: ... `/trust-file`"), but `trust` does not. Change: one sentence in `trust`: "With `path`, the file's worktree enters the honesty scope (`_used_checkouts`)". |

How far up for `trust`: the callers are the dispatch `case "honesty.trust"` (protocol/server.py:1377), `HonestyTrustParams` (protocol/messages.py:365), `Attach` `/trust-file` (attach.py:508) and `Actions.trust_file` (tui/actions.py:443). `HonestyTrustParams` also lists the effects ("The session then looks up its baseline again and sends `honesty.update`") and omits the watch and the scope entry: same one-sentence fix. The dispatch and the two client wrappers only forward the request and name the request: honest once `trust` and `HonestyTrustParams` say it. Two levels.

Callers of `HonestyState.certified_by_person`: only `Session.trust`.
- `trust`: the effect (the file is watched also when `certified_by_person` returns False) is covered. `trust` calls `state.watch(place)` itself two lines before and documents "the file is watched from now on". Honest for this effect. The first finding is therefore small: the method's own documentation is the only place that is wrong.

Callers of `DATA_PROGRAMS`: only `run_paths`.
- `run_paths` (checkouts.py:176): honest. Name and text say "paths that a command names as what it runs"; the exclusion of `rm ../b/x`, `tee ../b/x`, `chmod ../b/x` follows from that (they run nothing of `b`). The text defers to the constant for the list.
- `Checkouts.step_checkouts` (checkouts.py:479): honest. Its `run` parameter is "the paths it names as what it runs (`run_paths`)".
- `Session.step_checkouts` (session.py:7647): **dishonest (low).** Doc: "A command that only reads, compares or copies files of another checkout, and a git command, does not belong to it." Body: `run_paths` leaves out every program of `DATA_PROGRAMS`, so also `rm`, `mv`, `sed -i`, `tee`, `dd`, `chmod`, `touch`, `mkdir`, `ln`. `tee ../b/x` from the main checkout does not belong to `b`. A reader takes the list as complete and a command that writes as belonging to `b`. Change: "A command that only reads, compares, copies or changes files of another checkout, ... does not belong to it; what it writes is the shell parser's business (`_enter_scope`)."

Going up from `Session.step_checkouts` (callers: `_enter_scope`, `_check_step`, `_gate_honesty`, `_gate_review`, `_ignored_at_gate`, `_check_dirty_edits`, `call_locks`, `write_sets`, and the gate through `checkouts=`):
- `_enter_scope` (7710): honest. It names `step_checkouts` as "its own checkouts" and adds "the checkouts of the paths the shell parser says it writes (`_written_checkouts`)"; so a write by `tee ../b/x` enters the scope and the write scope.
- `_check_step` (pre-hook, ~7860), `_gate_honesty`, `_gate_review`, `_ignored_at_gate`: honest. They say "the step's checkouts (`step_checkouts`)" and so inherit the documentation of `step_checkouts`.
- `_check_dirty_edits` (3240): **dishonest (medium).** Doc: "Check the files a finished shell command changed, found without the honesty state ... A file counts as changed by the command when git's status lists it now with another content than in `before`." Body: `checkouts = await anyio.to_thread.run_sync(self.step_checkouts, step)`, then `after = await self._dirty_look(checkouts)`. `before` was taken in `_note_contents_before(step, reached)` over own checkouts plus the checkouts of written paths. `after` covers own checkouts only. A file that `echo x > ../b/f`, `tee ../b/f` or `sed -i ... ../b/f` changed in worktree `b` is in no `after.digests`, and `written_between` iterates `after.digests`: the change is never checked, with `honesty.mode` "off". Nothing in the text says that only the command's own checkouts are looked at (its sibling `_check_command_edits` does say "the command's own, and those of the paths the shell parser says it writes"). Change: look at `reached` in both places (store the checkouts with the look in `_note_dirty_before`), or document the limit. Callers: `_check_command_edits` delegates to it ("`_check_dirty_edits` does it, from git's status") and so inherits the gap; it is honest only after the fix or a sentence about the limit. Up to `_apply_honesty`: no claim there about files of other checkouts in this mode. Two levels.
- `CallLocks` module docstring and table (call_locks.py:1): **dishonest (low, stale).** "a command in the checkouts of its working directory and its `cd` targets (`Session.step_checkouts`)". Body: `_plan` locks `step_checkouts`, which since this diff also holds the checkouts of paths a command runs (`pytest ../b/tests` takes `b`'s lock). `check_begins` and `_plan` only refer to `step_checkouts`: honest.
- `WriteSets` module docstring (write_sets.py:42): **dishonest (low, stale).** "a command is snapshotted in every checkout it belongs to (its working directory and its `cd` targets)". Body: `_stores` uses `step_checkouts`, which includes the run paths. The measured write set of a command also does not see a write into another checkout by a `DATA_PROGRAMS` command or a redirection (`tee ../b/x`): the snapshot is of the checkouts it belongs to. The text does not claim otherwise.

Summary of how far up: `_state_for_path` stopped at `trust`/`_expect_edit` (they are the roots of their own effect; the protocol text one level above `trust` needs the same sentence). `DATA_PROGRAMS` reached `Session.step_checkouts` (one level), then the consumers that rely on its list: `_check_dirty_edits` (a real gap), the lock and write-set module texts (stale lists).

### 4.2 Dishonest tests

| Where | Test | Claim | Body |
|---|---|---|---|
| tests/unit/test_honesty_per_checkout.py:332 | `test_a_command_that_runs_a_path_of_another_checkout_needs_it_clean` | Docstring: "Reading a file of `old` from the main checkout stays free and brings `old` into no state." Also "with an honest worktree the same command passes". | `seen.append(states(session))` is taken after both commands ran, and `old` is in it because of the second command. The body checks only that `cat` is not denied and that `step_checkouts(cat)` is `["."]`. "brings `old` into no state" is not checked (no `states` look between the two steps). The honest-worktree case is the next test. |
| tests/unit/test_honesty_session.py:2811 | `test_a_step_that_needs_a_clean_state_waits_for_a_running_review` | Name and docstring: the step waits; "The gate then waits for that review before it refuses a commit for an open mark". | No step is run and nothing waits. The body calls `_gate_honesty` three times and compares `review_due` (False, True, True). Only the flag is checked, not the wait or the refusal. |
| tests/unit/test_refindex_per_checkout.py:375 | `test_a_server_without_a_rule_dismisses_nothing` | "It confirms a use, and a place that it resolves elsewhere stays undecided." | Only the place that resolves elsewhere is asked (`b.ts:3` is UNKNOWN, `navigator.ready` False). No use is confirmed in the test. |
| tests/unit/test_refindex_per_checkout.py:453 | `test_jdtls_is_ready_after_service_ready` | Rule text: "... and no work-done progress is open." | No progress is scripted. Only the status sequence is tested; the part about open progress is not. |
| tests/unit/test_refindex_per_checkout.py:183 | `test_a_session_keeps_one_language_server_per_checkout_and_bounds_them` | "The server of a checkout git no longer lists is stopped." | For the removed worktree the last assertion checks that no navigator of it is kept (`all(root == repo.resolve() ...)`). That it is stopped (`retire`) is checked only for the bound case ("stopped for good"). Also "No server process is started" is not asserted. |
| tests/unit/test_honesty_scope.py:866 | `test_the_contents_leave_out_what_no_review_judges` | "So a command during which only the session trace grew changed nothing, and schedules no review." | Only `state.contents()` equality is checked; no command and no review (first pass listed this as a consequence; the sentence is an explicit claim, so low). |
| tests/unit/test_honesty_scope.py:834 | `test_a_measured_write_set_brings_its_checkouts_into_the_scope` | "The worktree enters the scope and its review is due." | The roots returned and `states` are checked. "its review is due" is not checked. |
| tests/unit/test_honesty_scope.py:571 | `test_a_staged_content_in_the_stored_trust_needs_the_working_file_to_have_it` | "Staging the working file settles it". | Only `restage == ("README",)` and the refusal to certify are checked; staging the file is never done. |

Low and not counted: `test_a_dirty_worktree_holds_only_its_own_steps` (per_checkout:119) says "denied with the finding" and checks the decision only; `test_the_fixed_rule_reaches_the_change_checkers_with_honesty_on_and_off` (test_worktrees.py:649) also checks that an old phrase is gone from the instructions, which the name does not say; `test_doctor_names_each_language_without_a_server` (refindex:556) also tests the sandbox refusal and a directory without languages, which the docstring does not name.

No other changed test claims more than its body checks: the bodies of all others were read and agree with name and text (see 4.4).

### 4.3 The SQL against the documented payload

`0013_trust_changed_payload.sql` sends `json_build_object('table','action','sha256','commit','session_id','count')` from `calu_trust_notice`. Each caller was compared with `Notifier`'s module docstring (`calu/db/notify.py:11`), the header of the migration and `Session.trust_changed`:

| Function | table | action | sha256 | commit | session_id | count |
|---|---|---|---|---|---|---|
| `calu_certify_commit` | trusted_commits | add | NULL | commit | session or NULL | NULL |
| `calu_trust_file` (only `p_method = 'user'`) | trusted_files | add | hash | NULL | session or NULL | NULL |
| `calu_distrust_file` | trusted_files | remove | hash | NULL | session | NULL |
| `calu_untrust_commit` | trusted_commits | remove | NULL | commit | NULL | NULL |
| `calu_untrust_file` | trusted_files | remove | hash if one row, else NULL | NULL | NULL | rows |
| `calu_prune_trust` | trusted_commits and trusted_files, one notice each | remove | NULL | NULL | NULL | rows |

These match: `notify.py` ("the keys `table`, `action` ("add" or "remove"), `sha256`, `commit`, `session_id` and `count`; a key that does not apply is null"), the migration header, `Session.trust_changed` (reads `action`, `sha256`, `session_id`; only a removal is remembered; a payload without `action` counts as a removal) and `test_every_change_of_trust_names_what_changed_and_who_changed_it`, which asserts exactly this table.

Mismatches in the text around it:
- `notify.py:54`, `TRUST_CHANGED`: "Channel of changes to the trusted commits and trusted file contents (migration 0029)." The channel is created in `0001_baseline.sql`; no migration 0029 exists, and the same module's header says the payload is from migration 0013. Stale (rule 5). The line is unchanged by the branch, but it now contradicts the new text of the same file. `SESSION_REQUESTED` (line 58, "migration 0032") has the same defect and is older still.
- Migration header: "sha256 ... NULL for a commit, and for a removal of several rows at once (calu_untrust_file by path, calu_prune_trust)". `calu_prune_trust` never carries a hash even for one row (count 1 gives NULL); `calu_untrust_file` carries it for one row. The header is right for `calu_untrust_file` and for the prune (count of several or one, NULL either way): consistent, not a defect.
- `Session.trust_changed` says a payload without `action` "comes from a database whose migration 0013 was applied before the key existed". The committed 0013 has the key; the sentence describes a draft of the same migration. The sentence is true only for a database migrated with an earlier version of the file. No code or test can produce it otherwise. Not dishonest, but the statement cannot be checked against any file in the repository.
- `calu_trust_file` announces only for method `user`; the migration header says "action add: a row was added or got a stronger method" without that limit. `notify.py` says "a file content that a session's own checks or review verified is not announced", so the module text covers it. Honest.

### 4.4 Coverage

Test bodies read in full at `2db8fa5a`, each against its name and docstring:

| File | Bodies read / total | Notes |
|---|---|---|
| tests/unit/test_honesty_per_checkout.py | 23 / 23 test functions, plus all 10 helpers (`decisions`, `checkout_of`, `paths_run`, `tools_case`, `recheck_state`, `commit_at`, `add_worktree`, `certify_while_waiting`, and the two parametrized cases of the merge test) | the file has 23 test functions, 26 with parameter variants counted |
| tests/unit/test_honesty_scope.py | 30 / 30, plus helpers (`sha`, `leave_foreign_worktree`, `certify_first`, `spy_reviews`, `states`, `wait_quiet`, `run_with`, `trusted_change`, `staged_case`, `commit_index`, `certify_old`, `age`, `count_reads`, `reviews_of`) | 36 with parameter variants counted |
| tests/unit/test_serve_one_per_directory.py | 9 / 9, plus `Hosting`, `NamedStore`, `_warnings` | |
| tests/unit/test_refindex_per_checkout.py | 21 / 21 (the two real-TypeScript tests included), plus all helpers and the fixture | |
| tests/unit/test_honesty_session.py | 15 / 15 changed tests (1107, 1210, 1662, 2264, 2811, 2905, 2992, 3017, 3044, 3069, 3090, 3112, 3136, 3157, 3176) and the helper `watching_ignored`; also `test_a_contract_changed_in_a_worktree_leaves_the_main_checkouts_callers_alone` (1801), which calls `_state_for_path` | |
| tests/unit/test_worktrees.py | 7 / 7 changed tests (190, 510, 570, 611, 649, 665, 1037) | the `_state_for_path` use at 1053 is in the last one |
| tests/db/test_trust.py | 3 / 3 changed tests (`test_a_change_of_trust_is_announced`, `test_a_session_s_own_file_verifications_are_not_announced`, `test_every_change_of_trust_names_what_changed_and_who_changed_it`) and helpers `notices`, `notice` | |
| tests/db/test_ide_bridge_db.py | 1 / 1 (`test_an_automatic_reattach_does_not_resume_a_session_another_one_took_over`) | |

Source read for part 1: `_state_for_path`, `_known_state`, `_state_of`, `_used_checkouts`, `_use_checkouts`, `_scope_states`, `HonestyState.certified_by_person`, `DATA_PROGRAMS`, `run_paths`, `Checkouts.step_checkouts`, `Session.step_checkouts`, every caller listed in 4.1 with its whole docstring and body (`_note_contents_before`, `_dirty_look`, `_dirty_now`, `written_between`, `call_locks` module text and `_plan`, `write_sets` module text and `_stores`), the migration 0013 in full, `calu.db.notify`'s module text, `Session.trust_changed`.

Not done: the callers of `_apply_honesty` above `_check_dirty_edits` were not read for further claims about other checkouts in the "off" mode; `ide/bridge.py` and the TypeScript clients that call `honesty.trust` were not read (they forward the request).
