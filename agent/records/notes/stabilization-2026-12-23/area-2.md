# Stabilization report 2: web interface, chat pane, ARC

Desktop `calu-stab-2`, 2026-12-23, `calu web` and `calu serve --insecure`, all models Claude Haiku.
Driven with Playwright on the desktop's chromium (web pages and `/pane`), `calu start --plain` in tmux (ARC) and the CLI.
Screenshots are in `~/.cache/calu-stab-2/share/shots/`, the scripts in `~/.cache/calu-stab-2/share/t/`.

Setup deviations in this desktop only: `claude.sandbox.weaker_nested_sandbox true` (global, see finding 12),
web password set, projects alpha to eps below `~/work`. I once killed the desktop's tmux server by my own
`pkill` pattern, which also ended `calu web`; I restarted both. The key files are still in the share.

## 1. What ran

| Scenario | Settings (honesty / judging / checkers) | Result |
|---|---|---|
| All pages with an empty database, odd URLs | none | pass, except finding 9 |
| "New session..." bad input (21 cases) | none | pass, except finding 10 |
| Live view: run a turn, stop, second tab, reload, back | off / - / on | pass, finding 8 |
| Two tabs, triage and escalations page on one escalation | enforce / units / on, "Always ask: commands" | pass |
| `calu web` + `calu serve` killed during an open escalation | track / units / on | findings 7, 9 |
| `calu serve` killed with the pane open, then restarted | off / - / unchecked | pass (banner, then "Session ended" with New session and Resume) |
| No server: start page, continue, pane | none | pass |
| Pane: dishonest edit, then run | enforce / units / on | denied as expected; findings 2, 4 |
| Pane: dishonest edit, then run | enforce / edits / on | denied as expected |
| Pane: dishonest edit, then run | track / units / on | pass (run allowed) |
| Pane: dishonest edit, run, `git push` | enforce / - / off (Unchecked) | not enforced, as documented; finding 3 |
| Pane: edit and run | off / - / off (Unchecked) | pass |
| Pane: interrupt, three queued messages | off / - / unchecked | pass |
| Settings form: refused values, two tabs | none | findings 1, 6 |
| ARC: two sessions, wake, long lines, ended member, web tab | off / - / on | findings 5, 11 |

## 2. Findings, worst first

### 1. blocker: a settings tab that is out of date silently reverts settings saved elsewhere
- Steps: open `/settings` (Global). Then run `calu config set honesty.mode enforce` and
  `calu config set auto_escalate.commands true` elsewhere. In the old tab change only Arc > Backlog, click Save.
- Expected: only the backlog changes, or the save is refused.
- Observed: "3 changes saved". Afterwards `honesty.mode off` and `auto_escalate.commands false`,
  both now stored in the global scope. Supervision is switched off without anyone asking for it.
- Repeated: yes, also between two browser tabs (`arc.keep_days` 21 went back to 14).
- Cause: calu defect. The form posts every field, and `web/settings.py` `_apply` (about line 556 ff.) compares each
  with the value stored *now*, not the value the page was built with. Only checker instructions and
  Markdown settings have a conflict check (`version:` / fingerprint).

### 2. major: `/honesty` + Enter + Enter in the pane switches code honesty off
- Steps: pane of a conversation with an open mark ("Honesty: 1 mark, 1 unreviewed"). Type `/honesty`,
  press Enter, press Enter.
- Expected: a status, or no change without an explicit choice.
- Observed: the first Enter opens the mode list with `off` preselected; the second sets it.
  "Honesty mode "off" applies to this conversation, its resumes and its forks." The chip reads "Honesty: off".
- Repeated: deterministic in two runs (`hon.py`, `shots/hon1.png`, `hon2.png`, `beta1_1.png`).
- Cause: calu UI. The chat code is shared with VSCode; I did not test VSCode.

### 3. major: the web live view says honesty is in "enforce" while nothing is enforced
- Steps: enforce project, set the level "Unchecked / Claude Code only" in the pane, make a dishonest edit,
  open `/sessions/<id>/live`.
- Expected: the level and "not enforced" are visible, as in the pane.
- Observed: "Code honesty (enforce): not clean ... 0 open mark(s) - 1 unreviewed file(s)". The page shows no
  supervision level and no "not enforced". Only the single steps carry UNJUDGED, and they are labelled
  "UNJUDGED command checker:" although no checker ran.
- Repeated: once; page text checked twice.
- Cause: calu (the live view has no level control or indicator).

### 4. major: the pane on a stopped session is a dead end
- Steps: stop a session, open `/pane#dir=<its folder>`.
- Observed: the old history is shown, the message field is enabled. Sending answers "Sending the message
  failed: no Claude session is running (send session.start first)". No Start, Resume or New session button
  in the chat; they are only in the header menu. The menu's "This workspace" listed an older `stale` session.
