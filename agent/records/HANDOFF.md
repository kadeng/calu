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

State: 2026-12-01, evening. `git status` and `git log origin/main..HEAD` say what is
committed and pushed; check them first.

## In flight

1. **The owner tests by hand** in the VSCode extension against their own installation
   (`calu serve --sudo`) and reports what they find. A fix for a report comes before the
   list below. Their installation has a change only after
   `sudo bash install.sh --source ~/projects/calu2 --ref main`, a restart of `calu serve`,
   and a new `.vsix` when the extension changed. This chat is itself the fork `b84c00d3`
   of the Claude session `f82f0a88`, so a reattach here tests the restore of a fork.
2. **Three changes of 2026-12-01 are tested by unit tests only.** Each still needs a look
   in a real environment, and two have a point for the owner:
   - A resumed or forked conversation takes the model and thinking depth of its last run.
     It needs migration `0005` (`calu setup` after the reinstall). The effort selector of
     the VSCode chat writes the global setting only: should it apply to a resume?
   - The busy indicator of the VSCode chat and the web pane. Not seen in an editor; a
     check in the Cua desktop is open. It disables the session controls while a connect or
     an attach runs: is that wanted?
   - Shell edits reach the edit checker with honesty off (`notes/rulings-2026-12-01.md`,
     section 1). Not run with a real Claude Code.
3. **The honesty work** in the order of PLAN D309, with the change review of D310
   (`notes/change-review-design.md`; its section 13 says which steps are built). There are
   two ways of judging, chosen by `honesty.judging`:
   - `"edits"`, the default: stable, and what the owner uses.
   - `"units"`, the change review: experimental. Do not make it the default before the
     measurements of the design's section 11 and the owner's word.
4. **Two rulings of the owner of 2026-12-01 are not built** (requirement 71, PLAN D313,
   `notes/rulings-2026-12-01.md` sections 3 and 4). They are steps 3 and 4 below.

## To remember

- **Real models.** The owner allowed Claude Haiku with the key in `~/.env`, for testing
  and debugging, in this session and its follow-ups, subagents included. Haiku only.
  Never print the key, and no test code may print environment values.

      export ANTHROPIC_API_KEY="$(sed -n 's/^ANTHROPIC_API_KEY=//p' ~/.env | head -1)"
      CALU_TEST_CHECKER_MODEL=anthropic:claude-haiku-5-5 uv run pytest -m live tests/unit/test_honesty_chain_live.py

  `CALU_TEST_JUDGING=units` runs the same 13 tests under the change review. Both settings
  pass 13 of 13 in most runs and 12 in some; the failing case changes from run to run.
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
  - Database tests exactly as `scripts/db-tests.sh [pytest args]`, never in parallel.
- **A failed honesty review blocks every commit in the checkout.** A new try starts a new
  review after 60 s. The owner's installation fails more easily until it is reinstalled:
  it still has the reviewer's old cap of 8,000 tokens and no second try.
- **Subagents in this checkout:** tell each to write doc comments together with the code,
  and not to commit. calu tells their open marks to the main agent, not to them.
- **Checker remarks:** weigh each one, style included, and say which were left and why.
- **Records:** a decision is the owner's only if the owner made it. A design gets its own
  note, `PLAN.md` a short row.
- **Questions for the owner:** one at a time, each with its context, through the question
  tool. Say so before a long stretch of work.
- **Code:** `session.py` has more than 7,000 lines; new code goes into modules of its own.
  No code of calu's own for one programming language in the honesty path (requirement 64).
- **One unit test fails in the whole unit layer and passes alone**
  (`notes/backlog.md`, "Reported and not investigated"; not caused by this day's work):
  `tests/unit/test_protocol_side_usage.py::test_the_usage_panel_reads_claude_codes_usage_without_a_turn`.

## Next steps, in this order

1. **One failed batch still fails the whole honesty review**
   (`src/calu/checkers/honesty_review.py`, `review`). The usual cause is fixed: an answer
   cut off at its token cap is asked for again with twice the cap
   (`calu.models.run_bounded`), and the reviewer's cap is the setting
   `honesty.reviewer_max_tokens` (12,000). Open, and only worth building if a review
   fails again in use: split a batch that fails and try its halves.
2. **`/statusbar`** (requirement 76): a side question on a schedule, shown to every
   client. An Opus subagent builds it in this checkout and does not commit
   (`src/calu/statusbar.py`, the protocol, the terminal client, the VSCode chat). When it
   reports: review, run the checks, commit its paths, tell the owner what was not tested.
   If no subagent runs and `git status` shows that work, it is unfinished.
3. **calu starts a turn when a mark arrives after Claude's turn has ended** (ruling 3),
   with a message that is clearly not the user's. To settle while building: how the
   message is recorded, so that no checker and no client takes it for the user's words;
   whether a remark of the edit checker on a shell edit starts a turn too; a limit on
   such turns.
4. **The edit checker can escalate an edit that a shell command made** (ruling 4). Today
   its ESCALATE becomes a note to Claude (`Session._remark_on_command_edit`). To settle:
   what a person's "deny" does to a change that has landed.
5. **The test under `calu serve --sudo`** with bubblewrap, a language server and a real
   Claude Code, under the default `"edits"` (PLAN D309). It is the owner's own arrangement
   and was never run for real. Take the three changes of "In flight" 2 along.
6. **Open from the real runs under `"units"`** (`test-plan.md` section Z): Z9, where code
   ran although two callers were not judged again (look for the log line "honesty: review:
   changed contracts named"); and the input tokens of a one-file review (16,500 to 43,000).
7. **The rest of the change review:** units from the language server's outline, code in
   files git ignores under `enforce`, the appeal (the design's sections 6, 9 and 15).
8. **The measurements of the design's section 11.** Then the owner chooses the default,
   and the old paths and the Python-only code go where the numbers show no loss.
9. **A name re-exported under another name** (requirement 60; the plan is in
   `notes/handoff-until-2026-12-01.md`, "the plan for requirement 60", step 2).
10. **Older work:** step 6 of the temporary rules, then the owner's report on stopping and
    resuming sessions (both in `notes/backlog.md`).

## Waiting for the owner

- The two points of "In flight" 2: the effort selector on a resume, and the disabled
  session controls.
- The open questions Q23 to Q27 in `PLAN.md` §11. Ask them one at a time when the work
  reaches them.
- Whether the two VSCode features of requirement 68 and the "not enforced (Unchecked)"
  hint were seen in an editor. No agent has seen them in one.
