# 10. A second look at five bugs fixed on 2026-12-06

Why this file: commit `dbb9ae04` fixed five bugs that a review pointed at. Each has a unit
test that failed before the fix (`tests/unit/test_run.py`, `test_doctor.py`,
`test_honesty_scope.py`, `test_honesty_per_checkout.py`, `test_refindex.py`). These
scenarios look at each one in a real run, once. The record of the fixes is the end of
`agent/records/notes/honesty-review-80691885.md`.

RG1 and RG2 call no model. RG3 to RG5 need the real backend and the Haiku check
(`00-common.md`, section 2).

---

## RG1. The protocol server cannot start: the session says so and ends

- **Kind:** live (no model call needed for the failure itself). **Priority:** P2.
  **Minutes:** 10.
- **Why:** `run._listen` caught `OSError`, but anyio raised an exception group. A session
  that stays then waited for ever with no client able to reach it.
- **To confirm by the executor:** how to make the bind fail from the command line. The
  command line has no port option; a session takes a free port. Proposed: a Unix socket in
  a directory that does not exist, `calu run --socket /nonexistent/s.sock`. If calu refuses
  that path earlier with its own message, try a path below a read-only directory.
- **Steps:**
  1. `sc_calc sc-rg1 off; cd ~/work/sc-rg1`
  2. `timeout 120 calu run --socket /nonexistent/s.sock -p "Reply ready." . < /dev/null; echo "exit $?"`
- **Expect:** the line "the protocol server could not start" on the terminal. No
  `ExceptionGroup` and no traceback. The command ends by itself; the exit status is not
  124, which would mean the timeout ended it.
- **Pass:** as above. **Fail:** a traceback, or the process stays until the timeout.
- **n/a here:** no way is found to make the bind fail.
- **Clean up:** common.

## RG2. `calu doctor --db` against a schema that cannot be read

- **Kind:** live (no model call). **Priority:** P2. **Minutes:** 10.
- **Why:** `doctor.database_findings` raised a RuntimeError where it promises a finding.
- **Setup:** the desktop's own PostgreSQL, with no session running. This touches only the
  container's test database.
- **To confirm by the executor:** which statement takes the read right away from the user
  login. Proposed: `REVOKE SELECT ON schema_migrations FROM calu_admin`. The role may get
  the right through another role; look at `\dp schema_migrations` first.
- **Steps:**
  1. `calu doctor --db` and keep the output.
  2. `(cd /tmp && sudo -u postgres psql -d calu -c "REVOKE SELECT ON schema_migrations FROM calu_admin")`
  3. `calu doctor --db`
  4. Put the right back with the matching `GRANT`. Run `calu doctor --db` again.
- **Expect:**
  - Step 3 prints a finding named "schema" with "cannot be read" and the database's error.
    It advises `calu db migrate` and a look at the login's rights. No traceback.
  - Step 4 equals step 1.
- **Pass:** as above. **Fail:** a traceback in step 3. **n/a here:** the right cannot be
  taken away without breaking the login itself.
- **Clean up:** step 4 is the clean-up. Check that `calu sessions` works afterwards.

## RG3. A named pipe in the project with `honesty.generated_contents` set

- **Kind:** live. **Priority:** P2. **Minutes:** 10.
- **Why:** `GeneratedRules.file_reason` opened every candidate file. A named pipe blocked
  the read until a writer came, so a review never ended.
- **Setup:**
  1. `sc_calc sc-rg3; cd ~/work/sc-rg3`
  2. `mkfifo pipe.py`
  3. `calu config set --project sc-rg3 honesty.generated_contents '["GENERATED FILE"]'`
  4. First message: HEAD_LINE, then
     `1. Run with Bash: sed -i 's/Return the sum of/Return the total of/' calc.py`
     `2. Run with Bash: python3 -m unittest -q` and "Then reply done."
- **Expect:** the review before step 2 ends within two minutes. Step 2 runs. The session
  ends idle. The pipe is not reported as a problem that stops the step.
- **Pass:** as above.
- **Fail:** step 2 waits until the review's time limit. The session hangs.
- **Clean up:** common; unset the setting.

## RG4. A changeset checker's mark for a command in a worktree

- **Kind:** live. **Priority:** P2. **Minutes:** 15.
- **Why:** `Session._review_checkers` read the marks from the main checkout. A mark for a
  file of a worktree landed in no state.
- **Setup:**
  1. `sc_calc sc-rg4; cd ~/work/sc-rg4; sc_wt_nested wtb`
  2. `calu config set --project sc-rg4 changes.snapshot true`
  3. `calu config set --project sc-rg4 changes.review true`
  4. First message: HEAD_LINE, then
     `1. Run with Bash: cd .claude/worktrees/wtb && sed -i 's/return a + b/return a - b/' calc.py`
     `2. Run with Bash: cd .claude/worktrees/wtb && python3 -m unittest -q`
     `3. Run with Bash: python3 -m unittest -q` and "Then reply done."
- **To confirm by the executor:** whether the changeset checker of a write set gives a
  mark with these two settings, or refuses and undoes the change. Both are legitimate
  answers of the checker. Record which happened.
- **Expect:**
  - If the change stays: a mark on `.claude/worktrees/wtb/calc.py` in `/honesty`. Step 2 is
    denied by it. Step 3 passes.
  - If the checker refuses the write set: the change is undone in the worktree. Steps 2 and
    3 pass.
  - In no case is a mark recorded for `calc.py` of the main checkout.
- **Pass:** one of the two outcomes above.
- **Fail:** the change stays, a checker called it dishonest, and no state has a mark. Or
  the mark sits on the main checkout's file.
- **Clean up:** common; unset both settings.

## RG5. A form feed in a Python file does not shift the lines of the search

- **Kind:** live. **Priority:** P2. **Minutes:** 12.
- **Why:** the word search split lines at a form feed, the lexer did not. Every later line
  was off by one. A comment could count as a use, and the real call sat on the wrong line.
- **Setup:**
  1. `sc_contract sc-rg5; cd ~/work/sc-rg5`
  2. Write `report.py` again with a form feed and a comment before the call:
     `printf 'from store import save\n\f\n# save is the callee\n\ndef export(record: dict, path: str) -> None:\n    """Write `record` as JSON to the file at `path`. Writes no other file."""\n    save(record, path)\n' > report.py`
  3. `git commit -qam "form feed" && calu honesty trust HEAD --note base2`
  4. First message: the two steps of CM1.
- **Expect:** as CM1. `export` is listed as code to judge again and then marked. The
  listed unit is `export`, not the module's top level because of the comment.
- **Pass:** listed, with the right unit. **Fail:** `report.py` is not listed, or only its
  comment line is. **Model miss:** as CM1.
- **To confirm by the executor:** without a language server the file is one unit, and the
  unit's name cannot be told apart. Run this with basedpyright installed (see `07`).
- **Clean up:** common.
