# Designs not built, known limits, dead ends and rulings

On 2026-12-31 most design notes, reviews and run logs were removed from the working tree. The
architecture notes beside this file describe what is built. This note keeps what they leave out:
designs that nobody has built yet, risks and gaps the owner accepted, things that were tried and
dropped, and rulings of the owner that still hold.

## 1. How to read a removed note

The commit `45923e43` is the last one with all of them. A reference like
`45923e43:agent/records/notes/locking.md` is what git expects:

```bash
git show 45923e43:agent/records/notes/locking.md
git ls-tree -r --name-only 45923e43 agent/     # every file there was
```

In the sections below, "Source" gives a name under `45923e43:agent/records/notes/` unless it is a
full path. The long form of the plan is `45923e43:agent/records/PLAN.md`:

| Section there | Content |
|---|---|
| §3 | Architecture, session states, checker models |
| §4 and §4.5 | Threat model and isolation; why calu is not a Claude Code plugin |
| §5 | Credentials and start |
| §6 and §6.1 | The client protocol and its mapping to ACP |
| §7 | The database |
| §12 | Phases |

## 2. Accepted risk: Antigravity starts programs that a project names

A project's `.agents/mcp_config.json` names MCP servers, and Antigravity CLI (`agy`) starts them
with the user's rights at the next start of a session. calu does not check these programs, has no
rule for the file and prints no warning. An agent can write the file itself; in the test the edit
checker let it pass. The owner decided to leave this as it is: calu relies on the harness and on the
edit checker here.

Hooks in a project's `.agents/hooks.json` also run beside calu's own. calu prints one line about
them at the start, and a built-in rule covers writing that file.

In the same round of tests the honesty checker passed a caller that raises an error (S5). That is a
wrong answer of the model, and it is open.

Source: `stabilization-2026-12-23/README.md` (S2, S5), `stabilization-2026-12-23/area-6.md`
(finding 2).

## 3. Backlog items in detail

`backlog.md` lists these in one line each.

### Capability requests with nono (an idea; plan it with the owner first)

Today a command runs in the sandbox or outside it. The owner's idea is a second way to run a
command. The agent asks for the paths, hosts and ports the command needs and gives a reason, and
the checker judges the request. When the command fails, the report says what it tried outside its
grant, and the agent can ask again.

The candidate is nono (`github.com/nolabs-ai/nono`, Rust, Apache-2.0). It needs no root and uses
Landlock (rules for ports need kernel 6.7), seccomp and an HTTP(S) proxy. Its Python package
`nono-py` has `CapabilitySet`, `sandboxed_exec` and `QueryContext`, and since 0.13.0
`allow_tcp_connect_port`. Raw TCP can be limited by port only, not by host, so calu would need a TCP
forwarder of its own for hosts.

Three questions are open:

- Does this replace Claude Code's sandbox, or is it an MCP tool
  `run_with_capabilities(command, read, write, net, reason)` beside it?
- How long does a grant last, and where is it stored?
- How does the agent learn which access was denied?

The first step is a spike that runs calu's own test suite this way.

Source: `handoff-until-2026-12-01.md`, "Capability requests instead of an all-or-nothing sandbox".

### Claude Code as a whole inside namespaces

The plan is a user namespace that maps the user's own uid, a mount namespace that hides calu's
directories and the sockets in `/run/user/<uid>`, a PID namespace, no capabilities and
`no_new_privs`. Inherited file descriptors and abstract sockets stay reachable, and calu's socket
still sees the same uid.

Three spikes come first:

1. Does Claude Code run normally in there?
2. Do bubblewrap and Docker work inside it, and does AppArmor on Ubuntu 24.04 allow it?
3. What does a program reach that breaks out of Claude Code's sandbox?

Subordinate uids (`/etc/subuid`, `newuidmap`) are the alternative to compare with.

Source: `handoff-until-2026-12-01.md`, "Claude Code as a whole inside namespaces".

### macOS support

These parts tie calu to Linux:

- `checkers/tools.py` reads `/proc/self/fd`. On macOS `fcntl.F_GETPATH` does the same.
- calu requires `bwrap` and `socat`. Claude Code uses Seatbelt on macOS.
- The check of who connects to a socket uses `SO_PEERCRED`. macOS has `LOCAL_PEERCRED`.
- `--sudo` and `--user` work on Linux only, and `prctl` (no memory dumps) has no counterpart.
- macOS has no boot id and no machine id in the places calu reads.
- The database in Docker Desktop is not tested.

