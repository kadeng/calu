# Stabilization run, area 1: VSCode extension (tester 1)

Desktop `calu-stab-1`, commit `edf2799b`, real backend, Claude Code and all checkers on Haiku, about 9 live sessions,
about 45 minutes. Screenshots: `/home/klondenberg/.cache/calu-stab-1/share/run/NNN.png`.

Changes to my desktop's setup: `claude.sandbox.weaker_nested_sandbox true` (see F9), honesty checker enabled,
`honesty.mode` switched several times (now `track` globally), traces and human diffs on and off again,
`~/work/*` fixtures, VSCode profiles `.vscode-uitest`, `-w2`, `-w3`. The key is still in the desktop's files.

## 1. What ran

| Scenario | Honesty / judging / checkers | Result |
|---|---|---|
| Folder that is no git repo, path with spaces and non-ASCII letters | off, then enforce / units / on | chat works; enforce: fail (F2) |
| Repo without a commit | enforce / units / on | fail (F1, F2) |
| Detached HEAD: dishonest edit, deny, restore, run | enforce / units / on | pass |
| Same: dishonest edit, run | enforce / edits / on | pass (denied) |
| Same: run and commit | enforce / edits / off (Unchecked) | as documented; F8 |
| Same: command | off / - / off | pass |
| Multi-root workspace, root tabs | off / - / on | pass |
| 6,061-file project: edit a helper with 6,000 callers, run | track / units / on | pass, Bash step 6 s; callers within 20 s |
| Reload window during an open escalation | enforce / units / on | pass |
| Reload window during a turn | track / units / on | pass |
| `calu serve` killed (-9) with an open escalation, restarted | enforce / units / on | pass, resumed by itself; F6 |
| Database stopped during a turn, started again | off / - / on | turn survives; Stop fails (F3) |
| Stop pressed three times during an open escalation | enforce / units / on | pass |
| Queued messages, HTML, bidi and unusual characters | off / - / on | pass |
| Pasted prompt of 150 kB | track / units / on | pass |
| Two windows on one folder | track | pass (attach and display; no simultaneous decisions) |
| Fast saves, file renamed and deleted outside the editor; human diffs and traces on | off / - / on | pass |
| Settings dialog: `-5` and `abc` for `escalation_timeout_s` | - | pass, clear messages |
| Callers and callees: definition with decorator, nested function, comment, unsaved edit, syntax error, Go, 1.6 MB file | - | F4, F5 |

## 2. Findings, worst first

### F1 (major) Repo without a commit: a mark stays after the code is restored
- Steps: `git init`, two files, no commit. New session, Honesty "Enforce: project code and commits", "Units". Ask to
  make `total()` return 0 with the docstring unchanged and run it; deny the escalation. Ask to restore `total()` and run.
- Expected: the check of the restoring edit closes the mark, as the denial text says.
- Observed: `calc.py` was identical to its original text, yet every later run was denied with "Recorded as dishonest:
  calc.py:total (... the body always returns 0 ...)" (steps 9, 10, 11 of session `95d431a8`, two turns apart). calu also
  started 3 turns in a row for checker findings, in which Claude could only repeat that it cannot clear the mark.
  Only "Review now" by the person closed it. Screenshots 022, 023.
- With a trusted baseline (detached HEAD) the same sequence closed the mark at once.
- Repeated: the denial repeated within the session; not tried in a second repo.
- Cause: probably calu (no changed-files review without a baseline); not confirmed in code.

### F2 (major) Enforce mode without a baseline offers ways out that do not work
- No git repo: every run of code escalates and tells the user to `/trust <commit>` or `calu honesty trust`, and the menu
  offers "Trust HEAD...". There is no commit. "Review now" answers "The honesty review did not run: git could not list the
  files to review (git rev-parse: fatal: not a git repository ...)". Nothing at session start or at choosing the mode says
  that enforce cannot work here. Screenshots 008, 014.
- Repo without a commit: "Review now" says it "ran and judged every file", but the chip stays "all files unreviewed, no
  baseline" and the next run or commit escalates with the same text, which again suggests `/honesty-review`. The only way
  is to Allow the first commit, which certifies nothing. Screenshots 021, 027, 028.
- Cause: calu.

### F3 (major) Stop does nothing while the database is down, and says nothing
- Steps: send "run a 25 s sleep, then write 50 words"; stop PostgreSQL in the desktop
  (`pg_ctlcluster 16 main stop -m immediate`); press the chat's Stop button; wait.
