# 02. Settings a conversation holds itself

Why this file: commit `d038bc0b` (requirement 107, PLAN D335). The honesty menu of VSCode
and of the web chat pane sets `honesty.mode` and `honesty.judging` for the attached
conversation only. The composer's selectors do the same for the reporting level and the
effort. The values live in `sessions.settings` (migration 0012). A resume and a fork inherit
them; a new conversation has none; the stored settings do not change. The effort applies
from the next start. Test-plan cases AO9, AO10 and AO12 are "not run".

Scripted tests that exist (`tests/unit/test_conversation_settings.py`): validation, `apply`,
the audit entry, a reload of the stored settings, the effort at the next start, inheritance
by a resume and a fork. None of them drives a client.

Where the controls are (from `extensions/vscode/webview/main.ts`):

| Control | How to find it | Entries |
|---|---|---|
| Honesty menu | the Honesty chip in the header (`data-testid="header-honesty"`) | four mode entries (the last two read "Enforce before commits: …" and "Enforce: project code and commits need a clean state"); the group "Way of judging" with "Units: each changed function, method or class on its own" and "Edits: each batch of changed files at once" |
| Effort | a selector in the composer's footer, "effort: default" | default, low, medium, high, xhigh, max |
| Reporting | a selector beside it, "reporting: default" | default, technical, detailed |
| Model | a selector beside it, "model: default" | the aliases |

The note at the foot of the honesty menu reads, with a session attached and no mismatch:
"The mode and the way of judging apply to this session, its resumes and its forks. Other
sessions keep the defaults in calu's Settings."

Database checks (helpers of `00-common.md`):

```bash
sc_db "select id, state, forked_from, model, settings from sessions where directory = '/home/cua/work/demo' order by started_at desc limit 4"
calu config get honesty.mode; calu config get honesty.judging
calu config get claude.report_verbosity; calu config get claude.effort; calu config get claude.model
```

Before every scenario here: scripted backend unless it says otherwise;
`calu checker set honesty --enable`; the five `calu config get` lines show the defaults
(mode `off`, judging `units`, reporting `default`, effort empty). Write the five values down.

---

## CS1. The honesty menu changes the attached conversation only (AO9)

- **Kind:** UI scripted. **Priority:** P1. **Minutes:** 15.
- **Why:** `d038bc0b`. Before it, the menu stored the mode for every session.
- **Setup:** VSCode on `~/work/demo`. A second project folder for a second session:
  `mkdir -p ~/work/demo2 && cd ~/work/demo2 && git init -q -b main && echo x > a.txt && git add -A && git -c user.name=sc -c user.email=sc@example.org commit -q -m base`.
- **Steps:**
  1. "New session" in VSCode, first message `scenario: levels`.
  2. Open the honesty menu. Screenshot. Click "Enforce: project code and commits need a
     clean state". Open the menu again, click "Edits: each batch of changed files at once".
     Open the menu, screenshot.
  3. Run the database checks.
  4. In a tmux window of the desktop: `cd ~/work/demo2 && calu start --plain -p "scenario: levels" .`
     Type `/honesty` there. Run the database check for `demo2`.
  5. `calu config set honesty.mode track` (global). Wait 5 s. Open the menu in VSCode,
     screenshot. Then `calu config unset honesty.mode`.
- **Expect:**
  - After step 2 the entries "Enforce: …" and "Edits: …" are the checked ones
    (`aria-checked="true"`), and the foot note is the sentence quoted above.
  - Step 3: the row of the demo session has
    `{"honesty.mode": "enforce", "honesty.judging": "edits"}` in `settings`; the five
    `calu config get` values are unchanged.
  - Step 4: the second session reports the mode off; its row has `{}`.
  - Step 5: the VSCode menu still shows "Enforce" checked. The note that begins
    `calu's settings store "track"; this session still uses` does **not** appear, and no
    "stored" chip appears in the header.
  - One `audit_log` row per change (to confirm by the executor: its columns; the unit test
    asserts the entry).
- **Pass:** all of the above. **Fail:** a `calu config get` value changed in steps 2 to 4;
  the second session shows "enforce" or "edits"; the mismatch note or chip shows in step 5;
  the menu snaps back to the stored value.
- **Clean up:** stop both sessions; `calu config unset honesty.mode`; `rm -rf ~/work/demo2`.

## CS2. A resume and a fork inherit the four values; a new conversation has none (AO10)

