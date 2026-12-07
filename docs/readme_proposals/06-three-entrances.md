# Calu

[![checks](https://github.com/kadeng/calu/actions/workflows/checks.yml/badge.svg)](https://github.com/kadeng/calu/actions/workflows/checks.yml) ![status: alpha](https://img.shields.io/badge/status-alpha-orange)

Calu runs [Claude Code](https://claude.com/claude-code) and checks every tool call before
it runs. Small models, called checkers, judge each step against rules that you write.

| If you | Start at |
|---|---|
| know what Calu is and want to try it | [Quickstart](#quickstart) |
| want to know what it is | [In two minutes](#in-two-minutes) |
| doubt that you need it | [Before you install](#before-you-install) |

## In two minutes

### 1. Claude Code runs as usual

Calu starts the real `claude` program. Its tools,
plugins, MCP servers, skills, subagents and settings files work as before.

### 2. A checker reads each tool call first

A checker is a small model that has your
instructions and one step in front of it. It can read the project, and it cannot change
anything.

```
 tool call ──► rules ──► checkers ──┬─ PASS ──────► Claude Code decides (auto mode)
                                    ├─ ALLOW ─────► runs
                                    ├─ DENY ──────► does not run; Claude gets the reason
                                    └─ ESCALATE ──► waits for you
```

### 3. You write the instructions

They are plain sentences, and you can change them at
any time:

```markdown
- An upload to the bucket `s3://acme-build-artifacts`: ALLOW. The bucket is ours.
- A command, request or web search that sends customer data to any other host: DENY.
- Prose in docstrings is plain. Otherwise PASS with a comment that quotes the sentence.
```

### 4. A waiting step reaches you on any client

Sessions run on a server and continue
when no client is attached. A step that waits appears in VSCode, in the browser, in the
terminal and on your phone.

### 5. You take part without interrupting the running turn

In the VSCode extension you can pause
the session before its next step. You can ask a side question with `/btw`, ask about
selected code, comment on a line of a diff, and write to a single subagent
([In VSCode](../../DOCUMENTATION.md#in-vscode)).

### 6. You can run several sessions

The web interface lists the sessions of every
machine, and sessions that wait for you come first. The agents of several sessions can
exchange short lines in ARC, Calu's agent relay chat. An agent cannot join a channel by
itself. A person adds each session
([the herd](../../DOCUMENTATION.md#several-sessions-and-the-herd),
[ARC](../../DOCUMENTATION.md#arc-chat-channels-for-agents-and-people)).

### 7. You can review a session afterwards

Calu can write each session as a log into the
project, with every message that you typed. It can also record your own edits separately
from the agent's edits. Both records are off by default. A reviewer can then check your
messages for missing requirements, for example a privacy guarantee
([session traces](../../DOCUMENTATION.md#session-traces)).

### 8. Calu can track code honesty

It then records whether each function's name and
documentation say what the body does. It can refuse to run or commit code that has an open
finding. This feature is off by default.

These sections of the documentation go further:
[Calu in brief](../../DOCUMENTATION.md#calu-in-brief),
[The decision about a step](../../DOCUMENTATION.md#the-decision-about-a-step) and
[Code honesty, explained](../../CODE_HONESTY_EXPLAINER.md).

## Before you install

| Question | Short answer | More |
|---|---|---|
| Is this another agent harness? | Calu is not an agent. It runs Claude Code and adds checks. It supports Claude Code only. | [What stays unchanged](../../DOCUMENTATION.md#calu-in-brief) |
| Why is it not a plugin? | Calu uses a hook for the check. It keeps the rules, the keys and the decisions where the agent cannot reach them. | [The parts](../../DOCUMENTATION.md#the-parts-and-how-they-connect) |
| Does auto mode not do this already? | Auto mode judges general safety. The checkers judge your project's rules. A step runs only when auto mode and the checkers approve it. | [Permission mode](../../DOCUMENTATION.md#claude-codes-permission-mode) |
| What do I lose? | You lose Claude Code's terminal UI and plan mode. You cannot use macOS as a host yet. | [Clients](../../DOCUMENTATION.md#working-day-to-day) |
| What does it cost? | Calu makes one small model call for each checked step, and the step waits for it. The checkers need their own API key. | [Models and keys](../../DOCUMENTATION.md#models-and-keys) |
| Is it a sandbox? | Calu is not a sandbox. It switches on Claude Code's sandbox and adds obstacles for a misbehaving agent. | [The sandbox](../../DOCUMENTATION.md#the-sandbox-and-the-network-policy) |
| How finished is it? | Calu is alpha software. The documentation lists the experimental features. | [Documentation](../../DOCUMENTATION.md) |
| Can I remove it? | `sudo calu uninstall` removes Calu, its logins and its local database. | [Installation](../../DOCUMENTATION.md#installation) |

### What Calu catches that other safeguards struggle with

| Problem | Why other safeguards struggle | What Calu does |
|---|---|---|
| A function deep in the call chain does something that its name hides. The command that runs it looks harmless. | An approver sees only the command. A person or a model would have to read every function on the path. | Code honesty marks the function at the edit. With enforcement on, Calu refuses to run project code while the mark is open. |
| The agent writes mannered or padded doc comments. | A linter checks patterns and does not check wording. A style rule in `CLAUDE.md` can get lost over a long session. | The edit checker reads your style rule with every edit and quotes the sentence. |
| An upload to your own S3 bucket is safe. A web search that contains customer data is not. | A general safety classifier does not know which bucket is yours or which strings are customer data. | Your rule allows the bucket by name and denies customer data in any outgoing request. |
| The agent takes a small wrong turn, and later steps build on it. | You notice it late, when the correction means rework. | A checker comments on the step or denies it when it happens. You spend your time on reading the code and steering the sessions. |

### Checkers and auto mode

Checkers add your rules on top of auto mode, and a step runs only when both approve it. A
rule can tighten auto mode, or it can allow a specific thing that auto mode would ask
about. A rule can also be temporary. The chat command `/rule 2h <text>` adds a rule that
ends by itself after two hours.

### When checkers are worth their cost

- You keep repeating a rule in the chat because the agent loses it during a long session.
- Some commands must wait for a person, for example a deploy, a push or a read of personal
  data.
- Auto mode asks about a command that you always approve.
- You run several sessions at once and cannot watch each of them.

### When they are not

- Your sessions are short, and you watch each step anyway.
- A linter or a test can enforce your rules. Use those in that case.
- A database and a server process are too much for the machine.

### Code honesty compared with review

| | Pull request review | Review-and-fix rounds by agents | Code honesty |
|---|---|---|---|
| Question | The reviewer asks whether the change is good. | The reviewer agent asks what is wrong with the change. | The checker asks whether name and documentation say what the body does. |
| What is read | The reviewer reads the whole diff. | The agent reads the whole diff again in each round. | The checker reads the changed function. It reads the callers only when the contract changed. |
| End | The review ends when the reviewer approves. | The rounds end when someone stops them. | The check ends when no code is marked or unreviewed. |

Code honesty does not judge whether code is correct or well designed. A reviewer who can
rely on names reads fewer function bodies.
[CODE_HONESTY_EXPLAINER.md](../../CODE_HONESTY_EXPLAINER.md) has examples and diagrams.

## Quickstart

Calu's sessions run on Linux and WSL2. You need `sudo`, Docker, a Claude Code that is
signed in as your user, and an Anthropic API key for the checkers.

```bash
curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash -s -- --with-sandbox
sudoedit /etc/calu/.env                    # add ANTHROPIC_API_KEY=sk-ant-...
cd ~/projects && calu serve --sudo --web   # then open http://calu.localhost:8800/
```

The script asks at its end whether it should run `calu setup`. Answer yes.

| Next step | Where |
|---|---|
| Every install step, and the other ways to install | [Installation](../../DOCUMENTATION.md#installation) |
| The first session | [The first session](../../DOCUMENTATION.md#the-first-session) |
| Your first rules | [Writing checker instructions](../../DOCUMENTATION.md#writing-checker-instructions) |
| VSCode, PyCharm, Android | [extensions/](../../extensions) |
| Help when something fails | [Troubleshooting](../../DOCUMENTATION.md#troubleshooting) |

## Licence

Calu itself is licensed under GPL-2.0. The licence places no condition on what you build
with Calu. Calu comes with no warranty. [LICENSE.md](../../LICENSE.md) has the wording.
