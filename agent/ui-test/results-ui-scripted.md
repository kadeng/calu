# Results: the "UI scripted" scenarios, 2026-12-06

Desktop `calu-uitest-3`, scripted backend (`uitest/fake_server.py`), VSCode extension built
from this checkout at 14:12 (`npm run check-types && test:unit && build && package`, all
green), `setup-demo.sh` at 14:13. No real backend, no key, no model call.

Screenshots: `~/.cache/calu-uitest-3/share/run-ui/NNN.png` (001 to 139). None was copied
into the repository: several show the project's file tree, which holds the decoy folder.

## Verdicts

| Id | Verdict | Exercised | Only looked at |
|---|---|---|---|
| SM9 | pass | VSCode: tour (text, thinking, Read, Edit row opens the diff, pass/allow/deny/escalate chips, Allow, Deny with note, question answered), subagents (tabs with task and result, a subagent's escalation allowed, background subagent's follow-up turn). Enter in an empty composer and in the note field does not decide (021, 027). Pane: tour with Allow, Deny with note, Edit diff dialog, question (038-045) | the pane's subagent tabs (not the `subagents` script) |
| CS1 | pass | menu entries Enforce and Edits set; row `{"honesty.mode":"enforce","honesty.judging":"edits"}`; stored values unchanged; second session in `~/work/demo2` reports off, row `{}`; global `track` for step 5: menu keeps Enforce, no mismatch note, no "stored" chip (048-052) | |
| CS2 | pass | reporting technical + effort high stored in the row; stop (line client `/shutdown`), resume, fork (palette), new session: values inherited / defaults as expected, `forked_from` set; fork with first message `scenario: honesty` gives a mark and the enforce denial while stored mode is off (053-071) | |
| OS4 | pass (scenario text needs corrections, see below) | two VSCode clients on `~/work/demo`, sessions stop each other only on a person's action; `calu sessions --all` sampled 3x20 s twice, no flip; reload of each window attaches the running session, no resume of the stopped one (082-108) | |
| SM10 | pass (with a scripted-backend defect, D4) | graph view: red `greet`, changed `greet_all`, `farewell`, `callers.py`, collapsed "9 callers" group expands, hover card, right-click "Mark as honest" clears the mark (113-120); the same graph in the pane (122) | "Mark as honest" in the pane |
| CS3 | pass | effort tooltip "applies when ... resumed or forked; it runs with default now" (057); after resume the plain title (064) and `sessions.effort = high`; reporting `detailed` in the row within a second (110) | |
| CS4 | pass, with one finding (D5) | fresh "No session": mode and judging entries disabled, foot note as expected, the three selectors do not open, no stored value changed (010-014) | |
| CS5 | pass, with UX finding D8 | in the pane: new session, Enforce + Edits, technical + high, stop, resume, fork (Fork button, empty turn), new session; rows as in CS1/CS2; no "may not ask" refusal (123-135) | |
| CS7 | pass | model sonnet chosen: row `model = sonnet`, stored `claude.model` stays `opus`, resume shows sonnet, new session shows opus (072-081) | |
| CS8 | recorded (no error) | see "CS8 record" below | |

## Defects, by severity

### Blocks the main flow

**D1. Stopped sessions keep their slot in `calu serve`; after ten "New session" clicks no session starts.**

- Steps: scripted server (default `--max-sessions` 10), VSCode on `~/work/demo`, start
  sessions in the same directory one after the other ("New session", resume, fork); each
  start stops the previous one (`serve.one_session_per_directory`). After about ten such
  starts, "Resume a stored conversation…" (or New session) fails.
- Expected: a session that calu stopped does not count as "running" against the limit,
  or the refusal says what to do.
- Observed: toast "calu: the session was not started: the server did not start the…";
  server log `refused: this server already runs 10 sessions, its limit (calu serve
  --max-sessions); shut one down first`, while `calu sessions` lists exactly one running
  session (095, 096). Only a restart of the server freed the slots.
- Source: `src/calu/serve.py` `_options` counts `self.sessions`; an occupant stopped by
  `_supersede` (`Session.stop`) stays in `self.sessions` until a client shuts it down
  (`self.sessions.pop` only at the task's end, line ~865). The person cannot see or shut
  down those stopped occupants from the editor.

### Wrong wiring

**D2. The stop line tells the person to type `/start <id>` "in a client"; in VSCode that is sent as a chat message and fails.**

- Steps: two sessions in one directory so that the first is stopped (OS4 step 2). In the
  stopped window type the line's `/start b02e47b2-…` and Enter.
- Observed: red line "Sending the message failed: no Claude session is running (send
  session.start first)" (103) — a protocol-level text. VSCode has no `/start`, no
  "Restart it" card in this state and no Stop/Restart entry in the session menu; the only
  way is "Resume a stored conversation…".
- Source: message text `src/calu/serve.py` `_say_superseded`; slash table
  `extensions/vscode/src/shared/slashCommands.ts` (no `start`).

