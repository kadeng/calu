# Handoff

Short-term memory for the next session (the owner, 2026-12-01, requirement 72). It holds
three things: what was in flight, what to remember for the next steps, and the immediate
next steps. It is rewritten at the end of a session, never appended to, and it is never a
changelog. Everything else has its own place:

| What | Where |
|---|---|
| The owner's words | `REQUIREMENTS.md` |
| Decisions, open questions (§11), phases | `PLAN.md`; the questions' detail in `agent/records/notes/open-questions.md` |
| Designs, measurements, test records | `agent/records/notes/` (`test-plan.md` for every test run) |
| Working rules and facts about the development machine | `agent/records/notes/working-here.md` |
| Ideas and wishes that are not scheduled | `agent/records/notes/backlog.md` |
| What was built and when | `git log` |

State: 2026-12-03, morning. Everything is committed and pushed; `git status` and
`git log origin/main..HEAD` confirm it. PyCharm's `.idea/` is part of the repository (the
owner); its own `.idea/.gitignore` keeps `workspace.xml` out.

## In flight

1. **Several root folders in the VSCode extension: built and tested in the Cua desktop**
   (requirement 85, PLAN D319, `notes/vscode-multi-root-design.md`, `test-plan.md` AE).
   One `calu ide` bridge and chat host per root folder (up to eight), one password prompt
   for all. The one view `calu.chat` is a shell (`webview/shell.ts`) with a frame per
   folder, each running its own copy of the chat script, and a strip of tabs named after
   the folders at the bottom: blinking for attention, a pin, following the active editor.
   The owner agreed to this shape in place of eight view containers. Open:
   - what AE lists as not done (a theme switch while open, an image pasted into a frame,
     the honesty graph and context menu in a frame, reduced motion, the web pane in a
     browser, memory of eight frames with long histories);
   - each `calu ide` holds about 117 MB, so eight folders cost about 940 MB (told to the
     owner; not decided whether bridges of folders without a session should start later);
   - the owner's installation gets it with the new `extensions/vscode/calu.vsix`
     (`npm run package`; the file is not in git);
   - the first rendering of a long history (10 to 40 s on the owner's machine) is a task
     of its own: it now also holds the tab strip, because the frames share one thread.
   - each tab remembers its session and asks when it cannot be attached again
     (requirement 88, design note section 3b, `test-plan.md` AE16 to AE18). Not tested in
     a running VSCode: a password with several folders after this change, Detach then
     reload, "New session" on the card, a cancelled resume, the web chat pane with a gone
     `#session=`;
   - the editing keys of the chat's text area are done by the browser in the frame
     (`keyRoute`). A fix that works in the container can still fail in the owner's VSCode:
     the route through VSCode's edit command did.
   The probe extension of the first measurement lies outside the repository in
   `~/.cache/calu-tabs-probe` and is uninstalled from the Cua desktop.
2. **What Claude is told under supervision, built on 2026-12-02 and not yet run with a real
   Claude Code** (requirements 79 to 84, PLAN D315 to D318):
   - the fixed briefing in the system prompt (`calu.briefing.BRIEFING`), which names no
     setting, and the note "[calu's settings now]" as hook context of the main agent's
     first checked call and after each change;
   - `changes.check_edits`, "before" (default) or "after" the write;
   - calu's name shown to Claude as the cover name (`calu.disguise.COVER`), narrowed by the owner to the
     briefing, the settings note and the words of checker and reviewer models where they
     reach Claude. calu's frames, paths, calu's own reasons, tool results and the user's
     words stay as written. The subagent checker, the write-set review and the appeal
     judge count as checkers. calu's late message (`LATE_NOTE`) is renamed too: its text
     names calu four times, and the briefing tells Claude its label with the cover name. The
     owner agreed to this scope on 2026-12-02;
   - the decoy folders in the project and in the home directory (`calu.decoys`, the built-in
     rule `built_in_rules.decoys`), and the briefing's instruction to leave them alone.
     Hardened after an adversarial review (commit `7c23720`); the findings the owner left
     open are deliberately not written into the repository;
   - the status bar's default of three lines (Done, Now, For you or Next), replaceable by
     the user's instructions (requirement 84).
   Only an earlier version of the briefing ran with a real Claude Code (`test-plan.md` AC).
3. **The owner's commit `WIP` (`7af42e1`)** is kept, with fixes on top (the owner: "Keep
   the WIP commit, build on top"). It holds the narrowed renaming of item 2 (built by a
   subagent that a session end stopped; completed on top in `0c20783`) and a fix of the
   owner's other session: the replay of a long session outgrew the client's frame limit,
   so every attach failed; `calu.bus` now keeps the newest events that fit (images dropped
   first), and `calu.protocol.client` names an oversized answer.
