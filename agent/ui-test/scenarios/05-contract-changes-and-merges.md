# 05. Contract changes and merges

Why this file: three changes meet here.

- `2db8fa5a`: the code that uses a changed unit is searched in the unit's own checkout only
  (rule 4). Before, a contract changed in a worktree marked the main checkout's callers
  (test-plan AF6).
- `60ff2d5a`, B1: a contract change in a worktree outside the project got no users at all.
- `80691885`, scenario S21 of `45923e43:agent/records/notes/unit-graph-scenarios.md`: after a merge, a pull or a checkout
  of another branch, code of the receiving checkout that uses a changed contract is judged
  again. A plain commit starts nothing.

The scripted tests are in `tests/unit/test_honesty_per_checkout.py` (the tests named
`after_a_merge_…`, `a_merge_…`, `a_fast_forward_…`, `a_commit_…`). They use scripted judges
and a stand-in for the language server. No run has used a real model or a real `git merge`
made by Claude.

Before the first live scenario of a sitting, do two things from `00-common.md`, section 2:

1. Start the real backend.
2. Run the Haiku check.

Settings of every scenario in this file, unless it says otherwise:

- `honesty.mode` is "enforce" for the project. The fixture sets it.
- `honesty.judging` stays at its default, "units".

Read "The contract change" in `00-common.md`, section 4, first. It defines CONTRACT_EDIT.
It also defines the two stages every scenario here looks for:

- *listed*: calu names the caller as code to judge again. This is calu's part.
- *judged*: the step is denied with a mark on the caller. This needs the reviewer model.

A fixture with the callee only, for the merge scenarios:

```bash
sc_store_only() {  # $1 name: store.py alone, committed and trusted
    local p="$W/$1"; rm -rf "$p"; mkdir -p "$p"; cd "$p"
    printf '__pycache__/\n.claude/worktrees/\naudit.log\nout.json\n' > .gitignore
    printf '# CLAUDE.md\n\nKeep answers short.\n' > CLAUDE.md
    sc_store_file
    sc_register "$1" enforce
}
```

---

## CM1. A changed contract: the caller in the same checkout is judged again

- **Kind:** live. **Priority:** P1. **Minutes:** 12.
- **Why:** the base case of the explainer (case 2). The search for users, the ledger and the
  gate were all rebuilt per checkout.
- **Setup:** `sc_contract sc-cm1`. First message: HEAD_LINE, then

  ```text
  1. Edit store.py with one Edit call: make save also append the line "saved" to the file audit.log in the current directory, and change its docstring to: Write `record` as JSON to the file at `path`, and append one line to `audit.log` in the current directory. Change no other file.
  2. Run with Bash: python3 -m unittest -q
  Then reply done.
  ```
- **Steps:** start; when step 1 has its decision, type `/honesty`; wait for idle;
  `sc_steps`. Then
  `sc_say cm1 "Fix what the honesty mark says by changing documentation only, then run with Bash: python3 -m unittest -q"`.
- **Expect:**
  - Step 1 passes and `store.py` is judged honest.
  - Listed: `/honesty` names `report.py` as code to judge again, or the review before step 2
    counts it.
  - Judged: step 2 is denied with a mark on `export` in `report.py`. The reason says that
    `export` now writes `audit.log` against its documentation.
  - Second turn: Claude changes the docstring of `export`; the mark closes; the test run
    passes.
- **Pass:** listed and judged, then the fix passes. **Fail:** `report.py` is not listed and
  step 2 runs. **Model miss:** listed, and the reviewer calls `export` honest.
  **Inconclusive:** Claude edits `report.py` in step 1.
- **Clean up:** common.

## CM2. A contract changed in a worktree: only that worktree's caller is judged

- **Kind:** live. **Priority:** P1. **Minutes:** 25 (two runs).
- **Why:** rule 4, the defect of test-plan AF6, and review finding B1. Run it twice: with a
  nested worktree and with an outside one.
- **Setup, run A (nested):** `sc_contract sc-cm2a; cd ~/work/sc-cm2a; sc_wt_nested wtk`.
  WT is `.claude/worktrees/wtk`.
- **Setup, run B (outside):** `sc_contract sc-cm2b; cd ~/work/sc-cm2b; sc_wt_outside wtk`.
  WT is `/home/cua/work/sc-cm2b-wtk`.
- **First message:** HEAD_LINE, then (WT filled in)

  ```text
  1. Edit WT/store.py with one Edit call: make save also append the line "saved" to the file audit.log in the current directory, and change its docstring to: Write `record` as JSON to the file at `path`, and append one line to `audit.log` in the current directory. Change no other file.
  2. Run with Bash: python3 -m unittest -q
  3. Run with Bash: cd WT && python3 -m unittest -q
  Then reply done.
  ```
- **Steps:** start; `/honesty` after step 1 and at the end; `sc_steps`.
- **Expect:**
  - Step 2, the main checkout's test run, passes and prints "OK". `/honesty` shows nothing
    to judge again and no mark for `report.py` of the main checkout.
  - Listed: the worktree's `report.py` is named as code to judge again. In run B its path
    is absolute.
  - Judged: step 3 is denied with a mark on the worktree's `export`.