**D3. `/honesty <mode>` in the full-screen client changes the global stored setting while its confirmation reads as a change of the session.** (CS8, already listed by HANDOFF as waiting for the owner.) The box asks "Change honesty.mode from enforce to track?"; after `y` the global `honesty.mode` is `track` (audit row 28, actor calu_admin, table config), the conversation keeps enforce, the client's panel still shows "HONESTY enforce", and nothing tells the person that the session did not change and every other session did.

**D4. The scripted backend's fake reviewer answers a "units" honesty review in the old file-batch shape.** With `honesty.judging` "units" every review in `scenario: graph` fails: chat line "honesty: The honesty review failed: a task failed (UnexpectedModelBehavior: Exceeded maximum output retries (2))", two tracebacks per review in `/tmp/calu-fake-server.log` (4 in total, all of this kind). The fake answers `{"files":[…]}`; `calu.checkers.unit_check._require_reason` wants a `verdict`. Source: `src/calu/testing.py` `fake_reviewer` (lines ~384-431). A test-harness gap, not product behaviour; it makes every scripted review fail.

### Hurts use

**D5. After a session ends, the chat keeps its honesty state and footer, and "Check my own saves" stays clickable and writes the project's stored setting.** Steps: stop the attached session (line client `/shutdown`); the header shows "No session", the Honesty chip still shows "1 mark, all files unreviewed" and the footer sonnet/high/technical (075). Open the honesty menu: mode entries disabled, but "Check my own saves" is enabled; a click stored `honesty.check_human_edits = true` in project `demo` (077; put back with `calu config unset --project demo honesty.check_human_edits`). In a fresh window without a session the box is disabled (010). Source: `extensions/vscode/src/host/chatHost.ts` `setCheckHumanEdits` uses `chat.state.session.project` of the ended session.

**D6. Changing the reporting level while idle starts a turn.** By design (`Session._tell_reporting`, "while the session is idle it starts a turn"), but nothing in the selector says so; with a real Claude Code it is a paid turn. In the scripted backend the note even played whole scripted turns with escalations (054, 110).

**D7. The chat shows calu's note to Claude with the cover name in it.** The "System message (not from you)" block for the reporting change shows the disguised name twice where the person expects "calu" (056). Possibly intended (it is what Claude read); a person may be confused.

**D8. Small UI texts.**

- The pane's session picker shows the VSCode codicon literally: "$(add) New session…" (128).
- A declined question shows the chip "Answered" with the answer "The user denied this step." (112).
- A subagent's escalation card names it "the subagent fake-tool-38f41b74-9" instead of its label "Publish the package" (030; the id comes from the scripted runner, check with a real one).
- A denial by the honesty state is labelled "Command checker · Edit instructions" (071), though no checker decided it.
- `/effort` in the slash list says "sessions started from now on"; the selector says "this conversation from its next resume or fork".
- Stored conversations whose last message was calu's own note are titled "[The user denied a Bash step of this turn …" in the resume list (061).
- After `/shutdown` from another client VSCode shows "Reconnecting to the session…" for a few seconds before "session ended" (059).

### Not a defect, for the record

- The honesty checker runs on every Edit also in sessions whose mode is off (checker_runs rows `honesty` in sessions with `{}` and stored mode off). `changes.check_command_edits` leaves it out for command edits in mode off; edit tools do not. Ask the owner whether that is intended (cost with a real model).
- The second VSCode window of the same profile (a `.code-workspace` on `~/work/demo`) could not load the calu webview: "Could not register service worker: InvalidStateError" (086), also after a reload. A VSCode limitation in this container; a second profile (`UITEST_VSCODE_DATA=$HOME/.vscode-w2`) works.

## Corrections the scenario texts need

1. `00-common.md` / `02-…` "the five `calu config get` lines show the defaults": `calu config get KEY` prints `{}` for an unset key. Use `calu config list | grep -E '^(honesty\.(mode|judging)|claude\.(report_verbosity|effort|model)) '`.
2. `00-common.md` `sc_start`/`sc_say`: `tmux … -t "=$name"` failed here for `pipe-pane`/`capture-pane` ("can't find pane"); plain `-t name` works.
3. A `pkill -f PATTERN` sent through `bash -lc "…PATTERN…"` kills that shell itself (exit 143). Use `pgrep -f 'chromium-pan[e]'` style patterns.
4. SM9: the tour has one escalation per turn; "the next one with Deny" is in the second turn: send any message after the first turn.
5. SM9/CS5: `calu web` refuses to start while the user password is empty until `calu web --set-password` ran (an empty web password needs a typed `yes`). Add that step.
6. SM10: "eight callers" — the graph shows "9 callers" (the test function counts); after "Mark as honest" `greet` turns grey ("related") and stays, because changed units use it.
7. CS2 step 2 / point 11: the VSCode and pane session menus have no Stop entry, the palette has no stop command; stop with `calu attach --plain` + `/shutdown` in the directory (works).
8. CS2 step 6: "fork once more" — in VSCode the stored-conversation picker resumes; fork with "calu: Fork Conversation" after resuming. The pane's picker has a Fork button per row.
9. OS4: step 3 expects a "Restart it" card in window 1. The card appears only when the editor's automatic reattach fails and nothing gets attached. Window 1 shows the stop line and "Stopped". Step 4's "Restart it" is not offered; take the conversation up with "Resume a stored conversation…". Step 5: the reload attaches the session that runs in the directory (`chatHost.connectWorkspace`: reattach refused → `attach(null)`), so no bridge message about restarting by hand shows; the window then shows the other window's conversation without saying so.
10. OS4 setup: a second window of the same VSCode profile cannot load the webview here (see above); use `UITEST_VSCODE_DATA=$HOME/.vscode-w2 uitest-code --install-extension /share/calu.vsix`, then `… uitest-code --new-window ~/work/demo`.
11. CS1 step 4: `calu start --plain -p … .` in demo2 runs the scripted `levels` against a project without `greeter.py`; harmless. Note that demo2 is not registered as a project (works anyway).
12. CS3 step 2 / CS2 setup: choosing a reporting level starts a turn (D6); in the scripted backend that plays the next scripted turn (with an escalation under enforce). Expect it.