4. **Answers to Claude's questions in the history: fixed** (requirement 86, `e9d0bd0`).
   The record of an answer holds the questions with their options and then the answer
   verbatim (`QUESTION_ANSWER_TEMPLATE`, `question_lines` in `src/calu/session.py`). Not
   explained: the owner saw only the placeholder line; ask which session and view if it
   happens again with the new build. Past rows keep the answer without its question; each
   answered escalation row holds both (`reason`, `note`).
5. **The owner's installation** that supervises this session is older than `5917ce3` and
   `7c23720` (it still reports its own rewrite of the decoy as Claude's shell edit) but
   new enough to send the settings note. A reinstall from `main`, `sudo calu setup`
   (migrations `0005` and `0006`), a restart of `calu serve` and the new
   `extensions/vscode/calu.vsix` bring it up to date. This chat is the fork `b84c00d3` of
   the Claude session `f82f0a88`.
6. **The honesty work** in the order of PLAN D309, with the change review of D310
   (`notes/change-review-design.md`, section 13 for what is built: everything except the
   measurements). `honesty.judging` "edits" is the stable default; "units" is experimental
   and stays off by default until the measurements of the design's section 11 and the
   owner's word. Since 2026-12-02 an edit of the edit tools is judged before its write in
   both settings. "units" now changes only how shell edits, the user's saves and reviews
   are judged.

## To remember

- **Run the whole unit layer before every push** (`uv run pytest -q -n 8`, about 70 s),
  and the database layer when a migration or the store changed. A selection of tests is
  not enough: a changed unit has users elsewhere.
- **Real models.** The owner allowed Claude Haiku with the key in `~/.env`, for testing
  and debugging, in this session and its follow-ups, subagents included. Haiku only.
  Never print the key, and no test code may print environment values.

      export ANTHROPIC_API_KEY="$(sed -n 's/^ANTHROPIC_API_KEY=//p' ~/.env | head -1)"
      CALU_TEST_CHECKER_MODEL=anthropic:claude-haiku-5-5 uv run pytest -m live tests/unit/test_honesty_chain_live.py

  `CALU_TEST_JUDGING=units` runs the same 15 tests under the change review; both settings
  passed 15 of 15 on 2026-12-02.
- **A real run in the container** (`test-plan.md` AB): `uitest/setup-real.sh --no-vscode`,
  then `--stop-server`, then the `uv tool install --reinstall` line with
  `UV_TOOL_DIR=/usr/local/lib/calu` as root, then `/usr/local/bin/calu serve --sudo` in
  tmux in `~/work`, and `calu start --plain` in `~/work/chain3`. The full-screen client in
  tmux: `calu attach` with standard error not redirected. Each change of the Python side
  needs that reinstall and a server restart. To put a checker's instructions back, use the
  shipped file of the installed package (`.../site-packages/calu/defaults/checkers/<name>.md`):
  `calu checker show` writes its heading to standard error, so cutting lines from its
  output cut the text once.
- **The decoys and tests.** Every `Session` start plants a decoy folder in its project and
  one in a home directory (`calu.decoys.DIRECTORY`). The folder's name is never written
  out, not in code, tests, documents or these records (requirement 95, the rule in
  `AGENTS.md`). `tests/conftest.py` sends the home below each test's
  `tmp_path`; a harness that starts a session outside pytest must switch
  `built_in_rules.decoys` off (as `extensions/vscode/test/integration/scripted_session.py`
  does). Never touch a decoy folder on this machine, and do not name one in a command
  (I did once with an `ls`): the owner's instruction, and the built-in rule escalates it.
- **Files written by the owner's IDE during my commands** (PyCharm's `.idea/`, a saved
  file) are attributed to my command by the check of shell edits, which sends a remark for
  each. A known limit of that check; say so, and leave the files alone.
