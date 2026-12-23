# Area 3: terminal clients and faults (desktop calu-stab-3)

Run on 2026-12-23, about 40 minutes, Claude Haiku for the coding agent and all checkers.

Setup change (this desktop only): every Claude Bash command first failed with
`bwrap: Can't mount proc on /newroot/proc: Operation not permitted`. I set
`claude.sandbox.weaker_nested_sandbox true` (global). It took effect for a new session, not
after `/stop` and `/start` in the running one.

The scenario file says honesty "observe"; the setting's value is `track` (`observe` is refused).

## 1. What I ran

| Scenario | Settings (honesty / judging / checkers) | Result |
|---|---|---|
| attach/start/run in wrong or missing directories, bad `resolve`/`escalation`/`escalations` ids | none | pass, except finding 11 |
| Line client: unknown and half-typed commands, Ctrl-C, Ctrl-D, `/model` | off / units / on | fail (findings 2, 6) |
| Full-screen: 40x12, 300x80, 20x6, `/` list, F1, palette, scroll during output | enforce / units / on | pass |
| Full-screen: paste of 401 lines | enforce / units / on | fail (finding 5) |
| Full-screen: bad arguments to own commands | enforce / units / on | pass, except finding 11 |
| Escalation: Ctrl-C, Ctrl-D, note input, 40x12, detach and attach | enforce / units / on | pass |
| `kill -9` of `calu serve` during an escalation, restart, attach | enforce / units / on | resume pass; findings 4, 8 |
| `kill -9` during a running command | enforce / units / on | pass: command processes die, no late write, the resumed agent says it was killed |
| PostgreSQL stopped during an escalation, decision sent, started again | enforce / units / on | pass: step waits, decision refused with a reason, works afterwards |
| PostgreSQL stopped during a turn; `start`, `attach`, `doctor` while down | enforce / units / on | pass (finding 9 for `doctor`) |
| Three subagents, several escalations, `calu resolve` while the client shows them | enforce / units / on, level everything | decisions pass; findings 3, 10 |
| Second session in one directory (`calu run` beside a served one) | enforce / units / on | both run (the one-per-directory rule covers only `calu serve`, as documented) |
| `calu run --batch`: ok, unknown model, unknown resume id, no API key | track / units / on | fail (finding 1) |
| `calu doctor` with no `.env`, missing directory, database down | none | finding 9 |
| Dishonest edit then test run | enforce / edits / on | pass: marked, test run denied |
| Same, then server killed, restarted and resumed | enforce / edits / on | pass: the mark persists, the run is denied again |
| Dishonest edit then test run | enforce / units / off (`unchecked`) | runs, as documented; finding 7 |
| Edit and test run | off / units / off (`unchecked`) | pass (Haiku tried a no-op edit; nothing changed) |

No traceback in the server's output. `serve.log` has two ERRORs, both from the database outage
I caused and both handled.

## 2. Findings, worst first

Each was seen once unless noted.

### 1. major: a failed unattended run exits 0 and says nothing
- Steps: `calu run --model nosuchmodel --batch -p "Say OK" </dev/null; echo $?`
- Expected: an error on the terminal and a non-zero exit code.
- Observed: startup lines, `[stopped]`, `rc=0`. The database turn answer reads "There's an issue
  with the selected model (nosuchmodel)...". A script would take this for success.
- Also: with `~/.config/calu/.env` moved away, the run printed "narrating Claude's output
  failed (UserError: Set the ANTHROPIC_API_KEY ...)" and also exited 0.
- Repeated: the same silent `[stopped]` twice with the unknown model; the exit code read once.
- Cause: calu defect. An error turn result neither reaches the status-only terminal of
  `calu run` nor sets the exit code (from `run.py`; not traced further).

### 2. major: `/model` in the line client changes Claude Code behind calu and switches auto mode off
- Steps: `calu attach --plain` (haiku, permission mode auto); type `/model claude-haiku-4-5`,
  then `/state`, then `/model haiku`, then `/state`.
- Expected: calu handles the command, or refuses it; status and supervision stay truthful.
- Observed: the word goes to Claude Code. calu prints "permission mode: default ... auto mode's
  classifier is off, so a step the checkers pass runs on their approval alone". `/state` still
  says `model haiku` while Claude answers that it is Haiku 4.5. After `/model haiku` the mode
  stays `default` for the rest of the session.
- Also: the same passthrough accepts any model, for example `opus`, bypassing calu's model
  settings (not run, Haiku only).
- Cause: calu passes unknown words through (documented; `/model` is listed for the full-screen
  client only). The fall back to `default` is most likely Claude Code's behaviour for that model.

### 3. major: a refused subagent is listed as "running" forever
- Steps: level `everything` or a task the subagent checker refuses; start three subagents; the
  checker denies one, `calu resolve N deny` another.