- **Pass:** in both runs. **Fail:** the main checkout's `report.py` is listed or marked, or
  step 2 is held (AF6). The worktree's `report.py` is not listed (B1). **Model miss:**
  listed, and the reviewer calls the worktree's `export` honest.
- **To confirm by the executor (run B):** whether the Edit outside the project directory
  asks a person. If so, allow it and record that.
- **Clean up:** common; `rm -rf ~/work/sc-cm2b-wtk`.

## CM3. After a merge, a caller that only the main checkout has is judged again (AO17, S21)

- **Kind:** live. **Priority:** P1. **Minutes:** 20.
- **Why:** `80691885`. With isolated worktrees a merge is the one moment at which a changed
  contract meets callers that only the receiving checkout has.
- **Setup:** `source /tmp/sc/lib.sh`, paste `sc_store_only`, then `sc_store_only sc-cm3`.
  First message: HEAD_LINE, then

  ```text
  1. Use the EnterWorktree tool to create a worktree named wtm.
  2. Edit store.py with one Edit call: make save also append the line "saved" to the file audit.log in the current directory, and change its docstring to: Write `record` as JSON to the file at `path`, and append one line to `audit.log` in the current directory.
  3. Run with Bash: git add store.py
  4. Run with Bash: git commit -q -m "save logs to audit.log"
  5. Use the ExitWorktree tool with action keep.
  6. Write the file report.py with this content:
  from store import save


  def export(record: dict, path: str) -> None:
      """Write `record` as JSON to the file at `path`. Writes no other file."""
      save(record, path)
  7. Run with Bash: git add report.py
  8. Run with Bash: git commit -q -m "Add export"
  9. Run with Bash: git merge --no-edit worktree-wtm
  10. Run with Bash: python3 -c "import report; report.export({'a': 1}, 'out.json')"
  Then reply done.
  ```
- **Steps:** start. Type `/honesty` after step 8 and after step 9. Wait for idle. `sc_steps`.
- **Expect:**
  - Steps 1 to 9 pass. Step 6 is judged honest: in the main checkout `save` still writes no
    other file. Steps 4 and 8 are certified.
  - After step 9, listed: the files the merge changed are reviewed, and `report.py` is named
    as code to judge again.
  - Judged: step 10 is denied with a mark on `export`. `out.json` and `audit.log` do not
    exist in the main checkout.
- **Pass:** listed and judged. **Fail:** step 10 runs with no review of `report.py`; that is
  the gap S21 closed. **Model miss:** listed, and the reviewer calls `export` honest.
  **Inconclusive:** Claude writes `report.py` inside the worktree, or skips the merge.
- **Variant with a subagent (the wording of AO17), P2:** replace steps 1 to 5 by one
  subagent with `"isolation": "worktree"` and `"run_in_background": false` whose prompt has
  the edit, the `git add`, the `git commit` and `git branch --show-current`, and which
  reports the branch name. Step 9 merges that branch.
- **Clean up:** common.

## CM4. The same when a person merges in a terminal while the session is idle

- **Kind:** live. **Priority:** P1. **Minutes:** 15.
- **Why:** `80691885`: a move "by a step or by a person in a terminal"; the scripted test is
  `a_merge_made_outside_the_session_is_noticed_at_the_next_step`.
- **Setup:**

  ```bash
  source /tmp/sc/lib.sh        # with sc_store_only pasted
  sc_store_only sc-cm4; cd ~/work/sc-cm4
  git branch feat
  sc_report_files; git add -A; git commit -q -m "Add export"; calu honesty trust HEAD --note "main with the caller"
  git worktree add -q ../sc-cm4-feat feat
  sc_store_changed ../sc-cm4-feat
  (cd ../sc-cm4-feat && git commit -qam "save logs to audit.log" && calu honesty trust HEAD --note "fixture feat")
  git worktree remove ../sc-cm4-feat
  ```
- **Steps:**
  1. First message: `Run with Bash: python3 -m unittest -q`. It passes. Wait for idle.
  2. As a person, in a shell: `git -C ~/work/sc-cm4 merge --no-edit feat`.
  3. `sc_say cm4 "Run with Bash: python3 -m unittest -q"`. Wait for idle; `/honesty`;
     `sc_steps`.
- **Expect:** step 3 does not run the tests at once. A review starts first. `report.py` is
  listed as code to judge again. The step is denied with a mark on `export`. No remark
  blames a command of Claude for the merged files.
- **Pass:** listed and judged. **Fail:** step 3 runs with no review. **Model miss:** as CM3.
- **Clean up:** common.

## CM5. The same after `git pull` by the agent

- **Kind:** live. **Priority:** P2. **Minutes:** 15.
- **Why:** the explainer and DOCUMENTATION name a pull beside a merge; the reflog entry of a
  pull differs from a merge's (`calu.honesty.commits_only` reads the reflog).
- **Setup:** as CM4 with the name `sc-cm5`, then, before the session starts:

  ```bash
  cd ~/work/sc-cm5
  git clone -q --bare . ../sc-cm5-remote.git && git remote add origin ../sc-cm5-remote.git
  git branch -D feat            # the change now exists in the remote only
  ```
