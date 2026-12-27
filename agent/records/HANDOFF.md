# Handoff

Short-term memory for the next session (the owner, requirement 72): what was in flight, what to remember, the next steps. It
is rewritten, never appended to, and it is no changelog. The text until 2026-12-25 is `notes/handoff-until-2026-12-25.md`.

| What | Where |
|---|---|
| The owner's words | `REQUIREMENTS.md` |
| Decisions, open questions (§11) | `PLAN.md` |
| Test runs, designs, measurements | `notes/` (`test-plan.md` for every run) |
| Rules for the work and this machine | `notes/working-here.md` |
| Wishes and leftovers without a date | `notes/backlog.md` |

## State (2026-12-27)

The full round of tests is done (requirement 154, D391, `test-plan.md` CC), and so are the wishes for the Android app: checker instructions on the
phone, a lock and a terminal (requirements 155 and 156, D392, `test-plan.md` CD). The owner wants a stable release soon.

calu on this machine is still installed from `1d110eca`. The upgrade needs `sudo calu db migrate` (migration 0022) and the owner's word.

## Waiting for the owner

1. Q38 (when `claude_session_id` is renamed); whether `src/calu/refindex/lsp.py` and most of `servers.py` can go; whether `/honesty` in the
   terminal client sets the conversation's mode as in the other clients.
2. The key and the Antigravity login in the container `calu-uitest-4`: an agent was refused their removal. The owner removes them.
3. Should a mere comment of the edit checker on a file that a command wrote start a new turn, with honesty off (`backlog.md`, E4)?

Not for this release: the ChatGPT login (Q37); the rest of the dev containers (requirement 148). On hold until the owner says so: folding "edits" and "units" (D359). No PyPI package (D380).

## Next steps

1. The upgrade of this machine, then the new APK on the owner's phone: nobody has tried the app on a real phone yet.
2. Install from GitHub once more by the README, in both ways, with a database server that requires TLS (RI1, RI2).
3. The release itself: a version number, a `v*` tag, the draft on GitHub. Only on the owner's word.

## To remember

- `main` has new commit hashes since 2026-12-22: a clone from before has to be reset to `origin/main`.
- A push to `main` needs the owner's word each time. No force push.
- Desktops: `calu-uitest-3` runs the scripted server from `~/projects/calu3`. In both desktops bubblewrap can't mount `/proc`, so Claude Code's
  sandbox has to be off there. The root box with TLS and bubblewrap is `calu-rootbox-2`.
- Not tried by anyone: AWS RDS, arm64, WSL2, the app on a real phone, a session of hours on Antigravity or calu's own agent.