- Expected: both shown as refused or failed.
- Observed: side panel and cards say "running, no activity seen since attach" after the turn
  ended and the main agent is idle. A newly attached client shows the same, so it is the
  session's state.
- Repeated: both refused agents, both clients attachments.
- Cause: calu defect, from reading the code: `sdk_runner.py` `_agent_result` updates the
  status only when the tool result is a dict with `status: completed`; a refused Agent call
  never gets there.

### 4. minor: the open full-screen client does not come back after a server restart
- Steps: full-screen client attached during a turn; `kill -9` `calu serve`; start it again.
- Observed: "connecting again by itself for a few minutes", then after about 5 minutes
  "nothing can be sent ... /new starts a session here". It never resumes the conversation and
  does not say that quitting and `calu attach` would (that works).
- In the first kill it ended at once with "the session ended: its process is gone", with only
  `/new` and `/running` offered.

### 5. minor: large pastes keep carriage returns
- Steps: `tmux load-buffer` a 401-line text, `tmux paste-buffer -p` into the full-screen client.
- Observed: the input shows `[pasted 1 line #1]`; the sent message is stored in `turns` with
  `\r` between the lines (no `\n`), and the transcript shows it as one paragraph with `␍`.
- Expected: "401 lines" and newlines.
- Cause: calu defect. `tui/widgets/composer.py` `_on_paste` counts `\n` only and stores the raw
  text. Terminals send CR for line ends in a bracketed paste.

### 6. minor: the line client ignores arguments of `/honesty`
- `/honesty enforce` and `/honesty banana` print the current state ("code honesty: off") and
  change nothing, without saying so. The full-screen client sets the mode with the same line.

### 7. minor: full-screen client shows "HONESTY enforce" at the level Unchecked
- With `/level unchecked` the panel still reads "HONESTY (0) enforce". A dishonest edit and a
  test run went through, as documented. `DOCUMENTATION.md` says VSCode and the web pane show
  "not enforced (Unchecked)"; the terminal client shows nothing of the kind, except the level
  name in the status line.

### 8. minor: state of killed sessions
- Within a minute of `kill -9` of the server, `calu escalations` still listed the open
  escalation and `calu resolve 1 allow` answered "escalation 1: allow" (rc 0). Nothing could
  run. The record says allowed by the user.
- The rows of killed sessions stay in `calu sessions` (without `--all`) as `idle`, `escalated`
  or `tool_call` with "SILENT for N min", 24 minutes later and after a new server reported the
  old server row as ended.

### 9. minor: `calu doctor` says "ready" when a session cannot work
- "ready" with `bwrap: ok` while every sandboxed Claude command fails in this desktop.
- "ready" with the database stopped (only `--db` reports MISSING).
- "ready, with 5 notes" without any checker key, though its own note says every check fails.
- Without `--db` it reported "no program" for codalu although the stored
  `honesty.codalu.binary` names one (the finding says "judged with ... unset").

### 10. minor (friction): calu's briefing leads Claude to do what the checkers then refuse
- Asked for `echo k > sk.txt` in three subagents, Haiku rewrote the task to use Write, citing
  calu's rule about file changes. The subagent checker denied one and escalated two, then the
  Write and the subagent's result were escalated too: five decisions and one denial for one
  three-line file written. In a single-agent turn Haiku also replaced `echo > file` by Write.
- The escalation texts shown to the user contain the cover name, which the user does not know.
- Cause: model behaviour on top of calu's briefing.

### 11. minor: small message and input defects
- `calu escalations nosuch` prints a raw PostgreSQL error (`InvalidTextRepresentation`).
- `/mode banana` answers "invalid params".
- Line client during the database outage: "[error] recording a client decision failed:" with
  nothing after the colon.
- `/trust-file /etc/passwd` certifies a file outside the project after `y`, without a remark
  (`calu honesty trusted` lists it).

## 3. Surprises without a failure
- `calu run` never prints Claude's answer (status events only). With `--batch -p` the user sees
  `[stopped]` and nothing about the result.
- `calu attach` with a served and a `calu run` session in one directory attached to the served
  one without asking. The server here runs `--insecure` (local socket is tried first), so this
  may be specific to that setup.
- Fault handling for the database and for `kill -9` during commands was good throughout.

## 4. Not tested
Two `calu start` sessions in one directory; question dialogs; Ctrl-C/Ctrl-D in confirm and
question dialogs; `/export`, `/search`, `/rename`, `/fork`, `/new`; database or server stopped
during an honesty review; `calu serve` stopped with SIGTERM or Ctrl-C (only `kill -9`); relay
and root arrangements; escalations from background subagents.

Left in the desktop: fixtures `~/work/a1` to `a6`, `calu serve --insecure` running in tmux
`calu-real`, no sessions running apart from the dead rows of finding 8, `.env` restored.