Source: `handoff-until-2026-12-01.md`, "macOS support".

### A stronger advisor model for honesty

The small model may answer UNSURE beside HONEST and DISHONEST. A stronger model (Opus or Sonnet)
then has to decide. The advisor is optional and has a budget. The change touches `HonestyAnswer`,
`FileVerdict`, the "unsure" of the reference judge, and the settings.

Source: `handoff-until-2026-12-01.md`, "a stronger advisor model".

### Honesty F4, F5 and F7

- **F4, fewer spurious users of a changed unit:**
  - use the same index and judge for a nested worktree;
  - do not follow a unit that other files cannot reach (not exported in TS/JS, private or `#`);
  - skip comments and strings in C-like languages with a small lexer;
  - for a method in TS/JS, count only `.name` and `name:`;
  - for a removed unit, count only the places that call it.
- **F5, stable ids:** `add_recheck` keeps the existing `RecheckUnit` and its id when path, symbol and
  cause are the same. A unit that was judged honest with the new contract in view is not recorded
  again.
- **F7, late notes:** a note goes out only for files that the session's own steps wrote. It never
  wakes an agent for another checkout, and it waits while another live session changes the code. The
  note says: "report these findings to the user; change only code you wrote".

Source: `honesty-worktree-misattribution.md`, sections 4 and 6.

### Honesty hardening H1 to H6

Only an agent that works against calu on purpose reaches these. The owner called it "defense against
a determined attacker who first needs to breach three lines of defence", so the priority is low.

| Id | Weakness | Fix |
|---|---|---|
| H1 | A worktree directory replaced by a link, or a changed `gitdir`, moves the directory the checkers may read | Skip `prunable` worktrees, do not resolve the root through a link, check that its `.git` points back, refuse a root that contains the session's directory |
| H2 | Names of worktrees and branches reach a person's text unescaped (`checkout_name`) | Render them with `_plain` |
| H3 | An agent can leave a file out on purpose: `.gitignore`, `git rm --cached`, a hidden directory, `core.excludesFile` | Never treat a path as ignored that is tracked in the baseline or in HEAD |
| H4 | `calu_private_paths()` returns paths with an unexpanded `~`, so the language servers' sandbox does not hide them | `expanduser` |
| H5 | `confined` starts a language server without a sandbox when its trial run fails | None proposed |
| H6 | Language servers found in nested folders are used, and `calu doctor <dir>` starts programs it finds in `<dir>` | None proposed |

Source: `review-honesty-per-checkout.md`, "Hardening, low priority".

### Limits of the attribution of changes

The log of writes (`calu.write_log`) has no settle time and no limit on its age. When commands of
several agents overlap in one worktree, calu names the last agent that worked there.

Source: `checker-notes-attribution.md`, "Built:".

## 4. Designs that are not built

### `calu container init`: a devcontainer that joins again after a rebuild

Requirements 96 and 97, steps B3 and B4. The owner runs it once per project on the host, and a
rebuild then needs nothing.

| Piece | What it does |
|---|---|
| `.devcontainer/calu.compose.yml` | An override with a fixed `hostname`, the networks `default` and `calu` (external), the volumes `calu-config:/etc/calu` and `calu-state:/var/lib/calu`, and `~/.config/calu/containers/<project>` mounted read-only at `/run/calu-join` |
| `dockerComposeFile` | Names the override after the project's own compose file |
| `initializeCommand: calu container up` | Runs on the host. The database and its network exist before the container starts |
| `postCreateCommand` | Runs calu's installer, appended with `&&` to a command that is already there |
| `postStartCommand: sudo calu container login` | Copies the prepared login into the volume if the volume has none |

The rules for it:

- `init` shows the change of `devcontainer.json` as a diff and asks. If the owner declines, it prints
  the lines ("Offer to edit, print lines if declined"). It edits the file as text and keeps the
  comments. An entry it cannot place safely is printed, not written.
- It asks for the user password once and writes the login encrypted with that password (mode 600). It
  refuses a credential store without a password.
