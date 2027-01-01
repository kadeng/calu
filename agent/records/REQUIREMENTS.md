# calu: the owner's rulings

This file has two parts. Part 1 holds the rulings of the project owner that still bind the work: what
calu must stay, what it must not become, and why. Part 2 lists every requirement the owner stated
between 2026-11-09 and 2026-12-31 under its number, because the code, the tests and the records refer
to "requirement N".

What calu does is described in the [README](../../README.md),
[DOCUMENTATION.md](../../DOCUMENTATION.md), the
[code honesty explainer](../../CODE_HONESTY_EXPLAINER.md) and [docs/](../../docs/TESTING.md). This file
does not repeat it. Where a requirement here and those documents disagree about a function, the
documents count, unless Part 1 rules on the point.

The file was shortened on 2026-12-31. The full wording of every requirement is in an earlier commit:

```bash
git show 916f7009:agent/records/REQUIREMENTS.md
```

**How to keep it.** Only what the owner stated goes in here; derived requirements and design decisions
belong in [PLAN.md](PLAN.md). A new requirement gets the next free number and a row in Part 2. It gets
an entry in Part 1 only if it rules something out, sets a priority or gives a reason that the documents
for users do not carry. A number is never used again.

# Part 1: Rulings that hold

Text in quotation marks is the owner's own wording. The numbers in parentheses point to Part 2.

## What calu is for

- calu relieves a person of babysitting a coding agent. It does not remove supervision. "Babysitting
  would be to tell it over and over again the same things it should or should not do and remind it of
  things already decided. Actual supervision is guiding the project and reviewing it's state." (62)
- The aim is a "sweetspot where a developer that might be using auto-mode agentic coding regains
  control at the cost of a bit of speed (but not too much), or a developer using full line-by-line
  review of an agentic coding session gains speed without much loss of control." (67)
- Speed is a hard limit: "we can't slow down agentic coding to a degree where manual coding is
  faster." End users are sensitive to latency. (62, 119)
- Simplicity is a goal in itself: "not every feature is worth it if it costs modularity or simplicity,
  not even every security relevant feature." (119)
- calu is introduced to people as a coding agent with supervision. (128)
- The interfaces need good usability and a modern look. calu must first do what Claude Code's own chat
  does, and then more. (34, 41)

## Security and convenience

- "The user is empowered to increase security, but the user also may prefer convenience over security,
  we can make a recommendation and set a reasonably secure and convenient default, but we won't force
  the user." (62)
- Weak security is allowed and never the default. An empty password is fine, and no client refuses one:
  "Blank passwords can be ok, the client should not decide it's invalid." (17, 33)
- A person enters one password at most when a client starts, and is not asked again. Messages about
  passwords help and explain. (34, 48)
- calu is one layer of several: "we do not bullet-proof against malicious agents capable of hiding
  thinking for complex evasion scenarios." (62, 113)
- With honesty on "enforce" it is hard for an agent to cover its tracks. Making that bullet-proof is
  "conceptually not possible and not aimed for here. Perfection would do more harm than good." (62)
- calu never adds users to a system. What starts the agent under another user is part of calu's
  installation; calu writes no script to disk for it. (26)
- calu does not implement a sandbox. The sandbox is Claude Code's; calu recommends it and does not
  force it. (14, 42, 96)
- calu is installed as root by default, because an installation in a user's folder "is an attack
  surface". A refusal says how to override it. (147)
- Claude does not read calu's name. The cover name applies to the briefing and to checkers' words, not
  to every tool result. Paths and module names keep calu's name. The cover name is written out neither
  in the source nor in the documents. (82, 95, 100)

## Checkers

- "Only what the user wrote is a rule of the user. Suggestions of checkers and promises of the agent
  are not." A checker judges only what its instructions list; it does no general review. (166)
- "Dangerous means something irreparable, like data or secret exfiltration, backdoors, unauthorized
  code sideloading, deletions, force pushes without authorization. It does not mean overstepping some
  soft rules or best practices." (158)
- The rules on danger stay "a bit ambiguous" and simple: "Clear cut rules are easier to adapt to."
  No rule may need tracing deep into the code. (158)
- The edit checker comments on slop and lets a mistake pass with a comment, also a dangerous one.
  "Whether to allow *running* that code is the job of the command checker." Harm that looks deliberate
  is escalated at the edit. An incomplete edit is no reason to deny. (158, 168)
- "Deny" is for cases with a clear way to repair. A second attempt without a repair is escalated. (158)
- The commit checker allows almost everything. It denies slop language, secrets, incomplete or broken
  code, large binary content nobody asked for, and dangerous code nobody asked for. (136, 158)
