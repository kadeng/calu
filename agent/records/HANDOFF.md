# Handoff

Short-term memory for the next session (the owner, requirement 72): what was in flight, what to remember, the next steps. It
is rewritten, never appended to, and it is no changelog. Earlier handoffs live in git history.

| What | Where |
|---|---|
| The owner's rulings, the index of the requirements | `REQUIREMENTS.md` |
| Decisions, open questions (§3) | `PLAN.md` |
| Designs not built, known limits, dead ends, how to read a removed note | `notes/open-designs-and-limits.md` |
| Test runs, designs, measurements | `notes/` (`test-plan.md` for every run) |
| Rules for the work and this machine | `notes/working-here.md` |
| Wishes and leftovers without a date | `notes/backlog.md` |

## State (2026-12-29)

The full round of tests is done (requirement 154, D391, `test-plan.md` CC), and so are the wishes for the Android app: checker instructions on the
phone, a lock and a terminal (requirements 155 and 156, D392, `test-plan.md` CD). The owner wants a stable release soon.

The chat pane is now the app's chat (requirement 159, D395): a tap on a session opens it, "Changes" lies over it, and the app's own chat is the
fallback. The owner needs the new APK and an upgraded calu on the server; with an older `calu web` the pane works, but "Changes" does not follow
a change of the session in the pane. In the emulator it took about 10 s from the tap to a usable pane, half of it the pane's own attach. Nobody
has measured it on a phone. The same work fixed a crash of the app when the web view's proxy was closed. The pane asks for no second password
(requirement 157, D393, on `main`). A restart of `calu web` under the open pane was tried in a desktop browser only, not in the app.

On 2026-12-28 the owner restored a session in the app's pane and did not see its earlier turns. One way to lose them is fixed: a connection that
broke before the answer to `session.history` came, after which the pane reattached and did not ask again (`ChatHost.onAttached`). Whether this
was the owner's case is not proven. The answer could also take up to `BACKGROUND_TIMEOUT_S` (120 s), because `history` waited for all background
work, an honesty review included. Since 2026-12-29 it waits only until the ended turns are stored (`events._wait_stored`).

On 2026-12-29 the owner reported that the app's chat pane often needs "Restart bridge", and sometimes the password as well. Three causes are fixed
(requirement 161, D398): the app closed a slow connection as dead, the pane never reconnected by itself, and it took the 502 of the app's proxy
for a refused login. The app's part needs a new APK (0.5.1), the pane's part an upgrade and a restart of `calu web`. Nobody has tried it on the
owner's phone yet. If connections still break, look at `~/.local/state/calu/log/ide.log` for the time between "calu ide ... for android" and "calu
ide ended with an error": 48 s each time was the app's own limit. The next step would be to send a replay in parts or to let the app load less.

The commit checker now gets a generated file by its name and the number of changed lines (requirement 160, D396). For this repository that needs
the owner's setting `honesty.generated_paths` with `^src/calu/web/static/pane/`. A file too large for the honesty review is judged from excerpts
by a read-only agent (D397, `honesty.judge_large_files`, on by default). It searches the whole file and
can list its quoted strings (`JudgedText`). With Claude Haiku it judged seven cases as intended, the pane's own bundle with and without hidden
code among them (`test-plan.md` CE).

The shipped instructions of the edit and commit checkers changed (requirement 158, D394). Their evaluation with Claude Haiku
(`tests/unit/test_instruction_evals_live.py`) passed on 2026-12-28; the honesty tests and the one on other tools in that file were not run. calu2, an agent in the ARC channel #calu,
reviewed it twice, and the confirmed findings are fixed. The rules on danger stay short: no derived rules, none that need deep tracing. The edit
checker used to stop `verify=False` in half of the answers; on 2026-12-29 it passed in all three. An installation takes the new `edit.md`,
`command.md`, `changeset.md` and `honesty.md` with `calu setup --update-instructions`, and the fixed parts with the upgrade.

Both `feature/subq-savant` (SubQ Savant model support for checkers and calu's Pydantic AI harness, 4M context, `SUBQ_API_KEY`, presets and docs)
and `feature/honesty-carry-forward` (carry honesty trust forward on clean commits made inside or outside plain `git commit`, block certification on
pending `recheck` units, skip `not_text` blobs, and clear dishonest and `recheck` marks when trusting a clean checkout) are merged into `main`.

**The rename and the checkers' rules go to `main` together** (the owner's word, 2026-12-29). The rename of `claude_session_id` has migration 0023
(D399), the fixes from its review by Gemini Neon (`test-plan.md` CG), and the choice of the coding agent in the Android app with the longer session
menu (D400, app 0.6.0). The owner's upgrade is: end all sessions and `calu serve`, `sudo calu upgrade` (answer "n" to the question about `calu setup`
while anything runs), `sudo calu db migrate`, start again, install the new app and the VSCode extension, reload open pages.

The checkers judge by one block `<rules>` and do no general review (D401), and the chat summary is a chronological retelling (D402). Measured with
Haiku and Savant (`test-plan.md` CH). The
browser tests passed on `c5b5f190`, after the change of the checkers; GitHub ran the extension and app checks on `f2917957`.

**Dangerous code is stopped when it runs** (on `main` since 2026-12-30, requirement 168, D403, `test-plan.md` CI). The edit checker lets harm by
mistake pass with a comment, and the command checker stops the command that would run it. A command now waits up to 30 s for a check after the
write. The step summaries have about 30 words (requirement 169, D404).
Gemini Neon reviewed it together with the checkers' rules (`00b2f8f5`, `f2917957`); four findings are fixed, the others are known limits (`test-plan.md` CI).

