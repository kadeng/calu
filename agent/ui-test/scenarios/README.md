# UI and live test scenarios

Reusable test scenarios for agent-driven runs against real Claude Code sessions, the Cua
test desktop, and the scripted server. Results go into `agent/records/notes/test-plan.md`,
and screenshots worth keeping go into `agent/records/notes/screenshots/`.

## Safety rules for every executor

Taken from `.claude/skills/ui-testing-with-cua/SKILL.md` and `agent/records/notes/working-here.md`.

**Models**

- Claude Haiku only: for Claude Code, every checker, the reviewer, and the appeal judge. Run the
  Haiku check of `00-common.md`, section 2, before the first live scenario (`honesty.appeal_model`
  is empty by default, which means Opus; the Haiku check overrides it).
- Short prompts. Run the real backend only for `live` and `UI live` scenarios.
- In the UI, never choose a model other than `haiku` or `default` on the real backend.

**The API key**

- Never print, log, screenshot, commit, or pass it on a command line.
- It reaches the desktop only through `uitest/setup-real.sh` from a mode-600 file in the share.
- Check for leaks with scripts that print counts only (`scripts/manual/worktrees_leakcheck.py`).
- Before taking a screenshot, confirm no terminal displays an environment or settings file.
- `setup-real.sh --remove-key` deletes key files when finished.

**Off limits**

- `calu-db-postgres-1` (the owner's database) and `calu-dev-caludb-1` (the test suite's server).
- `~/.config/calu`, `/etc/calu`, `/var/lib/calu` on the host.
- `sudo` on the host (inside the desktop container is fine).
- Any Docker command without `CALU_UITEST_NAME` set to this run's desktop.

**In the desktop**

- Dismiss "Sign in", Copilot, marketing, and tips. Stop and screenshot any licence or agreement dialog.
- One driver per desktop at a time. Take a screenshot before every click.
- Never publish ports beyond `127.0.0.1` or start a container privileged.

**Other rules**

- Never write out the cover name in a file, command, or record. Never touch or list a decoy folder.
- Do not reword checker instructions to make a test pass; report model misses.
- Run database tests with `scripts/db-tests.sh`, never two at once.

## Files

| File | Area |
|---|---|
| `00-common.md` | setup of scripted and real backends, Haiku check, helpers, fixtures, verdicts, cleanup |
| `01-smoke.md` | core path: edits, checks, escalations, subagents, resume/fork, appeals, honesty graph |
| `02-conversation-settings.md` | per-conversation settings (`honesty.mode`, `effort`, `report_verbosity`, model) |
| `03-honesty-per-checkout.md` | per-checkout honesty state and worktree isolation |
| `04-crossing-checkouts.md` | cross-checkout deny and reformulation rules |
| `05-contract-changes-and-merges.md` | callers of changed units, merges, and pulls |
| `06-exclusions.md` | hidden and ignored file exclusions |
| `07-codalu.md` | codalu outlines, enforce mode, sweep, and `calu doctor` |
| `08-attribution.md` | post-command write attribution and subagent remark delivery |
| `09-one-session-per-directory.md` | one session per directory in `calu serve` |
| `15-release-check.md` | installation, upgrade, dev containers, new languages, and main client flows |
| `16-full-round.md` | full round across every client with and without honesty, speed/load, and usability |

## Order of a run

1. Run the scripted layers first (unit, database, browser, VSCode, Android).
2. Run UI scenarios on the scripted backend (`SM9`, `CS1`, `CS2`, `OS4`, then P2 scenarios).
3. Switch to the real backend and run the Haiku check (`00-common.md` section 2).
4. Run `SM1` first to confirm helpers work, then the remaining P1 live scenarios, then P2/P3.
5. Restore the scripted backend and remove the key from the desktop.