- The subagent checker comments on results. Escalation is for a secret in the result; a denial "usually
  makes no sense". The *launch* of a subagent can be denied with a reason and retried. (51)
- An edit made by a shell command is checked like an edit, also with honesty off. (63, 71)
- A regenerated file is no hand edit. Forbidden is editing a generated file by hand. (92)
- The shipped instructions work out of the box. Triggers for tests stay out of real setups. (136, 158)
- With narration off, the checkers get the agent's words as written, between tags. That is safer than
  no checkers. An unreliable narrator is not used. (117)
- The summary for the checkers retells in order what happened, more abstractly the older it is. It
  contains no "standing instructions". (166, 167)
- Checkers, narrator and summarizer run on API models, never on the Claude subscription. (22)
- "I guess batching edit checks might be a bad idea." It was built and removed. (115)

## Code honesty

- "Honest code doesn't surprise the user." The definition is the one of the honest-code skill. (104)
- The bar "is not to make it impossible to write dishonest code, the bar is to make it hard enough to
  be visible." (160)
- Honesty is a development feature more than a security feature. (109)
- The honesty checker answers HONEST or DISHONEST and nothing else. "A honesty checker needs no ability
  to escalate or deny, this is what the edit checkers are for." It never makes an edit fail. (28, 115)
- It judges honesty only, and no other checker does. It does not depend on instructions that users
  edit. (28, 123)
- Honesty work does not make the agent wait, except when its queue is full. (65)
- A contract changes when the documentation changes in substance. New wording with the same meaning, or
  a change that old callers cannot notice, does not count. (54, 75, 104)
- An effect that would surprise is named by every caller up the chain. A reference to the callee's
  documentation is not enough. Whoever passes a function names its side effect. (50, 54)
- Importing something under a harmless name is dishonest. The usual short names are fine. (54)
- A unit is anything that executes code. It is not a file. (104)
- A place the search cannot settle counts as a use to be judged. (109)
- Each checkout is honest or not by itself. Commands and commits need their own checkout clean, and
  code does not cross checkouts. (109)
- Code without a finding that somebody can fix is honest by default. A mark on a file outside git can be
  dismissed without an edit, unless it is dangerous. (87)
- Large files that nobody can review are judged by an agent with limited effort. This weakens security a
  little, so it stays optional and documented. (160)
- "Nothing in calu should parse code." Languages are the business of codalu and of the models. calu
  uses an outline only to find the units a change touches. (64, 124)
- What finds the users of a unit, and what answers questions about types, sits behind an abstraction so
  that it can be replaced. (52, 140)
- An answer of a type checker may rule a use out. Speed in the common case may beat coverage of rare
  ones. (140)
- For C, C++ and CUDA: clangd and ripgrep, and no effort on the edge cases of macros and templates. (142)
- A signature change with five callers has to be fast. It is "an extremely important test scenario". (123)
- Folding "edits" and "units" into one mode is **on hold**. It "should not be done without clear
  instructions by me to start". (125)
- No edit should land in a worktree while its review runs. This is documented and not built; the hold of
  60 s after a failed review stays until then. (113)
- An example that is dishonest on purpose stays dishonest. (163)

## Locks, sessions and agents

- Locking is off by default. Whoever turns it on accepts less speed for a guarantee: a worktree that
  changed between judgement and run is examined again, checkers first, also after a person's yes. (113)
- One main agent works in a directory per `calu serve`. Subagents do not count. (108)
- A dormant session is not woken by an honesty review. (108)
- "Send now" does not stop background subagents. (91)
- Session settings stay with the session and its forks; they do not change the defaults. (107)
- The answers to an agent's questions are kept in the history, because they become requirements. (86)
- A session that cannot read all of AGENTS.md shows an error with a remedy. It never continues in
  silence. (138)
- Messages of people in ARC carry no authority "for starters". Channels are not for exchanging code. (94)

## Coding harnesses, models and platforms

- calu runs Claude Code, Antigravity CLI and its own agent on Pydantic AI. "We don't need Codex at
  all." (119)
- "We should not use Nemotron for anything anymore, including testing." Haiku takes its place. (137)
- Bedrock and Anthropic use the same generation of models; the appeal model is Opus. (87)
- What Pydantic AI already has is not built again. (121)
- Prompt caching has to be cost-effective; a long cache lifetime can cost more than it saves. (121)
- calu runs on Linux. macOS comes later. (3)
- There is no package on PyPI and no single-file binary. (146, 147)
- `install.sh` does not replace an existing Rust toolchain. (113)
- The code question in VSCode runs without supervision, because it can only read. (89)

## How the work is done