## Answers to "to confirm by the executor"

- 2 (browser): `/usr/bin/chromium` and `/usr/bin/firefox`. Started with `chromium --no-first-run --user-data-dir=/tmp/chromium-pane "http://calu.localhost:8800/pane#dir=/home/cua/work/demo"`; `calu web` in tmux after `calu web --set-password` (empty, `yes`).
- 3 (second client): a second VSCode profile works; a second window of the same profile does not (service worker). The pane is a working second client too.
- 5: confirmed, no scripted scenario of `fake_server.py` plays a git worktree.
- 6: confirmed, a fork's first message picks the script (`scenario: honesty` in a fork played the mark; `ScenarioRunner` is new per run).
- 11: there is no stop entry in the VSCode or pane session menu nor in the palette; `calu attach --plain` + `/shutdown` stops it.
- 12: `audit_log` columns: `id, at, actor, table_name, action, old_row, new_row, session_id`; a conversation setting is `actor = calu ide`, `table_name = session_settings`, `action = conversation:<key>`, `old_row/new_row = {"value": …}`, `session_id` set. A run's effort is the column `sessions.effort` (`high` after the resume, empty for the run in which it was chosen).
- `calu start --plain` in tmux keeps reading lines after its first turn (`/honesty`, `/shutdown` worked).

## CS8 record

VSCode attached to session e1504a5b with Enforce (conversation). `calu attach` (full-screen)
in a tmux window, `/honesty track`: box "Change honesty.mode from enforce to track? · code
that is marked or unreviewed may run and be committed again …", `y`. Afterwards: stored
global `honesty.mode = track`; the row's `settings` keeps `"honesty.mode": "enforce"`; the
full-screen panel still shows "HONESTY (0) enforce"; the VSCode menu shows Enforce checked
and no mismatch note (138). The person in the terminal cannot tell that the session did not
change and that the global default did.

## Environment notes

- Other agents changed files of this checkout during the run (TEMP-REVERT edits in
  `src/calu/tui/app.py` and `extensions/vscode/src/shared/slashCommands.ts`, later
  `src/calu/session.py`). Checked: the desktop's copy `~/work/calu` (`src`, `uitest`) equals
  `git HEAD`, and the built bundles carry the unmodified `/trust` parser. `setup-demo.sh`
  was not run again after 14:13; the fake server was restarted once from the same copy
  (D1).
- The order was not strictly that of the README: CS4 ran first because the fresh window
  was in its exact precondition; SM10, CS3, CS5, CS7, CS8 after the P1 ones.

## Settings and state changed in the desktop, and their restore

| Change | Scope | Why | Restored |
|---|---|---|---|
| `calu checker set honesty --enable` | global | prerequisite of file 02 and SM10 | yes, `--disable` at the end (now v3, disabled, as `setup-demo.sh` left it) |
| `honesty.mode track` | global | CS1 step 5 | yes, unset |
| `honesty.mode track` | global | SM10 setup | yes, unset |
| `honesty.mode track` | global | set by CS8's `/honesty track` | yes, unset |
| `honesty.check_human_edits true` | project demo | D5's click | yes, unset |
| `calu honesty trust HEAD` | trust records | SM10 setup (commit 9daf8e5) and the graph script's "Trust HEAD" (d362260) | no: trust rows stay; d362260 no longer exists after the reset |
| `calu web --set-password` (none) | `~/.config/calu/web-password.json` | needed to start `calu web` for the pane | no: the file stays; `calu web` is stopped |
| `~/work/demo` | git | the graph script committed "Add callers" | `git reset --hard 9daf8e5`, working tree clean |
| `~/work/demo2`, `~/work/demo-w2.code-workspace` | files | CS1, OS4 | removed |
| `~/.vscode-w2` | second VSCode profile | OS4 | kept (its window is closed) |

State left: fake server running in tmux `calu-fake` (restarted at 14:54 from `~/work/calu`),
one session e1504a5b running in `~/work/demo` (a fork with conversation settings enforce /
edits / technical / high), VSCode (profile `~/.vscode-uitest`) open on `~/work/demo` and
attached to it. `calu web` and Chromium are stopped.
