# Calu

[![checks](https://github.com/kadeng/calu/actions/workflows/checks.yml/badge.svg)](https://github.com/kadeng/calu/actions/workflows/checks.yml) ![status: alpha](https://img.shields.io/badge/status-alpha-orange)

Calu is a supervision layer for [Claude Code](https://claude.com/claude-code). Checker
agents judge every tool call against rules that you write, before the call runs.

| Property | Value |
|---|---|
| Agent | Calu runs the real `claude` program, headless. |
| Additions | Calu adds checker agents, escalations to a person, a record of every step, and optional code honesty. |
| Platform | Sessions run on Linux and WSL2. macOS is not supported as a host yet. |
| Requirements | Calu needs Docker or a PostgreSQL server, a signed-in Claude Code, and an API key for the checkers. |
| Status | Calu is alpha software. |
| Licence | Calu itself is under GPL-2.0. The licence places no condition on what you build with it. |

## What stays, and what Calu adds

| Claude Code keeps | Calu adds |
|---|---|
| Models, tools, skills, subagents and slash commands work as before. | A checker judges each tool call before it runs. |
| Plugins and MCP servers work as before. | Allow, deny and ask lists decide a step without a model call. |
| Claude Code reads `CLAUDE.md` and the settings files as before. | A step can wait for a person. Calu calls this an escalation. |
| Permission rules and auto mode work as before. | Calu records every step in a database that Claude cannot write. |
| Claude Code's Bash sandbox stays in use. | Clients in the IDE, the browser, the terminal and on the phone attach to a session and detach from it. |

## The checkers

| Checker | What it judges | Default |
|---|---|---|
| `command` | It judges each Bash command and each tool call that no other checker covers. | on |
| `edit` | It judges each edit before the file is written. | on |
| `changeset` | It judges a whole `git commit`. It asks whether the change is complete and in scope, whether a test was weakened, and whether the message fits. | on |
| `subagent-result` | It judges the task that Claude gives a subagent, and the result that the subagent hands back. | on |
| `honesty` | It judges whether names and documentation still say what the code does. | off |

A checker is a small model. Claude Haiku is the default. The checker gets your
instructions and one step. It can read the project, and it cannot write or run anything.

## The four answers

| Answer | Effect |
|---|---|
| PASS | The checker has no objection. Claude Code then decides as it would without Calu, which by default means auto mode. |
| ALLOW | The step runs, whatever auto mode would say. |
| DENY | The step does not run, and Claude gets the reason. |
| ESCALATE | The step waits for your decision. |

When several checkers judge a step, the most restrictive answer wins. When an error occurs
on the way to a decision, the step waits for a person. A checker can add a comment for
Claude to a step that it lets through.

## Checkers and auto mode

| Topic | Detail |
|---|---|
| Order | Checkers add your rules on top of auto mode. A step runs only when auto mode's classifier and the checkers both approve it. |
| Tightening | A rule can escalate or deny a step that auto mode would let through. |
| Allowing | A rule can allow a specific thing that auto mode would ask about. |
| Temporary rules | The chat command `/rule 2h <text>` adds a rule that ends by itself. A temporary rule lasts at most 7 days and applies to the current session unless you widen it. |

## What Calu catches

| Problem | Why other safeguards struggle | What Calu does |
|---|---|---|
| A function deep in the call chain does something that its name hides. The command that runs it looks harmless. | An approver sees only the command. A person or a model would have to read every function on the path. | Code honesty marks the function at the edit. With enforcement on, Calu refuses to run project code while the mark is open. |
| The agent writes mannered or padded doc comments. | A linter checks patterns and does not check wording. A style rule in `CLAUDE.md` can get lost over a long session. | The edit checker reads your style rule with every edit and quotes the sentence. |
| An upload to your own S3 bucket is safe. A web search that contains customer data is not. | A general safety classifier does not know which bucket is yours or which strings are customer data. | Your rule allows the bucket by name and denies customer data in any outgoing request. |
| The agent takes a small wrong turn, and later steps build on it. | You notice it late, when the correction means rework. Watching each step costs your whole attention. | A checker comments on the step or denies it when it happens. You spend your time on reading the code and steering the sessions. |

## While the agents work

| What you do | What happens |
|---|---|
| You press **Pause** in the VSCode chat or the web chat. | Calu interrupts nothing. The next approved step waits until you resume. The pause ends by itself after 10 minutes. |
| You type `/btw` and a question in any client. | Claude answers while its work continues. The question and the answer stay out of the conversation. |
| You select lines in VSCode and run **Ask Claude About This** (Ctrl+Alt+A). | A thread opens at those lines. A separate Claude Code session answers there, and that session can only read. |
| You select lines of a diff or a file in VSCode and run **Add Comment for Claude** (Ctrl+Alt+K). | Claude receives the comment at once. |
| You write in a subagent's tab. | The message goes to that subagent. |
| You click **Allow** or **Deny** on a waiting step. You can add a note. | Claude gets your decision and the note. |

## Reviewing a session

| Feature | Detail |
|---|---|
| Session log | Calu can write each session as Markdown into the project. The log holds every message that you typed, Claude's words and each tool call with the checker's decision. Calu replaces secrets and personal data before it writes. This is off by default (`traces.enabled`). |
| Your own edits | Calu can record your saves in VSCode and PyCharm as diffs, separately from the agent's edits. This is off by default (`human_diffs.enabled`). |
| Review of your messages | A reviewer can read your messages as the highest-level description of the system. The reviewer can check whether you stated every requirement, for example a privacy guarantee. That check is hard on a large finished codebase. |

## Several sessions

| Feature | Detail |
|---|---|
| Headless sessions | A session runs in `calu serve` and continues when no client is attached. |
| Session list | `calu sessions`, `calu escalations` and the web interface list the sessions of every machine that uses the database. Sessions that wait for you come first. |
| Decisions from anywhere | You decide a waiting step in any client, on the command line with `calu resolve`, or in the Android app. |
| ARC | ARC is Calu's agent relay chat. The agents of several sessions and you exchange short lines in channels that are stored in Calu's database. |
| Joining a channel | An agent cannot join a channel by itself. A person adds each session. |
| Authority in a channel | A channel message never carries your authority. You authorize a step in the session's own chat. |
| Posting to a channel | Calu checks an agent's line before it posts it. The line must be one line of plain text, must hold no known secret, and must stay within a rate limit. |

## What it costs

| Cost | Detail |
|---|---|
| Money | Calu makes one checker model call for every step that no allow rule covers. The checkers use their own API key. |
| Time | Each such step waits for the checker's answer. |
| Setup | Calu needs a database, a password and a server process (`calu serve`). |
| Interface | You work in Calu's clients and not in Claude Code's terminal UI. |
| Modes | Calu refuses the permission modes `plan`, `dontAsk` and `bypassPermissions`. |

## Code honesty

Code is honest when its name and its documentation say what it does. Calu can track this.
The feature is off by default, and the setting `honesty.mode` controls it.

| `honesty.mode` | Effect |
|---|---|
| `off` | Calu tracks nothing. |
| `track` | Calu records and shows findings. It blocks nothing. |
| `enforce-commit` | A `git commit` runs only when no finding is open. |
| `enforce` | A command that runs project code also needs a state without open findings. |

[CODE_HONESTY_EXPLAINER.md](../../CODE_HONESTY_EXPLAINER.md) explains it with examples and
diagrams.

## Quickstart

```bash
curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash -s -- --with-sandbox
sudoedit /etc/calu/.env                    # add ANTHROPIC_API_KEY=sk-ant-...
cd ~/projects && calu serve --sudo --web   # then open http://calu.localhost:8800/
```

The script asks at its end whether it should run `calu setup`. Answer yes.
[Installation](../../DOCUMENTATION.md#installation) describes each step.

## Clients

| Client | State |
|---|---|
| [VSCode extension](../../extensions/vscode) | It is a first version. You install it from a `.vsix` file. |
| Web interface (`calu web`) | It has the chat, the settings and the sessions of all machines. |
| Terminal (`calu attach`) | It has a full-screen client and a line client for pipes. |
| [PyCharm plugin](../../extensions/jetbrains) | It is still unstable. |
| ACP editors (`calu acp`) | The adapter is experimental. |
| [Android app](../../extensions/android) | It is a first version and has run only in an emulator. |

## Documents

| Document | Content |
|---|---|
| [DOCUMENTATION.md](../../DOCUMENTATION.md) | It covers concepts, tasks and the reference. |
| [CODE_HONESTY_EXPLAINER.md](../../CODE_HONESTY_EXPLAINER.md) | It explains code honesty with examples and diagrams. |
| [docs/CONFIGURATION.md](../../docs/CONFIGURATION.md) | It lists every setting. |
| [LICENSE.md](../../LICENSE.md) | It says what the licence covers. |

Calu comes with no warranty. A checker is a language model that reads a step, and it can
be wrong.