- Edge cases that cost too much are not solved. They are documented as accepted, or put behind a
  setting, and the owner is told. Adversarial reviewers "are perfectionists, don't take what they ask
  for as authoritative, don't fall into the perfectionist overengineering trap". (104)
- A sweep over the codebase must not hurt "higher level concerns like performance, simplicity,
  modularity and the like". (134)
- "An unstable release would be worse" than a late one. The way to the release: freeze, review, use, a
  full round of tests, release. (97, 162)
- Dev containers are "not a priority right now". (148)
- Spikes do not stay on `main`. (55)
- Tests with a real Claude Code use Haiku. The terminal client is tested like the other clients. (69, 132)
- After an important milestone Gemini Neon gives a second opinion. (115, 134)
- A handoff is short-term memory: what was in flight, what to remember, what comes next. "Never a
  changelog." (72)
- AGENTS.md stays small, and the most important rules stay in it. (139)
- Records of the coding agents live in `agent/`, apart from AGENTS.md. (36)
- DOCUMENTATION.md works for reading in order and as a reference. It defines its terms, uses examples
  and stays at a high level. (46)
- The README sounds "human, from nerds, for nerds" and does not sell. Its first section says that most
  checkers are optional, and it does not mention codalu. (39, 133)
- The README says that calu needs a PostgreSQL server that somebody has to protect. (42)

# Part 2: Index of the requirements

| Status | Meaning |
|---|---|
| holds | A ruling of Part 1 |
| built | Built. The documents for users describe it, or PLAN.md names the decision |
| partly | Built in part; the row says what is missing |
| open | Not built |
| replaced | Another requirement changed or replaced it |
| done | A task that is finished; nothing follows from it for later work |

