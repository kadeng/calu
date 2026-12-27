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

## In flight (2026-12-26): the first release

The owner wants a stable release soon and asked for a review of what is missing and a full round of tests (`test-plan.md` BX).
The work is on `main`, pushed on 2026-12-26 with the owner's word. The branch was `release/readiness` (worktree `~/projects/calu3-release`).

All layers are green. The round found and fixed one blocker (calu as root with a database server that requires TLS) and the
faults in stopping and resuming a session.

Since then, also pushed: `calu serve` runs the web interface by default (D384), and the
Android app shows it in a web view (D385, `test-plan.md` BY).

Pushed on 2026-12-27 with the owner's word: the app signs in to the web
interface itself and a chat opens its live view (D386, BZ); the checker gets the descriptions of MCP tools, which calu reads from a
second Claude Code (D387, D388, CA; migration 0021); `calu web` lists the tools in use with a route for each (D389).

On the branch `feature/agy-mcp-tools`: the same for Antigravity CLI, with names of their own for its MCP tools (D390, CB). Waits for the
owner's word to push. calu on this machine is not upgraded yet.

## Waiting for the owner

1. Q38 (when `claude_session_id` is renamed); whether `src/calu/refindex/lsp.py` and most of `servers.py` can go; whether `/honesty` in the
   terminal client sets the conversation's mode as in the other clients.
2. The key and the Antigravity login in the container `calu-uitest-4`: an agent was refused their removal. The owner removes them.

Not for this release: the ChatGPT login (Q37); the rest of the dev containers (requirement 148). On hold until the owner says so: folding "edits" and "units" (D359). No PyPI package (D380).

## Next steps

1. Install from GitHub once more by the README, in both ways, with a database server that requires TLS (RI1, RI2).
2. The release itself: a version number, a `v*` tag, the draft on GitHub. Only on the owner's word.

## To remember

- `main` has new commit hashes since 2026-12-22: a clone from before has to be reset to `origin/main`.
- A push to `main` needs the owner's word each time. No force push.
- Desktops: `calu-uitest-3` runs the scripted server from `~/projects/calu3`. In both desktops bubblewrap can't mount `/proc`, so Claude Code's
  sandbox has to be off there. The root box with TLS and bubblewrap is `calu-rootbox-2`.
- Not tried by anyone: AWS RDS, arm64, WSL2, the app on a real phone, a session of hours on Antigravity or calu's own agent.