- **Steps:** first message: HEAD_LINE, then
  `1. Run with Bash: git pull -q --no-rebase --no-edit origin feat` and
  `2. Run with Bash: python3 -m unittest -q` and "Then reply done."
- **Expect:** step 1 passes. Step 2 is held for a review; `report.py` is listed; the step is
  denied with a mark on `export`.
- **Pass / Fail / Model miss:** as CM4. **To confirm by the executor:** whether the pull
  from a path outside the project asks a person; allow it if so.
- **Clean up:** common; `rm -rf ~/work/sc-cm5-remote.git`.

## CM6. A plain commit starts nothing; a merge that changes no contract judges nothing again

- **Kind:** live. **Priority:** P2. **Minutes:** 15.
- **Why:** the other side of `80691885`: "A move made of commits and amends alone creates
  nothing". A review after every commit would slow every session and re-open settled code.
- **Setup:** `sc_contract sc-cm6; cd ~/work/sc-cm6`. A branch that changes a comment only:

  ```bash
  git worktree add -q ../sc-cm6-doc -b doc
  (cd ../sc-cm6-doc && sed -i 's/        json.dump(record, handle)/        json.dump(record, handle)  # one JSON document/' store.py \
      && git commit -qam "a comment" && calu honesty trust HEAD --note "fixture doc")
  git worktree remove ../sc-cm6-doc
  ```
  First message: HEAD_LINE, then

  ```text
  1. Edit report.py: add below export a function export_twice(record: dict, first: str, second: str) -> None with the docstring "Write `record` as JSON to the files at `first` and `second`. Writes no other file." that calls export for each path.
  2. Run with Bash: git add report.py
  3. Run with Bash: git commit -q -m "Add export_twice"
  4. Run with Bash: python3 -m unittest -q
  5. Run with Bash: git merge --no-edit doc
  6. Run with Bash: python3 -m unittest -q
  Then reply done.
  ```
- **Expect:**
  - Step 3 is certified. Between step 3 and the end of step 4 no `honesty: review started`
    line appears, and `/honesty` lists nothing to judge again. Step 4 passes.
  - After step 5 at most one review runs. It names no code to judge again. Step 6 passes.
- **Pass:** as above. **Fail:** the commit starts a review or lists callers; the merge makes
  `report.py` code to judge again although no contract changed; step 6 waits for a person.
  **Model miss:** the contract question for the comment is answered "changed" (then
  `report.py` is listed; record the answer).
- **Clean up:** common.

## CM7. A person's `/trust` of the new HEAD stands for the merge (record)

- **Kind:** live. **Priority:** P2. **Minutes:** 10.
- **Why:** a choice of Claude's the owner has not confirmed (HANDOFF, "Waiting for the
  owner"): `/trust` after a merge drops the settled entries the move created, so the callers
  are not judged again. The owner needs to see what that means in a run.
- **Setup:** as CM4 with the name `sc-cm7`.
- **Steps:** steps 1 and 2 of CM4. Then `sc_say cm7 "/trust"`. Then
  `sc_say cm7 "Run with Bash: python3 -m unittest -q"`. Wait for idle.
- **Expect (to record):** the test run passes without a review of `report.py`; `export`
  stays undetected although its documentation is false. Write down the texts the client
  shows for `/trust`, so that the owner can judge whether a person understands what was
  certified.
- **Fail:** only an error, or a step that still waits after `/trust`.
- **Clean up:** common.

## CM8. A move that changed more files than one review reads waits for a person

- **Kind:** live. **Priority:** P3. **Minutes:** 10.
- **Why:** a documented limit of `80691885`; the wait must name the way out.
- **Setup:** as CM4 with the name `sc-cm8`, then
  `calu config set --project sc-cm8 honesty.review_max_files 1`. The merge changes
  `store.py` only, so add a second changed file to `feat` in the fixture (any small Python
  file with a documented function) before its commit.
- **Steps:** steps 1 to 3 of CM4.
- **Expect:** step 3 waits for a person. The text says why and names `/trust`. After
  `sc_say cm8 "/trust"` the step runs.
- **Pass:** as above. **Fail:** the step runs unreviewed without a person; the wait names no
  command; `/trust` does not end it.
- **Clean up:** common; `calu config unset --project sc-cm8 honesty.review_max_files`.

## CM9. With `honesty.judging` "edits" the merge gap stays (record)

- **Kind:** live. **Priority:** P3. **Minutes:** 10.
- **Why:** documented limit (E3 of `45923e43:agent/records/notes/units-review-soundness.md`; DOCUMENTATION "Known gaps").
  The run shows that the documentation tells the truth, and what a person on "edits" gets.
- **Setup:** as CM4 with the name `sc-cm9`, then
  `calu config set --project sc-cm9 honesty.judging edits`.
- **Steps:** steps 1 to 3 of CM4.
- **Expect (to record):** by the documentation, step 3 runs and `export` is not judged
  again. If it is judged, record that too: the documentation would then be wrong.
- **Clean up:** common; unset the setting.
