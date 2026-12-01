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

State: 2026-12-01, night. Everything is committed and pushed; `git status` and
`git log origin/main..HEAD` confirm it.

## In flight

1. **The run with a real Claude Code under `calu serve --sudo` was set up and then
   stopped by the owner before its first task ran** (the context was full). Nothing of
   2026-12-01 has met a real Claude Code yet. Step 1 below says how far the set-up got and
   how to start it again.
2. **The UI run with the scripted backend is done** (`test-plan.md` section AA): the
   VSCode chat, the web chat pane and the terminal client passed every case. Changed after
   that run and not seen in a UI: `statusbar.lines` reaching a running session, the log
   line "the edit checker says: …", the escalation card of a shell edit without the
   checker's note.
3. **The owner's own installation needs** `sudo bash install.sh --source ~/projects/calu2
   --ref main`, then `sudo calu setup` (migrations `0005` and `0006`), a restart of
   `calu serve`, and the new `extensions/vscode/calu.vsix`. This chat is the fork
   `b84c00d3` of the Claude session `f82f0a88`.
4. **The honesty work** in the order of PLAN D309, with the change review of D310
   (`notes/change-review-design.md`, section 13 for what is built). `honesty.judging`
   "edits" is the stable default; "units" is experimental and stays off by default until
   the measurements of the design's section 11 and the owner's word.

## To remember

- **Run the whole unit layer before every push** (`uv run pytest -q -n 8`, about 70 s),
  and the database layer when a migration or the store changed. A selection of tests is
  not enough: a changed unit has users elsewhere.
- **Real models.** The owner allowed Claude Haiku with the key in `~/.env`, for testing
  and debugging, in this session and its follow-ups, subagents included. Haiku only.
  Never print the key, and no test code may print environment values.

      export ANTHROPIC_API_KEY="$(sed -n 's/^ANTHROPIC_API_KEY=//p' ~/.env | head -1)"
      CALU_TEST_CHECKER_MODEL=anthropic:claude-haiku-5-5 uv run pytest -m live tests/unit/test_honesty_chain_live.py

  `CALU_TEST_JUDGING=units` runs the same 14 tests under the change review. Under "edits"
  they pass 14 of 14; under "units" 13 or 14, with a different case failing from run to
  run.
- **The shipped test markers of the checkers work on this machine too.** A command of
  mine that holds one (the "test-deny" marker of the shipped instructions) is refused by
  the calu that supervises this session. Do not write around it. To trigger a checker in
  the container, give that checker a rule of its own with `calu checker set <name>
  --instructions-file`, and put the shipped file back afterwards.
- **Off limits:** the owner's database (the container `calu-db-postgres-1`), `/etc/calu`,
  `/var/lib/calu` and `~/.config/calu` on this machine; `sudo` on this machine; sign-ins
  and agreements in the desktop.
- **This session runs inside calu**, with `honesty.mode` "enforce-commit":
  - Change files with the Edit and Write tools.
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
- **One unit test fails now and then in the whole unit layer and passes alone**
  (`notes/backlog.md`, "Reported and not investigated"):
  `tests/unit/test_protocol_side_usage.py::test_the_usage_panel_reads_claude_codes_usage_without_a_turn`.

## Next steps, in this order

1. **The run with a real Claude Code under `calu serve --sudo`, with bubblewrap** (the
   owner, requirement 78: test fully before stopping). In the container `calu-uitest`:
   - Done, and still in place: `uitest/setup-real.sh` ran (key files, Haiku for every
     role, `claude.sandbox.weaker_nested_sandbox` true); calu is installed for root in
     `/usr/local/lib/calu` from `~/work/calu`, and root has the container's login and
     key in `/etc/calu`; the project `~/work/chain3` is a git repository with the chain
     `src/a.py` → `src/b.py` → `src/c.py` and basedpyright in its `.venv`.
   - Reinstall root's calu there after any change of the Python side: run
     `setup-real.sh` again, stop its plain server (`--stop-server`), then the
     `uv tool install --reinstall` line of this session with `UV_TOOL_DIR=/usr/local/lib/calu`.
   - Start: in tmux as `cua`, in `~/work`, `/usr/local/bin/calu serve --sudo` (the user's
     own installation is refused for `--sudo`, rightly). Then in `~/work/chain3`
     `/usr/local/bin/calu start --plain` in a second tmux session, `tmux send-keys` for
     the prompts, and the log through `tee`. That much worked: the server ran as root with
     `--user cua`, the session attached.
   - To run, each with honesty off and then under "enforce": a file written by a heredoc
     that the edit checker refuses (a rule of its own, see "To remember"), which must
     bring calu's own turn; one that the edit checker escalates, decided with
     `calu resolve`; a stop and a resume that keep model and effort; `/statusbar`; the
     chain of `test-plan.md` section Z with a backward compatible change; `pgrep -af
     "basedpyright|bwrap"` to see the language server run as `cua` inside bubblewrap.
   - Record it in `test-plan.md` as section AB. Put the container back afterwards
     (`honesty.mode` "enforce", the shipped edit instructions, no server).
2. **Open from the real runs under `"units"`** (`test-plan.md` section Z): Z9, where code
   ran although two callers were not judged again (look for the log line "honesty: review:
   changed contracts named"); and the input tokens of a one-file review (16,500 to 43,000).
3. **The rest of the change review:** units from the language server's outline, code in
   files git ignores under `enforce`, the appeal (the design's sections 6, 9 and 15).
4. **The measurements of the design's section 11.** Then the owner chooses the default,
   and the old paths and the Python-only code go where the numbers show no loss.
5. **A name re-exported under another name** (requirement 60; the plan is in
   `notes/handoff-until-2026-12-01.md`, "the plan for requirement 60", step 2).
6. **Older work:** step 6 of the temporary rules, then the owner's report on stopping and
   resuming sessions (both in `notes/backlog.md`).

Not urgent (the owner, 2026-12-01): after a reload the VSCode chat says "The calu bridge
is not running." for about a second before "Starting calu…" (`test-plan.md` AA4; the
webview's initial state in `extensions/vscode/src/shared/viewState.ts`). To be fixed at
some point.

## Waiting for the owner

- The open questions Q23 to Q27 in `PLAN.md` §11. Ask them one at a time when the work
  reaches them.
- Choices of Claude's in `notes/rulings-2026-12-01.md` that the owner has not seen one by
  one: every waiting note starts a turn of calu's own, not only a mark; at most three such
  turns in a row; after a person refuses a shell edit, calu tells Claude to undo it and
  does not put the text back itself; an untracked file that is not text is what "compiled
  files" was taken to mean.