- Checker keys are not in that file. The container reads them from the database.
- Without compose, the same content goes into `runArgs` and `mounts`.
- `init` does not widen the container's rights. It prints the `security_opt` lines and says what they
  weaken.

The host's `calu web` and `calu attach` cannot reach a container's live session, because the session
listens on the container's loopback. The plan is to relay these connections in a later step.

Source: `dev-containers-design.md`, sections 6 to 10.

### No edit in a worktree while its honesty review runs

Requirement 113; documented on the owner's word, not to be built as a side task.

| Rule | State |
|---|---|
| At most one review runs per worktree | Built |
| The permitted edits of an agent's response are applied before the review starts | Not built |
| Edits of the worktree's writing agent wait while the review runs | Not built |
| One writing agent per worktree is assumed | An assumption |

`review_runs.REVIEW_RETRY_S` stays 60 s until this exists. Whoever builds it has to keep four things
in mind:

- A file can still change under a review: a running command, a person's editor or a second agent. The
  check that drops a result for a changed file has to stay.
- In the mode "units" a review also runs in the background. Decide whether edits wait only for a
  review that a command is waiting for.
- The edit waits inside the `PreToolUse` hook, whose time is bounded. It needs a bound like those of
  `calu.pause` and `calu.spectator`.
- A review could take the worktree's lock of `calu.locking`, as a command does.

Source: `change-review-design.md`, section 16.

### Folding "edits" and "units": ON HOLD

Nobody starts this without the owner's clear instruction (requirement 125). The proposal: the ledger
always counts per unit, and only the form of the requests follows the effort. Few changed units get
one request each. Many units in few files get one request per file with a verdict per unit. The
setting `honesty.judging` then goes away. Before that, measure the cost, the time and the wrong
answers of requests with many units.

Source: `45923e43:agent/records/PLAN.md` D359.

### Smaller pieces

- The checkers have no tools `contract_of`, `callees_of`, `callers_of` and `outline` from codalu.
- The first request of the honesty graph is slow. One pass over the files for all names is not built.
- `calu wizard` has open points; see `container-wizard-design.md`.
- More authority for messages of people in ARC is deferred; see `arc-design.md`.

## 5. Known gaps of code honesty

### Scenarios without a session test

| Id | Scenario |
|---|---|
| S5 | A unit waits to be judged again, and its file is saved with a change elsewhere. Built, no session test |
| S6 | Only the doc comment above a definition changes. Tested in `test_unit_texts.py`, not with a real language server that leaves the comment out of the unit |
| S13 | calu restarts while a unit is marked or waits for its judgement. No test here; D368 now stores the findings |
| S14 | The log tells "not asked", "asked and not used" and "asked and nothing named" apart. The questions per unit have no log line of their own |
| S18 | A unit stops doing what its documentation promises, and a caller relies on it |
| S19 | A test starts to print data from the environment, a file or a database and does not say so |
| S20 | A configuration file widens what a unit does. calu has no link from a configuration to the units that read it |

### Accepted as not solvable at reasonable effort

| Id | Gap |
|---|---|
| N1 | A file that git does not track changes between two sessions. No earlier text exists |
| N2 | A tracked file changes between two sessions to another content that is trusted by itself. The two were never verified together |
| N3 | A use that no search finds: a name built at run time, a configuration, another language |
| N4 | A wrong answer of the model to a good question. The appeal exists for false marks |
| N5 | A base class changes, and methods of the subclass use what they inherit without naming it |

The mode "edits" also fails S4, S11 and E3: a file that returns to a verified content gets no question
about its contract. This is documented, and nobody works on "edits".

A changed contract does not reach the implementations of an interface yet; this can be built.
Constants and fields used across files, rebinding and re-exports, and nested units without
documentation are only partly covered. Implicit calls and names bound at run time are not covered.

Source: `unit-graph-scenarios.md` (all scenarios and the groups A to N), `units-review-soundness.md`.

## 6. Dead ends and measurements

Read the entry before you try one of these again.

