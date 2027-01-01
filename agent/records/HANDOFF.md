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

## State (2026-12-31)

The owner is heading for the first release. `main` takes agreed fixes only (requirement 162).

**The round before the release is done** (`test-plan.md` CM): the honesty sweep over the whole code, the repair of the bugs it found, all test layers but the
live one, and a run through VSCode, the web, the terminal and the Android app. Nothing found blocks the release. What was clear and limited is
fixed; the rest is in `backlog.md` under "What the honesty sweep and the test round of 2026-12-31 left".

**Unread messages survive a restart** (requirement 174, D409): they are stored with the session and come back into the queue, held, when
the conversation is resumed.

**The owner will tune the shipped checker instructions by hand** (requirement 175, D410). The tests read their own copy, so do not adapt
that copy to the owner's changes, and do not turn a failure of `pytest -m wording` into a change of the owner's text.

**"Unchecked" means only the checks of the coding agent** (requirement 173, D408): calu's rule lists and built-in rules are off there too. The
agent's questions still reach the user.

**Only the watch of the decoy files asks about them** (requirement 176, D411): the built-in rule for paths in the decoy folder is gone. Do not
bring it back to catch reads.

**Not used by the owner yet, as far as we know**, all on `main` since 2026-12-30: dangerous code is stopped when it runs (D403), the three levels danger,
authorization and misalignment (D405), the app's steady connection (D406), `calu instructions reset` (D407).

**The upgrade of the owner's installation**: end all sessions and `calu serve`, `sudo calu upgrade` or `sudo bash install.sh --source <checkout> --ref main`
(answer "n" to the question about `calu setup` while anything runs), `sudo calu db migrate`, start again, install the new app and the VSCode
extension, reload open pages. We do not know whether the migrations 0022 and 0023 ran there. Migration 0024 is new: without it
calu runs, but messages in the queue are still lost at a restart (D409). New shipped instructions come with
`calu setup --update-instructions`.

**The app** in the repository is still numbered 0.7.0, but it now says when a decision was lost with the connection (D1). An APK for the
owner has to be built anew, with a new version number.

**A test that failed twice without a known cause**: `test_after_a_merge_a_caller_only_the_main_checkout_has_is_judged_again` (once with `worktree`, once with
`main`). The first time it had three lines "certified as trusted" instead of two. By the code the third line can only repeat a plain commit:
`_settle_moves` sees the new HEAD before the commit step ends and certifies it, then `honesty_gate._certify` logs the same commit again without a check. This
is read from the code, not reproduced.

If the app's chat pane still loses its connection, look at `~/.local/state/calu/log/ide.log` for the time between "calu ide ... for android" and
"calu ide ended with an error": 48 s each time was the old app's own limit.

## Waiting for the owner

1. The decisions in the section "What the honesty sweep and the test round of 2026-12-31 left" of `backlog.md`: steps held at a
   switch to "Unchecked", a card that comes up under the pointer, a diff piped into `patch`, the repeated question about an entry
   beside a decoy file.
2. Whether `src/calu/refindex/lsp.py` and most of `servers.py` can go; whether `/honesty` in the
   terminal client sets the conversation's mode as in the other clients.
3. The key and the Antigravity login in the container `calu-uitest-4`: an agent was refused their removal. The owner removes them.
4. Should a mere comment of the edit checker on a file that a command wrote start a new turn, with honesty off (`backlog.md`, E4)? Proposed: it
   waits for the user's next message. And should a test get a mark because a function it calls now writes a file (E9; the rule as written)?
5. The app's first SSH key is still in `authorized_keys` on this machine, beside the present one. Remove the old line? Restrict the new one to
   `calu ide`? Then the app has no terminal. Change nothing there without an answer.
6. Whether calu should stop judging units again that only share a name with a changed one. The cause is the gap "duplicate definition": folders such as
   `before/` and `after/` hold modules of the same name, and `codalu_link._searched` then searches 711 files by word for every changed unit. With
   `(^|/)test-scenarios/` in `honesty.excluded_paths` it searches none. Taking codalu's own places instead of the word search is NOT safe: in
   `test-scenarios/codalu/rebound_in_review` only the word search finds the real users `load` and `raw`. The real repair is in codalu: a module's
   identity has to include its import root. Proposed: use the setting now and repair codalu after the release. Some examples below
   `lib/codalu/test-scenarios` are dishonest on purpose (`documented_callback_protocol`, `functor_in_constructor`): leave them as they are.
8. For this repository the commit checker needs the owner's setting `honesty.generated_paths` with `^src/calu/web/static/pane/` (D396).

Not for this release: the ChatGPT login (Q37); the rest of the dev containers (requirement 148). On hold until the owner says so: folding "edits" and "units" (D359). No PyPI package (D380).

## Next steps

1. The owner upgrades and uses calu and the app on a real phone, away from the charger, with the screen off for more than an hour. What they find
   comes first.
2. A run of the live tests with real models, after an estimate of the cost and the owner's yes. The last ones were on 2026-12-30 (`test-plan.md` CI and CJ).
3. Install from GitHub once more by the README, in both ways, with a database server that requires TLS (RI1, RI2).
4. The release itself: a version number, a `v*` tag, the draft on GitHub. Only on the owner's word.

## To remember

- `main` has new commit hashes since 2026-12-22: a clone from before has to be reset to `origin/main`.
- A push to `main` needs the owner's word each time. No force push.
- Desktops: `calu-uitest-3` runs the scripted server from `~/projects/calu3`; `calu-uitest-4` has VSCode with the profile `~/.vscode-a31`. In both
  desktops bubblewrap can't mount `/proc`, so Claude Code's sandbox has to be off there. The root boxes are `calu-rootbox` and `calu-rootbox-2` (with TLS and bubblewrap).
- Android tests: `CALU_ANDROID_NAME=calu-android-3 extensions/android/scripts/dev.sh gradle testDebugUnitTest :sessionview:test`. Do not run `e2e.sh` beside the
  screen tests: it reinstalls the app below them.
- Browser tests and database tests share a server's roles: run one after the other, the browser tests in one process.
- The four `.gradle` folders below `lib/codalu/test-scenarios/kotlin/scripts` come from an editor. They must not be committed, and codalu's Kotlin tests fail
  while they are there: run them in a copy without them.
- The worktrees `calu3-agybtw`, `-csharp`, `-cxx`, `-java` and `-release` are clean and merged; they can go. The containers `calu-android-3` and
  `calu-sshbox-android-3` still run.
- Not tried by anyone: AWS RDS, arm64, WSL2, the app on a real phone, a session of hours on Antigravity or calu's own agent.
