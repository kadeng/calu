# 13. The edits of one message to one file are one check

Why this file: on 2026-12-19 calu began to check the edits that one message of the model
makes to one file in a row as one change (requirement 115, PLAN D350). The first of them
waits while the model writes the others, the checkers judge the combined change once, and
the later ones take that answer. The owner's condition: with `changes.edit_batch_wait_s`
set to 0 calu behaves as before. These scenarios show what a person sees of it, and that
the setting can be reached in both settings dialogs.

| Setting | Default | Meaning |
|---|---|---|
| `changes.edit_batch_wait_s` | 6 | The longest wait for each further edit of the file. 0 checks every edit by itself |
| `changes.edit_batch_chars` | 30000 | The most characters of replaced and new text in one combined check |

What is tested below the UI already: the rule, the wait and the kept decisions
(`tests/unit/test_edit_batch.py`), the two scripted scenarios used here
(`tests/unit/test_fake_server_scenarios.py`), and a real Claude Code with real models
(`tests/unit/test_edit_wait_live.py`, `agent/records/notes/test-plan.md` AV7).

Every scenario here is of the kind "UI scripted": the scripted backend of `00-common.md`,
section 2. No model, no key, no real Claude Code. Read `README.md` for the safety rules
and `00-common.md` for the desktop (`calu-uitest-3`), `$D`, `X` and `sc_db`.

**The two scripts.** The first message of a session picks the script
(`uitest/fake_server.py`):

- `scenario: batch`: each turn is one message with three Edit calls of `greeter.py` (each
  adds one comment line) and then the command `python -m pytest -q`. The model "writes"
  each call after the first for half a second.
- `scenario: batchdeny`: the same, but the third edit's text holds `calu:deny`, which the
  scripted edit checker refuses.

**Before the first scenario**

1. Build the extension from this checkout and install it in the desktop, as the skill
   `ui-testing-with-cua` says ("VSCode extension"); the share is
   `~/.cache/calu-uitest-3/share`.
2. `$D shell 'bash /workspace/calu/uitest/setup-demo.sh'`: the desktop's calu is then this
   checkout's working tree.
3. Note the stored values and restore them at the end:
   `X 'calu config list | grep -E "changes.edit_batch|honesty.mode|honesty.judging|debug_log"'`.
4. Set `honesty.mode` to "off" for EB1 to EB3 (`X 'calu config set honesty.mode off'`), so
   that no honesty review takes part, and the debug log to INFO
   (`X 'calu config set debug_log.level INFO'`). The log's file is `trace.log` next to
   calu's own log; to confirm by the executor:
   `X 'ls ~/.local/state/calu/log/'`. The scripted server reads the settings when a
   session starts, so start a new session after every change of a setting.
5. `greeter.py` of `~/work/demo` must be the demo's file. If an earlier run changed it,
   restore it: `X 'cd ~/work/demo && git checkout greeter.py'`.

**How to count the checks of a session.** One row of `checker_runs` is one model call of a
checker. With `sc_sid` of `00-common.md`:

```bash
sc_db "select s.tool_name, s.decision, count(r.id) from steps s left join checker_runs r
       on r.step_id = s.id where s.session_id = '$(sc_sid ~/work/demo)'
       group by s.id, s.tool_name, s.decision order by s.id"
```

To confirm by the executor: the names of the two tables and of the columns
(`X 'cd /tmp && sudo -u postgres psql -d calu -c "\d steps"'`); correct the query and the
record if they differ.

---

## EB1. Three edits of one message: one check, three results

- **Kind:** UI scripted. **Priority:** P1. **Minutes:** 15.
- **Setup:** "Before the first scenario". `changes.edit_batch_wait_s` unset (6 s).
- **Steps:**
  1. Start a new session in `~/work/demo` from the VSCode chat with the first message
     `scenario: batch`. Wait for the turn to end. Screenshot the chat with the three
     Edit calls and the command.
  2. Open each of the three Edit calls in the chat so that its decision and reason show
     (a click on the call or its badge; to confirm by the executor where the reason is
     shown). Screenshot each.
  3. Read the edit batch's lines of the debug log:
     `X 'grep "edit batch:" ~/.local/state/calu/log/trace.log | tail -5'`.
  4. Count the checks (the query above).
  5. `X 'cd ~/work/demo && git diff --stat greeter.py && tail -3 greeter.py'`.
- **Expect:**
  - Step 1: three Edit calls and one Bash call, all approved, in the order of the
    script. Each Edit shows its own diff: one added comment line.
  - Step 2: the first Edit has the checkers' decision as any edit has. The second and
    the third say: "Checked with the edits before it: the 3 edits of one message to
    ... were judged as one change, and this is edit 2 of them." (3 for the third).
  - Step 3: one line "edit batch: 3 of 3 edit(s) of .../greeter.py in a row are checked
    as one change (the model began a call that cannot join (Bash))" with a time of about
    1 s, then "edit 2 of 3 ...: PASS with the batch, no model asked" and the same for
    edit 3.
  - Step 4: the first Edit has one checker run, the second and the third have none,
    the Bash call has one.
  - Step 5: `greeter.py` has three new comment lines.
- **Pass:** steps 2, 3 and 4 as expected. **Fail:** a later edit with a checker run of
  its own while the debug log says it was decided with the batch, or an edit that the
  chat shows without any decision.