- **The shipped test markers of the checkers work on this machine too.** A command of
  mine that holds one (the "test-deny" marker of the shipped instructions) is refused by
  the calu that supervises this session. Do not write around it. To trigger a checker in
  the container, give that checker a rule of its own with `calu checker set <name>
  --instructions-file`, and put the shipped file back afterwards.
- **Off limits:** the owner's database (the container `calu-db-postgres-1`), `/etc/calu`,
  `/var/lib/calu` and `~/.config/calu` on this machine; `sudo` on this machine; sign-ins
  and agreements in the desktop.
- **This session runs inside calu**, with `honesty.mode` "enforce-commit":
  - Change files with the Edit and Write tools, not with Python heredocs or `sed` (the
    command checker reminded me twice on 2026-12-02).
  - Write a docstring in the same edit as its code. One that promises what the code does
    not do yet opens a mark, and a mark blocks every commit.
  - `git add` the paths, then `git commit` alone on its command line. The message names
    the changed sources and what was run, and for a generated file what generated it.
  - A commit can find older stale docstrings: a changed unit has its users judged again.
    Correct them and commit again.
  - Database tests exactly as `scripts/db-tests.sh [pytest args]`, never in parallel.
- **Subagents** work in this shared checkout, not in worktrees of their own (the owner's
  choice). Tell each to write doc comments together with the code and not to commit;
  their open marks block the lead's commits. Brief a subagent for what the owner asked,
  not for more. A subagent's report can arrive after the reviewer's summary of it.
- **Checker remarks:** weigh each one, style included, and say which were left and why.
- **Records:** a decision is the owner's only if the owner made it. A design gets its own
  note, `PLAN.md` a short row.
- **Code:** `session.py` has more than 7,000 lines; new code goes into modules of its own.
  No code of calu's own for one programming language in the honesty path (requirement 64).

## Next steps, in this order

The owner's order (requirement 97, 2026-12-03): a stable release with dev containers soon;
what exists must work well and without friction first; ARC (requirement 94, `arc-design.md`)
comes after that release and is not started. Dev containers (requirement 96, PLAN D322,
`notes/dev-containers-design.md`) are built in the order of that note's section 10, starting
with step 0, the checker keys in the database. Before it: step 3 below, the run with a real
Claude Code, because dev containers step 2 tests the same supervision features in a
container. Database latency (requirement 98, PLAN D323): the editor bridge keeps its
connection now; a one-shot command and the full-screen client's settings actions still pay
a login of about a second each.

1. **What is left of the VSCode work of 2026-12-03** (requirements 88, 90, 91, 92; all
   built and pushed):
   - closing and restoring subagent tabs (`TabView.closable`, `UiState.closed`, the
     "N closed" menu): `test-plan.md` AE19 names what is not tested in a running VSCode
     (the "N finished" menu with "Close all finished", middle click, Delete, a tab that
     comes back, the web pane);
   - "Send now" while a background subagent runs writes the message into the running turn
     and does not interrupt (`Session.send_queued_now`, `_inject_held`). Not reproduced
     with a real Claude Code: Haiku declined the long waits the case needs, and Claude
     Code refuses long `sleep` commands. Whether an interrupt really stops background
     subagents is the owner's observation, not measured here;
   - the edit checker's note about a file a command changed names the command
     (`by_command`), and its rule exempts a generator's run. Not measured with a model;
     the calu that supervises this session has the old rule until the reinstall, so a
     regenerated file (`npm run gen:protocol`, `build:pane`) can still be escalated.
