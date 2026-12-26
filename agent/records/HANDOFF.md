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
The work is on the branch `release/readiness`, in the worktree `~/projects/calu3-release`; the local `main` holds it too. It is not pushed.

All layers are green. The round found and fixed one blocker (calu as root with a database server that requires TLS) and the
faults in stopping and resuming a session.

## Waiting for the owner

1. **The push** of `release/readiness` to `main`.
2. **calu installed without root.** The agent can change calu's program files there, and no built-in rule asks about it. Proposed: a
   rule for writes to calu's installation; root as the standard, with an option and a warning at each start for the other way.
   Or that way goes. Requirement 26 says that calu's source never lies in the user's home.
3. **The single-file binary** (`scripts/build-binary.sh`, `release.yml`): it cannot start calu's helper processes. Proposed: drop it.
4. **Dev containers**, which requirement 97 counts into the first release: a devcontainer that is joined again after a rebuild
   (`calu container init`) and live access from the host are not built. `dev-containers-design.md`, sections 6 and 10.
5. Whether Start on the live page of `calu web` resumes the conversation, with a separate "New conversation".
6. Q38 (when `claude_session_id` is renamed); whether `src/calu/refindex/lsp.py` and most of `servers.py` can go; whether `/honesty` in the
   terminal client sets the conversation's mode as in the other clients.
7. The key and the Antigravity login in the container `calu-uitest-4`: an agent was refused their removal. The owner removes them.

Not for this release: the ChatGPT login (Q37). On hold until the owner says so: folding "edits" and "units" (D359). No PyPI package (D380).

## Next steps

1. After the owner's answers: build what they choose of 2 to 5, then the affected test layers again.
2. After the push: install from GitHub once more by the README, in both ways, with a database server that requires TLS (RI1, RI2).
3. The release itself: a version number, a `v*` tag, the draft on GitHub. Only on the owner's word.

## To remember

- `main` has new commit hashes since 2026-12-22: a clone from before has to be reset to `origin/main`.
- A push to `main` needs the owner's word each time. No force push.
- Desktops: `calu-uitest-3` runs the scripted server from `~/projects/calu3`. In both desktops bubblewrap can't mount `/proc`, so Claude Code's
  sandbox has to be off there. The root box with TLS and bubblewrap is `calu-rootbox-2`.
- Not tried by anyone: AWS RDS, arm64, WSL2, the app on a real phone, a session of hours on Antigravity or calu's own agent.
