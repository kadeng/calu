# Backlog

Work and ideas that are not in the next steps of `agent/records/HANDOFF.md`. Each entry
says who asked, when, and where the detail is. "Record" below means
`45923e43:agent/records/notes/handoff-until-2026-12-01.md`, the handoff as it stood until that day; the quoted section
names are its headings. `open-designs-and-limits.md` has a short version of the larger items:
capability requests, namespaces, macOS, the advisor model, honesty F4, F5 and F7, the hardening,
`calu container init`, and no edit during a review.

## On hold: only on the owner's clear instruction to start

Nobody starts these on their own, also not as a part of other work.

| What | Since | Detail |
|---|---|---|
| Folding `honesty.judging` "edits" and "units" into one way of judging, which picks the cheaper form of the requests | 2026-12-22 | "This should be marked as a task that should not be done without clear instructions by me to start. e.g. its on hold" (requirement 125); the proposal is in `open-designs-and-limits.md`, section 4 |

## Scheduled after the honesty work

1. **Dev containers, steps B3 and B4** (requirements 96 and 97; not a priority since 2026-12-26, requirement 148). Not built: a
   devcontainer that is joined again after a rebuild (`calu container init`, `45923e43:agent/records/notes/dev-containers-design.md` section 6), and the
   host's `calu web` and `calu attach` reaching a container's sessions live. The skill of `calu wizard` says to run
   `calu container join` again after every rebuild.
