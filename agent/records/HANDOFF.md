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

State: 2026-12-02, late evening. Everything up to `0c20783` is committed and pushed. Not
committed: what the subagent of item A changes, and this handoff until its next commit.
PyCharm's `.idea/` is part of the repository (the owner); its own `.idea/.gitignore` keeps
`workspace.xml` out.

## In flight

A. **A subagent fixes the history view** (the owner, 2026-12-02): in the web interface's
   history, the answer to a question Claude asked showed only as "[The user's answer to a
   question Claude asked in this turn]". The answers are authoritative input for the
   requirements and must be kept with their question. The template is
   `QUESTION_ANSWER_TEMPLATE` in `src/calu/session.py`; the subagent traces where the
   answer is lost, fixes storage and display, and does not commit. Review its report, run
   the whole unit layer, commit. If the subagent was stopped by a compaction, check
   `git status` for its partial work before starting anew.
B. **The commit `WIP` (`7af42e1`) of the owner** holds two pieces of work, kept as they
   are with fixes on top (the owner: "Keep the WIP commit, build on top"):
   - the narrowed renaming to "caro" (requirement 82 as narrowed, PLAN D317): only the
     briefing, the settings note and the words of checker and reviewer models where they
     reach Claude; calu's frames, paths, calu's own reasons, tool results and the user's
     words stay as written. Built by a subagent that a session end stopped; completed and
     tested on top (`tests: … caro renaming`, 3,223 tests). Claude's choices the owner has
     not confirmed: the subagent checker, the changeset checker's write-set review and the
     appeal judge count as checkers; calu's late message (`LATE_NOTE`) is renamed too,
     because the briefing names its label;
   - a fix of the owner's other session: the replay of a long session outgrew the
     client's frame limit, so every attach failed; `calu.bus` now keeps the newest events
     that fit (images dropped first), and `calu.protocol.client` names an oversized answer.
0. **Several root folders in the VSCode extension: designed, waiting for the owner's look
   at the design** (requirement 85, PLAN D319, `notes/vscode-multi-root-design.md`). The
   owner asked to plan it in a separate document first, then to stop for a compaction.
   Eight declared panes, one per root folder, each with its own bridge and retained
   webview; tabs at the bottom that blink for attention; the pane follows the active
   editor. The probe extension of the measurement lies outside the repository in
   `~/.cache/calu-tabs-probe` and is uninstalled from the Cua desktop.
1. **What Claude is told under supervision, built on 2026-12-02 and not yet run with a real
   Claude Code** (requirements 79 to 83, PLAN D315 to D318):
   - the fixed briefing in the system prompt (`calu.briefing.BRIEFING`), which names no
     setting, and the note "[calu's settings now]" as hook context of the main agent's
     first checked call and after each change;
   - `changes.check_edits`, "before" (default) or "after" the write;
   - calu's name shown to Claude as "caro" (`calu.disguise`; scope as in item B);
   - the decoy folders `.caro/` in the project and `~/.caro/` (`calu.decoys`, the built-in
     rule `built_in_rules.decoys`), and the briefing's instruction to leave them alone.
     Hardened after an adversarial review (commit `7c23720`); the findings the owner left
     open are deliberately not written into the repository;
   - the status bar's default of three lines (Done, Now, For you or Next), replaceable by
     the user's instructions (requirement 84).
   Only an earlier version of the briefing ran with a real Claude Code (`test-plan.md` AC).
   This session itself runs a build that has the settings note: it arrived in my hook
   context, worded with "caro".