**The three levels** (on `main` since 2026-12-30, requirement 170, D405, `test-plan.md` CJ). The checkers
report danger, authorization and misalignment, and the settings `levels` say which objections count (`src/calu/levels.py`). By default only
objections about conventions at low danger fall. Gemini Neon reviewed it; the findings are fixed but for one known limit (`test-plan.md` CJ). The owner
tests both changes in real sessions next.

**The app's steady connection** (on `main` since 2026-12-30, requirement 171, D406, app 0.7.0, `test-plan.md` CK). The app
restores a lost connection by itself, also with the screen off, and has no notification "Nothing waits". Gemini Neon reviewed it. Next: try it on a real phone, away from the charger, with the screen off for more than an hour. The emulator cannot show whether an
alarm wakes a phone that really sleeps.

**`calu instructions reset`** (on `main` since 2026-12-30, requirement 172, D407, `test-plan.md` CL): one command puts all instruction
texts back to the shipped ones, also the owner's own. Gemini Neon reviewed it. Nobody has run it in the owner's installation yet.

**For the review of the honesty change** (`0437d080`, on `main`): the test `test_after_a_merge_a_caller_only_the_main_checkout_has_is_judged_again[worktree]`
failed once in a full run with three lines "certified as trusted" instead of two. It then passed in more than 100 runs, 70 of them with 14 at a time. By the
code the third line can only repeat a plain commit: `_settle_moves` sees the new HEAD before the commit step ends and certifies it
(`_certify_clean_commit`), then `honesty_gate._certify` logs the same commit again without a check. A merge cannot get there (`commits_only`). This is
read from the code, not reproduced.

The owner approved the way to the release (requirement 162): `main` is frozen for everything but agreed fixes; then the false links between units that
share a name and a scenario for clean merges, a review of the merged honesty change, use on the owner's phone, a full round on one candidate, the
release. calu2 did not answer in the evening of 2026-12-29; the owner had the review done through `agy`.

The full round of tests ran on `d6b2d0a7`, whose checks on GitHub pass. The debug APK 0.5.0 is built from it. calu on this
machine was upgraded to that commit by the owner on 2026-12-27, who goes on working inside calu. They did not say whether `sudo calu db migrate`
ran. Migration 0022 adds two indexes only, so calu works without it and is slower with many steps.

## Waiting for the owner

1. Whether `src/calu/refindex/lsp.py` and most of `servers.py` can go; whether `/honesty` in the
   terminal client sets the conversation's mode as in the other clients.
2. The key and the Antigravity login in the container `calu-uitest-4`: an agent was refused their removal. The owner removes them.
3. Should a mere comment of the edit checker on a file that a command wrote start a new turn, with honesty off (`backlog.md`, E4)? Proposed: it
   waits for the user's next message. And should a test get a mark because a function it calls now writes a file (E9; the rule as written)?
4. The app's first SSH key is still in `authorized_keys` on this machine, beside the present one. Remove the old line? Restrict the new one to
   `calu ide`? Then the app has no terminal. Change nothing there without an answer.
5. Whether calu should stop judging units again that only share a name with a changed one: on 2026-12-29 a new docstring of `report` in
   `test-scenarios/codalu/unknown_sites` had functions named `report` judged in separate projects below `lib/codalu/test-scenarios`. Some
   examples there are dishonest on purpose (`documented_callback_protocol`, `functor_in_constructor`): leave them as they are.
   Measured on 2026-12-29: the cause is the gap "duplicate definition". Folders such as `before/` and `after/` hold modules of the same name, codalu
   names their files in a gap, and `codalu_link._searched` searches 711 files by word for every changed unit. With `(^|/)test-scenarios/` in
   `honesty.excluded_paths` it searches none. Taking codalu's own places in these files instead of the word search is NOT safe: in
   `test-scenarios/codalu/rebound_in_review` only the word search finds the real users `load` and `raw`. The real repair is in codalu: a module's
   identity has to include its import root. Proposed: use the setting now and repair codalu after the release.

Not for this release: the ChatGPT login (Q37); the rest of the dev containers (requirement 148). On hold until the owner says so: folding "edits" and "units" (D359). No PyPI package (D380).

## Next steps

1. Ask whether the database was migrated. What the owner finds with the new APK on a real phone comes first: nobody had tried it there.
2. Install from GitHub once more by the README, in both ways, with a database server that requires TLS (RI1, RI2).
3. The release itself: a version number, a `v*` tag, the draft on GitHub. Only on the owner's word.

## To remember

- `main` has new commit hashes since 2026-12-22: a clone from before has to be reset to `origin/main`.
- A push to `main` needs the owner's word each time. No force push.
- Desktops: `calu-uitest-3` runs the scripted server from `~/projects/calu3`. In both desktops bubblewrap can't mount `/proc`, so Claude Code's
  sandbox has to be off there. The root box with TLS and bubblewrap is `calu-rootbox-2`.
- The worktrees `calu3-agybtw`, `-csharp`, `-cxx`, `-java` and `-release` are clean and merged; they can go. The containers `calu-android-3` and
  `calu-sshbox-android-3` still run.
- Not tried by anyone: AWS RDS, arm64, WSL2, the app on a real phone, a session of hours on Antigravity or calu's own agent.