2. **Stopping and resuming sessions** (the owner's report of 2026-11-27): "Did you test
   and improve session stop and resume behavior? Both if an escalation times out or when a
   calu serve process was ended and started again, sessions in the IDE had issues to
   resume. I sometimes got this to work, but it was not smooth, and it's not clear to me
   why some methods worked while others refused to. There are a lot of ways to resume
   sessions, and this is also confusing."
   - The web session list has "history", "chat", "live" and "resume". The difference
     between "chat" and "live" is not clear, and "resume" never worked for the owner.
   - In the IDE a session is picked from a dropdown by its id. The IDE offers to start the
     server, which the owner does not want there: their `calu serve` runs in tmux.
   - To do: test an escalation timeout (D282) and a restarted `calu serve` in the Cua
     desktop with the VSCode chat and the web interface; reduce the ways to resume to few
     that always work; name sessions so that a person recognises them; never offer to
     start the server where one runs or is started by hand.

## Small things the full run of 2026-12-23 left

Seen by the executors (`test-plan.md` BH; reports in the desktops' shares), none of them blocks anything:

- A step that calu sends back after a certification shows "Cancelled" and a cut-off text in VSCode; the
  reason (the commit is certified, try again) is only in what the agent reads.
- After a correction the command checker can still say that the mark is open, because it runs beside
  the review; Claude then asks for a review that isn't needed.
- A compaction in the middle of a step with many large results can leave the next request above the
  limit; the turn after it compacts again.
- The reason of a failed turn of our own agent is in the chat and not in `serve.log`.
- `calu web` asks for the password again on `/triage` after the sign-in to the chat pane.
- "Done 1s" behind a turn whose calls took longer.
- `calu doctor --db` says "honesty.codalu.binary unset" when it is set. The spectator's log says "showed the
  diffs that waited" after a switch to Off. With honesty off, the terminal's `/honesty` page says "every
  changed file was verified".
- PyCharm's plugin and the Android app don't show the todo list, and PyCharm's stored honesty mode can
  go stale as VSCode's did.
- The scripted server plays no reference judge with `honesty.codalu.mode` "outline", and its script `honesty`
  opens no mark with "units".
- A finding of the checker about another file than the saved one marks the saved file (`honesty.judging`
  "edits").

## Small things the release check of 2026-12-26 left

From `test-plan.md` BX; none of them blocks anything:

- A text typed in VSCode is lost when the window is reloaded while its session is stopped (`shared/drafts.ts`: the chat no
  longer knows which conversation the old session had).
- `calu web` at 390 pixels: a session's page scrolls sideways.
- `calu web` sends its pages uncompressed. In the Android app over a connection with 100 ms of delay the settings page needs 3 to 4 s,
  the others below 1.5 s after their first load.
- `/honesty` says "clean" after a file was changed outside the session, until the next review or `/honesty-review`.
- VSCode shows "Honesty: off" before a session is attached, also if the project's mode is another; the calu view stays blank
  after a folder is trusted, until "Open Chat" or a reload.
- After `/btw` the message field stays in side-question mode, so the next text goes out as a side question.
- `calu container serve` reports a start in a container without calu. `calu uninstall` doesn't name the decoy folders, `gcc` and
  uv's cache among what stays. A wrong answer to the sandbox question ends `calu setup`.
- PyCharm's plugin (dormant) still installs calu with `uv tool install` for the user (D381).
- A session that somebody stopped is resumed (idle) by every chat that shows it when the server is restarted.
- After another client began a new conversation in a session, the chat says that calu "could not resume" the old one, although
  it did not try.
- In C++ `clangd` is asked twice when a declaration and its definition change together.
- The words and buttons for "the conversation is there, go on" differ after a stop, a restart and a timeout, and between the clients.

## What the honesty sweep and the test round of 2026-12-31 left

From `test-plan.md` CM. The ids are those of the testers' reports.

- **For the owner to decide**:
  - A restart of `calu serve` loses the messages that wait in the queue, and the pane shows the warning only briefly (A2, `session/lifecycle.py`).
    A repair has to store the queue or give the texts back to the client.
  - Steps that waited behind another step's open card stay held after a switch to "Unchecked" and then go to the checkers (A6).
  - A card that comes up under the pointer just before a single click can still be decided unread. Only the second click of a double click is
    ignored since 2026-12-31 (A1).
  - A diff piped into `patch` or `git apply` from a program other than `cat` is not checked by the rules. The command checker sees the line.
  - An entry beside a decoy file asks again after every decision until somebody deletes it.
- **VSCode and the pane**: Main loses its scroll position after a second escalation (A7, the cause is not proven). An image in the composer is gone after
  a reload of the window (A10). At 200 % zoom in a narrow bar a card shows only its buttons, not the command (135). The pane switches to
  "Unchecked" without a question; the live view asks, but does not mention code honesty (C7).
- **Terminal**: drafts held during a `/start` are sent only after the next turn (C2). `/start` is refused while the client reconnects (C3).
  `calu arc` shows no messages in 60 columns or less (C5). `calu protocol` and `calu token list` end with 120 when their output pipe closes (C6).
  `/level` is missing in `--plain` (C7). A draft held while `/start` still starts the session is lost.
- **Android**: the keyboard hides "Start" and "Cancel" of the dialog "New session" (D2). The dialog opens again with the directory and message of the
  session just started (D3). The button "To the newest message" can cover the middle of "Answer" (D4). In the pane one tap switches to "Unchecked",
  without a question or a description (D5). An open pane ignores a new font size until it is opened again (D6). After a lost connection the banner
  shows "The kexTimeout (30000 ms) expired."
- **Levels**: reads that need no check show PASS at "Unchecked", not UNJUDGED (C4). The history shows ESCALATE for a step that was decided (C8, as C18 below).
- **Server**: after a failed first start of the local database the owner password stays in the container's configuration until a later start
  succeeds. The next `calu db up` recreates the container once. `server_state` passes tmux the target `calu` without `=`, which also matches `calu-x`.
  `uitest/setup-demo.sh` migrates before it stops the old server (T1).
- **codalu** misses callers in these rare cases: a write through `this` in a TypeScript class, read in a subclass or through a variable; a
  destructuring default outside `require()`; a destructured namespace constant; a Java private method and a static import of one name; a C# class
  derived from `BlockingCollection`; a Kotlin operator on `Double`; a call in an array length inside a Rust field type; a static C function included through a macro.
- **Comments in the migrations** 0001, 0005 and 0018 are wrong. An applied migration must not change, so this needs a new one.

## Small things the full test round of 2026-12-27 left

From `test-plan.md` CC; none of them blocks anything. The ids are those of the testers' reports.

- **For the owner to decide**: with honesty off, a comment of the edit checker on a file that a command wrote (such as a log) starts
  a new turn after the agent has finished (E4, as requirement 71 says); a test gets a mark because a function it calls now
  writes a file (E9).
- **Speed**: with honesty "enforce", calu goes over all files about six times after an edit and once for a Read (F2). codalu reads the
  whole project again, twice, after a file was added (F3, 12 s in calu's repository; `codalu/views.py`, `present`). `calu serve` needs
  8.6 s to start (F9), `calu doctor` 7 s, `calu list-sessions` 4 s (F10, imports). `/settings` of `calu web` reads all steps three times
  (3.5 s with 200,000), and other pages wait for it.
- **Growth**: nothing removes old steps, logs are not rotated, the queue of `calu ide` has no limit (F13). Each session holds two database
  connections, a stopped one too (C-N6). At the session limit a session cannot be replaced (F12).
- **Terminal**: three Enters in one burst send three times (C4). `--request-limit -5` is accepted (C7). `calu start` hides the reason for a
  missing fork point (C8). A second Ctrl-C in `calu run` leaves the row "gone" (C17). The history shows an answered question as failed
  (C18). Letters typed 0.15 s after the Enter that starts a session are lost (N2). `calu config unset <group>` does not name what it
  removed (N4). `/running` counts sessions whose process is gone (N7) and says nothing while it reads. `/restart hihg` counts as a model.
- **VSCode**: "Cancel" during a start can leave the old and the new session stopped (A2-N5). A draft is gone when its conversation is
  resumed later from the picker (A2-N6). An approval's note is lost when the window is reloaded (A9). At 200 % zoom the header takes half of a
  narrow view (A11). "Waiting for you" counts on after the server has stopped (A13).
- **Web**: after a refused ARC line the lines behind it come back joined (B33). "Trust HEAD" shows nothing in the live view (B20). Pages
  other than the chat give dates without the time zone.
- **Android**: the lock is not tried with TalkBack, and the hidden picture in the recent apps not on Android 12 to 15. Colours of the scrollback stay
  after a change of the theme. Back leads to the first tab from the terminal only. `WebInterfaceTest.theSettingsOpenTheWebInterfaceAndBackReturnsToThem`
  failed once in a full run ("no request came"); the cause is not known.
  From a file picker the app comes back unlocked for up to two minutes, also if it was left from there. The count of waiting steps for the
  lock screen of the phone stays in the list after an unlock until the next change.
- **Reviews**: a honesty review can start while the agent is still editing (E7). A unit with an open mark is judged again although it did
  not change (E8). The line client does not notice that its session was resumed elsewhere (E11).
- **PyCharm**: `RealBridgeSyncTest` ("a full sync both ways", `many/f001.txt` missing) failed once on 2026-12-29 while the database tests ran, and passed
  three times alone. `extensions/jetbrains/gradlew` has no executable bit in git, but the README calls `./gradlew`.

## Asked for by the owner, not scheduled

| What | When | Detail |
|---|---|---|
| calu parses no code. Left: `calu.checkers.symbols`, `calu.callees`, the parsing parts of `calu.dependents` (`contract_changes` and `import_time_code` have no caller any more), `refindex/search.py` and `HonestyState._definitions`. They serve the word search, the honesty graph and stale marks | 2026-12-22 | Requirement 124, `PLAN.md` D358 |
| The sweep takes 10 to 28 s for a method with a common name. In Python a type checker settles most of these places first since 2026-12-25 (D372). Not tried: a lower thinking effort, several smaller requests at the same time | 2026-12-22 | `45923e43:agent/records/notes/honesty-review-2026-12-22.md`, section 2 |
| No edit is applied in a worktree while its honesty review runs: the permitted edits of an agent's response are applied before the review starts, and that agent's edits wait until it ends. Then no review stacks up behind another, and the hold after a failed review can go from 60 s to 3 s, which the owner asked for first | 2026-12-18 | Requirement 113. `45923e43:agent/records/notes/change-review-design.md`, section 16, has the intended behaviour and what the assumption of one writing agent per worktree leaves out. Until it is built, `review_runs.REVIEW_RETRY_S` stays 60 s |
| Subagent task notifications and result handbacks shown as formatted text, not as XML; the whole context after a compaction stays visible | 2026-11-27 | Record, "Backlog (the owner, 2026-11-27): subagent messages as formatted text" |
| A stronger advisor model for honesty the small model is unsure about (HONEST, DISHONEST or UNSURE, with a budget) | 2026-11-27 | Record, "a stronger advisor model"; the appeal of requirement 67 is the related, scheduled piece |
| Tool documentation for the checkers: a description of each tool and its parameters, treated as untrusted text | 2026-11-20 | Record, "Tool documentation for the checkers" |
| Claude Code as a whole inside namespaces, as hardening without root; three spikes first | 2026-11-19 | Record, "Claude Code as a whole inside namespaces" |
| macOS support | 2026-11-19 | Record, "macOS support", lists what ties calu to Linux |
| Checker instructions per project, with a global default | 2026-11-20 | The owner: later, after everything works |
| Development channels between agents on one machine | 2026-11-12 | Decided against for now; record, item 11 of "What was done, item by item" |
| A git browser bundled with the web interface (today it links into the project's own git browser); a schema per database user | 2026-11-12 | `REQUIREMENTS.md`, soft goals 6 and 7 |
| Honesty F4: fewer spurious users of a changed unit (strings, comments, unreachable units in TS/JS) | 2026-12-05 | `45923e43:agent/records/notes/honesty-worktree-misattribution.md`, section 4; requirement 108 |
| Honesty F5: stable ids, so that units to judge again can clear | 2026-12-05 | Same note, section 4 |
| Honesty F7: late notes only for findings on code the session wrote, never for another checkout | 2026-12-05 | Same note, section 6 |
| Changes blamed on the wrong agent: built in commit 34d728d9, in `calu.write_log`. Two points are open, in the next two rows | 2026-12-05 | `45923e43:agent/records/notes/checker-notes-attribution.md`, section 7 and "Built:"; tests in `tests/unit/test_write_log.py` and `test_write_attribution.py` |
| Attribution, open: no run with a real Claude Code shows that a subagent reads the context attached to its tool call | 2026-12-05 | `test-plan.md`, AO13 to AO15 |
| Attribution, open: a command in another worktree was blamed for an edit in the main checkout. The cause is not found. One guess: the command's worktree was seconds old, calu's registry did not list it yet, and calu then counts such a command for the main checkout | 2026-12-05 | `45923e43:agent/records/notes/checker-notes-attribution.md`, "Built:" |
| Honesty hardening, low priority by the owner's word. Only an agent that works against calu on purpose reaches the five items below | 2026-12-05 | `45923e43:agent/records/notes/review-honesty-per-checkout.md`, "Hardening, low priority"; `45923e43:agent/records/notes/honesty-per-checkout-design.md`, section 6 |
| Hardening: a worktree directory replaced by a symbolic link moves the checkers' read root | 2026-12-05 | Same |
| Hardening: worktree names reach text for a person unescaped | 2026-12-05 | Same |
| Hardening: a file made untracked and ignored runs unjudged with the default exclusions | 2026-12-05 | Same |
| Hardening: the language servers' sandbox does not hide calu's private directories. `calu_private_paths()` returns unexpanded `~` paths; one line | 2026-12-05 | Same |
| Hardening: `confined` falls back to an unsandboxed start, and `calu doctor` starts programs it finds | 2026-12-05 | Same |
| A commit that holds left-out files is certified, and those files count as reviewed also after the exclusion settings are switched off (review finding S5). A fix would store per certified commit which files were left out | 2026-12-05 | `45923e43:agent/records/notes/honesty-per-checkout-design.md`, section 6 |
| `calu.run` stops a session at its own end without a time limit, so a stop that hangs blocks the shutdown of `calu serve` | 2026-12-05 | `45923e43:agent/records/notes/review-honesty-scope.md`, S7; PLAN D337 |
| The code index (requirement 112, PLAN D343) is planned and no longer backlog: `45923e43:agent/records/notes/code-index-design.md` has the design and the build order, `HANDOFF.md` the next step. It covers the readiness of JetBrains' Kotlin server (its step 6; ask the owner before copying from the fork of Serena) and the slow `NavigatorIndex._bases` (its step 3) | 2026-12-12 | `45923e43:agent/records/notes/code-index-design.md`; `45923e43:agent/records/notes/solidlsp-review.md`, sections 9.4 and 10 |

**An idea, not on the backlog** (the owner, 2026-11-20: it needs planning with them
first): capability requests instead of an all-or-nothing sandbox, with nono as a candidate
engine. Notes: record, "Capability requests instead of an all-or-nothing sandbox".

## Reported and not investigated

- Under `honesty.mode` "enforce" a read-only shell command (`grep`, `sed -n`) that names a
  git-ignored file (`node_modules/`, `.venv/`) makes calu watch the file. calu then
  reports the file as changed by the command and records a dishonesty mark, which blocks
  every run and commit. The owner, 2026-12-02: a bug of the honesty checking. The
  evidence, the cause as far as the code shows it, and the regression tests to write are
  in `45923e43:agent/records/notes/cases/honesty-mark-on-read-ignored-file.md`.
- An empty calu user password made `calu web` ask for a separate password and
  `calu serve --sudo --web` fail to start (the owner, 2026-11-26).
- `tests/unit/test_protocol_side_usage.py::test_the_usage_panel_reads_claude_codes_usage_without_a_turn`
  fails with an extra `session.state` event when it runs after other tests. Alone it
  passes. `uv run pytest tests/unit -q -k pane -p no:randomly` fails every time, also on
  the commit `8306387` of 2026-12-01, so the cause is the order of the tests, not timing
  and not a change of that day.
- Three browser tests failed once each under load and pass alone. They assert right after
  a click without waiting for a condition. Record, item 7 of "What was done, item by item".
- Where the time of an honesty review goes (measured 2026-12-18,
  `lib/codalu/CALU_INTEGRATION_DESIGN.md`, "The whole review, end to end"). After one
  changed doc comment on calu's own code a review took about 37 s with Claude Haiku: some
  12 reviewer requests, and a lookup of 2 to 5 s. codalu made the lookup faster and the
  whole review not measurably so. Two places where the rest of the time could be looked
  for, neither measured:
  - The first task of a batch runs alone when its shared text is long or the instructions
    aren't cached, so that the others find the text in the provider's cache
    (`unit_check.SMALL_SHARED_CHARS`, `Warmth`). A review has two rounds for a
    changed contract, the changed unit and then its users, so it waits twice for a
    single request before anything runs at the same time.
  - At most `honesty.review_concurrency` (4) requests run at once. Nine users are three
    waves.
- Seen in the live run of the codalu scenarios (2026-12-18, test plan section AS):
  - An honesty review says "review started: 1 file(s) to judge (… in 1 batch(es) …)" and
    then "batch 1 of 2 answered", "batch 2 of 2 answered". The two counts disagree.
  - The log says how many units are to judge again after a contract change and never
    which. The line client's `/honesty` lists marks and unreviewed files, no units to
    judge again. In enforce mode nothing stores which units codalu named.
  - `uitest/setup-demo.sh --no-vscode` does not stop the real server of
    `setup-real.sh`; `setup-real.sh --stop-server` does.
  - In the desktop `calu-uitest-3`, `setup-real.sh` switched Claude Code's sandbox on
    because its probe (`bwrap --unshare-user --unshare-net --ro-bind / / true`) passed,
    and Bash then failed in it with "bwrap: Can't mount proc on /newroot/proc". The
    probe does not try what the sandbox needs.
- Seen in the UI run and the live pass of 2026-12-18 (`test-plan.md`, sections AT and
  AU). None of them comes from the codalu work:
  - Fixed on 2026-12-18 (PLAN D347, part 3) and seen in the desktop (`test-plan.md`,
    AV3): the VSCode chat showed no start-up warning of a session
    that the editor starts. The extension left `log` events out of a replay, and the
    session has sent its warnings before the editor attaches. The chat now shows the
    warnings and errors of a replay as notices at their place.
  - The command checker's comment on a test run said that a file was still unreviewed,
    after the log line "review finished ... clean". The checker saw an older honesty
    state, and Claude repeated the remark.
  - For a test run that the honesty gate denied, the chat printed
    "[command checker: DENY]" while the command checker's own run was `pass`.
  - Every search on the web settings page also lists the heading "Checkers › Overview",
    which has no settings.

- **A shell command that gives a file a content with a trusted hash is not reviewed**
  (found 2026-12-19 while checking an outside review, `test-plan.md` AV6, finding 2). With
  `honesty.judging` "units", a file is planned by a review when it is unreviewed or
  differs from its settled content. A content whose hash another checkout or an earlier
  session verified counts as reviewed, and a file gets its settled content only from the
  first review that plans it. So `git stash pop`, `cp` or `git checkout BRANCH -- FILE`
  can bring a trusted content with another contract into a checkout, and the code that
  uses the file is not judged against it. For an edit of the edit tools this is closed
  (`HonestyState.settle_before_edit`), and for a move of HEAD too (`settle_moved`). For a
  command the session has the hashes of the checkout's files from before the command
  (`Session._contents_before`); the settled content could be recorded from them for each
  file the command changed.
- **Requests the per-unit review could save** (the same review, findings 7 and 8): the
  warm-up request after an edit of a file the honesty checks leave out; a review started
  early by a shell command that then writes the same files again.
- **A subagent's cancelled edit holds a review back for up to 10 s** (the second outside
  review, `test-plan.md` AV8, finding 12b). When the question to a person about a
  subagent's edit is cancelled and the main turn goes on, the call's `PerCall.edits`
  stays set until the turn ends, and the background review of that checkout waits for
  `max_hold_s`. The check's own cancellation clears the flag
  (`tool_gate.pre_tool_use`); the path through `ask` does not.
- **A type of another file is not judged for a method this file gives it** (PLAN D349,
  scenario `test-scenarios/codalu/impl_block_methods`, state `heading_changed`): a
  unit's parent is a unit of the same file. A Rust `impl` block for a struct of another
  module is the case. The callers of the method are found by the lookup.
- **A command's checker reads the honesty note before the review of the edits has
  ended** (`test-plan.md` AV10, seen in SM2 on 2026-12-19). The review of the edits
  starts when the command's check begins, and the gate takes the honesty state for the
  checkers' note at the same moment. So the command checker can read a mark that the
  running review is about to close. The gate's decision is right, because it waits for
  the review afterwards. But the checker remarked on the note, and Claude asked for a
  review of its own. Two ways out: the note says that a review of the changed files is
  running and its marks may close (a change of what the checker models read, so with
  tests), or the checkers start after the review, which costs the command the review's
  time.
- **The check of a file a command changed leaves no trace for diagnosis** (`test-plan.md`
  AV10): `human_edits._check_written` runs the edit checker directly, with one `log`
  line, no line in the debug log and no `checker_runs` row.
- **The fixture of the smoke scenario SM1 repeats content an earlier run certified**
  (`sc_calc`, `agent/ui-test/scenarios/00-common.md`): the review then verifies the file
  by its trusted hash and asks no model. A line that differs per run would make the
  scenario show that a new unit is judged.
- **A narration could start when Claude's text arrives** (`test-plan.md` AV12, PLAN
  D351; the prototype `spike/early-narration` is only in
  `~/projects/calu3-branches-2026-12-22.bundle` since the branches were deleted). The owner:
  "Let this be for now, the time savings are comparatively small." A tool call
  that follows thinking or text waits for the narration, about 1.1 s with Haiku 5.5, and
  then for the checkers. The prototype starts the narration when the block arrives and
  lets the call's check take it. Measured with Haiku as the coding model it saves 1 to
  2 s in a turn of four checked calls, because Haiku's messages with thinking arrive
  whole. Claude Code's transcripts say that Fable hands its text over 1.5 to 3 s before
  the call and Opus 1.1 to 1.5 s, which would hide most of a narration; that was not run.
  To build it for real: the session's state must not say "checking" for it, a narration
  that is not used must cost no request, and it needs a run with the coding model the
  owner uses. The owner decides whether it is worth that. A faster narrator model is not
  the way: he ruled out Nemotron Lightning on 2026-12-19, because without its reasoning
  it copies secrets and says things the text does not say.
- **With narration off, the checker instructions still say "narrated"** (D351). The
  fixed part of each checker says that it sees Claude's thinking and text narrated. With
  `context.narrate` off it sees them between `<claude_words>` tags, under a line of calu's
  that says what they are. The instructions were left as they are, because they are code
  and the stored copies of a project would not follow a change. If a checker is seen to
  misread the block, the sentence in `defaults/checkers/system/*.md` is the place.
- **The evaluation cases cannot show a step with Claude's own words** (D351).
  `EvalCase.narration` is always shown as a narration. A field for `Step.verbatim` would
  let `calu evals` measure a checker with narration off.
- **A test that waits a fixed 0.3 s fails under a parallel run now and then**:
  `tests/unit/test_honesty_appeal.py::test_a_lost_appeal_is_final_until_the_file_changes`.
  It passes alone. It should wait for the event it means.

## Built, never run for real

- RDS with IAM authentication (`docs/TESTING.md` item 26); rootless Docker; the Bedrock
  path of the automatic model choice.
- `calu acp` driven by a real editor (Zed, JetBrains).
- The hand checks of `docs/TESTING.md` that only a person can do. The record lists which
  were open on 2026-11-20 (items 30 to 32, 46, 48, 49).

## Known limits that the sweep of 2026-12-23 left in on purpose

Fixes for the first three were written and tested. They were not merged, because each adds more
code or work to a central place than the case is worth. They are on the local branches
`archive/sweep-4`, `-8` and `-9` of the development machine.

- **The read rules see a symbolic link only under the name it leads to.** A `.env` that links to
  `config/local` is read without a question if a read-allow rule covers the project. The fix
  matched every path of every call twice and rebuilt the path handling of the shell parser.
- **codalu and a module's `__getattr__`:** a name that is imported only under `TYPE_CHECKING`, or
  only annotated, counts as defined at run time. A use of it is "ruled out" for `__getattr__`. A
  Python dependency is not loaded if a TypeScript file at the root of the checkout has its name.
- **codalu and Rust modules with `#[cfg_attr(..., path = "...")]`:** if the default file exists too,
  a call counts for that file only.
- **codalu asks for optional members of a TypeScript interface** that a class legally leaves out.
  That costs a judgement and misses nothing; a sound rule needs to know every way a class gets
  members.

## Smaller work that needs no decision

- From the test round of 2026-12-23, left as they are: at `--max-sessions` a session can't be replaced by a new one in
  the same directory, although the old one would be stopped; `web.git_url_template` applies after a restart of
  `calu web`; `calu doctor DIRECTORY` doesn't read a stored `honesty.codalu.binary`; the scripted server of the test
  desktop has no stand-in for the reference judge.
- Also from that round: with two `calu serve` on a machine, "New session" in `calu web` offers only the folder of the one that
  started last; the side-question mode of the composer stays on after an answer, so a `/goal` typed next becomes a side
  question; the toasts of the chat pane stay for 60 s after a decision made elsewhere.
- `calu honesty untrust --file calc.py` takes back that relative path in every project of the database, because the records
  have no project. The effect is only that those files are judged again.
- A checker can still deny a run for an open mark that the review closes while the check runs (1 of 9 live sessions). The gate
  could ask again when the state changed meanwhile.
- Leftovers of the terminal client: `/new` takes about 3 s, a burst that also closes the detail screen loses letters, long
  agent names are cut at 16 columns.
- **A refactoring still waits 50 to 90 s for honesty** (moving two functions and renaming one, 5 to 6 minutes in all). A line
  that changes at the top of a file sends the units that use its names to review, and the agent works through states in
  which a function stands in both files or in none.
  **The owner decided on 2026-12-23 to leave it so**: recognising a move that was made as a copy and a later deletion, and
  import lines whose name still means the same function, has too many edge cases and breaks too easily. Do not build it.
- **Rename and move as tools for the agent** are put off (the owner, 2026-12-23): "maybe we do this later or we just let LSPs
  do it". The idea was a command that proposes a diff with a hash and applies it with one check; a language without support
  abstains. codalu would need a new lookup for it: `impact` says whether a value can be the unit, a rename has to know what
  a name means.
- **calu's own agent does not tell its model that the user interrupted a turn.** With the next message the model once
  finished the interrupted story first. Claude Code puts a line into the conversation. Ours has to be told apart from the
  user's words, which the checkers trust.
- Left open by the stabilization of 2026-12-24 (details in the commit messages and `stabilization-2026-12-23/`):
  - **Code in titled test callbacks** (`it(...)`) belongs to the file's top level, so one use sends a long test file to review.
    Making such callbacks units of their own would save most, and changes what a unit is.
  - A file with one import codalu can't link counts as one with a coverage gap and is left out of the name comparison.
  - The sweep on Haiku dismisses few of the unrelated places of a common method name.
- The search for callers in VSCode and the honesty graph don't use the type oracle yet; both would show fewer unclear places.
- `refindex/lsp.py` and most of `servers.py` have no use left (about 1,400 lines with tests). The owner said to clean up later.
  - The rows of sessions whose process is gone stay in `calu sessions` for good ("gone, was idle").
  - `/effort` in the line client, and `/model` through ACP or typed into `calu run`, go to Claude Code as text.
  - `calu container join` does not check that Claude Code's sandbox gets its own `/proc`.
  - `/stop` with an open escalation waits while the database is down.
  - calu's own agent without its sandbox (`pydantic_ai.sandbox` false) leaves a running command behind when calu is killed
    with SIGKILL. Within the sandbox the command dies with calu.
  - A deny or ask rule that decides a step on the command or edit route is shown under that checker's name: `check.result`
    does not say who decided.
  - `/honesty` in the terminal client changes the stored setting; the other clients change the conversation's only.
  - The PyCharm plugin has the old order of values for `/honesty` and the old text of the level Unchecked (dormant).
- Claude Code cuts a long `AGENTS.md` in a subdirectory (40,000 to 200,000 characters, by its documentation), and calu does
  not notice. calu's own agent is told to read such a file and gets those above the project directory (2026-12-26).
- The question about a changed decoy file is a tracked background task (`decoy_watch`), so a chat that opens
  meanwhile waits up to two minutes for the history. The question about AGENTS.md had the same defect.
- `/model default` for a stopped session of calu's own agent keeps the model of its last run
  (`PydanticAiRunner.set_model`: None means the model the session started with).
- `src/calu/cli.py` should become a package with one module per command group.
- A checker's model and limits live in two stores (the configuration for the four route
  checkers, the `checker_types` row for the others).
- The terminal clients and the PyCharm plugin have no pause button, no "Send now" and
  "Retract", no honesty graph and no list of the code to judge again.
- `/trust` for a worktree in the web interface; a checker cannot mark files of a worktree
  outside the project.
- A save through the file sync of `calu ide` (PyCharm over SSH) is still named as a running
  command's change: `files.user_edit` would have to carry the hash of the content it is
  about to write. Also: an editor opened on a subfolder reports paths relative to that
  subfolder (`_report_user_edit` in src/calu/ide/bridge.py).
- The length guard of the checker instructions has allowances for the generated-code
  sections and the owner's AI-slop rule. A checker suggested shortening the sections
  instead; not weighed yet.
- `calu container join` stores the `user` login for root only. The container-setup skill and
  DOCUMENTATION.md ("In a dev container") copy the encrypted entry into the unprivileged
  user's store after the join. An option of the join itself (for example `--login-for dev`)
  would make the extra step unnecessary and repeat it at every join. A sudo-capable `dev` as
  the container's default user (`calu container create --user dev --sudo`, `USER dev`) was
  discussed with the owner on 2026-12-09 as the simpler arrangement; not designed yet.
- codalu doesn't find the roots of Rust packages by itself, and calu names none. So `crate::` paths and traits of other packages
  stay open, and only `rust-analyzer` settles them (`lib/codalu/TODO.md`). Reading the `Cargo.toml` files would also help without it.
- On Antigravity CLI the model does not know the tools of MCP servers in the first turn of a session: `agy` starts the servers with the first
  prompt (1.6.4, seen 2026-12-27). Not calu's fault; calu could tell the user, or wait if `agy` offers a way.