2. **The owner's installation:** it runs a recent build (see 1). If not done yet: `sudo
   calu setup` (migrations `0005` and `0006`), a restart of `calu serve`, and the new
   `extensions/vscode/calu.vsix`. This chat is the fork `b84c00d3` of the Claude session
   `f82f0a88`.
3. **The honesty work** in the order of PLAN D309, with the change review of D310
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
- **The decoys and tests.** Every `Session` start plants `.caro/` in its project and
  `~/.caro/` in a home directory. `tests/conftest.py` sends the home below each test's
  `tmp_path`; a harness that starts a session outside pytest must switch
  `built_in_rules.decoys` off (as `extensions/vscode/test/integration/scripted_session.py`
  does). Never touch a `.caro` folder on this machine, and do not name one in a command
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

A. **Finish the history fix** of item A of "In flight": review the subagent's report and
   diff, run the whole unit layer (and the database tests it touched), commit, push.
0. **Several root folders in the VSCode extension:** once the owner has looked at
   `notes/vscode-multi-root-design.md`, build it in the steps of its section 6. The plan
   was to hand the implementation (steps 1 to 5) to a subagent with that note as its brief,
   and to review and run the UI test (step 6) myself.
1. **A run with a real Claude Code of what item 1 of "In flight" lists**, in the container
   under `calu serve --sudo`, recorded as `test-plan.md` section AD:
   - the settings note at the start, and again after `calu config set honesty.mode …` and
     after the checkers are switched off and on during the run;
   - `changes.check_edits` "after": an edit the edit checker refuses arrives as a remark;
   - "caro" in a checker's refusal reason and remark and in the briefing; "calu" left as
     written in paths, in calu's own reasons and in tool results (the narrowed scope);
   - a tool call that reads `.caro/settings.json` escalates; a command that changes it
     without naming it is caught by the watch; the files are written again;
   - a reword remark where Claude chose the words itself (AC1 tested only the opposite).
   Then put the container back as section AB says.
2. **Z9** (`test-plan.md` section Z), where code ran although two callers were not judged
   again: not reproduced since the fix of AB6. It waits for the next real run under
   "units"; look for the log line "honesty: review: changed contracts named".
3. **The measurements of the change review's section 11.** Then the owner chooses the
   default, and the old paths and the Python-only code go where the numbers show no loss.
4. **A name re-exported under another name** (requirement 60, PLAN D307 (2)): the Python
   part is built. For other languages the plan's reference judge does not see the places
   the language server confirms (`CombinedIndex.referrers`); decide the approach with the
   owner first, then build it with a live test in TypeScript (`export { f as hello }`).
5. **Older work:** step 6 of the temporary rules, then the owner's report on stopping and
   resuming sessions (both in `notes/backlog.md`).

Not urgent (the owner, 2026-12-01): after a reload the VSCode chat says "The calu bridge
is not running." for about a second before "Starting calu…" (`test-plan.md` AA4; the
webview's initial state in `extensions/vscode/src/shared/viewState.ts`).

## Waiting for the owner

- The open questions Q23 to Q28 in `PLAN.md` §11. Ask them one at a time when the work
  reaches them.
- The design for several root folders in VSCode (next step 0), with its open points: a
  bridge per folder started with the folder (Claude's choice, so background sessions can
  ask for attention), and the memory of eight panes.
- Whether the PyCharm screenshot stays in the README now that the plugin is called unstable
  there.
- The scope of the renaming to "caro" beyond what the owner named (checker comments, the
  briefing): Claude's choices that the subagent checker, the write-set review and the
  appeal judge count as checkers, and that calu's late message is renamed because the
  briefing names its label. Paths stay as written (the owner, 2026-12-02).
- The installed calu that supervises this session is older than `5917ce3` and `7c23720`:
  it still reports its own rewrite of the decoy as Claude's shell edit. A reinstall from
  `main` and a restart of `calu serve` fix that.
- The approach for re-exports in other languages (next step 4).
- Choices of Claude's of 2026-12-02 the owner has not confirmed: `changes.check_edits`
  defaults to "before"; the decoys' content, the 20 s interval and one switch for the
  files and the rule; side questions (`/btw`) and the user's own words are not renamed to
  "caro"; the appeal judge's model is the owner's to choose (tested with Haiku only).
- Choices of Claude's in `notes/rulings-2026-12-01.md` that the owner has not seen one by
  one: every waiting note starts a turn of calu's own, not only a mark; at most three such
  turns in a row; after a person refuses a shell edit, calu tells Claude to undo it and
  does not put the text back itself; an untracked file that is not text is what "compiled
  files" was taken to mean.