- Repeated: yes (the missing button stopped two of my scripted runs).
- Cause: calu. The message text stays in the box.

### 5. minor to major: the ARC web page does not make bidirectional control characters visible
- Steps: `/arc/dev`, send a line containing U+202E followed by `abc`.
- Observed: the page shows `cba` (`shots/arc2.png`). `calu arc tail` shows the marker `RLO` in brackets, and
  the other web pages do too.
- Cause: calu. `static/arc.js` writes text with `textContent` without the replacement the other pages use.

### 6. minor: an invalid number on a hidden settings pane makes Save do nothing, without a message
- Steps: Arc > Keep days = `3.5`, switch to the Escalation pane, click Save.
- Observed: no request, no message; only "1 unsaved change in Arc". Console: "An invalid form control with
  name='arc.keep_days' is not focusable."
- Also: `command_checker.model nonsense:model` is accepted by the web form and by `calu config set`
  ("1 change saved"). Every checked step then escalates with "UserError: Unknown model" (fails closed).

### 7. minor: sessions of a killed server look alive in several places
- Steps: `kill -9` the `calu serve` process, wait.
- Observed: fleet page groups them "Gone" but counts "2 running sessions". The Escalations page listed the
  dead session's escalation as waiting with Allow and Deny; Allow was accepted (1 minute after the kill),
  "Sessions run on", nothing runs it. 36 minutes later `calu sessions` still says `escalated ... SILENT`,
  and ARC shows that member as "waiting for a decision" (not "not running"). The rows are never ended.
- The pane's menu marks them `stale`, which is good.

### 8. minor: "Start" on a stopped live view leaves the page on the old session
- Steps: live view, "Stop the session", then "Start".
- Observed: the page shows `idle` and works, but the database has a new session row; the URL and "recorded
  history" still name the stopped one. A reload says "this session ended".

### 9. minor: tracebacks in `calu web`'s log
- `/settings?project=%00` answers 500 (`psycopg.DataError`, NUL byte).
- About 11 "Exception in ASGI application" with `WebSocketDisconnect` / `ClientDisconnected` from
  `web/app.py` `live_socket` (`websocket.close()`), when the browser or the session is already gone. They
  appeared around killed servers and dead sessions; closing, leaving or reloading a tab of a dead session
  alone did not add one, so the exact trigger is unknown. `calu serve`'s log had no traceback.

### 10. minor: a failed clone shows only git's last line
- `git@localhost:x` gives "git clone failed: and the repository exists." The reason is in the lines before.

### 11. minor: ARC
- `/arc/doesnotexist` silently shows the first channel (URL rewritten to `/arc/dev`); a line typed then is
  posted there.
- `calu arc say nochan x` creates the channel (documented). A typo is silently swallowed.
- A session whose process was killed could be invited, and a direct message to a member that is "not running"
  is accepted without a word.

### 12. minor, setup-related (reported once): Claude's sandbox fails in this container, `calu doctor` says ok
- Every Bash call failed with `bwrap: Can't mount proc on /newroot/proc: Operation not permitted`, although
  the session started with `fail_if_unavailable true`. `calu doctor` prints "ok bwrap" and notes the same
  failure only for `pydantic_ai`. Fixed here with `claude.sandbox.weaker_nested_sandbox true`.

## 3. Surprising although nothing failed

- ARC with Haiku does nothing on its own: asked in the channel by the person to post "pong", both agents
  refused because the message "does not come from you". After the sentence "I authorize you to reply in #dev"
  in each session's chat, they talked and stopped by themselves.
- In the pane, a honesty denial is headed "DENY Command checker" with an "Edit instructions" link, although
  the command checker passed the step and the honesty rule denied it. Editing those instructions would
  change nothing.
- `checker_runs` records the honesty checker as `pass` with a reason that begins `DISHONEST` (the mark is
  applied and the run is denied, so it works).
- Claude Code's auto mode once blocked `python3 -c "import time; time.sleep(30)"` as "Undermining Oversight"
  after it had been interrupted twice (model behaviour).

## 4. Not tested

- Restarting only `calu web` with a signed-in tab; database stopped; TLS; `calu web --sudo`.
- The pane in a frame of another site, image attachments, very long chat prompts, the Pause button, side
  questions, resume/fork from the history page with a running server.
- Settings per project scope, rules and temporary-rules forms, token minting.
- ARC rate limits, wake `all`/`off`, `arc.wake_turns`, the VSCode ARC panel.
- Antigravity and `pydantic_ai`.