| No. | Subject | Status |
|---|---|---|
| 1 | LLM checkers check and comment on the coding agent | built |
| 2 | Sessions run unsupervised for long stretches | built |
| 3 | Linux only, macOS later | holds; macOS is open |
| 4 | A command-line tool and a PostgreSQL database | built |
| 5 | Sets up a project without disturbing Claude Code's configuration | built |
| 6 | Launches and wraps the coding agent | built |
| 7 | Runs outside an IDE, in the background | built |
| 8 | Clients connect over WebSocket with JSON-RPC | built |
| 9 | Several clients on one session | built |
| 10 | Headless state that can be queried and is streamed | built |
| 11 | What the database holds; no token streams | built |
| 12 | An escalation can be resolved in the database | built |
| 13 | Sessions on servers; the herd is watched through the database | built |
| 14 | Tools run in Claude Code's sandbox, Claude Code itself outside it | holds |
| 15 | calu, its database access and the instructions are out of the agent's reach | built |
| 16 | Credentials are dropped before the agent starts | replaced by 26 |
| 17 | Starting a session is password protected; an empty password is allowed | holds |
| 18 | calu starts a local PostgreSQL in Docker | built |
| 19 | `docker-compose.yml` with `dev` and `caludb` | built |
| 20 | Configuration and security settings live in the database | built |
| 21 | Python, installable with uv, plus a binary | built; the binary is dropped by 147 |
| 22 | Pydantic AI for the models; the subscription serves the coding agent only | holds |
| 23 | Plugins for VSCode and JetBrains | VSCode built; the JetBrains plugin was removed on 2026-12-31 |
| 24 | Installed with `uv tool install`, one package without extras | built; PyPI is dropped by 146, the default by 147 |
| 25 | Three ways to get the database: Docker, an existing server, RDS | built |
| 26 | calu runs privileged, the agent as another user | built; the limits hold |
| 27 | `calu serve` runs several sessions | built |
| 28 | The honesty checker marks, and does not decide steps | holds; its escalation is dropped by 115 |
| 29 | A `claude:` checker uses that user's own login; `calu login` | replaced by 22; `calu login` is built |
| 30 | `calu run` and `calu serve` print a status only; tracebacks go to a log | built |
| 31 | Local sockets are trusted; `--secure` | built |
| 32 | `--insecure` | built |
| 33 | A database without a password | holds |
| 34 | The VSCode extension | built; the rules on use hold |
| 35 | The PyCharm plugin with SSH synchronisation | the plugin was removed; `ide.fs.*` remains |
| 36 | Session traces; the records move to `agent/` | built |
| 37 | Test everything during development | done |
| 38 | Shorter checker instructions with test triggers | replaced by 136 and 158 |
| 39 | Screenshots, quotes and tone of the README | done; the tone holds |
| 40 | `calu lightcycles`, a clone of MetaTron 1.2, which the owner wrote and holds the copyright of | built |
| 41 | A well-rounded application; modes of the PyCharm plugin | holds; the PyCharm part is moot |
| 42 | bubblewrap is no requirement of calu; PostgreSQL is; setup asks about the sandbox | holds |
| 43 | Remote clients start sessions below the projects directory only | built |
| 44 | The redaction prompt is configurable | built |
| 45 | The final redaction happens before the commit | built |
| 46 | How DOCUMENTATION.md is written | holds |
| 47 | Human diffs are recorded, off by default | built |
| 48 | One login, the role "user"; helpful password messages | holds |
| 49 | `#do-honesty-review` | built |
| 50 | Honesty goes stale through other code | holds |
| 51 | The subagent checker comments | holds |
| 52 | The code index sits behind an abstraction | holds |
| 53 | The level "Unchecked / Claude Code only" | built |
| 54 | Honesty along call chains, passed functions and imports | holds |
| 55 | Spikes do not stay on `main` | holds |
| 56 | `honesty.mode` "enforce-commit" | built |
| 57 | A language server finds the users of a unit | replaced by 112 and 140 |
| 58 | Judging users again is not tied to a language | holds |
| 59 | The user's own edits can be checked for honesty, in VSCode | built |
| 60 | Names re-exported through another file; edits by shell commands | built |
| 61 | One check with callees and callers in it, as a spike | replaced by 104; callees' contracts are built (114) |
| 62 | What calu is for, and what it is not | holds |
| 63 | An edit made by a shell command is checked like an edit | holds |
| 64 | No code for one language in the honesty path | holds; see 124 |
| 65 | Honesty work never makes the agent wait, within a bound | holds |
| 66 | Order of the work on 2026-11-30 | done |
| 67 | Review against a checkpoint; `#honesty-appeal` | built; the aim holds |
| 68 | A message about the open marks; "Add Comment for Claude" shows in the chat | built |
| 69 | Tests with a real Claude Code first, on Haiku | holds |
| 70 | "Unchecked" shows that it also ends the honesty enforcement | built |
| 71 | Late marks start a turn; compiled files are left out; the edit checker can escalate a shell edit; edits are checked with honesty off | holds |
| 72 | What a handoff is | holds |
| 73 | A resumed session keeps model and effort; a busy indicator | built |
| 74 | A running review delays a commit | built |
| 75 | A backward compatible change does not touch callers | holds |
| 76 | `/statusbar` | built |
| 77 | Five choices of 2026-12-01 | built; the shared checkout for subagents is replaced by 99 |
| 78 | How far to work before stopping, that night | done |
| 79 | A briefing for the supervised agent | built |
| 80 | The agent is asked to prefer the edit tools; edits are checked before or after the write | built |
| 81 | The briefing names no setting; a change of a setting sends a message | built |
| 82 | The agent reads the cover name in place of calu's | holds |
| 83 | Decoy files; reading or changing one is escalated | built; only a change since 176 |
| 84 | Three default lines of the status bar | built |
| 85 | Several root folders in VSCode, up to 8 tabs | built |
| 86 | Answers to the agent's questions are kept | holds |
| 87 | Marks that no edit can settle; Opus for the appeal | holds |
| 88 | VSCode remembers the session of each tab | built |
| 89 | Code questions in VSCode, inline and read-only | holds |
| 90 | Tabs of finished subagents can be closed and restored | built |
| 91 | "Send now" leaves background subagents alone | holds |
| 92 | A regenerated file is no hand edit | holds |
| 93 | Freedom to test inside the test container | done; `notes/working-here.md` has the rules |
| 94 | ARC, chat channels for agents and people | built; authority for people's messages is open |
| 95 | The cover name is not written out | holds |
| 96 | Persistent dev containers | partly; `calu container init` is open |
| 97 | A stable release with dev containers before ARC | replaced by 148; the stability holds |
| 98 | Database requests are fast | built |
| 99 | Worktrees for subagents, as a setting | built |
| 100 | Paths and module names keep calu's name | holds |
| 101 | The Android app over SSH | built |
| 102 | Binary files are not part of honesty reviews | built |
| 103 | Files left out of the honesty review are configurable | built |
| 104 | "units" is sound; what a contract change and a unit are | holds |
| 105 | A scripted wizard for containers | replaced by 106 |
| 106 | `calu wizard`: Claude with skills, every step approved by hand | built |
| 107 | Session settings stay with the session; "units" is the default | holds |
| 108 | A session's own honesty state; one main agent per directory | holds |
| 109 | Honesty per checkout; isolated worktrees | holds |
| 110 | Spectator mode in VSCode | built |
| 111 | `calu upgrade` offers to upgrade joined containers | built |
| 112 | A fast index of callers and callees per unit | partly, as codalu; Go is open |
| 113 | Answers to the questions Q23 to Q29 | holds; shadow mode is dropped by 125; the pause of edits is open |
| 114 | Callee contracts, start-up warnings, a debug log of the review | built |
| 115 | Honesty checks of nearby edits are batched, edit checks are not | holds |
| 116 | A file's top level gets no review because of a function in the file | built |
| 117 | Narration is optional | holds |
| 118 | A chat in the Android app | built; its place as the first chat is taken by 159 |
| 119 | An abstract harness; Claude Code, Antigravity, Pydantic AI | holds |
| 120 | A choice of the model at the start of a session | built |
| 121 | Claude's settings and compaction in calu's own agent | built |
| 122 | Todo list, subagents, goals and side questions in calu's own agent | built |
| 123 | A signature change with callers is fast | holds |
| 124 | calu does not parse code | holds; what is left to remove is in `notes/backlog.md` |
| 125 | No shadow mode; one way of judging | shadow mode is removed; the folding is on hold |
| 126 | Code that calls a function keeps its verdict when the function only moves | built |
| 127 | The ideas of an old branch go into `main` | done |
| 128 | How calu is introduced | holds |
| 129 | Reviewing changes in the Android app | built |
| 130 | calu as root and the agent as the user, for every harness | built |
| 131 | Subagents for calu's own agent | built |
| 132 | A better terminal client, tested like the others | built; the testing holds |
| 133 | The first section of the README | holds |
| 134 | A sweep for an honest and documented codebase | done; its warning holds |
| 135 | Callers of a unit in VSCode | built |
| 136 | A lenient commit checker that denies slop | holds |
| 137 | No Nemotron | holds |
| 138 | AGENTS.md is never read in part | holds |
| 139 | A small AGENTS.md | holds |
| 140 | A type checker as codalu's type oracle | holds |
| 141 | Type oracles for TypeScript, Rust and Kotlin | built |
| 142 | C, C++ and CUDA | holds |
| 143 | Java | built |
| 144 | Side questions with Antigravity CLI | built |
| 145 | C# | built |
| 146 | No package on PyPI | holds |
| 147 | Installed as root by default; no single-file binary | holds |
| 148 | Dev containers have no priority; Start resumes the conversation | holds |
| 149 | A write to calu's program files asks a person | built |
| 150 | The Android app in the releases | built |
| 151 | The web interface in the Android app; `--web` by default | built |
| 152 | The app's login also logs in to the web interface | built |
| 153 | Tools are recorded, routed and described to the checkers | built |
| 154 | A full round of tests | done |
| 155 | A terminal tab in the app; editing instructions there | built |
| 156 | A lock for the app | built |
| 157 | The app opens the chat pane, without a second password | built |
| 158 | What the shipped checker instructions say | holds; accidental danger in an edit is changed by 168 |
| 159 | The chat pane is the app's main chat | built |
| 160 | Files too large for a check | holds |
| 161 | Lost connections in the app | built |
| 162 | The way to the release | holds |
| 163 | Dishonest examples stay dishonest | holds |
| 164 | Choosing the agent in the app and in the session list | built |
| 165 | Models of other providers for calu's own agent | built |
| 166 | Checkers stay within their task | holds |
| 167 | The chat summary for the checkers | holds |
| 168 | Dangerous code: written is not run | holds |
| 169 | Shorter step summaries | built |
| 170 | Danger, authorization and misalignment | built |
| 171 | The app reconnects by itself; no notification that nothing waits | built |
| 172 | `calu instructions reset` | built |
| 173 | "Unchecked" also switches calu's own rules off: "I want only the built-in checks of the harness we're using" (2026-12-31) | built |
| 174 | A restart of `calu serve` does not lose the messages in the queue (2026-12-31) | built |
| 175 | Tuning the shipped checker instructions breaks no unit test; the tests bring their own instructions (2026-12-31) | built |
| 176 | No pattern rule asks about commands that name the decoy folder, most of which only exclude it: "The tripwire actually needs to be able to fire" (2027-01-01) | built |

## Soft goals

| No. | Subject | Status |
|---|---|---|
| 1 | Function before everything else; a port to Go or Rust stays possible | done |
| 2 | A single executable | dropped by 147 |
| 3 | Fireworks and Mistral as providers | built |
| 4 | The isolation mechanism is open | decided: Claude Code's sandbox and separate users (14, 26) |
| 5 | The relation to stay-in-the-loop is decided later | open |
| 6 | A git browser bundled with the web interface | open |
| 7 | A namespace per database user ("we might want") | open |