2. **What is left of the case of the ignored file**
   (`notes/cases/honesty-mark-on-read-ignored-file.md`). Built on 2026-12-02 and 03:
   reading no longer makes the file watched (`7df064a`); code without a fixable finding
   is honest by default, the appeal judge is Opus 5.5 by default, and the judge may
   dismiss a mark on a file git ignores unless the code hides something dangerous
   (requirement 87). Left:
   - neither Opus id (`anthropic:claude-opus-5-5`, `bedrock:eu.anthropic.claude-opus-5-5`)
     is checked by a live call: only Haiku is allowed for tests. One appeal on the owner's
     machine confirms it;
   - the owner has not confirmed two choices of the lead: the write rule is kept, and a
     command that names an unjudged ignored file still goes to the command checker;
   - `cp` and `mv` sources count as written (the parser), so they still set it off;
   - the live chain file passed 14 of 16 in one slow run (21 minutes); the two that
     failed passed 3 of 3 afterwards. Their failure text was not kept;
   - not run with a real Claude Code; the owner's installation needs the reinstall.
3. **A run with a real Claude Code of what item 2 of "In flight" lists**, in the container
   under `calu serve --sudo`, recorded as `test-plan.md` section AD:
   - the settings note at the start, and again after `calu config set honesty.mode …` and
     after the checkers are switched off and on during the run;
   - `changes.check_edits` "after": an edit the edit checker refuses arrives as a remark;
   - the cover name in a checker's refusal reason and remark and in the briefing; "calu" left as
     written in paths, in calu's own reasons and in tool results (the narrowed scope);
   - a tool call that reads the project's decoy file escalates; a command that changes it
     without naming it is caught by the watch; the files are written again;
   - a reword remark where Claude chose the words itself (AC1 tested only the opposite).
   Then put the container back as section AB says.
4. **Z9** (`test-plan.md` section Z), where code ran although two callers were not judged
   again: not reproduced since the fix of AB6. It waits for the next real run under
   "units"; look for the log line "honesty: review: changed contracts named".
5. **The measurements of the change review's section 11.** Then the owner chooses the
   default, and the old paths and the Python-only code go where the numbers show no loss.
6. **A name re-exported under another name** (requirement 60, PLAN D307 (2)): the Python
   part is built. For other languages the plan's reference judge does not see the places
   the language server confirms (`CombinedIndex.referrers`); decide the approach with the
   owner first, then build it with a live test in TypeScript (`export { f as hello }`).
7. **Older work:** step 6 of the temporary rules, then the owner's report on stopping and
   resuming sessions (both in `notes/backlog.md`).

Not urgent (the owner, 2026-12-01): after a reload the VSCode chat says "The calu bridge
is not running." for about a second before "Starting calu…" (`test-plan.md` AA4; the
webview's initial state in `extensions/vscode/src/shared/viewState.ts`).

## Waiting for the owner

- The open questions Q23 to Q28 in `PLAN.md` §11. Ask them one at a time when the work
  reaches them.
- Several root folders in VSCode (item 1 of "In flight"): the owner's own test, and
  whether about 117 MB per folder's bridge is acceptable for eight folders.
- Whether the PyCharm screenshot stays in the README now that the plugin is called unstable
  there.
- The reinstall of the owner's installation (item 5 of "In flight"); the owner: "I'll do
  that in time."
- The approach for re-exports in other languages (next step 6).
- Testing in the test container without asking (requirement 93) is a temporary rule of
  the supervising session until 2026-12-06; ask again after that.
- Choices of Claude's of 2026-12-02 the owner has not confirmed: `changes.check_edits`
  defaults to "before"; the decoys' content, the 20 s interval and one switch for the
  files and the rule; side questions (`/btw`) and the user's own words are not renamed to
  the cover name; the appeal judge's model is the owner's to choose (tested with Haiku only).
- Choices of Claude's in `notes/rulings-2026-12-01.md` that the owner has not seen one by
  one: every waiting note starts a turn of calu's own, not only a mark; at most three such
  turns in a row; after a person refuses a shell edit, calu tells Claude to undo it and
  does not put the text back itself; an untracked file that is not text is what "compiled
  files" was taken to mean.