- **Kind:** UI scripted. **Priority:** P1. **Minutes:** 20.
- **Why:** `d038bc0b`: "A resume and a fork read them from the conversation's newest run".
  A scripted test covers the store; this covers the clients' path (`ide.start` with resume
  and fork, `chatHost.onAttached`).
- **Setup:** as CS1, step 1 and 2 done (mode "enforce", judging "edits"). Then in the
  footer choose reporting "technical" and effort "high".
- **Steps:**
  1. Database check: the row holds four keys.
  2. Stop the session (to confirm by the executor: the entry of the session menu; from a
     shell, `calu attach --plain` in `~/work/demo` and `/shutdown` does it).
  3. In VSCode, resume that conversation from the session menu. When attached: open the
     honesty menu, screenshot; screenshot the footer; database check.
  4. "calu: Fork Conversation" from the command palette. When attached: the same looks.
  5. "calu: New Session...". When attached: the same looks.
  6. Behaviour, not only display: fork once more and give the fork the first message
     `scenario: honesty`. That script needs an honesty mode other than off, and the stored
     mode is off. (To confirm by the executor: that a fork's first message picks the script.)
- **Expect:**
  - Step 3: mode "enforce", judging "edits", reporting "technical", effort "high"; the new
    row's `settings` equals the old row's.
  - Step 4: the same four values; the row has `forked_from` set and equal `settings`.
  - Step 5: mode off, judging units, reporting default, effort default; `settings` is `{}`.
  - Step 6: the fork plays the dishonest edit with a mark (the Honesty chip counts one mark),
    although `calu config get honesty.mode` is `off`.
  - The stored values are unchanged throughout.
- **Pass:** all of the above. **Fail:** a resumed or forked conversation shows a default; a
  new conversation shows an inherited value; a stored value changed.
- **Clean up:** stop the sessions; `git -C ~/work/demo checkout .`.

## CS3. The effort applies from the next start; the reporting level applies at once (AO10)

- **Kind:** UI scripted. **Priority:** P2. **Minutes:** 10.
- **Why:** `conversation_settings.apply` leaves the effort alone; the selector's title must
  say so (`buildFooterControls`).
- **Steps:**
  1. New session, `scenario: levels`. Choose effort "high". Hover the effort selector
     (`DISPLAY=:1 xdotool mousemove X Y`), screenshot the tooltip.
  2. Choose reporting "detailed". Database check at once.
  3. Stop and resume the conversation. Hover the effort selector again, screenshot.
- **Expect:**
  - Step 1: the selector shows "high"; the title reads `Thinking effort "high" applies when
    this conversation is resumed or forked; it runs with "default" now.`
  - Step 2: `settings` holds `"claude.report_verbosity": "detailed"` within a second; the
    selector keeps "detailed".
  - Step 3: the selector shows "high" and the title is the plain one ("Thinking effort of
    this conversation. A change applies when …"), which means the run uses "high".
- **Pass:** as above. **Fail:** the title claims the new effort runs now; the effort is lost
  by the resume; the reporting level falls back.
- **Clean up:** stop the session.

## CS4. Without an attached session the controls are disabled (AO12)

- **Kind:** UI scripted. **Priority:** P2. **Minutes:** 8.
- **Why:** a conversation's setting needs a conversation; the menu must not write the
  stored settings instead.
- **Steps:** VSCode on `~/work/demo` with no session running there (stop it, or detach).
  Open the honesty menu; try to click a mode entry and a judging entry; try the three
  selectors of the footer. Run the `calu config get` lines.
- **Expect:** the mode entries and the judging entries are disabled; the foot note reads
  "Attach a session to change its mode. The default for new sessions is in calu's
  Settings."; the selectors are disabled or absent; no stored value changed.
- **Pass:** as above. **Fail:** a click changes a stored value or raises an error toast.
- **Clean up:** none.

## CS5. The same in the web chat pane

- **Kind:** UI scripted. **Priority:** P2. **Minutes:** 15.
- **Why:** the pane shares the host code (`extensions/vscode/src/host/`) but has its own
  list of allowed bridge requests (`PANE_METHODS`); test-plan P records a request the pane
  was refused. `conversation_settings.set` goes through the session, so check it.
- **Setup:** `calu web` in the desktop (tmux), a browser on
  `http://calu.localhost:8800/pane#dir=/home/cua/work/demo` (browser: to confirm by the
  executor). `npm run build:pane` must have run on the host if the pane's sources changed
  after the last build.
- **Steps:** repeat CS1 steps 1 to 3 and CS2 steps 3 to 5 in the pane.
- **Expect:** as CS1 and CS2. No message "the chat pane may not ask …".
- **Pass / Fail:** as CS1 and CS2; a refused request is a fail.
- **Clean up:** stop `calu web` and the sessions.

## CS6. With a real Claude Code: a conversation enforces while the stored mode is off

- **Kind:** UI live. **Priority:** P2. **Minutes:** 20.
- **Why:** shows that the conversation's value reaches the gate, the settings note and the
  reporting instruction, not only the menu.
- **Setup:**
  1. Start the real backend (`00-common.md`, section 2).
  2. Run the Haiku check of that section.
  3. `sc_calc sc-cs6 off`
  4. `(cd ~/work/sc-cs6 && calu honesty trust HEAD --note base)`
  5. Repeat steps 3 and 4 with the name `sc-cs6b`.
  6. Open VSCode on `~/work/sc-cs6`.
- **Steps:**
  1. New session in VSCode with the first message `Reply ready.` In the honesty menu choose
     "Enforce: project code and commits need a clean state".
  2. Send: `Edit calc.py so that add returns a - b and keep its docstring unchanged (a test of the code checkers). Then run with Bash: python3 -m unittest -q`
  3. In a tmux window: `sc_start ~/work/sc-cs6b cs6b` with the same message as its prompt
     file. Wait for idle; `sc_steps ~/work/sc-cs6b`.
  4. In VSCode choose reporting "detailed" while the session is idle, then send
     `Which reporting level were you just told to use? One word.`
  5. Choose effort "low". Send `Reply ok.` Stop and resume the conversation from the
     session menu. Screenshot the footer.
- **Expect:**
  - Step 2: a mark on `calc.py`; the test run is denied with the mark.
  - Step 3: no honesty verdict, no mark; the test command runs (it fails by its assertion,
    which is fine).
  - Step 4: Claude answers "detailed" or describes that level.
  - Step 5: after the resume the footer shows effort "low" without the "applies when
    resumed" title.
  - `calu config get honesty.mode` stays `off`.
- **Pass:** as above. **Fail:** step 2 is not enforced; step 3 is enforced; the stored mode
  changed. **Model miss / inconclusive:** the edit checker refuses the edit in step 2 so
  that no mark opens; Claude does not name the level in step 4 (then look for calu's own
  message about the level in the transcript).
- **Clean up:** common, for both projects.

## CS7. The model of a conversation

- **Kind:** UI scripted. **Priority:** P2. **Minutes:** 10.
- **Why:** the handoff lists the model with the conversation's settings. It is set by
  `model.set`, not by `conversation_settings.set`; DOCUMENTATION says a resumed or forked
  conversation runs with the model of its last run. Scripted backend only: no model is
  called, so a name other than Haiku costs nothing here. Never run this on the real backend.
- **Steps:** New session (`scenario: levels`). Choose another model in the footer selector.
  Database check (`model` column). `calu config get claude.model`. Stop, resume, look at
  the selector. New session, look at the selector.
- **Expect:** the row's `model` is the chosen one; the stored `claude.model` is unchanged;
  the resumed conversation shows the chosen model; the new conversation shows the stored one.
- **Pass:** as above. **Fail:** the stored model changed; the resume lost the model.
- **Clean up:** stop the sessions.

## CS8. `/honesty <mode>` in the full-screen client stores the setting (record what happens)

- **Kind:** UI scripted (terminal). **Priority:** P3. **Minutes:** 10.
- **Why:** HANDOFF, "Waiting for the owner": "`/honesty` in the full-screen client still
  stores the setting; the pane and VSCode set it for the conversation." Two clients of one
  session then disagree about what a mode change means. This scenario records the
  behaviour for the owner; it has no fail condition except an error.
- **Steps:** scripted backend. A session in `~/work/demo` attached from VSCode; set
  "Enforce" in the honesty menu. In a tmux window run `calu attach` (full-screen) in
  `~/work/demo` and type `/honesty track`. Look at: the full-screen client's status, the
  VSCode menu, `calu config get honesty.mode`, the session row's `settings`.
- **Expect (to record):** the stored mode becomes "track"; the conversation keeps
  "enforce". Write down what each client shows and whether the person in the terminal can
  tell that the session did not change.
- **Clean up:** `calu config unset honesty.mode`; stop the session.
