# 12. Codalu: the three modes in the settings dialogs

Why this file: the owner asked on 2026-12-18 that a person can switch among the values of
`honesty.codalu.mode` in the settings dialog of the VSCode extension and in the web
interface. The recorded runs were made with a fourth mode, "shadow", which is gone since
2026-12-22 (requirement 125), and with the default "outline". The texts below are for the
three modes and the default "enforce"; they have not been run yet.

| Mode | Outlines of files | Who decides which code is judged again |
|---|---|---|
| `off` | none | the word search |
| `outline` | from codalu | the word search |
| `enforce` (the default) | from codalu | codalu |

What is tested below the UI already: the setting and its default
(`tests/unit/test_codalu_enforce.py`), the web form's select (`tests/db/test_web.py`), the
row the editor bridge sends (`tests/db/test_ide_bridge_db.py`) and the dialog's model of
that row (`extensions/vscode/test/unit/settings.test.ts`). These scenarios show the same in
the real dialogs, and that both dialogs change one stored value.

Every scenario here is of the kind "UI scripted": the scripted backend of `00-common.md`,
section 2. No model, no key, no real Claude Code. Read `README.md` for the safety rules
and `00-common.md` for the desktop (`calu-uitest-3`), `$D`, `X` and `sc_db`.

**Before the first scenario**

1. Build the extension from this checkout and install it in the desktop, as the skill
   `ui-testing-with-cua` says ("VSCode extension"); the share is
   `~/.cache/calu-uitest-3/share`.
2. `$D shell 'bash /workspace/calu/uitest/setup-demo.sh'`: the desktop's calu is then this
   checkout's working tree.
3. Note the stored value: `X 'calu config list | grep honesty.codalu'`. If
   `honesty.codalu.mode` is set, unset it (`X 'calu config unset honesty.codalu.mode'`) and
   say so in the record. Leave `honesty.codalu.binary` as it is and note its value: the
   scenarios need to know whether the desktop's calu has the program
   (`X 'calu doctor ~/work/demo | grep -i codalu'`).

**How to read the stored value.** `X 'calu config list | grep honesty.codalu.mode'` prints
the value in force and whether it is set. To confirm by the executor: the exact form of
that line. `sc_db "select value from config where key = 'settings'"` shows the stored
JSON; the mode is under `honesty` → `codalu` → `mode`, and is absent while unset.

---

## MS1. The VSCode settings dialog offers the three modes

- **Kind:** UI scripted. **Priority:** P1. **Minutes:** 15.
- **Why:** the owner's requirement. The dialog builds its rows from what calu sends, so a
  nested setting that the dialog cannot show would only be seen here.
- **Steps:**
  1. In VSCode open the calu settings dialog (the gear of the calu view, or the command
     palette: "calu: Settings"). To confirm by the executor: the command's exact title.
  2. Choose "All settings" in the dialog's navigation and scroll to the section "Honesty".
     Find the row "Codalu › mode". Screenshot.
  3. Type `codalu` into the dialog's search field. Screenshot.
  4. Open the row's select. Screenshot of the open list.
  5. Choose `outline`. Wait for the save status. Read the stored value in the desktop.
  6. Choose `off`, then `enforce`, and read the stored value after each.
  7. Use the row's reset (the control that returns a modified row to its default). Read
     the stored value.
- **Expect:**
  - Step 2: the row exists in the section "Honesty", shows `enforce`, and is not marked
    as modified. Its description names all three modes.
  - Step 3: the search leaves the codalu rows (`Codalu › mode`, `Codalu › binary`) and
    hides unrelated sections.
  - Step 4: the list holds exactly `off`, `outline`, `enforce`, in this order, and no empty
    entry.
  - Steps 5 and 6: after each choice the dialog reports the save, the row shows the chosen
    value and is marked as modified (also for `enforce`, which is then a stored value
    equal to the default), and the stored value is the chosen one.
  - Step 7: the row shows `enforce`, is not marked as modified, and the stored JSON has
    no `mode` under `honesty.codalu`.
- **Pass:** all of the above. **Fail:** a missing row, another list of values, a choice
  that is not stored, or a stored value that differs from the one shown.
- **Clean up:** the mode is unset (step 7).

## MS2. The web settings form offers the three modes, and both dialogs show one value

- **Kind:** UI scripted. **Priority:** P1. **Minutes:** 20.
- **Why:** the owner's requirement names both dialogs. They read one store, so a value
  set in one must show in the other.
- **Setup:** `calu web` in the desktop and a browser on it, as `00-common.md` says under
  "The web chat pane" (the web password, tmux, chromium), but open the address
  `http://calu.localhost:8800/settings` instead of the pane.
- **Steps:**
  1. On the settings page find the field `honesty.codalu.mode` (the group "codalu" of
     the honesty pane). Screenshot with the select open.
  2. Choose `outline` and save the page. Reload the page. Screenshot.
  3. Read the stored value in the desktop.
  4. In VSCode, reload the settings dialog (close and open it) and look at the row
     "Codalu › mode". Screenshot.
  5. In the VSCode dialog choose `off`. Reload the web page. Screenshot.
  6. On the web page use the field's "Reset" link and save. Read the stored value, and
     look at the VSCode row after reopening the dialog.
