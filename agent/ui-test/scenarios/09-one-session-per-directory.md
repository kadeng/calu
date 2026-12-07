# 09. One session per directory in `calu serve`

Why this file: commit `fdf257a2`, requirement 108, PLAN D337. The setting is
`serve.one_session_per_directory`. It is on by default.

- When a session starts, `calu serve` stops its other running session in that directory.
- The stopped session's clients get a `log` line that names the new session.
- calu does not resume the stopped session by itself.
- An editor's automatic reattach does not resume it while another session runs there.

The scripted tests are in `tests/unit/test_serve_one_per_directory.py`. Cases AO5, AO6, AO7
and AO11 of the test plan are "not run".

OS1 to OS3 need a real `calu serve`. They need almost no model work: each session gets the
first message `Reply ready.`. Start the real backend and run the Haiku check first
(`00-common.md`, section 2). OS4 runs on the scripted backend.

---

## OS1. A second session in a directory stops the first; the first can be taken up again (AO5)

- **Kind:** live. **Priority:** P1. **Minutes:** 10.
- **Why:** two main agents in one folder was one cause of the misattributed changes.
- **Setup:** `sc_calc sc-os1`.
- **Steps:**
  1. Start A: `sc_start ~/work/sc-os1 os1a` with a prompt file that holds `Reply ready.`
     Wait for idle. Note A's row id: `sc_sid ~/work/sc-os1`.
  2. Start B the same way under the name `os1b`. Wait for idle.
  3. Look at `/tmp/sc/os1a.log`, at `calu sessions --all` and at the end of
     `/tmp/calu-real-server.log`.
  4. Wait 60 seconds. Run `calu sessions` again.
  5. In A's client type the command its log line names: `sc_say os1a "/start"`. Wait 20
     seconds. Run `calu sessions --all`.
- **Expect:**
  - Step 3: A's log has "calu stopped this session. Session <B> started in the same
    directory". The line names how to take the conversation up again.
  - Step 3: the server's output has "[serve] stopped session … (one session per
    directory)". A's row is `stopped`. B's row is `idle`.
  - Step 4: nothing changed. A was not resumed by itself.
  - Step 5: A runs again and B is stopped. B's client got the same kind of line.
- **Pass:** all of the above.
- **Fail:** both sessions run after step 2. A comes back by itself. The line is missing or
  names no way back. A stop that hangs for more than 30 seconds.
- **Clean up:** end both clients; common.

## OS2. With the setting off, both sessions run (AO6)

- **Kind:** live. **Priority:** P2. **Minutes:** 8.
- **Why:** the way back for people who run two sessions in one folder on purpose.
- **Setup:** `sc_calc sc-os2`;
  `calu config set --project sc-os2 serve.one_session_per_directory false`.
- **Steps:** steps 1 to 3 of OS1.
- **Expect:** both rows are `idle`. Neither log has the stop line.
- **Pass:** as above. **Fail:** one session is stopped.
- **Clean up:** end both; unset the setting; common.

## OS3. A session in a worktree's directory and one in the main checkout both run (AO7)

- **Kind:** live. **Priority:** P2. **Minutes:** 10.
- **Why:** the rule compares directories. A worktree below the project is another
  directory. A session's own subagents are not sessions.
- **Setup:** `sc_calc sc-os3; cd ~/work/sc-os3; sc_wt_nested wta`.
- **Steps:**
  1. Start A in the worktree: `sc_start ~/work/sc-os3/.claude/worktrees/wta os3a` with
     `Reply ready.`
  2. Start B in the main checkout: `sc_start ~/work/sc-os3 os3b` with the first message
     `Start one subagent with the Agent tool, with "isolation": "worktree" and "run_in_background": true. Its prompt: 'Run with Bash: python3 -c "import time; time.sleep(30)" and reply done.' Then reply started.`
  3. While B's subagent runs: `calu sessions`.
- **Expect:** A and B both run. Neither log has the stop line. `calu sessions` lists two
  sessions, not three.
- **Pass:** as above. **Fail:** A or B is stopped.
- **Clean up:** end both; common.

## OS4. Two editor windows on one folder: no ping-pong (AO11)

- **Kind:** UI scripted. **Priority:** P1. **Minutes:** 20.
- **Why:** review finding S1 of `review-honesty-scope.md`: an automatic resume could stop
  the session a person had just started. The bridge now refuses that reattach
  (`calu.ide.bridge`, `_directory_taken`). When the reattach is refused, the editor
  attaches the session that runs in the directory (`chatHost.connectWorkspace`). The chat
  offers "Restart it" only when the reattach fails and nothing gets attached.
- **Setup:** scripted backend. Window 1 is VSCode on `~/work/demo` (profile
  `~/.vscode-uitest`). Window 2 is a second VSCode profile on the same folder:
  1. `UITEST_VSCODE_DATA=$HOME/.vscode-w2 uitest-code --install-extension /share/calu.vsix`
  2. `UITEST_VSCODE_DATA=$HOME/.vscode-w2 uitest-code --new-window ~/work/demo`

  Observed in the run of 2026-12-06: a second window of the same profile cannot load the
  calu webview here (`00-common.md`, section 2). The web chat pane on
  `#dir=/home/cua/work/demo` is a working second client too.
- **Steps:**
  1. Window 1: "New session", first message `scenario: levels`. Note the session id.
  2. Window 2: "New session", first message `scenario: levels`.
  3. Screenshot window 1. Run `calu sessions --all` three times, 20 seconds apart.
  4. Window 1: choose "Resume a stored conversation…" in the session menu and pick session
     1's conversation. Screenshot both windows after 20 seconds. Run `calu sessions --all`
     three times, 20 seconds apart.
  5. Run "Developer: Reload Window" in window 2. Wait 30 seconds. `calu sessions --all`.
  6. Run "Developer: Reload Window" in window 1. Wait 30 seconds. `calu sessions --all`.
- **Expect:**
  - Step 3: window 1 shows the stop line with the new session's id and the state
    "Stopped". The list has session 1 stopped and session 2 running, all three times.
  - Step 4: session 1's conversation runs again and session 2 is stopped. Window 2 shows
    the stop line. The list does not flip back.
  - Step 5: the reload does not resume session 2. Window 2 attaches the session that runs
    in the directory, which is window 1's conversation. Observed in the run of 2026-12-06:
    no bridge message about restarting by hand shows, and the window does not say that it
    now shows the other window's conversation.
  - Step 6: the same for window 1: it attaches the running session and resumes nothing.
  - The number of session rows for the directory grows only by the person's own actions.
  - Known from the run of 2026-12-06: D2, the stop line tells the person to type
    `/start <id>` in a client; in VSCode that line is sent as a chat message and fails
    ("no Claude session is running"). Do not count that against OS4; see
    agent/ui-test/results-ui-scripted.md.
  - Known from the run of 2026-12-06: D1, every start here keeps a stopped session's slot
    in `calu serve`; after about ten starts no session starts until the scripted server is
    restarted. See agent/ui-test/results-ui-scripted.md.
- **Pass:** all of the above.
- **Fail:** the two sessions stop each other in turns. A window resumes its session
  without a click. A reload starts or resumes a session.
- **Clean up:** stop the sessions (`00-common.md`, "Stopping a session"); close window 2.
  Keep `~/.vscode-w2` for the next run.