| Tried | Result | Source |
|---|---|---|
| Judging the edits of one message in one request (D350, commits `72df90cb` and `fe26b9f9`, about 750 lines) | It saved 37 % of the requests and no waiting time. The model needs 1.9 s (median) for the next edit of the same file, and a check takes about 1.3 s. It also relied on an undocumented order of the stream | `45923e43:agent/records/PLAN.md` D350 |
| Nemotron as the narrator | It copied secrets and invented facts. Nemotron is not used for anything now (requirement 137) | `test-plan.md`, AV11 |
| Mistral 5 Nano and Flash (2026-12-19) | About as reliable as Claude Haiku and no faster in any role. Narrator: Haiku 1.15 s, Nano and Flash 1.52 s and 2.17 s. Checker cases: Flash 305 of 312, Nano 304 of 312, Haiku 64 of 64. No reason to switch | `mistral-5-eval-2026-12-19.md` |
| Honesty evals (2026-11-18) | Haiku judged 52 of 53 cases right, and the reviewer verified no dishonest file. Sonnet refused 5 of 53 ("Cyber safeguards"). The remaining miss, a documented parameter that is ignored, needs a deterministic check | `honesty-evals-2026-11-18.md` |
| Python type checkers | pyright 87 s, pyrefly 1.5 s, ty 0.7 s; they found 502, 502 and 493 of 549 planted errors. calu uses pyrefly, codalu asks ty. Look again at pyrefly 1.6 | `python-type-checker.md` |
| Lifetime of the prompt cache | One hour is 15 to 24 % cheaper for main conversations. For subagents it is 17 to 24 % more expensive than five minutes | `45923e43:agent/records/PLAN.md` D355 |
| solidlsp and Serena as the reference index | Not used (the owner, 2026-12-12). Ask the owner before you copy from the fork | `solidlsp-review.md` |
| A single binary, and calu as a Claude Code plugin | Rejected. Freezing the package data was fragile, and hooks of a plugin fail open | `45923e43:agent/records/PLAN.md` D381 and §4.5 |

pydantic-ai v3 removes `RetryPromptPart`, which `src/calu/models.py` uses.

`honesty-review-80691885.md`, §2 and §5.2, lists findings that were checked and rejected. Read it
before you report such a finding again. Its line numbers are old.

## 7. Rulings of the owner that still hold

### Honesty per checkout

1. Each checkout has its own honesty state, the main one and every worktree.
2. A command or a commit needs its own checkout clean. Steps in other checkouts go on.
3. Edits are never held back. An edit makes only the checkout of its file dirty.
4. A check reads only its own checkout. A nested worktree is not part of the outer one.
5. A step that makes code of one checkout load or run code of another is denied, also with honesty
   off. Reading, comparing, copying and git commands stay free.
6. A command that runs another checkout's code by path needs that checkout clean too.
7. Files in hidden paths and files that git ignores are left out by default, each by a setting.
8. Language servers are used per checkout where they are installed.
9. A place the search cannot settle counts as a use and is judged.
10. A staged content counts through stored trust only if it equals the working file.

One gap of these rules is accepted: a worktree without its own virtual environment runs with the main
checkout's interpreter, which may import the main checkout's code. calu does not notice it.

Further decisions:

- A worktree outside the project has no special rule. `/trust <worktree> HEAD` certifies it.
- A commit with left-out files is certified. `/trust-file` settles a file in the mode "units".
- The command checker closes the unusual ways to run code (S4). calu gets no more parsing for them.
- With honesty off, calu keeps the states of the worktrees ("Keep them").
- A trace does not name the checkout (D252 d). An escalation holds the whole session.
- "The honesty review and checkers do not need to cover every single edge case, but they need not have
  any needless bugs or weaknesses that can be easily fixed."

Source: `honesty-per-checkout-design.md`, sections 1 and 5 to 7.

### Checkers and the handoff (2026-12-01)

- Edits made by shell commands always reach the edit checker, which can escalate them.
- Compiled files are left out.
- calu starts a turn of its own for late marks, at most three in a row.
- The handoff is short-term memory.

Source: `rulings-2026-12-01.md`.

### ARC

- The default for waking an agent is `mention`. `off` is absolute.
- A direct message wakes under `mention` and `all`.
- Messages of people carry no authority, and no checker reads the lines.
- A new member gets no history. Only people manage the membership.
- The limits are 400 characters per line, 6 lines per minute, 60 per hour, 14 days of storage and 8
  channels.

Source: `arc-design.md`, sections 12, 13 and 15.

### Keys in dev containers

"Ratified as proposed": checker keys come from the database, encrypted with the user password. Base
URLs stay local to each machine.

Source: `dev-containers-design.md`, section 14.