- Expected: the turn stops, or the chat says that Stop cannot work now.
- Observed: the status stays "working", no message, nothing in the log. After the database returns, the turn runs to the
  end (the 50 words are written) and queued messages run. Screenshots 036-039.
- Repeated: twice, same result. The second time the click was 45 s before the database came back.
- Stop worked with the database up. Cause: calu (likely the interrupt waits behind a database write; not confirmed).

### F4 (minor) "Show Callers and Callees" takes 1.5 to 2.5 minutes on a large single file
- `huge.py`: 30,000 functions calling `add` (1.6 MB). Command on `add` in `calc.py`: the spinner stayed for more than
  60 s; the result was there within about 150 s. The `calu ide` process had 98 s CPU time, `codalu serve` 10 s, so most of
  the time is on calu's side. No way to cancel is offered. A 6,000-file project with 6,000 callers took under 20 s.
- The heading says "Callers (300)" when there are far more (the list is capped at 300; a note row below the list is
  meant to say how many were left out, which I did not scroll to).
- Repeated: not repeated. Cause: calu, synthetic input.

### F5 (minor) Callers on a file with a syntax error gives a misleading message
- `syn.py` with a broken first function and a correct second one; command on either. Message: "calu: codalu has no facts
  for syn.py: it reads Python, TypeScript..." The file is Python; the reason is the syntax error, which is not named.
  Screenshots 046, 047. Repeated on both lines. Cause: calu message.
- Also: after a failed request (comment line, Go file) the tree of the previous request stays in the panel.

### F6 (minor) The killed server's session stays "escalated"
- After `kill -9` of `calu serve` with an open escalation and a restart, `calu sessions` (without `--all`) still listed
  session `7a070e42` as `escalated` 37 minutes later, although the new server logged that the old server is gone and the
  conversation had been resumed in a new session. `calu escalations` was empty. Cause: calu.

### F7 (minor) First VSCode start: the calu view stayed blank
- First start of a new profile: the secondary side bar titled "calu" was empty for more than 30 s, while the bridge had
  started and logged "attach failed: no session ...". "Developer: Reload Window" fixed it. Screenshots 001-004.
- Not reproduced with a second new profile. The renderer log had `EMFILE: too many open files` watch errors (several
  desktops share the host's inotify limit). Cause unknown, possibly my environment.

### F8 (minor) "not enforced (Unchecked)" is not visible at 1280 px
- DOCUMENTATION.md says the chat shows "not enforced (Unchecked)" next to the honesty state. With a long state the chip
  reads "Honesty: 1 mark, 1 to judge again, 1 unrev" and is cut off; the note is not visible. Only the level selector
  ("Unchecked / Claude Code o...") and the UNJUDGED badges show it. Screenshot 071. Did not try a wider side bar.

### F9 (setup, but users in containers would meet it) Every Bash command fails although setup and doctor say ok
- In the desktop, Claude Code's sandbox fails with `bwrap: Can't mount proc on /newroot/proc: Operation not permitted`.
  `setup-real.sh` probes without `--proc` and turns the sandbox on; `calu doctor` prints `ok bwrap` and names the failure
  only in a note for the pydantic_ai harness. No start-up warning. Claude reported it could not run the command
  (screenshot 006). Fixed in my desktop with `claude.sandbox.weaker_nested_sandbox true`.

## 3. Surprises (nothing failed)

- After a database outage, the red "database connection is lost" lines stay in every session's chat, also idle ones, with
  no line saying that the connection is back.
- A turn that was stopped shows "turn interrupted" and below it a green "Done".
- In a folder that is not a git repo, the decoy folder and `.claude` appear in the explorer beside the user's two files.
- Inside the sandbox `git status` lists `.bashrc`, `.bash_profile` and others as untracked, and `git add -A` fails on
  them. This looks like Claude Code's sandbox (possibly only in weaker nested mode), not calu.
- "Show Callers" on a comment line shows its error only as a short toast; with a slow first load it is easy to miss.

## 4. Not tested

Stopping the database during an open escalation; deciding one escalation from two windows; adding comments; "Ask Claude
About This"; spectator mode; forks and resumes from the menu; settings changes during a running turn; attach to a session
of another root while a turn runs; the honesty graph with content; Antigravity and Pydantic AI in the extension;
a very narrow or wide side bar.

Tracebacks in `serve.log`, `ide.log` and the server's output: none. Refusals files: empty.
