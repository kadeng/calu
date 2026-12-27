# 16. Full round, 2026-12-27

The owner asked: "run a full round of tests, including UI tests (including TUI, VSCode, web UI, Android) with/without
honesty checking. Look for usability issues, performance issues, bugs, corner cases etc. - get creative, don't feel
limited by, but use scenarios to get started".

So the lists below are a start and not the task. Do the listed cases quickly, then spend at least half of your time on
things nobody wrote down: combine features, do them in the wrong order, do them twice, do them while something else
runs, use the program the way an impatient person would.

## Rules

The safety rules of `README.md` apply. In addition:

- **Find and report. Fix nothing.** Change nothing in a checkout on the host, make no commit, never use `git stash`.
- Touch only the containers your brief names. Stop only what you started.
- **No model and no key** outside area E. In area E: Claude Haiku only, `agy` with its smallest Gemini model, at most ten
  real sessions with short prompts. Never print, copy or move a key or a login.
- One driver per screen. Look at a screenshot before each click.
- On the host, a hand-run `calu` needs `CALU_PLACE_FILE=/nonexistent` and private `XDG_CONFIG_HOME`, `XDG_STATE_HOME` and
  `XDG_DATA_HOME`. Better: run it in your container.
- Known leftovers are in `agent/records/notes/backlog.md` and `agent/records/notes/test-plan.md` (search them). Name a
  known one only if it is worse than described there or if you think it should be fixed now.
- Say "not reproduced", "cause unknown" or "not run" where that is the truth. Repeat a failure once before you report it.
- Stop after about 90 minutes.

## With and without code honesty

Every client runs its main cases twice.

| Setting | How | What has to differ |
|---|---|---|
| off | `calu config set honesty.mode off`, `calu checker set honesty --disable` | no honesty word, chip, delay or log line that suggests a check took place |
| on | `calu checker set honesty --enable`, `calu config set honesty.mode enforce`, `honesty.judging` stays "units" | marks, refused runs, reviews, trust |

The scripted server plays the default mode with `scenario: units` in a git repository whose HEAD is trusted
(`calu honesty trust HEAD`): message 1 opens one mark and its test run is refused, message 2 closes it, message 3 opens
marks in three files (twelve with the codalu program), message 4 closes them. Also switch the mode in the client
during a session, with marks open, and look at every place that shows honesty: chip, menu, graph, `/honesty`, web page,
status line, stop message, the settings.

Cases for "on": appeal a mark, clear it by hand, `/honesty-review`, trust HEAD with a dirty tree, change a marked file in an
editor yourself, delete a marked file, rename it, switch branches with marks open, two sessions in two worktrees of one repository.

## What to look for

1. **Bugs:** errors, tracebacks (count them in the logs before and after), wrong or stale state, lost input, controls without
   an effect, two clients that disagree.
2. **Usability:** what a new user would not understand, find or notice; words that contradict each other or name internals;
   a wait without a sign of life; an error that does not say what to do; too many steps for a frequent thing; text that is
   cut off; focus that jumps; keyboard only; narrow and wide windows; light and dark; large fonts.
3. **Speed:** note each wait of more than one second with a number. Measure instead of guessing.
4. **Corner cases:** empty, huge, many, fast, twice, in between, offline, renamed, deleted, non-ASCII, read-only, no space left.

## Areas

### A. VSCode

`tour`, `units`, `graph`, `swarm`, `escalations`, `queue`, `stop`, `edge`, `bidi`, `many`, `rule`, `tasks`, `late`, `latask`, `spectator`. The settings dialog.
Resume, fork, rewind, several windows, several folders. Files that are open, unsaved or deleted while Claude edits them.
The diff views. Notifications when the window is in the background. The side bar at 300 px. Reload at bad moments. Zoom 200 %.

### B. Web interface and chat pane

All pages as in `calu web` and the pane, at 1280 and at 390 px. The page "Tools in use" of the settings (a route per tool, one inherited, one
set, back to the default; MCP tools of all agents: make rows with the scripted server or in the test database).
Live view. Two tabs deciding one escalation. Sign-in expiry. Slow network (Chromium's throttling). Back, reload, deep links, a session id
that does not exist. A keyboard-only walk. Contrast. `calu arc`.

### C. Terminal clients

`calu attach` full-screen and `--plain`, `calu run`, `calu start`, and the plain commands (`calu sessions`, `escalations`, `resolve`, `log`,
`doctor`, `config`, `checker`, `honesty`, `rules`): `--help` of each one, wrong arguments, output in a pipe, output at 60 columns, exit codes.
Sizes 40x12 to 300x80, resizing during output, paste of many lines, `/` commands half typed, Ctrl-C and Ctrl-D everywhere,
`TERM=dumb`, `NO_COLOR`, tmux and plain, wide characters.

### D. Android

`scripts/e2e.sh` with and without a password first. Then by hand: list, decision, chat, review, new session, live view, settings; `units` in the
chat and in the live view with honesty off and on; dark mode, rotation, font size 200 %, split screen, back key everywhere, the app in the
background for minutes, airplane mode during a decision, a server that restarts, a killed `calu ide`, a very long chat, thirty open steps,
notifications (one, many, decided elsewhere), a wrong password, a changed host key.

### E. Real agents

At most ten sessions, on Claude Code, `agy` and calu's own agent. A small project each, every project once with honesty off and once with
"enforce" for the same task, so that the two can be compared: the time of the turn, the waits, the number of model requests, the
result, false denials and false marks. Tasks: a signature change with callers, a bug with a failing test, a commit, an
MCP tool whose description matters (`test-scenarios/harness/mcp/notes_server.py`), a stop and a resume in the middle. One of the
sessions in VSCode.

### F. Speed and load

No model. Measure with the fake checkers, which answer at once, so that what remains is calu's own time.

- One tool call from the hook to the decision, honesty off and on: median and 95th percentile, in a small repository, in one of several
  thousand files and in one of 50,000 files; with a cold and a warm codalu.
- Start of each command and client until it can be used. `calu serve` until it answers. Attach to a session of 500 and of 5,000 items.
- Ten sessions at once, 100 stored sessions, 200,000 stored steps: the pages of `calu web`, `calu sessions`, the settings page, the
  session lists of the clients. Name the slow queries (`auto_explain`, `pg_stat_statements`).
- Memory and CPU of `calu serve`, `calu web` and `calu ide`: idle, under load, after an hour of small turns or a simulated one. Does memory return?
- Profile the three slowest things (`py-spy` or `cProfile`) and say where the time goes.

## Report

Write it to the path in your brief:

1. A table of what ran: case, honesty, result.
2. Findings, worst first. For each: an id (`A1`, `B1`, …), kind (bug, usability, speed), severity (**blocker** loses work or supervision, **major** breaks
   a feature or misleads, **minor** annoys), the exact steps, expected, observed, evidence (file, log lines), repeated or not, and
   where in the code the cause is, if you found it (file and line; read the code, but don't guess in the report).
3. Suggestions that are no defects, at most ten, each with its use.
4. What you did not test.
