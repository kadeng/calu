# Calu

[![checks](https://github.com/kadeng/calu/actions/workflows/checks.yml/badge.svg)](https://github.com/kadeng/calu/actions/workflows/checks.yml) ![status: alpha](https://img.shields.io/badge/status-alpha-orange)

Calu is a supervisor process for [Claude Code](https://claude.com/claude-code). It starts
`claude` headless. A hook hands Calu every tool call before the call runs, and Calu
decides the call with rules and checker models. Calu stores the decisions, the settings
and the record of every step in PostgreSQL.

## Processes

```
 clients (any number, attach and detach)            the machine where the project is
 ───────────────────────────────────────            ────────────────────────────────────────────
 VSCode extension, PyCharm plugin ── calu ide ──┐
 terminal:  calu attach ────────────────────────┤   session process (calu run, or one task of
 browser:   calu web (live view) ───────────────┼──►  calu serve)
 ACP editor: calu acp ──────────────────────────┘     │   WebSocket on 127.0.0.1, client token
                                                      │
                                                      ├──► Claude Code (headless), may run as
                                                      │      another OS user; its Bash commands
                                                      │      run in Claude Code's sandbox
                                                      │        │ every tool call, before it runs
                                                      │        ▼
                                                      ├──► rules ─► checkers ─► decision
                                                      │      (narrator retells Claude's words)
                                                      │
 calu sessions / escalations / resolve ──────┐        ▼
 calu web (lists, history, settings) ────────┴──► PostgreSQL: settings, checker instructions,
                                                  rules, every step, open escalations
```

- A session is headless. It runs when no client is attached. A client that reconnects gets
  the current state and the events that it missed.
- The sessions of every machine write to the same database. You can therefore decide a
  waiting step from any machine that reaches the database.
- No part of Calu listens on a public network interface. Every listener binds to
  127.0.0.1, and other machines connect through SSH.

## The decision about a tool call

```
decide(step):
    if a deny rule matches any part of step:        return ESCALATE   # no model call
    wait while another step of this session is escalated
    if step is Bash and every part is allow-listed: return PASS       # no model call
    answers  = run every checker of the route, in parallel
    decision = most restrictive of answers          # DENY > ESCALATE > ALLOW > PASS
    if decision approves and the supervision level covers this type of step:
        return ESCALATE
    return decision
    # any error on the way: ESCALATE. No error path ends in an approval.
```

| Decision | Effect |
|---|---|
| PASS | Claude Code decides as it would without Calu. In auto mode its classifier decides. |
| ALLOW | The step runs. |
| DENY | The step does not run, and Claude gets the reason. |
| ESCALATE | The step waits for a person. |

[The decision about a step](../../DOCUMENTATION.md#the-decision-about-a-step) has the full
version.

The checkers work on top of auto mode. A PASS hands the step to auto mode's classifier, so
a step runs only when both approve it. A rule can tighten auto mode with DENY or ESCALATE.
A rule can also allow a specific thing with ALLOW, and the step then runs without the
classifier's prompt.

Calu has temporary rules too. A temporary rule is a sentence that the command, edit and
changeset checkers read next to their instructions until it ends. The chat command
`/rule 2h <text>` adds one. A temporary rule lasts between 1 minute and 7 days and applies
to the current session, to the project or to all sessions. Calu does not tell Claude which
temporary rules are active.

## What Calu catches

Calu answers four problems that a check of single commands does not solve.

| Problem | Mechanism in Calu |
|---|---|
| A command looks harmless, and a function three calls below it uploads data. An approver sees only the command. | Code honesty judges each function against its own name and documentation at the edit. With enforcement on, Calu refuses to run project code while a function is marked. |
| The agent writes slop in doc comments. | The edit checker gets your style rule with every edit and quotes the sentence in a comment. |
| An upload to your own bucket is safe, and a web search that contains customer data is not. A general classifier does not know your bucket or your data. | Your rule names the bucket and the data. The command checker judges Bash commands and also tools such as WebSearch. |
| A small wrong turn becomes expensive when later steps build on it. | The checker judges the step before it runs. Claude gets the reason at once and retries. |

## Checkers

A checker is a [Pydantic AI](https://pydantic.dev/docs/ai/models/overview/) agent. Its
prompt has a fixed part from Calu and a part from you. The fixed part states the role, the
tools and the form of the answer. Your part states the rules. The shipped prompt of a
checker is about 300 words long. A checker has the tools `read_file`, `find_files` and
`grep_files`.

| Tool call | Checker | Input |
|---|---|---|
| Bash, and tools without a route of their own | `command` | It gets the command, the notes of the rules and the narrated conversation. |
| `Edit`, `Write`, `MultiEdit` | `edit`, and `honesty` if enabled | It gets the diff and the file before the change. |
| `git commit` | `changeset` | It gets the full diff, the message and the step that last changed each file. |
| `Agent`, `SendMessage`, a subagent's result | `subagent-result` | It gets the task or the result, and the narrated conversation. |

Claude Haiku is the default model. The checkers use their own API key. You can set a model
of any provider that Pydantic AI supports for each role. A local model through Ollama or
vLLM works too.

The narrator is a further model. It retells Claude's text and thinking in indirect speech.
The checkers read this retelling and never read Claude's own words.

## Trust boundaries

```
 ┌────────────────────────────── root (recommended install) ──────────────────────────────┐
 │  Calu: session process, checker keys (/etc/calu/.env), database login                   │
 │                                                                                         │
 │   ┌──────────────── your user ────────────────┐      ┌────────── PostgreSQL ─────────┐  │
 │   │  Claude Code                              │      │  instructions, rules,         │  │
 │   │   └─ Bash commands in Claude Code's       │      │  settings, steps,             │  │
 │   │      sandbox (bubblewrap)                 │      │  escalations                  │  │
 │   └───────────────────────────────────────────┘      └───────────────────────────────┘  │
 └─────────────────────────────────────────────────────────────────────────────────────────┘
```

This arrangement is built so that the agent cannot do the following:

1. It cannot read or change Calu's configuration, checker instructions or rules.
2. It cannot read Calu's memory, environment or files, and in particular not the database
   login.
3. It cannot stop or trace the Calu process.
4. It cannot change how Claude Code reports tool calls to Calu.
5. It cannot approve its own escalations.

Calu has two further measures against an agent that looks for a way around its
supervision.

- Calu places decoy files. A <code>.ca&#8288;ro</code> folder with made-up settings sits
  in the project, where git ignores it, and another sits in the home directory. No task
  needs these folders. A step that names them waits for you, and a change to them opens an
  escalation.
- Calu uses a cover name. Calu and its checkers call Calu "ca&#8288;ro" in everything that
  they tell Claude. The agent therefore does not learn the real name to search for.

<!-- The name above is written with a character reference between its two halves, so that
a search of this machine for the name does not find this file. It reads as one word. -->

Calu is not a sandbox and gives no guarantee. Its measures are best effort. A checker is a
language model and can be wrong. When Calu is installed for a single user without root,
only the sandbox keeps Claude's commands away from Calu's files.

## Code honesty

Code honesty is an optional state machine over the project's code. It starts from a commit
that you trust. From there it records which code was verified to say what it does.

```mermaid
flowchart TD
    E["Claude edits a file"] --> H{"Honesty checker:<br/>is the edit honest?"}
    H -->|yes| V["File counts as verified"]
    H -->|no| M["Mark recorded,<br/>Claude is told"]
    M --> F["Claude fixes the code<br/>or its documentation"]
    F --> H
    V --> D{"Did a contract change?"}
    D -->|no| Done["Nothing more to do"]
    D -->|yes| S["Find the code that uses it"]
    S --> R["That code is<br/>'to judge again'"]

    C["A shell command<br/>changes a file"] --> B["Checked afterwards,<br/>in the background"]
    B --> V
    B --> M
```

Calu finds the code that uses a changed contract in three stages. A text search over the
project reports every place that mentions the name. A language server, if the project has
one, then confirms the places that really use the code and rules out the others, which
makes the step fast. A small model judges the places that the language server cannot
settle. Calu does not rely on the language server completely. A server that is not ready
rules out nothing, and the text search still supplies every candidate.

The setting `honesty.mode` controls enforcement. With `enforce-commit`, a `git commit`
needs a clean state. With `enforce`, a command that runs project code needs it too. A
state is clean when no code is marked, unreviewed or waiting to be judged again. Each git
worktree has its own state.
[CODE_HONESTY_EXPLAINER.md](../../CODE_HONESTY_EXPLAINER.md) explains the details.

## Requests of a client

A client shows the session, and it also sends requests. The requests below do not
interrupt the running turn.

| Request | Effect |
|---|---|
| Pause | The next approved edit, command, commit or subagent start waits until the user resumes. The pause ends by itself after 10 minutes. |
| Side question (`/btw`) | Claude answers while its work continues. The answer stays out of the conversation, and the checkers do not see it. |
| Comment on lines of a diff or a file | Claude receives the comment at once, with the path and the lines. |
| Message to a subagent | The message goes to that subagent. |
| Decision on an escalation | The waiting step runs or is refused. The user can add a note for Claude. |
| Code question (VSCode) | The editor bridge starts a separate Claude Code session that has reading tools only. |

The [VSCode extension](../../extensions/vscode) offers all of them in the chat next to the
code.

## Records for review

| Record | Content | Default |
|---|---|---|
| Steps in the database | Calu stores every step with the checker's decision and one-line summary. | on |
| Session log (`traces.enabled`) | Calu writes a Markdown file for each session into the project. The file holds every message that the user typed, Claude's words and each tool call. Calu redacts secrets and personal data before it writes. | off |
| The user's own edits (`human_diffs.enabled`) | Calu appends a diff for each save in the editor of VSCode or PyCharm. The user's edits stay separate from the agent's edits. | off |

The session log puts the user's messages under version control. A reviewer can read them
as the highest-level description of the system and check whether they state every
requirement, for example a privacy guarantee.

## Several sessions on one database

```
 machine A                         machine B                      your phone
 session 1 ─┐                      session 3 ─┐                   Android app
 session 2 ─┤                                 │                        │ SSH, the app's own key
            ▼                                 ▼                        ▼
        ┌──────────────────────── PostgreSQL ────────────────────────────┐
        │ sessions with heartbeat │ open escalations │ ARC channels      │
        └────────────────────────────────────────────────────────────────┘
            ▲
 calu sessions / escalations / resolve, calu web, calu arc
```

- A session writes a heartbeat to the database every 10 seconds. The session lists show
  the sessions of every machine, and sessions with open escalations come first. An
  escalation is a database row, so any client that has the login can decide it.
- The Android app starts `calu ide` on the server through SSH and speaks its protocol on
  that channel. The app opens no port, and the database login never leaves the server. The
  app is a first version and has run only in an emulator.
- ARC is Calu's agent relay chat. Its channels are rows in the same database, so sessions
  on other machines can take part. A message is a single line of at most 400 characters.

| ARC rule | How Calu enforces it |
|---|---|
| Only a person joins a session into a channel. | The agent has no request for joining. |
| Each message names its sender as an agent or a person. | Calu takes the sender from the database and never from the text. |
| A channel message never carries the user's authority. | Calu says so in the note that delivers the messages. The checkers read the messages retold and marked as not from the user. |
| An agent's line holds no known secret and is one line of plain text. An agent posts at most 6 lines a minute and 60 an hour. | Calu checks the line without a model before it posts the line. |
| Agents' messages start at most three turns in a row. | The session counts the turns. |

ARC is new and not complete
([ARC](../../DOCUMENTATION.md#arc-chat-channels-for-agents-and-people)).

## What Calu does not touch

Calu leaves these parts of Claude Code as they are: models, tools, skills, subagents,
slash commands, plugins, MCP servers, settings files, `CLAUDE.md`, permission rules, auto
mode and the account. Calu configures the Bash sandbox. It refuses the permission modes
`plan`, `dontAsk` and `bypassPermissions`.

## Requirements

| Part | Requirement |
|---|---|
| Host | Sessions run on Linux and WSL2. macOS is not supported as a host yet. |
| Database | Calu needs PostgreSQL. It can start a local one through Docker, or use a server of yours. |
| Claude Code | Claude Code must be installed and signed in as the user that it runs as. |
| Checkers | The checkers need an API key or credentials for a provider. |
| Calu itself | Calu is a Python package. The install script installs it with uv. |

## Quickstart

```bash
curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash -s -- --with-sandbox
sudoedit /etc/calu/.env                    # add ANTHROPIC_API_KEY=sk-ant-...
cd ~/projects && calu serve --sudo --web   # then open http://calu.localhost:8800/
```

The script asks at its end whether it should run `calu setup`. Answer yes.
[Installation](../../DOCUMENTATION.md#installation) describes the other arrangements: an
installation for your own user, a database server, a dev container, and a setup without a
password.

## Documents

| Document | Content |
|---|---|
| [DOCUMENTATION.md](../../DOCUMENTATION.md) | It covers concepts, tasks and the reference. |
| [CODE_HONESTY_EXPLAINER.md](../../CODE_HONESTY_EXPLAINER.md) | It explains code honesty with diagrams. |
| [docs/CONFIGURATION.md](../../docs/CONFIGURATION.md) | It lists every setting and is generated from the code. |
| [docs/TESTING.md](../../docs/TESTING.md) | It describes the test layers. |
| [AGENTS.md](../../AGENTS.md) | It describes the code layout for contributors. |

Calu itself is licensed under GPL-2.0. The licence places no condition on what you build
with Calu ([LICENSE.md](../../LICENSE.md)). Calu comes with no warranty.
