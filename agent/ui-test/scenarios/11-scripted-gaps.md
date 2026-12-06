# 11. Scripted scenarios, written to become tests

These scenarios were turned into tests on 2026-12-06. The test names and the two defects
they show (SG3, SG5) are in `agent/ui-test/results-scripted-gaps.md`. The text below is the
brief as it was written before that work.

These need no model. Each names a fixture that exists and the assertion to write, so that
an agent can turn it into a pytest test or a vitest test.

The author of this file read the names and docstrings of the existing tests, not every
body. So the first step of each scenario is the same:

1. Search the named test files for a test that already asserts this.
2. If one exists, record its name in the test plan and write no new test.
3. If none exists, write the test. See it fail with the behaviour switched off, where that
   is possible. Then run the layer.

Rules for the test come from HANDOFF, "To remember". Every claim in a test's name or
docstring needs an assertion that fails if the claim is false. Tests that need the
database are marked `db`.

Run commands, on the host in the checkout:

- `uv run pytest -q tests/unit/FILE.py`
- `PATH=$HOME/.local/bin:$PATH scripts/db-tests.sh tests/db/FILE.py` (never two at once)
- `cd extensions/vscode && npx vitest run test/unit/FILE.test.ts`

---

## SG1. `calu honesty trust` inside a worktree certifies that worktree's HEAD

