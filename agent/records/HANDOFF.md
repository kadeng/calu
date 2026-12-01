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

State: 2026-12-01, late evening. `git status` and `git log origin/main..HEAD` say what is
committed and pushed; check them first.

## In flight

1. **The owner tests by hand** in the VSCode extension against their own installation
   (`calu serve --sudo`) and reports what they find. A fix for a report comes before the
   list below. Their installation has a change only after
   `sudo bash install.sh --source ~/projects/calu2 --ref main`, then `sudo calu setup`
   (migration `0005`), a restart of `calu serve`, and the new `calu.vsix`. This chat is
   itself the fork `b84c00d3` of the Claude session `f82f0a88`.
2. **Everything built on 2026-12-01 is covered by unit tests only** (some also by live
   tests with Haiku). None of it ran with a real Claude Code or was seen in an editor:
   - a resume takes the model and thinking depth of the conversation's last run;
   - the busy indicator of the VSCode chat and the web pane;
   - shell edits reach the edit checker with honesty off (`calu.dirty_files`);
   - an answer cut off at its token cap is asked for again with twice the cap;
   - a step that needs a clean state waits for a running honesty review;
   - a backward compatible change keeps the status of the code that uses the unit;
   - an untracked file that is not text does not count as unreviewed;
   - `/statusbar` (`calu.statusbar`).
3. **The honesty work** in the order of PLAN D309, with the change review of D310
   (`notes/change-review-design.md`; its section 13 says which steps are built). There are
   two ways of judging, chosen by `honesty.judging`:
   - `"edits"`, the default: stable, and what the owner uses.
   - `"units"`, the change review: experimental. Do not make it the default before the
     measurements of the design's section 11 and the owner's word.
4. **Two rulings of the owner of 2026-12-01 are not built** (requirement 71, PLAN D313,
   `notes/rulings-2026-12-01.md` sections 3 and 4). They are steps 1 and 2 below.

## To remember

- **Run the whole unit layer before every push** (`uv run pytest -q -n 8`, about 70 s).
  A selection of tests is not enough: a changed unit has users elsewhere.
- **Real models.** The owner allowed Claude Haiku with the key in `~/.env`, for testing
  and debugging, in this session and its follow-ups, subagents included. Haiku only.
  Never print the key, and no test code may print environment values.

      export ANTHROPIC_API_KEY="$(sed -n 's/^ANTHROPIC_API_KEY=//p' ~/.env | head -1)"
      CALU_TEST_CHECKER_MODEL=anthropic:claude-haiku-5-5 uv run pytest -m live tests/unit/test_honesty_chain_live.py

  `CALU_TEST_JUDGING=units` runs the same 14 tests under the change review. Under "edits"
  they pass 14 of 14; under "units" 13 or 14, with a different case failing from run to
  run.
- **A real Claude Code** runs in the Cua desktop container only, set up by
  `uitest/setup-real.sh`, with Haiku. `test-plan.md` section Z says how it was driven
  (`calu start --plain` in tmux, `tmux send-keys`, a helper call ends after 120 s,
  `claude.sandbox.weaker_nested_sandbox true`).
- **Off limits:** the owner's database (the container `calu-db-postgres-1`), `/etc/calu`,
  `/var/lib/calu` and `~/.config/calu` on this machine; `sudo` on this machine; sign-ins
  and agreements in the desktop.
- **This session runs inside calu**, with `honesty.mode` "enforce-commit":
  - Change files with the Edit and Write tools. A shell edit leaves the file unreviewed
    and the checkers remark on it.
  - Write a docstring in the same edit as its code. A docstring that promises what the
    code does not do yet opens a mark, and a mark blocks every commit.
  - `git add` the paths, then `git commit` alone on its command line. The message names
    the changed sources and what was run, and for a generated file what generated it.
  - A commit can find older stale docstrings: a changed unit has its users judged again.
    Correct them and commit again.
  - Database tests exactly as `scripts/db-tests.sh [pytest args]`, never in parallel.
- **Subagents in this checkout:** tell each to write doc comments together with the code,
  and not to commit. Their open marks block the lead's commits, and calu tells those marks
  to the lead, not to them. Whether a subagent may get its own git worktree is asked and
  not answered. Brief a subagent for what the owner asked, not for more: the first brief
  for `/statusbar` was wider than the request.
- **Checker remarks:** weigh each one, style included, and say which were left and why.
- **Records:** a decision is the owner's only if the owner made it. A design gets its own
  note, `PLAN.md` a short row.
- **Questions for the owner:** one at a time, each with its context, through the question
  tool. Say so before a long stretch of work.
- **Code:** `session.py` has more than 7,000 lines; new code goes into modules of its own.
  No code of calu's own for one programming language in the honesty path (requirement 64).
- **One unit test fails now and then in the whole unit layer and passes alone**
  (`notes/backlog.md`, "Reported and not investigated"):
  `tests/unit/test_protocol_side_usage.py::test_the_usage_panel_reads_claude_codes_usage_without_a_turn`.

## Next steps, in this order

1. **calu starts a turn when a mark arrives after Claude's turn has ended** (ruling 3),
   with a message that is clearly not the user's. To settle while building: how the
   message is recorded, so that no checker and no client takes it for the user's words;
   whether a remark of the edit checker on a shell edit starts a turn too; a limit on
   such turns.
2. **The edit checker can escalate an edit that a shell command made** (ruling 4). Today
   its ESCALATE becomes a note to Claude (`Session._remark_on_command_edit`). To settle:
   what a person's "deny" does to a change that has landed.
3. **A run with a real Claude Code** in the Cua desktop for the list of "In flight" 2,
   and with it the test under `calu serve --sudo` with bubblewrap and a language server,
   under the default `"edits"` (PLAN D309). That is the owner's own arrangement and was
   never run for real.
4. **Open from the real runs under `"units"`** (`test-plan.md` section Z): Z9, where code
   ran although two callers were not judged again (look for the log line "honesty: review:
   changed contracts named"); and the input tokens of a one-file review (16,500 to 43,000).
5. **The rest of the change review:** units from the language server's outline, code in
   files git ignores under `enforce`, the appeal (the design's sections 6, 9 and 15).
6. **The measurements of the design's section 11.** Then the owner chooses the default,
   and the old paths and the Python-only code go where the numbers show no loss.
7. **A name re-exported under another name** (requirement 60; the plan is in
   `notes/handoff-until-2026-12-01.md`, "the plan for requirement 60", step 2).
8. **Older work:** step 6 of the temporary rules, then the owner's report on stopping and
   resuming sessions (both in `notes/backlog.md`).

Only if it happens again: one failed batch fails a whole honesty review
(`src/calu/checkers/honesty_review.py`, `review`); a failing batch could be split.

## Waiting for the owner

- The effort selector of the VSCode chat writes the global setting only, so a resume takes
  the conversation's last effort: should the selector apply to a resume?
- The busy indicator disables the session controls while a connect or an attach runs: is
  that wanted?
- `/statusbar`: tool calls count as interactions, and the default is every 10
  interactions. Are both right?
- `honesty.check_command_edits` also works with honesty off now: rename it?
- May a subagent that works in parallel get its own git worktree?
- The open questions Q23 to Q27 in `PLAN.md` §11. Ask them one at a time when the work
  reaches them.
