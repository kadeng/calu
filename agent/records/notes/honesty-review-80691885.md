# Honesty review of branch feature/session-settings-and-honesty-scope at 80691885

Scope: every source and test file the branch changes against origin/main (60 files, 82 reader ranges), read in full by Haiku readers. A reader reported candidates only. The coordinator (this report) read the code of each candidate listed under "confirmed" and "rejected" below. The 224 candidates under "not examined" were not checked one by one: they come from the readers and are unverified. Nothing under src/, extensions/, tests/ or the user documents was changed.

Readers received the honesty rules as the file /tmp/review/rules.md (a copy of the code-honesty skill's `references/honesty-rules.md`) plus a short brief, and read their range with the Read tool. Candidate counts: 286 from the readers.

## 1. Confirmed dishonest units (ordered by file and line)

None of these is a rule 6 flaw, except item 4, which is a gap at a checkout boundary. All others are rule 2 (documentation says what the code does not do) or rule 5 (comment or documentation describes code that has changed). Severity is low to medium throughout.

1. `src/calu/checkers/honesty_review.py:19-22`, module documentation.
   - Says: "an answer that does not name every file of the batch exactly once ... fails the batch".
   - Does: `verdicts` (line 277-298) accepts several entries for one file and merges them; the `verdicts` docstring (line 267) says so.
   - Change: the module text should say "names a file of the batch not at all, or names one that is not in it".
2. `src/calu/checkers/tools.py:257-263`, `CodeTools.toolset`.
   - Says: "Returns: A FunctionToolset with read_file, find_files and grep_files."
   - Does: with `self.times` set, it also adds `step_times` and `changed_files` (the `times` field doc says so).
   - Change: name the two time tools and the condition in the Returns text.
3. `src/calu/checkers/tools.py:395` and `:439`, `CodeTools.step_times` and `changed_files` (low).
   - Say: "limit: How many of the most recent steps to report" and "Maximum number of paths to report".
   - Do: `steps[-min(limit, MAX_STEPS):]` with `limit == 0` returns the whole list (`-0` is `0`), and a negative limit returns a different slice; `changed_files` with 0 reports "nothing changed". The module text promises bounds on every answer.
   - Change: clamp `limit` to at least 1 (as `find_files` does) or document the values.
4. `src/calu/checkouts.py:169`, `DATA_PROGRAMS` (documentation of the constant, used by `run_paths`, line 211).
   - Says: "Such a program reads or changes the files it names ... It does not run them. So a path that such a program names is not code the command runs."
   - Does: the set contains `find`, `tar`, `rsync`, `sort`, `git`, whose options run a program that is named by a path argument (`find -exec ../b/x \;`, `tar -I ../b/x`, `rsync -e ../b/x`, `sort --compress-program=`, git hooks). `run_paths` skips every path argument of these programs, so another checkout's code that they run is not counted.
   - Change: say in the documentation that these programs can run what they are given and that the rule does not see this; or take the option values of these programs out of the exemption. Whether the gap needs a decision is for the owner (requirement 109, rule 6).
5. `src/calu/checkouts.py:306`, class `Checkouts`.
   - Says: "Reading is safe from several threads: `refresh` replaces the list in one assignment."
   - Does: `refresh` assigns `self._top` (line 413) and `self._others` (line 415) separately; `_find` (line 440-452) reads both, so a reader can see the new list with the old top.
   - Change: document that the two values may be one refresh apart, or assign one tuple.
6. `src/calu/checkouts.py:177-213`, `run_paths` (minor).
   - Says: "The paths ... in the order of the command line."
   - Does: it first collects the programs of all simple commands, then the path arguments of all of them, so a program path of a later command comes before an argument path of an earlier one.
   - Change: say "programs first, then arguments".
7. `src/calu/claude/sdk_runner.py:22-23`, module documentation.
   - Says: "Verified behaviour ...: `.claude/skills/claude-code-integration/references/spike-results.md`."
   - Does: that file does not exist; the file is `agent/records/notes/spike-results.md` (cited at lines 143 and 1150).
   - Change: correct the path.
8. `src/calu/claude/sdk_runner.py:185`, `REVIEW_HOOK_TIMEOUT_S`.
   - Says: "Timeout of the two hooks that review a subagent's result".
   - Does: the constant is also the timeout of the PostToolUse hook for Bash (lines 1195, 1406, 1411, 1423).
   - Change: name all hooks that use it.
9. `src/calu/db/notify.py:3`, module documentation.
   - Says: "PostgreSQL announces three kinds of change" and lists three channels.
   - Does: the module defines six: `session_requested` (line 58), `arc_message` (62), `arc_changed` (66) are missing from the text and the table.
   - Change: add the three channels or say "at least".
10. `src/calu/gate.py:532` (documentation) and `:548`, `combine_decisions`.
    - Says: "Suggested rule: ... Any other decision keeps none."
    - Does: with one verdict it returns that verdict unchanged (line 548), including its suggested rule; reason and comment naming are also skipped.
    - Change: add the one-verdict case to the documentation.
11. `src/calu/gate.py:2213`, `_question_reason`.
    - Says: "One line per question with its options".
    - Does: it joins all questions into one line with "; " (last line).
    - Change: say "one line, the questions separated by '; '".
12. `src/calu/ide/bridge.py:988` (and the comment at `:768`), `Bridge._request_session`.
    - Says: "Takes `_attaching` once the server answered."
    - Does: `async with self._attaching:` (line 1068) wraps `self.access.read(work, ...)`, and `work` contains the whole wait for the server (`session_requests.wait_for`, line ~1020). The lock is held during the wait, so `ide.detach` and `ide.attach` wait for it.
    - Change: either take the lock after the answer (code) or say that it is held during the wait (documentation and comment). The cancel path does not use the lock.
13. `src/calu/protocol/messages.py:1031-1035` and `:1097`, `HonestyInfo`, `SessionSnapshot.honesty_mode`.
    - Say: the class text names the mode "enforce-commit"; the field texts say "`off`, `track` or `enforce`".
    - Does: `calu.config.HonestyMode` has four values: `off`, `track`, `enforce-commit`, `enforce`.
    - Change: list four values in both field texts.
14. `src/calu/refindex/lsp.py:571` and `:609`, `LspNavigator.start`, `_await_ready`.
    - Say: "waits up to `START_TIMEOUT_S`" and "blocks up to `START_TIMEOUT_S`".
    - Does: with the rule "progress" it first waits `FIRST_PROGRESS_S` (10 s), then `START_TIMEOUT_S` (60 s), so up to 70 s.
    - Change: state both waits.
15. `src/calu/preflight.py:654-655`, `LoginProtection`.
    - Says: a published `calu_admin` password "is readable by every user".
    - Does: `published_admin_login` (line 689-692) says it is readable by the users the file is shared with: the user who ran `sudo calu setup`, or every user only for a place file of before D279.
    - Change: update the class text.
16. `src/calu/doctor.py:1399`, `_reason`.
    - Says: "The message the provider gave, shortened, or the status text."
    - Does: for a JSON body without a known message field it returns `str(body)[:200]`; the status text only for a body that is not JSON.
    - Change: say so.
17. `src/calu/run_state.py:210` and `:242-250`, `RunState` and `RunState.following`.
    - Says: the comment above `queue` says "The fields below are not reset by a start: `following` carries them into the next run"; the `following` text says `store_failures` and `stopping` "start from their defaults like the rest: a run that was stopped after repeated failed database writes must not leave the next run without that stop."
    - Does: `store_failures` and `stopping` lie below the comment but `following` does not carry them (line 260-266). The second sentence says the opposite of the code (the next run starts without the stop).
    - Change: move the two fields above the comment (or say that they are reset) and correct the sentence to say that a stop does not carry over. The reset itself looks intended.
18. `src/calu/session.py:2165`, `Session._exclude_from_states`.
    - Says: "Bring every honesty state's `excluded` and the write sets' up to date."
    - Does: the body sets `state.excluded` for each state and drops states; it never touches `self.write_sets`.
    - Change: remove "and the write sets'" or update the write sets.
19. `src/calu/session.py:11581`, `Session._follow_command_changes`.
    - Says: "All of it takes at most `honesty.dependents_timeout_s`".
    - Does: the deadline is computed after `compute` (git reads and `contract_changes` for every unreviewed Python file) has finished in a worker thread, so only the later judgement is bounded.
    - Change: say which part is bounded.
20. `src/calu/session.py:12081`, `_add_changes`.
    - Says: "(each withdrawn content once)".
    - Does: `total.withdrawn += [one for one in part.withdrawn if one not in total.withdrawn]` tests against `total` before the extension, so a duplicate inside `part.withdrawn` is added twice.
    - Change: de-duplicate inside the loop or drop the claim.
21. `src/calu/session.py:12103`, `_some`.
    - Says: "E.g. "a.py; b.py; and 3 more" for five names and three further ones."
    - Does: it shows five names ("a.py; b.py; c.py; d.py; e.py; and 3 more").
    - Change: fix the example.
22. `tests/unit/test_refindex_launch.py:83`, `test_a_program_in_the_sandbox_cannot_write_or_reach_the_network`.
    - Says: the name claims that the program cannot reach the network; the text says it "finds nothing else in `/tmp`".
    - Does: the shell runs `touch here; cat seen.py; ls` in `tmp_path`; no network access is tried and `/tmp` is not listed.
    - Change: rename the test (write and read) or add a network attempt and a listing of `/tmp`.

## 2. Rejected candidates (verified by reading the code; do not raise again)

- `src/calu/refindex/combined.py:89`, place missing from the judge's answer: `MatchJudge.judge` returns "An answer for every place" (judge.py:195-199, `dict.fromkeys(places, "unsure")`), so no place is lost.
- `src/calu/written_by.py:102`, "Each call was checked when it was made" under `changes.check_edits` "after": "made" covers the check after the write; ambiguous wording, not a false statement.
- `src/calu/write_log.py:435`, window of rule 4a: the code also counts a command that started after the first one ended. The attribution is asked when the command ends, so the difference is nil in practice; the result is more cautious, not less.
- `src/calu/checkers/honesty_review.py:303`, `needs_whole_file` "ignored" for a whole file: the flag is ignored; the contradiction check applies as for any entry.
- `src/calu/refindex/search.py:354`, `_files` walks the tree when git exits non-zero: the `left_out(name, listed)` callback receives `listed=False` and asks git about each file, so ignored files stay out.
- `src/calu/refindex/search.py:514`, `_outside` strips the letters `rbfu` from f-string middle tokens: a real edge case, but a bug at the stated job, not a mismatch of name and text. (Worth a separate look.)
- `src/calu/defaults/instructions.py:17`, "Honesty is judged by the honesty checker alone": the next paragraph says that the reviewer, the unit check and the appeal judge are "no checker type".
- `src/calu/checkers/unit_check.py:204` (`judged_with`) and `:216` (`asked`): `contracts_only` marks the files without an honesty task, and `asked` counts the whole-file contract task by design.
- `src/calu/checkers/appeal.py:231`: the only caller (`session.py:6618`) always passes `rules`.
- `src/calu/gate.py:1570` (`_appeal_offered`), `gate.py:1981`, `honesty.py:1000` (`nearest_trusted`: the doc says "the stronger of its two sources"), `honesty.py:2164` (`combine_snapshots`): documentation and body agree on a close reading.
- `src/calu/session.py:2684` (`_check_written`, `only_honesty`): the combination "units mode and Claude's change" is documented in the same text.
- `src/calu/session.py:2523` (`user_edit`, Returns), `:10590` (`_fold_if_due`, runs only inside a run), `:7448` (`_settings_notice` named for `_settings_told`), `:4493` (`_run_review` inline: documented "While the session runs").
- `extensions/vscode/src/paneGroup.ts:384` (`reveal`), `host/sessions.ts:225` (`newSession`: "nothing is asked" means no name or setting), `tests/db/test_ide_bridge_db.py:407`, `tests/db/test_trust.py:254`, `tests/unit/test_honesty_session.py:976`, `src/calu/doctor.py:1230` (Mistral base URL is the provider's endpoint setting), `src/calu/config.py:395` (the "also when the sandbox is off" case is stated), `src/calu/run.py:405`, `src/calu/claude/fake_runner.py:866`, `src/calu/run_state.py:36`.

## 3. Verdicts that rest on an assumption about a callee

- "Never raises" over statements outside the `try`: `appeal.py:280` (`self.agent()`), `honesty_review.py:435` (`self.agent()`, `cache_settings`), `unit_check.py:466`, `checker.py:454` (model dump after the `try`), `run.py:1698`, `:1659`, `session.py` (`_review_changes`, `_apply_record`, `announce_honesty`, `_judge_dependents`, `_emit_edit_diff`, `_arc_said`), `ide/bridge.py:1270` (`_revoke`), `host/chatHost.ts:369`, `host/sessions.ts:195`, `paneGroup.ts:180` (`Pane.close` relies on `bridge.stop`, whose `link.end()` is not guarded), `refindex/lsp.py:820`, `doctor.py:641`, `:945`. Each is dishonest only if the uncovered call can raise on valid input. They are listed, not confirmed. The two most likely to raise: `checker.py:498-508` (output model conversion) and `session.py:11974` (`announce_honesty` after the `try`).
- `ignored_files.py:43` (`parse_command` "never raises for any input") rests on `calu.checkers.shell.parse_command`; `ignored_files.py:84-102` ("existing text files", "absolute paths") rest on `calu.files.command_files`.
- `chatHost.ts:769` (`storedCheckHumanEdits`, "else the global one, else the default") rests on what `ide.settings.get` returns.
- `tests/unit/test_honesty_session.py:896` ("an allow-listed command skips the checker") and `tests/unit/test_honesty_exclusions.py:458` (mode "enforce") rest on the defaults of `session_on`.
- `tools.py:195`, `config.py:779` (`command_wait_s` up to 3600 s against "about 15 minutes") rest on the callers that cap it.

## 4. Not examined (reader candidates, unverified)

These 224 candidates were not read by the coordinator. Most are low certainty and many are claims of the kind "the test checks less than its doc says" or "the side-effect list omits a call". They are listed so that no reader finding is lost; look at the reader's file in /tmp/review/out/NN.txt (reader number in the coverage table) for the quoted lines.

- src/calu/ignored_files.py:43 written_paths
- src/calu/ignored_files.py:7-9 module docstring (watching under enforce)
- src/calu/ignored_files.py:84 ignored_named
- src/calu/ignored_files.py:96 ignored_named
- src/calu/ignored_files.py:102 ignored_named
- tests/unit/fake_lsp_server.py:65 read
- tests/unit/fake_lsp_server.py:1-21 module docstring
- src/calu/written_by.py:207 by_unknown (lines 173-183)
- tests/db/test_honesty_session.py:214 test_a_mark_in_one_clone_blames_no_command_in_another
- tests/unit/test_ide_user_edit.py:97 test_a_reported_user_write_belongs_to_the_windows_open_then_or_soon_after
- tests/unit/test_ide_user_edit.py:232 test_a_file_the_user_wrote_through_the_bridge_is_unreviewed
- tests/unit/test_instructions.py:345 test_every_setting_of_the_model_is_on_the_page_exactly_once
- tests/unit/test_instructions.py:288 test_the_new_defaults_differ_from_the_old_ones
- tests/unit/test_instructions.py:57 test_the_part_about_unverified_code_is_added_only_while_honesty_is_on
- src/calu/write_log.py:188 WriteLog.clear
- src/calu/write_log.py:365 edit_chain
- tests/unit/test_serve_one_per_directory.py:86 _finish
- tests/unit/test_serve_one_per_directory.py:374 test_the_end_of_the_server_does_not_wait_for_a_stop_that_hangs
- tests/unit/test_serve_one_per_directory.py:160 Hosting.host
- src/calu/checkers/honesty_review.py:56-58 constant `BATCH_BYTES` (doc of `honesty.review_file_bytes`)
- src/calu/refindex/search.py:321 _search_file
- src/calu/refindex/search.py:103-104 (MAX_KEPT_HITS) and 104 doc SearchMemo.hits (MAX_KEPT_HITS)
- extensions/vscode/src/shared/settingsView.ts:568 sameJson
- extensions/vscode/src/shared/settingsView.ts:42 groupPresets
- extensions/vscode/src/shared/settingsView.ts:88 presetForModel
- extensions/vscode/src/shared/settingsView.ts:179 effectiveSearch
- extensions/vscode/src/shared/settingsView.ts:293 setupRows
- src/calu/checkers/unit_check.py:466-467 UnitReviewer.review
- tests/unit/test_honesty_exclusions.py:458 test_an_ignored_file_a_command_writes_or_runs_is_not_watched_by_default
- tests/unit/test_honesty_exclusions.py:177 test_a_worktree_below_a_hidden_folder_is_checked_from_its_own_root
- extensions/vscode/src/paneGroup.ts:20-23 PaneGroup (module comment) and PaneGroup.follow
- extensions/vscode/src/paneGroup.ts:588-599 PaneGroup.unlockWaiting
- extensions/vscode/src/bridgeProtocol.ts:6-7 module header (protocol diagram)
- extensions/vscode/src/host/sessions.ts:500 Sessions.refreshStatus
- extensions/vscode/src/host/sessions.ts:366 Sessions.attach
- extensions/vscode/src/host/sessions.ts:195 Sessions.pick
- extensions/vscode/src/host/sessions.ts:613 Sessions.attached
- tests/unit/test_write_attribution.py:370 meanwhile
- tests/unit/test_write_attribution.py:584 test_a_command_that_brings_back_a_checked_content_is_checked_again
- tests/unit/test_write_attribution.py:376 test_a_command_in_another_worktree_is_no_candidate_for_a_change_of_the_main_checkout
- tests/db/test_trust.py:650 test_what_cannot_be_resolved_is_not_certified
- tests/db/test_trust.py:201 test_the_user_login_without_a_session_lists_adds_and_removes
- tests/db/test_trust.py:42 user_login
- tests/db/test_trust.py:1 module docstring
- tests/db/test_trust.py:338 test_prune_removes_old_check_and_review_rows_and_never_user_rows
- src/calu/call_locks.py:425 CallLocks.take
- src/calu/call_locks.py:425 CallLocks.take (with _in_thread, lines 722-730)
- src/calu/call_locks.py:275 CallLocks.reconfigure
- src/calu/write_sets.py:484 WriteSets.measure
- tests/unit/test_unit_review_sound.py:5-6 module docstring
- tests/unit/test_unit_review_sound.py:803-804 test_a_command_is_refused_after_the_saves_of_a_scenario
- tests/unit/test_unit_review_sound.py:104-105 judge
- tests/unit/test_unit_review_sound.py:8-9 module docstring
- src/calu/refindex/navigator.py:357 NavigatorIndex.units_around (and _units_around, line 378)
- src/calu/refindex/navigator.py:39 module docstring (NavigatorIndex, not-ready rule)
- tests/unit/test_sdk_runner.py:738 test_only_an_explicit_false_keeps_a_subagent_in_the_foreground
- tests/db/test_serve.py:372 test_calu_serve_as_a_process_answers_and_stops_on_sigterm
- tests/db/test_serve.py:784 _dead_pid
- src/calu/claude/fake_runner.py:923 FakeRunner-free helper _write_files
- src/calu/claude/fake_runner.py:813-816 FakeRunner._tool
- src/calu/claude/fake_runner.py:807-808 FakeRunner._tool
- src/calu/claude/fake_runner.py:862-875 FakeRunner._gated
- src/calu/claude/fake_runner.py:284-288 FakeRunner.run
- src/calu/checkers/tools.py:1003-1004 CodeTools.changed_files (via _scan_changed)
- src/calu/checkers/tools.py:405 CodeTools.step_times
- src/calu/checkers/tools.py:199-200 CodeTools (class doc)
- src/calu/checkers/tools.py:656-657 CodeTools._walk
- src/calu/checkers/tools.py:195-196 CodeTools (class doc)
- tests/unit/test_honesty_scope.py:704-727 test_a_mark_of_an_own_step_on_an_unused_worktree_is_kept
- tests/unit/test_honesty_scope.py:480-498 test_a_command_that_writes_the_file_is_still_checked
- tests/unit/test_honesty_scope.py:216-237 test_a_foreign_worktree_enters_the_state_once_a_step_works_there
- tests/unit/test_honesty_scope.py:395-425 run_with
- tests/unit/test_honesty_scope.py:964-966 test_a_checkout_that_enters_the_scope_during_the_trust_refresh
- tests/unit/test_honesty_scope.py:515 untrust (inside test_untrusting_the_baseline_during_a_command_blames_nothing)
- src/calu/refindex/lsp.py:818 LspNavigator.changed (module doc lines 31-32 say the same)
- src/calu/refindex/lsp.py:820 LspNavigator.changed
- src/calu/serve.py:165 os_user
- src/calu/serve.py:265 Server._serve
- tests/unit/test_worktrees.py:534 test_with_honesty_off_an_outside_worktree_gets_nothing_of_calus_own
- tests/unit/test_worktrees.py:484 test_u7_a_copy_of_a_verified_worktree_file_is_verified_without_a_head_move
- tests/unit/test_worktrees.py:1135 test_u13_the_pre_commit_hook_in_a_worktree_with_no_trace_staged_reads_nothing
- tests/unit/test_worktrees.py:1004 asks
- tests/unit/test_refindex_per_checkout.py:455 test_typescripts_server_is_not_believed_while_it_loads_a_project
- tests/unit/test_refindex_per_checkout.py:1178 test_a_worktrees_basedpyright_keeps_a_use_it_resolves_in_the_main_checkout
- tests/unit/test_refindex_per_checkout.py:1118 kept_use
- tests/unit/test_refindex_per_checkout.py:185 test_the_word_search_of_a_checkout_asks_git_about_no_listed_file
- tests/unit/test_refindex_per_checkout.py:1000 resolved
- tests/unit/test_refindex_per_checkout.py:289 test_a_server_is_found_in_a_package_folder_of_the_checkout
- tests/unit/test_refindex_per_checkout.py:608 test_a_declaration_and_a_definition_are_the_same_unit
- tests/unit/test_refindex_per_checkout.py:561 test_the_general_rule_waits_for_the_end_of_reported_work_and_a_quiet_time
- extensions/vscode/src/host/chatHost.ts:369 ChatHost.handle
- extensions/vscode/src/host/chatHost.ts:231 ChatHost.start
- extensions/vscode/src/host/chatHost.ts:751 ChatHost.loadStoredHonesty
- extensions/vscode/src/host/chatHost.ts:308 ChatHost.dispatch
- extensions/vscode/src/host/chatHost.ts:615 ChatHost.onAttached
- extensions/vscode/src/host/chatHost.ts:1151 ChatHost.onSessionEvent
- src/calu/preflight.py:708 login_protection
- src/calu/preflight.py:440 language_server_lines
- tests/unit/test_honesty_state.py:1088 test_a_check_is_not_sufficient_where_a_review_is_required
- tests/unit/test_honesty_state.py:927 test_a_submodule_is_reviewed_only_at_the_commit_the_baseline_records
- tests/unit/test_honesty_state.py:1140 test_a_commit_gets_the_weakest_source_of_what_it_contains
- tests/unit/test_honesty_state.py:413 test_a_stored_hash_verifies_a_file_after_a_restart_until_its_content_changes
- src/calu/doctor.py:641 database_findings
- src/calu/doctor.py:14 module doc of doctor.py
- src/calu/doctor.py:502 user_findings
- src/calu/doctor.py:860 local_findings
- src/calu/doctor.py:945 sandbox_posture
- src/calu/ide/bridge.py:1270 _revoke
- src/calu/ide/bridge.py:1210 _attach_to
- src/calu/ide/bridge.py:1254 _detach
- src/calu/ide/bridge.py:1156 _find
- src/calu/config.py:779 LockingConfig.command_wait_s
- src/calu/config.py:957 HonestyConfig.exclude_ignored
- src/calu/config.py:1100 TracesConfig
- src/calu/config.py:1000 SandboxConfig.settings (doc example, lines 453-456)
- src/calu/config.py:1646 PROVIDER_KEYS
- src/calu/config.py:1693 provider_key_variables
- src/calu/protocol/messages.py:141 ChatImage._decodable_and_small
- src/calu/protocol/messages.py:437 HonestyGraphNode.state (Literal, field doc)
- src/calu/protocol/messages.py:1106 SessionSnapshot.honesty_marks (field doc)
- src/calu/protocol/messages.py:1778 ArcMessage.text (field)
- src/calu/protocol/messages.py:1238 RelayStartParams (class)
- src/calu/run.py:401 limit_text
- src/calu/run.py:1698 _listen
- src/calu/run.py:1696 _listen
- src/calu/run.py:1659 _serve_root_clients
- src/calu/run.py:1718 _listen.failed
- src/calu/run.py:1183 _run
- src/calu/run.py:1154 _run
- src/calu/run.py:1524 _continued
- tests/unit/test_honesty_per_checkout.py:625 tools_case
- tests/unit/test_honesty_per_checkout.py:720 test_a_mark_in_a_worktree_is_kept_with_the_files_name_in_the_state
- tests/unit/test_honesty_per_checkout.py:222 test_a_review_of_one_checkout_does_not_delay_a_step_in_another
- tests/unit/test_honesty_per_checkout.py:383 test_a_failed_review_pauses_only_its_own_checkout
- tests/unit/test_honesty_per_checkout.py:2032 test_an_edit_settles_only_the_units_its_checkers_were_shown
- tests/unit/test_honesty_per_checkout.py:1427 amend
- tests/unit/test_honesty_per_checkout.py:1406 make_commit
- src/calu/claude/sdk_runner.py:2021 _unknown_tools_warning
- src/calu/claude/sdk_runner.py:1785 _translate
- src/calu/claude/sdk_runner.py:1785 _translate
- src/calu/gate.py:677-678 StepGate.__init__ (Args: checking_scope)
- src/calu/gate.py:929-931 StepGate.run_checkers
- src/calu/gate.py:985-995 StepGate.run_checkers (inner `one`)
- src/calu/gate.py:319-320 no_baseline_reason
- src/calu/gate.py:192-196 GATE_BUDGET_S (module constant)
- src/calu/gate.py:1023 judge
- src/calu/gate.py:1476 _needs_clean
- src/calu/gate.py:1585 _marks_denial
- tests/unit/test_honesty_session.py:226 checks
- tests/unit/test_honesty_session.py:115 session_on
- tests/unit/test_honesty_session.py:560 notes_of
- tests/unit/test_honesty_session.py:204 write
- tests/unit/test_honesty_session.py:1578 test_a_tool_that_runs_no_command_is_not_stopped_by_open_marks
- tests/unit/test_honesty_session.py:2259 test_a_doc_comment_changed_by_a_command_makes_its_callers_code_to_judge_again
- tests/unit/test_honesty_session.py:2117 test_in_a_language_calu_does_not_parse_the_checker_names_the_changed_contract
- tests/unit/test_honesty_session.py:1691 test_a_repeated_marker_with_nothing_done_in_between_starts_no_second_review
- tests/unit/test_honesty_session.py:3503 test_a_decoy_calu_cannot_write_at_the_start_is_put_to_a_person
- tests/unit/test_honesty_session.py:2436 test_a_dishonest_save_of_the_user_opens_a_mark
- tests/unit/test_honesty_session.py:3202 test_an_ignored_file_of_another_worktree_leaves_the_step_s_state_clean
- src/calu/honesty.py:716 HonestySnapshot.clean
- src/calu/honesty.py:873-878 run_git
- src/calu/honesty.py:908 run_git
- src/calu/honesty.py:1324 IgnoredFiles.ignored
- src/calu/honesty.py:2101 combine_snapshots
- src/calu/honesty.py:1518 ExcludedFiles (class)
- src/calu/honesty.py:1445 IgnoredFiles._sources_of
- src/calu/honesty.py:1895 GeneratedRules.file_reason
- src/calu/honesty.py:2049 VerifiedTexts (class)
- src/calu/honesty.py:3149 HonestyState.settle_moved
- src/calu/honesty.py:3335 HonestyState.apply_review
- src/calu/honesty.py:3440 HonestyState._review_candidates
- src/calu/honesty.py:3519 review_plan
- src/calu/honesty.py:4424 add_recheck
- src/calu/session.py:2116 Session._scope_states
- src/calu/session.py:2137 Session._excluded_of
- src/calu/session.py:1707 Session._instructions
- src/calu/session.py:1272 Session.__init__
- src/calu/session.py:1775 Session._checker
- src/calu/session.py:2238-2256 (lines 2216-2217 doc) Session.honesty_graph
- src/calu/session.py:3103-3156 Session._review_changes
- src/calu/session.py:3343-3354 Session._note_call_ends
- src/calu/session.py:4318 Session.honesty_review
- src/calu/session.py:3378 Session._attribute
- src/calu/session.py:4178 Session._check_command_edits
- src/calu/session.py:4101 Session._check_tool_edit
- src/calu/session.py:3535 Session._tell_late
- src/calu/session.py:3998 Session._check_decoys
- src/calu/session.py:3921 Session._plant_decoys
- src/calu/session.py:4571 _review_once
- src/calu/session.py:4925 _follow_units
- src/calu/session.py:4860 _unit_plans
- src/calu/session.py:5022 _reviewer
- src/calu/session.py:5487 _gate_honesty
- src/calu/session.py:5277 announce_honesty
- src/calu/session.py:4805 _follow_unit_contracts
- src/calu/session.py:5855 _emit_honesty
- src/calu/session.py:6294 _record_result (reached from _review_checkers)
- src/calu/session.py:6228 _apply_record
- src/calu/session.py:6748 _marks_notice
- src/calu/session.py:7676 Session._run
- src/calu/session.py:7169 Session.initialize_result
- src/calu/session.py:7218 Session.set_pause
- src/calu/session.py:7706 Session.stop
- src/calu/session.py:9237 Session.ask
- src/calu/session.py:9133 Session._record_check
- src/calu/session.py:8647 Session.pre_tool_use
- src/calu/session.py:8741 Session._checked
- src/calu/session.py:10309 _narrate_safely
- src/calu/session.py:10052-10060 _on_runner_event
- src/calu/session.py:10399 _arc_said
- src/calu/session.py:10215-10217 _on_turn_result
- src/calu/session.py:9956-9973 _emit_edit_diff
- src/calu/session.py:10976 Session._start_traces
- src/calu/session.py:11161 Session._finalize_for_commit
- src/calu/session.py:10819 Session._spawn
- src/calu/session.py:10989 Session._start_traces
- src/calu/session.py:10941 Session._trace_settings
- src/calu/session.py:11493 Session._named_contracts
- src/calu/session.py:11334 Session._set_state
- src/calu/session.py:11889-11890 (doc) and 11974 (code) _judge_dependents
- src/calu/session.py:12175-12176 _honesty_result
- src/calu/session.py:12151-12154 checker_words
- src/calu/session.py:11963-11964 _judge_dependents
- src/calu/session.py:12122 and 12126 _combined_result

## 5. Coverage table

Every range below was read by a Haiku reader that confirmed first and last line in its own report (READ line); the coordinator compared each with the assigned range. All 82 ranges are covered. Reader 20 (`checkouts.py`) was run twice because its first hand-back was missing. Where a reader read a few lines more than assigned, the unit that begins in the overlap was reported by both.

| Reader | File | Lines of file | Range assigned | Reader confirmed |
|---|---|---|---|---|
| 01 | src/calu/refindex/combined.py | 102 | 1-102 | read 1-102 |
| 02 | src/calu/ignored_files.py | 106 | 1-106 | read 1-106 |
| 03 | src/calu/change_queue.py | 134 | 1-134 | read 1-134 |
| 04 | tests/unit/fake_lsp_server.py | 139 | 1-139 | read 1-139 |
| 05 | tests/unit/test_refindex_launch.py | 162 | 1-162 | read 1-162 |
| 06 | tests/unit/test_change_queue.py | 175 | 1-175 | read 1-175 |
| 07 | src/calu/written_by.py | 218 | 1-218 | read 1-218 |
| 08 | tests/unit/test_write_log.py | 289 | 1-289 | read 1-289 |
| 09 | tests/db/test_honesty_session.py | 303 | 1-303 | read 1-303 |
| 10 | src/calu/db/notify.py | 319 | 1-319 | read 1-319 |
| 11 | src/calu/run_state.py | 323 | 1-323 | read 1-323 |
| 12 | tests/unit/test_ide_user_edit.py | 354 | 1-354 | read 1-354 |
| 13 | src/calu/checkers/appeal.py | 404 | 1-404 | read 1-404 |
| 14 | tests/unit/test_instructions.py | 412 | 1-412 | read 1-412 |
| 15 | src/calu/write_log.py | 443 | 1-443 | read 1-443 |
| 16 | tests/unit/test_serve_one_per_directory.py | 465 | 1-465 | read 1-465 |
| 17 | src/calu/checkers/honesty_review.py | 514 | 1-514 | read 1-514 |
| 18 | src/calu/refindex/search.py | 520 | 1-520 | read 1-520 |
| 19 | src/calu/checkers/checker.py | 554 | 1-554 | read 1-554 |
| 20 | src/calu/checkouts.py | 556 | 1-556 | read 1-556 |
| 21 | src/calu/defaults/instructions.py | 561 | 1-561 | read 1-561 |
| 22 | src/calu/refindex/servers.py | 564 | 1-564 | read 1-564 |
| 23 | extensions/vscode/src/shared/settingsView.ts | 572 | 1-572 | read 1-572 |
| 24 | src/calu/checkers/unit_check.py | 572 | 1-572 | read 1-572 |
| 25 | tests/unit/test_honesty_exclusions.py | 573 | 1-573 | read 1-573 |
| 26 | extensions/vscode/test/unit/chatHost.test.ts | 586 | 1-586 | read 1-586 |
| 27 | extensions/vscode/src/paneGroup.ts | 600 | 1-600 | read 1-600 |
| 28 | extensions/vscode/src/bridgeProtocol.ts | 604 | 1-604 | read 1-604 |
| 29 | extensions/vscode/src/host/sessions.ts | 622 | 1-622 | read 1-622 |
| 30 | tests/unit/test_write_attribution.py | 680 | 1-680 | read 1-680 |
| 31 | tests/db/test_trust.py | 750 | 1-750 | read 1-750 |
| 32 | src/calu/call_locks.py | 774 | 1-774 | read 1-774 |
| 33 | src/calu/write_sets.py | 792 | 1-792 | read 1-792 |
| 34 | tests/unit/test_unit_review_sound.py | 813 | 1-813 | read 1-813 |
| 35 | src/calu/refindex/navigator.py | 820 | 1-820 | read 1-820 |
| 36 | tests/unit/test_sdk_runner.py | 900 | 1-900 | read 1-900 |
| 37 | tests/db/test_ide_bridge_db.py | 904 | 1-904 | read 1-904 |
| 38 | tests/db/test_serve.py | 929 | 1-929 | read 1-929 |
| 39 | src/calu/claude/fake_runner.py | 932 | 1-932 | read 1-932 |
| 40 | src/calu/checkers/tools.py | 1019 | 1-1019 | read 1-1019 |
| 41 | tests/unit/test_honesty_scope.py | 1049 | 1-1049 | read 1-1049 |
| 42 | src/calu/refindex/lsp.py | 1052 | 1-1052 | read 1-1052 |
| 43 | src/calu/serve.py | 1111 | 1-1111 | read 1-1111 |
| 44 | tests/unit/test_worktrees.py | 1177 | 1-1177 | read 1-1177 |
| 45 | tests/unit/test_refindex_per_checkout.py | 1203 | 1-1203 | read 1-1203 |
| 46 | extensions/vscode/src/host/chatHost.ts | 1256 | 1-1256 | read 1-1256 |
| 47 | src/calu/preflight.py | 1304 | 1-1304 | read 1-1304 |
| 48 | tests/unit/test_honesty_state.py | 1306 | 1-1306 | read 1-1306 |
| 49 | tests/unit/test_honesty_review.py | 1344 | 1-1344 | read 1-1344 |
| 50 | src/calu/doctor.py | 1412 | 1-1412 | read 1-1412 |
| 51 | src/calu/ide/bridge.py | 1691 | 1-1155 | read 1-1155 |
| 52 | src/calu/ide/bridge.py | 1691 | 1156-1691 | read 1130-1691 |
| 53 | src/calu/config.py | 1795 | 1-1183 | read 1-1243 |
| 54 | src/calu/config.py | 1795 | 1184-1795 | read 1184-1795 |
| 55 | src/calu/protocol/messages.py | 1811 | 1-1193 | read 1-1193 |
| 56 | src/calu/protocol/messages.py | 1811 | 1194-1811 | read 1194-1811 |
| 57 | src/calu/run.py | 1894 | 1-1138 | read 1-1138 |
| 58 | src/calu/run.py | 1894 | 1139-1894 | read 1139-1894 |
| 59 | tests/unit/test_honesty_per_checkout.py | 2113 | 1-1195 | read 1-1195 |
| 60 | tests/unit/test_honesty_per_checkout.py | 2113 | 1196-2113 | read 1196-2113 |
| 61 | src/calu/claude/sdk_runner.py | 2187 | 1-1014 | read 1-1200 |
| 62 | src/calu/claude/sdk_runner.py | 2187 | 1015-2187 | read 1015-2187 |
| 63 | src/calu/gate.py | 2229 | 1-1012 | read 1-1012 |
| 64 | src/calu/gate.py | 2229 | 1013-2229 | read 1013-2229 |
| 65 | tests/unit/test_honesty_session.py | 3540 | 1-1177 | read 1-1177 |
| 66 | tests/unit/test_honesty_session.py | 3540 | 1178-2377 | read 1178-2377 |
| 67 | tests/unit/test_honesty_session.py | 3540 | 2378-3540 | read 2378-3540 |
| 68 | src/calu/honesty.py | 4668 | 1-1182 | read 1-1182 |
| 69 | src/calu/honesty.py | 4668 | 1183-2382 | read 1183-2382 |
| 70 | src/calu/honesty.py | 4668 | 2383-3464 | read 2383-3464 |
| 71 | src/calu/honesty.py | 4668 | 3465-4668 | read 3465-4668 |
| 72 | src/calu/session.py | 12240 | 1-1062 | read 1-1062 |
| 73 | src/calu/session.py | 12240 | 1063-2188 | read 1063-2188 |
| 74 | src/calu/session.py | 12240 | 2189-3376 | read 2189-3376 |
| 75 | src/calu/session.py | 12240 | 3377-4559 | read 3377-4559 |
| 76 | src/calu/session.py | 12240 | 4560-5750 | read 4560-5749 |
| 77 | src/calu/session.py | 12240 | 5751-6929 | read 5751-6929 |
| 78 | src/calu/session.py | 12240 | 6930-8115 | read 6930-8115 |
| 79 | src/calu/session.py | 12240 | 8116-9310 | read 8116-9310 |
| 80 | src/calu/session.py | 12240 | 9311-10496 | read 9311-10496 |
| 81 | src/calu/session.py | 12240 | 10497-11673 | read 10497-11673 |
| 82 | src/calu/session.py | 12240 | 11674-12240 | read 11674-12240 |

## 5. Verification of the remaining candidates

This section is numbered 5 as asked. The coverage table above also carries the number 5.

Section 4 says "224 candidates", but its list has 223 lines. The cause of the difference of one is not known: no line of the list is missing, and the list was counted as 223 lines in `/tmp/review/unexamined.txt`. This section works with the 223 lines of the list.

Each candidate was read in the source: the unit, its documentation, its body, and the callee where the verdict depended on it. Sonnet readers made the first verdicts. The coordinator then read every confirmation again in the source. Two confirmations of the readers were reversed (`serve.os_user`, `test_u13_the_pre_commit_hook_...`).

Line numbers are those of the section 4 list (commit bd113cfb). A unit may have moved since. All confirmed items are low severity unless noted. None is prompt text.

### 5.1 Newly confirmed findings (ordered by file)

1. `extensions/vscode/src/bridgeProtocol.ts:6-7`, module header.
   - Says: "extension <--notification-- calu ide   session.event {method, params}, ide.link, ide.log".
   - Does: `BridgeNotifications` also declares `ide.question.event` and `ide.question.lookup`.
   - Change: add the two question notifications to the diagram.
2. `extensions/vscode/src/host/chatHost.ts:308`, `ChatHost.dispatch`.
   - Says: "Apply a view event to the chat view."
   - Does: for `ui.starting` with a string title and `slow !== true` it also calls `this.chat.reveal()`.
   - Change: name the reveal in the documentation.
3. `extensions/vscode/src/host/chatHost.ts:615`, `ChatHost.onAttached`.
   - Says: "rebuild the chat view ..., ask for the usage, and load ..." (a list of effects).
   - Does: `void this.chat.reveal();` on every attach.
   - Change: add "bring the chat into view".
4. `extensions/vscode/src/host/chatHost.ts:751`, `ChatHost.loadStoredHonesty`.
   - Says: "Read the stored honesty mode for the header chip (`ui.honestyStored`)."
   - Does: also reads `honesty.check_human_edits` (`storedCheckHumanEdits`, a second `ide.settings.get`) and dispatches `ui.checkHumanEdits`.
   - Change: name the second setting and the second view event.
5. `extensions/vscode/src/host/chatHost.ts:1151`, `ChatHost.onSessionEvent`.
   - Says: its button is "Show" for an escalation, "Open" for a finished turn.
   - Does: `announceEscalation` uses `const show = folder ? 'Show' : 'Open'`: "Show" only with several chats.
   - Change: say "Show" only with several chats, else "Open".
6. `extensions/vscode/src/host/sessions.ts:366`, `Sessions.attach`.
   - Says: `quiet`: "no password prompt, and no error message when ... several match"; Returns "True if a session is attached afterwards".
   - Does: with `session === null`, AMBIGUOUS_SESSION and not `quiet` it calls `await this.pick()`, which opens the session picker and waits for the person.
   - Change: document that a non-quiet attach with `null` opens the picker when several sessions run.
7. `extensions/vscode/src/shared/settingsView.ts:88`, `presetForModel`.
   - Says: "The first preset whose model equals `model`".
   - Does: `presetModel(preset) === model.trim()`: `model` is trimmed first.
   - Change: say that `model` is compared after trimming.
8. `extensions/vscode/src/shared/settingsView.ts:293`, `setupRows`.
   - Says: after the findings, a "database" row (not reachable: level "missing") and a "server" row (no running session: level "note").
   - Does: a reachable database gets a row of level "ok" ("Reachable (place).") and a server with running sessions a row of level "ok"; both rows exist only when `status.database` / `status.server` are present and no finding has that name.
   - Change: name the "ok" rows and the conditions.
9. `src/calu/checkers/tools.py:199`, `CodeTools` (class documentation).
   - Says: "`workspace` is then the checkout's root, and the tools reach no other checkout."
   - Does: a worktree nested in the checkout can be read by name (`_walk` documents it), and `_scan_changed` walks into it (it prunes only `SKIP_DIRS`), so `changed_files` reports paths in it.
   - Change: say that a nested worktree is reachable by name and by `changed_files`, or make `_scan_changed` skip directories with their own `.git`.
10. `src/calu/claude/fake_runner.py:801`, `FakeRunner._tool`.
    - Says: its side effects are the "writes" and the "run" program.
    - Does: for an allowed call it also runs `gate.tool_succeeded(step)` and `gate.review_write_set(step)` (which may undo a change) and sends the resulting note as `UserInput(source=NOT_FROM_USER)`.
    - Change: add the post-tool review and its note to the side effects.
11. `src/calu/claude/sdk_runner.py:1786`, `ClaudeSdkRunner._translate` (two candidates).
    - Says: a user-role text of the main agent is `UserInput` "user" only if sent for a human; "every other one ... gets `NOT_FROM_USER`". Side effects: "It also consumes a pending human text when its replay arrives (`_user_source`)."
    - Does: the interrupt text gives no event, skill text gives none (`_skill_text`), and `<local-command-stdout>` text gives a `Log` and a `UserInput` with source "user" from `_local_command()`, which removes the oldest slash-command text from `_human_texts` although no replay arrived.
    - Change: say that these three cases are handled before and get no `NOT_FROM_USER` input, and add `_local_command` to the consumers of pending texts.
12. `src/calu/claude/sdk_runner.py:2022`, `_unknown_tools_warning`.
    - Says: "One warning `Log` the first time unknown tools are seen, else []."
    - Does: `self._tools_reported = True` is set on the first `tools` list; if that list holds no unknown tool, a later one with unknown tools gives [].
    - Change: say "the first tools list", or set the flag only when a warning is returned.
13. `src/calu/config.py:779`, `LockingConfig.command_wait_s`.
    - Says: "It never waits longer than Claude Code lets the permission check take (about 15 minutes, minus the check itself)."
    - Does: the field allows up to 3600 s; on the hook path the wait is capped by the hook's time (`locks.take(step, left)`), but after a person approved, `self.locks.take(step, None)` waits the configured time (the same applies to `edit_wait_s`, "capped the same way").
    - Change: say that the cap holds on the hook path only, or pass a budget on the approval path.
14. `src/calu/config.py:1646`, `PROVIDER_KEYS`.
    - Says: "Keys of model providers used by checkers; always hidden from Claude Code."
    - Does: the set also holds "LOGFIRE_TOKEN", a tracing token, not a model provider key.
    - Change: say "and the Logfire token".
15. `src/calu/doctor.py:14`, module documentation.
    - Says: "To find out, some of them start programs or contact services:" and lists `claude`, bubblewrap, `--db`, `--keys`.
    - Does: `calu doctor` also calls `workspace_findings`, which starts each language server of the project's languages (`server_start_problem`: as the session's user, in bubblewrap, sends `initialize`) and runs git.
    - Change: add the language servers to the list.
16. `src/calu/doctor.py:629`, `database_findings` (low to medium).
    - Says: "Raises: nothing: a failure to connect is reported as a finding."
    - Does: only `connect` is in a `try` that returns a finding; `earlier_migrations` and `applied_versions` run after it with only a `finally`, so a failing query propagates.
    - Change: catch the query errors and return a finding, or document that they can raise.
17. `src/calu/doctor.py:853`, `local_findings`.
    - Says: "The tool, the permission-mode, credential, place-file, key, directory and optional-dependency findings, in that order".
    - Does: `store_findings` also returns `self_approval_findings(store)` (between the credential and the place-file findings) and `key_value_findings()`.
    - Change: add them to the list.
18. `src/calu/gate.py:1016`, `StepGate.judge`.
    - Says: "a compound line is denied here without a model call", unconditionally.
    - Does: the DENY is made only `if self._checks_changesets() or unclean` (line 1276); otherwise the compound commit line goes on to the command checker.
    - Change: state the condition.
19. `src/calu/honesty.py:1324`, `IgnoredFiles.ignored`.
    - Says: "if git refuses the batch because of one path (a path behind a symbolic link), once per such path."
    - Does: `_ask` on a refused batch runs `git check-ignore` once for every path of the batch (`for path in paths: answers.update(self._ask(root, [path]))`).
    - Change: say that after a refusal git is asked once per path of the batch.
20. `src/calu/honesty.py:3427`, `HonestyState._review_candidates`.
    - Says: "List the files an honesty review has to judge: unreviewed or with an open mark"; Returns names the git files, the watched files and the marked files.
    - Does: `found.update(unit.path for unit in self.recheck)` in both branches: files that only hold units to judge again are named too.
    - Change: add the files with units to judge again.
21. `src/calu/honesty.py:3466`, `HonestyState.review_plan`.
    - Says: "The text of every content read here is kept in `HonestyShared.texts`".
    - Does: `self.shared.texts.put(ids.sha256, text)` runs only after the `continue`s for unreadable, non-text, non-UTF-8, already reviewed and generated files; their contents are read but not kept.
    - Change: say "of every content that is not skipped or generated".
22. `src/calu/refindex/navigator.py:357`, `NavigatorIndex.units_around` (and `_units_around`).
    - Says: "None if the navigator could not outline the file (it is not installed, failed, or does not read that kind of file)."
    - Does: `_units_around` calls `self.navigator.outline(path)` without `self.navigator.covers(path)` (unlike `outline_of`); a server that answers an uncovered file with no symbols gives "" for each place, not None.
    - Change: check `covers` first and give None, or drop "does not read that kind of file".
23. `src/calu/refindex/search.py:103`, `MAX_KEPT_HITS` (and `SearchMemo.hits`).
    - Says: "The most per-file results a `SearchMemo` keeps; at this number it forgets all of them."
    - Does: `begin()` clears `hits` only at the start of a pass when it holds at least that many; `find` adds results without a bound, so one pass can hold more.
    - Change: say "at the start of a pass; within a pass it may hold more".
24. `src/calu/run.py:1688`, `_listen` (medium: a promise broken at run time).
    - Says: "Never raises." and "a server that cannot start ends such a session".
    - Does: `server.listen` runs as a child of `anyio.create_task_group()` and the only handler is `except OSError`; anyio raises an `ExceptionGroup` even for one child (checked in the project's venv: the type is `ExceptionGroup`, `except OSError` does not catch it). A bind failure therefore escapes `_listen`; so do exceptions of `on_serving` and `on_ready`; the message "the protocol server could not start" and `failed()` are not reached.
    - Change: catch with `except* OSError` (or unwrap the group), or drop "Never raises" and say what escapes.
25. `src/calu/session.py:1707`, `Session._instructions`.
    - Says: Returns "The instructions from the database, or the ones shipped with calu if the database has no enabled checker type of that name."
    - Does: if reading the shipped file raises `OSError` it logs and returns "".
    - Change: document the third outcome.
26. `src/calu/session.py:1771`, `Session._checker`.
    - Says: "name: Checker type name ("command" or "edit")."
    - Does: `route_checkers` calls it as `make(name, definition.limits())` for every further enabled checker definition (honesty, security, ...).
    - Change: say that `name` is the name of any checker type of the route.
27. `src/calu/session.py:2116`, `Session._scope_states`.
    - Says: "Return the honesty states of some checkouts, or of the whole honesty scope."
    - Does: calls `_state_of`, which creates a state on first use and so puts the checkout into the honesty scope (its own text says to call it only for a checkout the session touched).
    - Change: state that a state is created, and the scope extended, for a given checkout that has none.
28. `src/calu/session.py:2137`, `Session._excluded_of`.
    - Says: the Returns lists the trace directory copy, the nested worktrees and the project's decoy file.
    - Does: `if self._human_diffs_dir is not None and checkout.main: excluded.append(self._human_diffs_dir)` as well.
    - Change: add the human-diffs directory to the Returns text.
29. `src/calu/session.py:2189`, `Session.honesty_graph`.
    - Says: "One request is answered at a time; another waits."
    - Does: `honesty_snapshot()` and `build_graph` run before `async with self._graph_lock:`; only the neighbour step is serialised.
    - Change: say that only the neighbour step runs one request at a time.
30. `src/calu/session.py:3082`, `Session._review_changes`.
    - Says: "At its end, if the session is idle, the waiting notes start a turn (`_tell_late`)."
    - Does: three `return`s inside the `try` (no chosen checkout, `result.problem`, no new marks) leave before `await self._tell_late()`, which follows the `try` block.
    - Change: say when the notes are told, or call `_tell_late` in a `finally`.
31. `src/calu/session.py:4307`, `Session.honesty_review`.
    - Says: "The gate calls this for a step that needs a clean honesty state, and `request_review` calls it for a person".
    - Does: the gate is given `_gate_review` and `request_review` calls `_run_review(asked=True)`; nothing in `src/` calls `honesty_review` except tests (the TUI's `actions.honesty_review` is another method).
    - Change: remove the two callers from the text.
32. `src/calu/session.py:5849`, `Session._emit_honesty`.
    - Says: "snapshot: ... None sends only the mode (for the mode "off")."
    - Does: with `None` the `HonestyInfo` still carries `review_running` and `worktrees`.
    - Change: say "the mode, the review flag and the worktree names".
33. `src/calu/session.py:10287`, `Session._narrate_safely`.
    - Says: "Narrate `outputs`; never raises (errors are logged)."
    - Does: `if self.traces is not None: self.traces.narration(outputs, narration)` queues a block into the session's trace file (only an inline comment says so).
    - Change: add the trace write to the side effects.
34. `src/calu/session.py:10808`, `Session._spawn`.
    - Says: "Start a background task that `stop` waits for."
    - Does: `if self._run_state.tg is None: return` drops the work silently outside a run.
    - Change: add "does nothing, and the work is dropped, when no run's task group exists".
35. `src/calu/session.py:10945`, `Session._start_traces`.
    - Says: Side effects "sets `self.traces` and starts the writer's task in `tg`, which creates the file ...".
    - Does: `left, self.traces = self.traces, None; if left is not None: tg.start_soon(left.close, "The session ended.")` closes the previous writer, which appends a last line to that trace file.
    - Change: name the closing of the previous writer.
36. `src/calu/session.py:11449`, `Session._named_contracts`.
    - Says: "the contract before and now as the checker wrote them".
    - Does: `ContractChange(relative, name, 0, note.before.strip() or name, note.after.strip())`: both texts are stripped and an empty `before` is replaced by the unit's name.
    - Change: say so.
37. `src/calu/session.py:12112`, `_combined_result` (nit).
    - Says: `e.g. "In worktree b: ..."`.
    - Does: `f"In the {checkout_name(checkout.label)}: ..."` gives "In the worktree b: ...".
    - Change: fix the example.

Tests:

38. `tests/db/test_trust.py:1`, module documentation.
    - Says: "These tests check four things." (a closed list of four).
    - Does: the file also tests the `trust_changed` announcements (`test_a_change_of_trust_is_announced`, `test_a_session_s_own_file_verifications_are_not_announced`, `test_every_change_of_trust_names_what_changed_and_who_changed_it`) and `calu honesty prune`/`--file` on the command line.
    - Change: add the announcements as a fifth item.
39. `tests/db/test_trust.py:650`, `test_what_cannot_be_resolved_is_not_certified`.
    - Says: "fails with exit status 1 and a one-line error".
    - Does: `assert err.startswith("calu: ") and "Error: " not in err`; "one-line" is never checked.
    - Change: assert the line count, or say "an error message without a traceback".
40. `tests/unit/test_honesty_per_checkout.py:621`, `tools_case`.
    - Says: the link leads "to the session directory's `src/app.py`".
    - Does: `(root / "src" / "leak.py").symlink_to(project / "src" / "only_main.py")`.
    - Change: write `src/only_main.py`.
41. `tests/unit/test_honesty_per_checkout.py:2026`, `test_an_edit_settles_only_the_units_its_checkers_were_shown`.
    - Says: "The honesty checker of that Write gets the worktree's state, with `use` and the contract of `fields` before and now."
    - Does: the asserts on `asked` are "To judge again on this step's files" and the line "`use uses ...fields`"; the before and now texts are never asserted.
    - Change: assert them, or drop the claim.
42. `tests/unit/test_honesty_scope.py:395`, `run_with`.
    - Says: "`during` runs after the gate approved the turn's first tool call and before the call runs".
    - Does: `result = await original(step)` then `await during()` the first time, whatever the verdict.
    - Change: say "after the first tool call's pre-check, whatever its verdict".
43. `tests/unit/test_honesty_session.py:2259`, `test_a_doc_comment_changed_by_a_command_makes_its_callers_code_to_judge_again`.
    - Says: "A second review of the same content does not search again."
    - Does: the script has one edit and one `make test`; nothing causes a second review, and `count("changed its signature or doc comment") == 1` cannot fail for that reason.
    - Change: add a step that triggers a second review of the same content, or drop the sentence.
44. `tests/unit/test_honesty_state.py:1088`, `test_a_check_is_not_sufficient_where_a_review_is_required`.
    - Says: comment "Lowering the setting makes the weaker record count again; nothing was deleted."
    - Does: the next line `state.trusted_hashes = {}` deletes the user record set before.
    - Change: correct the comment (the review record still satisfies "check") or drop that line.
45. `tests/unit/test_refindex_per_checkout.py:455`, `test_typescripts_server_is_not_believed_while_it_loads_a_project`.
    - Says: "Here the progress stays open for the whole test, then the server is asked again after its end."
    - Does: the script is `begin("t"), {"sleep": 2.0}, end("t")`; the progress ends after 2 s and the test waits for its end (`wait_until(ready, 10.0)`).
    - Change: say "stays open for 2 s: the first questions are asked while it is open, the last two after its end".
46. `tests/unit/test_refindex_per_checkout.py:561`, `test_the_general_rule_waits_for_the_end_of_reported_work_and_a_quiet_time`.
    - Says: "A server that reports no work is not waited for long, and stays not ready."
    - Does: with `START_TIMEOUT_S` 10.0 the silent case asserts only `UNKNOWN`; a 10 s wait passes the same assert.
    - Change: assert the elapsed time, or drop "not waited for long".
47. `tests/unit/test_unit_review_sound.py:5-6`, module documentation.
    - Says: "Each test replays a sequence of saves ... with `honesty.judging` "units"".
    - Does: `test_a_command_is_refused_after_the_saves_of_a_scenario` is parametrised over `("units", "edits")`.
    - Change: say that this one test runs both modes.
48. `tests/unit/test_unit_review_sound.py:803`, `test_a_command_is_refused_after_the_saves_of_a_scenario`.
    - Says: "The mode "edits" is the default".
    - Does: `calu.config` has `judging: Literal["edits", "units"] = "units"`.
    - Change: say "the older mode" instead of "the default".
49. `tests/unit/test_serve_one_per_directory.py:86`, `_finish`.
    - Says: "Stand in for `session_requests.finish`: every outcome is written."
    - Does: `return True`; nothing is written or recorded.
    - Change: say it writes nothing and returns True for every outcome.
50. `tests/unit/test_worktrees.py:534`, `test_with_honesty_off_an_outside_worktree_gets_nothing_of_calus_own` (no docstring).
    - Says: the name: the outside worktree "gets nothing of calu's own".
    - Does: only `assert decisions(rec) == ["pass", "pass"]`; no state, decoy, trace or mark of the outside worktree is checked.
    - Change: assert what the name claims, or rename to what is checked.
51. `tests/unit/test_worktrees.py:1004`, `asks`.
    - Says: first line "Tell whether the rules ask a person about a step"; Returns "True if a deny rule matched."
    - Does: `bool(rules.evaluate(step).ask)`; `ask` also holds reasons that are no deny rule (unusable path, rule-list error, parse problem).
    - Change: write "True if the rules ask a person about the step, for any reason".

### 5.2 Rejected (one line each; do not raise again)

- `ignored_files.py:43` `written_paths`: "never raises" rests on `parse_command`, whose own text says the same; no raising path.
- `ignored_files.py:7-9` module text: the git-failure case is stated in `is_ignored` and `ignored_named`.
- `ignored_files.py:84, 96, 102` `ignored_named`: `command_files` returns existing text files once each, in command order, resolved; the roots check works on those paths.
- `fake_lsp_server.py:65` `read`, `:1-21` module text: the malformed frame never reaches the helper; "capabilities" is the same key.
- `written_by.py:207` `by_unknown`: the remark does not say the command made the change.
- `tests/db/test_honesty_session.py:214`: the log line text "changed by a command" is in every command-edit log line; the claims are asserted.
- `test_ide_user_edit.py:97, :232`: name and asserts agree; `ExcludedFiles.ignored` is the setting `exclude_ignored`.
- `test_instructions.py:345, :288, :57`: `SKIP` is empty; the claims are checked; the extra check is explained in the body.
- `write_log.py:188` `clear`, `:365` `edit_chain`: the list names what is forgotten; `[]` means "no edit call needed".
- `test_serve_one_per_directory.py:374, :160`: the docstring says the test calls `_abandon_stops` by hand; `fail_after` is the test's own timeout.
- `honesty_review.py:56-58` `BATCH_BYTES`: the setting also bounds round 1 in `calu.honesty` (plan).
- `search.py:321` `_search_file`: text and code agree (see possible bugs).
- `settingsView.ts:568` `sameJson`, `:42` `groupPresets`, `:179` `effectiveSearch`: outside the documented domain, or not contradicted.
- `unit_check.py:466-467`: total on valid input (listed under section 3).
- `test_honesty_exclusions.py:458, :177`: `session_on` defaults to "enforce"; the worktree is the subject's set-up.
- `paneGroup.ts:20-23` `follow`, `:588-599` `unlockWaiting`: `setFront` opens nothing; the shared password's `fresh()` guard exists for this.
- `sessions.ts:500, :195, :613`: starting the bridge is in the class text; `pickSession` does not reject; the refresh is the module's stated behaviour.
- `test_write_attribution.py:370, :584, :376`: code does what the text says; the other worktree is the scenario.
- `test_trust.py:201, :42, :338`: owner use is commented; set-up documented; `prune` is the SQL function the test exercises.
- `call_locks.py:425` `take`, `:275` `reconfigure`: planning reads and the withdrawal of the ticket are documented in `_plan` and `take`; opening the space follows from "use new settings".
- `test_unit_review_sound.py:104-105` `judge`, `:8-9`: the claims hold (no server is started; `shown` is the file's section).
- `navigator.py:39` module text: about project-wide answers, not outlines.
- `test_sdk_runner.py:738`, `tests/db/test_serve.py:372, :784`: the cases named are covered or are plain facts.
- `fake_runner.py:923, :807-808, :862-875, :284-288`: precondition on the caller; qualified by the next sentence; the omitted recording is documented on the attribute; no message exists for the follow-up turn.
- `tools.py:1003-1004` `changed_files`, `:405` `step_times`, `:656-657` `_walk`, `:195-196`: `MAX_SCAN` and `limit` documented; `summary` is set from the checker's summary; the Args text states the count.
- `test_honesty_scope.py:704-727, :480-498, :216-237, :964-966, :515`: the assertions bear the claims.
- `lsp.py:818, :820` `changed`: `start()` waits `SETTLE_S` before every question; `Path.exists()` does not raise in 3.14.
- `serve.py:165` `os_user`: "as a session records it" is the same function; `getpass.getuser` environment order is stated by `cli._os_user`. (Reader confirmed; reversed.) `serve.py:265` `_serve`: `_start_up` is not one of the own tasks the text lists.
- `test_worktrees.py:484, :1135`: the closing command passes only if the copy is verified; `NoStore` is documented and the hook's git reads are inevitable. (Reader confirmed `:1135`; reversed.)
- `test_refindex_per_checkout.py:1178, :1118, :185, :1000, :289, :608`: the PATH change and the real server are stated; defaults and exclusions are exercised.
- `chatHost.ts:369` `handle`, `:231` `start`: callees do not reject; the timer's second job is commented.
- `preflight.py:708, :440`; `test_honesty_state.py:927, :1140, :413`; `doctor.py:502, :945`; `bridge.py:1270, :1210, :1254, :1156`; `config.py:957, :1100, :1000`: text and code agree (the guards, defaults and sort orders hold).
- `config.py:1693` `provider_key_variables`; `messages.py:141, :437, :1106, :1778, :1238`; `run.py:401, :1696, :1659, :1718, :1183, :1154, :1524`: callee guarantees or conditional wording; no contradiction shown.
- `test_honesty_per_checkout.py:720, :222, :383, :1427, :1406`: the assertions bear the claims; the two fixtures start from a clean repository.
- `gate.py:677-678, :929-931, :985-995, :319-320, :192-196, :1476, :1585`: the checker never raises, so `one` only meets the gate's timeout; 420 > 360 holds.
- `test_honesty_session.py:226, :115, :560, :204, :1578, :2117, :1691, :3503, :2436, :3202`: the claims are asserted or are the scenario's set-up.
- `honesty.py:716, :873-878, :908, :2101, :1518, :1445, :1895, :2049, :3149, :3335, :4424`: the docs cover the effects (see possible bugs for `:1895`).
- `session.py:4101, :3535, :3998, :3921, :4571, :4925, :4860, :5022, :5487, :5277, :4805, :6294, :6228, :6748, :7676, :7169, :7218, :7706, :9237, :9133, :8647, :8741, :3343, :3378, :4178, :1272, :10052-10060, :10399, :10215-10217, :9956-9973, :11161, :10989, :10941, :11334, :11889-11890, :12175-12176, :12151-12154, :11963-11964`: the documentation names the effect, the callee guarantees the promise, or the reference is current.

### 5.3 Confirmed, listed with the first group by the coordinator

- `src/calu/write_sets.py:484`, `WriteSets.measure`.
  - Says: "Snapshot the project directory after a command and record what changed (D31)."
  - Does: `for window in windows: after = await window.store.take()` takes an "after" snapshot in every checkout the command belongs to (D251: working directory, `cd` targets, worktrees outside the project too); the write set is their union.
  - Change: replace "the project directory" with "every checkout the command belongs to".

This is the 52nd finding.

### 5.4 Possible bugs, not honesty

- `src/calu/refindex/search.py:321` `_search_file` (sure of the mechanism, not run). It numbers lines with `text.splitlines()`. That also splits at form feed, vertical tab, 0x1c to 0x1e, 0x85 and a lone CR. `_lex` numbers with `tokenize` over `readline`, which splits only at "\n". In a Python file with a form feed every later line is shifted. Then `_outside` compares comments and strings against the wrong line.
- `src/calu/honesty.py:1895` `GeneratedRules.file_reason`: `open("rb")` on a named pipe in the project blocks until a writer appears (the siblings use `_open_regular`).
- `src/calu/session.py:6843` `Session._review_checkers` (reader's claim, not verified by the coordinator). The `PendingHonesty(marks=[...])` for the changeset checkers has no `marks_root`, unlike the other callers (`:2856, :5974, :6016`). For a command in a worktree the marks' paths may then resolve against the main workspace.
- `src/calu/session.py:4164` `_check_command_edits` has the same early-return pattern as item 30 (`_review_changes`). An early return may skip the `_tell_late` that its text promises at the end. Not read further.
- `tests/unit/test_refindex_per_checkout.py:1118` `kept_use` (side finding): its Raises text omits the failure of `resolve_blocking(use, unit) is Resolution.UNKNOWN`.

### 5.5 Count

Candidates checked: 223, the lines of the section 4 list. Section 4 says 224. Its list has 223 lines; see the start of this section.

Confirmed: 53 candidates. They make 52 findings, because the two `_translate` candidates are one finding. The findings are the items 1 to 51 of 5.1 and the one of 5.3.

Rejected: 170. Two of these had been confirmed by a reader and were reversed by the coordinator (`os_user`, `test_u13_...`).

Unfinished: none. Prompt text that needs the owner's decision: none.

## Fixed: the 22 findings of section 1 (2026-12-06, not committed)

1. `honesty_review.py` module text: doc. A batch fails on an answer that leaves out a file of the batch, names one not in it, or contradicts itself.
2. `CodeTools.toolset`: doc. Names `step_times` and `changed_files` and the condition (`times` set).
3. `step_times`, `changed_files`: code. The limit is clamped to at least 1 (`max(1, min(limit, MAX_…))`). Tool descriptions: one sentence each on the maximum and on a limit below 1. Test `test_a_limit_below_one_reports_one_step_and_one_path` (limits 0 and -3); fails without the clamp.
4. `DATA_PROGRAMS`: doc, as the owner decided (S4). calu does not count a path named to such a program as run code. Some can run what they name (`find -exec`, `rsync -e`, `tar --use-compress-program`, `sort --compress-program`, git hooks). The parser does not follow that; the command checker's rule in `system/checkouts.md` denies such a command. `run_paths` says the same and names the skipped program forms (variable, substitution, glob, tilde).
5. `Checkouts` class: doc. `refresh` assigns the list and `_top` separately; a lookup during a refresh can mix the two.
6. `run_paths` Returns: doc. Programs first, then path arguments; how relative paths multiply.
7. `sdk_runner.py` module text: doc. The path is `agent/records/notes/spike-results.md`.
8. `REVIEW_HOOK_TIMEOUT_S`: doc. Names its three hooks (PostToolUse for `Agent|Task` and for Bash, SubagentStop).
9. `calu.db.notify` module text: doc. Six channels in the table, with when each is sent and its payload.
10. `combine_decisions`: doc. A single verdict is returned unchanged.
11. `_question_reason`: doc. One line, the questions joined by "; ".
12. `Bridge._request_session` and the comment in `_attach`: doc. `_attaching` is held from the filing to the end of the attach; `ide.attach` and `ide.detach` wait meanwhile. `ide.start.cancel` takes no lock and ends the wait, so this is not a bug. Test `test_a_detach_waits_for_a_waiting_start_and_its_cancel_still_answers` (tests/db).
13. `HonestyInfo.mode`, `SessionSnapshot.honesty_mode`: doc. Four modes. The generated TS types carry no field texts and did not change.
14. `LspNavigator.start`, `_await_ready`: doc. Names the `initialize` wait and the `FIRST_PROGRESS_S` wait before `START_TIMEOUT_S`.
15. `LoginProtection`: doc. The published password is readable by the users of `published_admin_login`.
16. `doctor._reason`: doc. Says which text it returns for each kind of body.
17. `RunState` comment and `following`: doc. The comment lists the four carried fields; `store_failures` and `stopping` start from their defaults, so the next run counts from zero and can stop again.
18. `Session._exclude_from_states`: doc. "and the write sets'" removed.
19. `Session._follow_command_changes`: doc. The comparison has no time limit; only the search for users is bounded.
20. `_add_changes`: code. Each withdrawn content is added once, also within one part. Test `test_the_changes_of_a_step_name_each_withdrawn_content_once`; fails without the change.
21. `_some`: doc. The example shows five names.
22. `test_a_program_in_the_sandbox_cannot_write_or_reach_the_network`: test. It now tries a connection to a loopback listener of the test (reached outside, refused inside) and checks that `/tmp` inside shows only the way to the project directory.

Also done at the lead's request: `CombinedIndex.referrers` iterates over the places it gave the judge, and a place missing from the answer stays unclear (code; test `test_a_place_the_judges_answer_leaves_out_stays_unclear`, fails without the change). `HonestyReviewer` `verdicts()`: doc on an entry that asks for the whole file of a file shown whole.

## Fixed: the 52 findings of section 5 and the possible bugs of 5.4 (2026-12-06, not committed)

Section 5.1:

1. `bridgeProtocol.ts` header: doc. The diagram names `ide.question.event` and `ide.question.lookup`.
2. `ChatHost.dispatch`: doc. Names the reveal for a `ui.starting` with a string title and without `slow: true`.
3. `ChatHost.onAttached`: doc. Names the reveal; the history and the stored honesty settings load only without `resumed`.
4. `ChatHost.loadStoredHonesty`: doc. Names `honesty.check_human_edits` and `ui.checkHumanEdits`.
5. `ChatHost.onSessionEvent`: doc. "Show" only with several chats, else "Open".
6. `Sessions.attach`: doc. A non-quiet attach with `null` opens the picker when several sessions run.
7. `presetForModel`: doc. `model` is compared trimmed.
8. `setupRows`: doc. Names the "ok" rows and the conditions of both rows.
9. `CodeTools`: doc. A nested worktree is left out of `find_files` and `grep_files`, but readable by path and listed by `changed_files`.
10. `FakeRunner._tool`: doc. Names `tool_succeeded`, `review_write_set` and its note.
11. `ClaudeSdkRunner._translate`: doc. The three cases handled first; `_local_command` consumes a pending slash command.
12. `_unknown_tools_warning`: doc. Only the first tools list is looked at.
13. `LockingConfig.command_wait_s`, `edit_wait_s`: doc, checked in the code. In the PreToolUse hook the wait is capped by the hook's time left minus 30 s (`Session.pre_tool_use`). After a person approved through `ask`, the setting alone limits it (`locks.take(step, None)`). `docs/CONFIGURATION.md` regenerated.
14. `PROVIDER_KEYS`: doc. Names the Logfire token.
15. `doctor` module text: doc. Names `git ls-files` and the start of each language server.
16. `database_findings`: code. A failed query of the migrations is a "schema" finding "cannot be read". Test `test_a_database_whose_schema_cannot_be_read_is_a_finding_and_no_traceback`; it failed with the RuntimeError before.
17. `local_findings` and `store_findings`: doc. Name the self-approval and key-value findings.
18. `StepGate.judge`: doc. The two conditions of the DENY of a compound commit line.
19. `IgnoredFiles.ignored`: doc. After a refusal git is asked once per path of the batch.
20. `HonestyState._review_candidates`: doc. Names the files of the units to judge again.
21. `HonestyState.review_plan`: doc. Only the contents that are not skipped, left out as reviewed or generated are kept.
22. `NavigatorIndex.units_around`: doc. `covers` is not asked; such a file gives "".
23. `MAX_KEPT_HITS`, `SearchMemo.hits`: doc. Bounded at the start of a pass only.
24. `run._listen`: code. `except* OSError`. Test `test_a_taken_port_is_reported_and_ends_a_session_that_stays` (a port that is taken); it failed with an ExceptionGroup before. The docstring names what is caught and what escapes.
25. `Session._instructions`: doc. "" when the shipped file cannot be read.
26. `Session._checker`: doc. `name` is any checker type of a route.
27. `Session._scope_states`: doc. Creates a state, and so extends the scope.
28. `Session._excluded_of`: doc. Names the human-diffs directory.
29. `Session.honesty_graph`: doc. Only the neighbour step runs one request at a time.
30. `Session._review_changes`: doc. Says when `_tell_late` runs and the three returns without it.
31. `Session.honesty_review`: doc. The two callers removed; `_gate_review` and `request_review` named as they are.
32. `Session._emit_honesty`: doc. None sends the mode, the review flag and the worktree names.
33. `Session._narrate_safely`: doc. Names the trace block.
34. `Session._spawn`: doc. Without a task group the work is dropped.
35. `Session._start_traces`: doc. Names the closing of the previous writer.
36. `Session._named_contracts`: doc. Stripped texts; an empty "before" becomes the name.
37. `_combined_result`: doc. The example reads "In the worktree b: ...".
38. `tests/db/test_trust.py` module text: doc. Five things; the announcements and `prune`/`--file`.
39. `test_what_cannot_be_resolved_is_not_certified`: test. Asserts one line of error output.
40. `tools_case`: doc. The link leads to `src/only_main.py`.
41. `test_an_edit_settles_only_the_units_its_checkers_were_shown`: test. Asserts the contract of `fields` before and now in the checker's request.
42. `run_with`: doc. After the first call's pre-check, whatever its verdict.
43. `test_a_doc_comment_changed_by_a_command_...`: doc. The sentence on a second review is replaced by what is asserted: the change is logged once.
44. `test_a_check_is_not_sufficient_where_a_review_is_required`: doc. The comment says the review's record counts again once the user's record is gone.
45. `test_typescripts_server_is_not_believed_while_it_loads_a_project`: doc. The progress is open for 2 s; which calls run before and after.
46. `test_the_general_rule_waits_...`: test. Asserts that the silent case takes less than 5 s.
47. `test_unit_review_sound.py` module text: doc. One test also runs the mode "edits".
48. `test_a_command_is_refused_after_the_saves_of_a_scenario`: doc. "the older mode".
49. `_finish`: doc. Writes nothing and reports success.
50. `test_with_honesty_off_...`: test. Renamed to `test_with_honesty_off_an_outside_worktrees_steps_pass_and_it_gets_no_decoy`, with a docstring and an assertion that no decoy folder is planted there. Not asserted: that the session keeps no honesty state of that worktree. It does keep one with the mode "off"; whether it should is open.
51. `asks` in `test_worktrees.py`: doc. True for any reason the rules ask.

Section 5.3:

52. `WriteSets.measure`: doc. Every checkout the command belongs to; the union of the changes.

Section 5.4:

- `GeneratedRules.file_reason`: bug, fixed. It reads through `_open_regular`. Test `test_a_named_pipe_is_judged_by_its_path_without_waiting_for_a_writer` (a FIFO, 5 s thread timeout); it showed the call blocked before. Side effect of the fix: a symbolic link is judged by its path alone, as in the other reads of `calu.honesty`; test `test_a_link_to_a_generated_file_is_judged_by_its_own_path`.
- `Session._review_checkers`: bug, fixed. The marks are read from the checkout of `_step_root(step)`, where the gate rooted the changeset checkers' tools. Test `test_a_write_set_checkers_mark_relative_to_its_worktree_is_recorded_there` (both worktree places); before the fix the mark on `src/extra.py` landed in no state.
- `_search_file`: bug, fixed. A lexed Python file has its lines split at "\n" only. Test `test_a_form_feed_in_a_python_file_does_not_shift_the_line_numbers`; before, a comment hit was reported and the call was on line 4 instead of 3.
- `_check_command_edits`: no bug. The returns without `_tell_late` add no note; a note from elsewhere is told by its own source or by the end of the turn. No test can show a lost note. Its docstring and that of `_check_dirty_edits` now say when `_tell_late` runs (doc only).
- `kept_use`: doc. Its Raises names the `Resolution.UNKNOWN` assertion; it names the start of the language server.