- **Kind:** scripted. **Priority:** P2. **Minutes:** 30.
- **Why:** the design note lists it under "Limits the builders named": "`calu honesty
  trust` inside a worktree is not tested". DOCUMENTATION offers it as one of three ways to
  certify a worktree.
- **Fixture:** `tests/db/test_trust.py` for the command against the test database. The
  repository fixture with a worktree is in `tests/unit/test_honesty_per_checkout.py`; the
  tests `trust_of_a_worktree_lets_its_waiting_step_run` and
  `the_reason_without_a_baseline_names_the_checkout_and_its_command` build it.
- **Scenario:** a repository with a main checkout at commit A and a worktree at commit B.
  B is no descendant of a trusted commit. Run the command's handler with the worktree as
  the working directory and the revision `HEAD`.
- **Assert:** the stored trusted commit is B, not A. A session whose step waited in that
  worktree then lets the step run.
- **Live counterpart:** PC6, step 3.

## SG2. A rewind inherits the conversation's settings

- **Kind:** scripted. **Priority:** P2. **Minutes:** 20.
- **Why:** `d038bc0b` names a resume and a fork. A rewind (`--fork-before-turn`) is a fork
  with a turn number and takes a different path at the start.
- **Fixture:** `tests/unit/test_conversation_settings.py`, the test
  `a_resume_and_a_fork_inherit_and_a_new_conversation_does_not`.
- **Scenario:** a conversation sets `honesty.mode` "enforce" and `claude.effort` "high".
  Start a run that branches off before turn 2.
- **Assert:** the new run's own settings equal the original's. Its effort is "high".

## SG3. A worktree is removed while its review runs

- **Kind:** scripted. **Priority:** P2. **Minutes:** 40.
- **Why:** S2 covers a worktree that is gone at the next step
  (`a_worktree_whose_directory_is_gone_is_no_checkout`). The review's "Not checked" lists
  concurrent reviews with real timing. A review that reads a directory which vanishes must
  end, and must not leave "review running" set for a checkout that no longer exists.
- **Fixture:** `tests/unit/test_honesty_per_checkout.py`. The test
  `a_step_waits_for_the_running_review_of_its_own_checkout_only` holds a review open on an
  event.
- **Scenario:** hold the review of worktree B open. Remove B's directory and its git
  record. Release the review. Then send a command in the main checkout and a refresh of
  the checkouts.
- **Assert:** no exception leaves the session. The main checkout's command passes. The
  state has no entry for B. No review flag for B stays set.
- **Live counterpart:** PC9.

## SG4. A file that a merge deletes: the documented limit, pinned

- **Kind:** scripted. **Priority:** P3. **Minutes:** 30.
- **Why:** `80691885`, "Limits": "A file that a move deletes gets no entry. Code that still
  uses it is not judged again because of the deletion." A test should state the limit, so
  that a later change of it is a decision and not an accident.
- **Fixture:** the merge scenarios of `tests/unit/test_honesty_per_checkout.py`
  (`after_a_merge_a_caller_only_the_main_checkout_has_is_judged_again`).
- **Scenario:** the merged branch deletes `store.py`. The main checkout has a caller.
- **Assert:** `settle_moved` creates no entry for the deleted path. Mark the test with the
  limit's wording in its docstring. Do not mark it as an expected failure: it asserts what
  the code does today.

## SG5. A save the editor reports during a command is not the command's change

- **Kind:** scripted. **Priority:** P2. **Minutes:** 40.
- **Why:** `tests/unit/test_ide_user_edit.py` shows that a reported user write is kept out
  of the write set. `tests/unit/test_write_attribution.py` covers agents only. No test
  named there joins the two: a `files.user_edit` during a command, then the look after the
  command.
- **Fixture:** the session harness of `test_write_attribution.py`.
- **Scenario:** the main agent runs a command. While it runs, the file's content changes
  and the session gets `files.user_edit` for that path.
- **Assert:** the look after the command gives Claude no note worded "a shell command of
  yours" for that file. Record in the test's docstring what happens to the file instead:
  unreviewed, or checked as the person's save when `honesty.check_human_edits` is on.
- **If the assertion fails:** that is a finding for the owner, not a test to bend. The
  design's rule 4a gives such a change to the command when nothing else explains it.
- **Live counterpart:** AT6, case A.

## SG6. The honesty menu shows no "stored" note while the conversation holds its own mode

- **Kind:** scripted (vitest). **Priority:** P2. **Minutes:** 20.
- **Why:** AO9: "the 'stored' chip stays away while the conversation holds its own mode".
  The function is `honestyStoredNote(h, view.honestyStored, view.conversation)` in the
  webview's shared code.
- **Fixture:** `extensions/vscode/test/unit/viewState.test.ts`. The function is exported by
  `extensions/vscode/src/shared/viewState.ts`. That test file already names the function,
  so read its cases first.
- **Scenario and assert:**
  - Stored mode "track", session mode "enforce", the conversation's own `honesty.mode`
    is "enforce": the function returns no note.
  - The same without an own value: it returns the note.
  - Stored "track", own "track", session "track": no note.
- **Live counterpart:** CS1, step 5.

## SG7. `/trust` with the path of an outside worktree, in each client's parser

- **Kind:** scripted. **Priority:** P2. **Minutes:** 30.
- **Why:** S1. DOCUMENTATION: "A worktree inside `.claude/worktrees/` goes by its directory
  name. Any other worktree goes by its path." The test of S1 types the nested form into
  the line client's parser.
- **Fixture:** the test of S1 in `tests/unit/test_honesty_per_checkout.py`
  (`the_reason_without_a_baseline_names_the_checkout_and_its_command`), and the parser
  tests of the full-screen client and of the extension's slash commands.
- **Scenario:** the waiting step's text for an outside worktree at `/tmp/x/out`.
- **Assert:** the command in the text, typed into the line client's parser, the
  full-screen client's parser and the extension's parser, gives the same pair: that
  worktree, the revision `HEAD`. A path with a space must be handled or refused with a
  clear message; assert which.

## SG8. With honesty off, does the session keep a state for a worktree it touched?

- **Kind:** scripted. **Priority:** P3. **Minutes:** 20.
- **Why:** the fix record of `honesty-review-80691885.md`, item 50: "Not asserted: that the
  session keeps no honesty state of that worktree. It does keep one with the mode 'off';
  whether it should is open."
- **Fixture:** `tests/unit/test_worktrees.py`, the test
  `with_honesty_off_an_outside_worktrees_steps_pass_and_it_gets_no_decoy`.
- **Scenario:** the same run.
- **Assert:** write down the present behaviour as an assertion on the number of states
  the session holds. Put the open question into the docstring and into the test plan, so
  that the owner can decide it.