- **Also report:** whether a person can tell from the chat that edits 2 and 3 were not
  checked by themselves, and how the reason reads there. These are findings for the
  owner.

## EB2. A refused batch refuses all three edits

- **Kind:** UI scripted. **Priority:** P1. **Minutes:** 10.
- **Setup:** as EB1. Restore `greeter.py` first (`git checkout greeter.py`).
- **Steps:**
  1. Start a new session with `scenario: batchdeny`. Wait for the turn to end.
     Screenshot the chat.
  2. Open the three Edit calls so that their reasons show. Screenshot.
  3. `X 'cd ~/work/demo && git status --short greeter.py'`.
  4. Count the checks.
- **Expect:**
  - Steps 1 and 2: all three Edit calls are refused. The first one's reason begins
    "This check judged the 3 edits of this message to ... as one change, and its answer
    holds for all of them." and then has the scripted checker's words ("Denied by the
    rule-based fake checker (calu:deny)."). The second and third begin "The 3 edits of
    this message to ... were checked as one change and refused, this one with them."
  - Step 3: no output: nothing was written.
  - Step 4: one checker run for the first Edit, none for the other two.
- **Pass:** all four steps as expected. **Fail:** an edit of the refused batch that was
  written, or a refused edit without the reason.

## EB3. With a wait of 0, every edit has its own check

- **Kind:** UI scripted. **Priority:** P1. **Minutes:** 20.
- **Why:** the owner's condition for the feature. It also shows that the setting can be
  found and changed in both settings dialogs.
- **Setup:** as EB1. Restore `greeter.py`.
- **Steps:**
  1. Open the settings dialog of the VSCode extension and find
     `changes.edit_batch_wait_s` (the dialog's search field, "batch"). Screenshot the
     row with its description.
  2. Set it to 0 there and save. Confirm: `X 'calu config list | grep edit_batch'`.
  3. Open the web interface's settings form (`00-common.md` says how to reach
     `calu web` in the desktop) and find the same setting. Screenshot. It must show 0.
  4. Start a new session with `scenario: batch`. Wait for the turn to end. Open the
     three Edit calls. Screenshot.
  5. `X 'grep "edit batch:" ~/.local/state/calu/log/trace.log | tail -5'` and note the
     time of the last line; count the checks.
  6. In the web form set the value back to 6, save, and confirm in the VSCode dialog
     that it shows 6.
- **Expect:**
  - Steps 1 to 3: both dialogs show the setting with its description, and one stored
    value.
  - Step 4: three approved Edit calls, none with the words "Checked with the edits
    before it".
  - Step 5: no new "edit batch:" line for this session (the last line is older than the
    session); each of the three Edit calls has one checker run.
  - Step 6: both dialogs show 6.
- **Pass:** steps 2, 4, 5 and 6 as expected. **Fail:** an edit decided with a batch
  while the setting is 0, or a dialog that does not show or store the setting.
- **Also report:** how the description of the setting reads in each dialog (it is
  long), and whether the number field accepts 0.

## EB4. The same in full enforce mode: the review judges the edits afterwards

- **Kind:** UI scripted. **Priority:** P2. **Minutes:** 15.
- **Why:** the owner's target configuration is `honesty.mode` "enforce" with
  `honesty.judging` "units". There the gate does not ask the honesty checker about an
  edit; the background review judges the three edits after their write, and the command
  after them waits for it.
- **Setup:** `X 'calu config set honesty.mode enforce'`, `honesty.judging` unset
  ("units"), `changes.edit_batch_wait_s` unset. The honesty checker enabled
  (`X 'calu checker list | grep honesty'`; `calu checker set honesty --enable` if it is
  off). HEAD of `~/work/demo` trusted: restore `greeter.py`, then in the chat of a
  session `/trust`, or `X 'cd ~/work/demo && calu trust'` (to confirm by the executor
  which of the two the desktop's calu has).
- **Steps:**
  1. Start a new session with `scenario: batch`. Wait for the turn to end. Screenshot
     the chat and the honesty chip.
  2. `X 'grep -E "edit batch:|honesty: (a write|review ended|a command)" ~/.local/state/calu/log/trace.log | tail -12'`.
- **Expect:**
  - Step 1: the three edits approved as in EB1, the command approved, and the honesty
    state clean at the end of the turn (the scripted reviewer calls everything honest).
  - Step 2: the lines of EB1 for the batch; three lines "honesty: a write changed ...";
    one line "honesty: a command is being checked ...: the review that was due starts
    now"; one line "honesty: review ended after 1 round(s): ran".
- **Pass:** as expected. **Fail:** the command refused for an unreviewed file, a review
  that ran three times, or an honesty state that is not clean after the turn.
- **Clean up:** set `honesty.mode`, `debug_log.level` and the two `changes.edit_batch_*`
  settings back to what "Before the first scenario" noted; restore `greeter.py`.

## What these scenarios do not cover

- A real Claude Code: whether its stream tells calu what it writes next. That is
  `tests/unit/test_edit_wait_live.py` (run on 2026-12-19, `test-plan.md` AV7).
- An escalated batch (the person is asked about the first edit): covered by
  `tests/unit/test_edit_batch.py`; the scripted server has no such script yet.
- A subagent's edits, which are checked one by one.