- **Expect:**
  - Step 1: the select offers `off`, `outline`, `enforce` and no empty entry. While nothing
    is stored it selects `enforce` and shows neither the badge "modified" nor "Reset"; both
    appear for a stored value.
    Known from the run of 2026-12-18: the select then had an empty entry "—", and saving
    it was refused, for every dropdown of a setting without an empty value. Fixed the same
    day: such a dropdown has no empty entry. `claude.effort`, which may be empty, keeps
    its "—".
  - Steps 2 and 3: after the reload the select shows `outline`, and the stored value is
    `outline`.
  - Step 4: the VSCode row shows `outline`, marked as modified.
  - Step 5: the web page shows `off`.
  - Step 6: the stored JSON has no `mode` under `honesty.codalu`, and the VSCode row
    shows `enforce`, not modified.
- **Pass:** all of the above. **Fail:** a value that one dialog stores and the other does
  not show, or a mode missing from the web select.
- **Clean up:** the mode is unset (step 6). Stop `calu web` and the browser
  (`pkill -f 'calu we[b]'`, `pkill -f 'chromium-pan[e]'` or the profile name used).

## MS3. The start-up warning names the mode in force

- **Kind:** UI scripted. **Priority:** P2. **Minutes:** 15.
- **Why:** the default changed, and the warning quotes the mode. CD2 of `07-codalu.md`
  tested this with a real Claude Code while "shadow" was the default.
- **Setup:** a calu without the codalu program for runs A and B. If the desktop's calu
  has the program through `honesty.codalu.binary`, note the value and unset it for A and
  B (`X 'calu config unset honesty.codalu.binary'`), and set it again for run C. If the
  program is inside calu's package, name a missing file instead for A and B:
  `X 'calu config set honesty.codalu.binary /nonexistent/codalu'`.
  The honesty mode must not be "off": `X 'calu config set honesty.mode track'`.
- **Steps:** for each run start a new scripted session in `~/work/demo` from VSCode with
  the first message `scenario: tour`, and read the first lines the chat shows before the
  script's own text.
  1. Run A: no program, codalu mode unset.
  2. Run B: no program, `X 'calu config set honesty.codalu.mode off'`.
  3. Run C: with the program, codalu mode unset again
     (`X 'calu config unset honesty.codalu.mode'`).
- **Expect:**
  - Run A: one warning that starts "honesty.codalu.mode is 'enforce', but there is no
    codalu program at" and names `install.sh` and `calu upgrade`.
  - Runs B and C: no such warning.
- **Pass:** all three. **Fail:** a warning in B or C, none in A, or another mode named.
- **Known from the run of 2026-12-18:** the VSCode chat shows none of a session's
  start-up warnings, and neither the scripted server's output nor `serve.log` has them.
  Read them with `calu attach --plain` in the session's directory: it prints them as
  `[warning]` lines. The extension leaves `log` events out of a replay, and the session
  has sent these before the editor attaches (`test-plan.md`, section AT).
- **Clean up:** restore `honesty.codalu.binary` and `honesty.mode` to what they were.

## MS4. `calu doctor` says how to get the program

- **Kind:** UI scripted (a command in the desktop, no session). **Priority:** P3.
  **Minutes:** 5.
- **Why:** the advice changed with `install.sh`, which now builds the program by default.
- **Steps:**
  1. Without the program (as in MS3, run A): `X 'calu doctor ~/work/demo'`. Keep the
     `codalu` finding.
  2. With the program: the same command.
- **Expect:**
  - Step 1: the finding `codalu` is printed as a `note` (it is not essential), not as
    `ok`. Its advice says that `install.sh` builds the
    program into calu's package and that `calu upgrade` runs that script again. It does
    not name the option `--with-codalu`.
  - Step 2: the finding is ok and names the program, the files and the units it read.
- **Pass:** both. **Fail:** the old advice, or a finding that is ok without the program.

## MS5. A scripted session runs the same after each switch of the mode

- **Kind:** UI scripted. **Priority:** P3. **Minutes:** 20.
- **Why:** a switch in the dialog reaches the next session, and no mode breaks it. What a
  mode does needs a live session (`07-codalu.md`, CD3 and CD5): the scripted edits do not
  reach the file, no review runs and no `codalu serve` process starts.
- **Setup:** with the program. The honesty checker enabled and `honesty.mode` "track", as
  the scripted scenario `honesty` needs (`uitest/fake_server.py`, its docstring).
- **Steps:** for each mode, in the order `enforce` (unset), `outline`, `off`:
  1. Set the mode **in the VSCode settings dialog** (the row of MS1), not with the
     command line.
  2. Start a new scripted session in `~/work/demo` with the first message
     `scenario: honesty` and let both turns run.
- **Expect:** in every mode the mark opens in turn 1 and is gone after turn 2.
- **Pass:** the same course in all three modes. **Fail:** a session that fails after a
  switch.
- **Known from the run of 2026-12-06:** D4 of `agent/ui-test/results-ui-scripted.md`: the
  fake reviewer answered a "units" review in the old shape, so a scripted review failed
  while `honesty.judging` was "units". If that still shows, record it, set
  `honesty.judging` to "edits" for this scenario, and say so.
- **Clean up:** unset the mode, restore the honesty checker's state and `honesty.mode`.

---

## What these scenarios do not cover

- A review that judges unit by unit with a real model in the mode "outline". The live
  scenarios of `07-codalu.md` use the default, "enforce".
- `install.sh` itself. It was run for real outside the desktop (`HANDOFF.md`).
- The second check of a command a person allowed, with locking on. It is tested with a
  scripted checker (`tests/unit/test_call_locks_recheck.py`).
