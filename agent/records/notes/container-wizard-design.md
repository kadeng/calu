# Setting calu up with Claude: `calu wizard`, the container commands, the plugins

Requirements 105 and 106; PLAN D334 (D333, the scripted wizard, superseded before it was
merged). Built on the branch `feature/container-wizard`. Tested: `test-plan.md` AL (the
scripted wizard's run with real Docker, whose steps live on as the commands) and AM.

## 1. How it came about

1. `examples/dockerized`: a script and a README for a long-running Ubuntu 24.04 container
   with uv, as root or with an unprivileged user (requirement 105, first part).
2. The owner asked for a wizard in calu. A scripted `calu container wizard` was built and
   tested end to end (D333).
3. The owner then chose a different shape (requirement 106): Claude does the setup with
   skills, the wizard's steps become separate commands, and `calu wizard` starts Claude Code
   outside calu, with every step approved by the person. The scripted wizard was dropped.

Why not a skill inside a calu session: calu hides its name from the agents it supervises
(requirement 95, the cover name), and a skill that teaches `calu container ...` would reveal
it. A supervised session gets only the code-honesty skill, which names neither.

## 2. The parts

    calu wizard ──► Claude Code (as the person, own login, current folder)
                      --plugin-dir  calu-setup: skills container-setup, configuration
                      --setting-sources ""      no settings files, AGENTS.md, CLAUDE.md
                      --permission-mode manual  every command and write asks
                      --settings  disableAutoMode, disableBypassPermissionsMode
                      environment without calu's checker keys,
                                  + CLAUDE_CODE_DISABLE_CLAUDE_MDS, _AUTO_MEMORY
                      │ runs, after the person's approval:
                      ▼
                    calu container status | create | add-user | install | serve
                    docker ..., git ...
                      │ hands to the person (a terminal of their own):
                      ▼
                    calu setup, calu container join, calu keys set, calu login,
                    the server's password in tmux, calu project add, sudo

    calu run / calu serve ──► every session: --plugin-dir code-honesty (skill honest-code)

| Part | Where |
|---|---|
| The commands | `src/calu/container_tools.py`, `calu container ...` in `src/calu/cli.py` (`_container_step`) |
| The wizard | `src/calu/wizard.py`, `cmd_wizard` in `src/calu/cli.py` |
| The plugins | `src/calu/defaults/plugins/{code-honesty,calu-setup}`, found by `src/calu/plugins.py` |
| Sessions load `code-honesty` | `SdkRunner._options` (`plugins=`) |
| calu's image | `src/calu/defaults/container/Dockerfile`: Ubuntu 24.04, uv, git, curl, tmux, tzdata |

## 3. The commands

All of them use only Docker, ask nothing and need no password; `status` changes nothing.

| Command | Does |
|---|---|
| `status [NAME] [--json]` | the host's containers without calu's database, running first, "joined" when on the network `calu`; for NAME: mounts, users, programs, user namespaces, calu, the proposed projects directory, the server's tmux session, Claude Code's login per user |
| `create NAME --folder DIR [--clone URL] [--mount PATH] [--user USER [--uid --gid]] [--no-sandbox-support]` | checks every choice first; then the clone or the folder, the image from a temporary copy of the Dockerfile, `docker run` (`--init`, `--restart unless-stopped`, the bind mount, the volume `NAME-home`, the sandbox options), `safe.directory` |
| `add-user NAME USER [--uid --gid]` | `groupadd` if needed and `useradd`, refusing a taken name or uid |
| `install NAME PROGRAM...` | tmux, bwrap, socat, curl with the container's package manager |
| `serve NAME --user U --projects P` / `--status` / `--stop` | `calu serve` detached in the tmux session `calu` with `remain-on-exit`; the person attaches, types the password, detaches with Ctrl-b d; `--stop` sends Ctrl-C and waits up to 30 s for the clean end before it closes the session |

## 4. The wizard's limits

- "accept edits" (Shift+Tab) cannot be locked: it approves file edits, never commands.
- Managed settings of the machine, if any, still apply; calu does not look at them.
- The skills can be wrong about a step; the person approves each one and sees the command.

## 5. Open

- `calu doctor` as root in a container with the sandbox options says that bubblewrap cannot
  create a sandbox (`bwrap --ro-bind / / true` as root needs `CAP_SYS_ADMIN`, which Docker
  drops); as an unprivileged user it can. `join` runs `calu doctor` without `--user`.
  Whether Claude Code's sandbox starts as root there needs a run with a real Claude Code
  (step B2 of `dev-containers-design.md`).
- Devcontainers: `calu container init` (step B3) is not built; the skill says to join again
  after every rebuild.
- A real `calu wizard` session with a person has not been run yet.
