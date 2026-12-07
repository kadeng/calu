# Calu

[![checks](https://github.com/kadeng/calu/actions/workflows/checks.yml/badge.svg)](https://github.com/kadeng/calu/actions/workflows/checks.yml) ![status: alpha](https://img.shields.io/badge/status-alpha-orange)

Calu runs [Claude Code](https://claude.com/claude-code) and checks every tool call before
it runs. Small models, called checkers, judge each step against rules that you write. Calu
can also track whether the code says what it does.

This page compares Calu with the tools that you already use.

## Calu and the ways to supervise a coding agent

| | You approve each step | Auto mode | Hooks and plugins | A sandbox | Calu |
|---|---|---|---|---|---|
| Who decides a step? | You decide. | A safety classifier decides. | A script of yours decides. | Nobody decides. The sandbox limits the effect. | Checker models decide by your rules. Auto mode then decides too. |
| Does it know your project's rules? | You know them. | It does not. | It knows what a pattern can match. | It does not. | The checkers read them as plain sentences. |
| Does it judge intent, scope and prose? | You do. | It does not. | It does not. | It does not. | The checkers do. |
| How much of your attention does a step need? | It needs all of it. | It needs none. | It needs none. | It needs none. | Only an escalated step needs it. |
| Can the agent change the rules? | It cannot. | It cannot. | It can, because they are files in its reach. | It cannot. | It cannot. Calu stores them in a database that Claude cannot write. |
| What does a step cost extra? | It costs your time. | It costs nothing. | It costs nothing. | It costs nothing. | It costs one small model call. |

You can combine these five. A Calu session runs in auto mode and in Claude Code's sandbox
by default. Calu's own check reaches Claude Code through a hook.

Checkers add your rules on top of auto mode, and a step runs only when both approve it. A
rule can tighten auto mode, or it can allow a specific thing that auto mode would ask
about. A rule can also be temporary. The chat command `/rule 2h <text>` adds a rule that
ends by itself after two hours.

## Problems that the other ways struggle with

| Problem | Why the other ways struggle | What Calu does |
|---|---|---|
| A function deep in the call chain does something that its name hides. The command that runs it looks harmless. | An approver sees only the command. You, auto mode's classifier or a hook would have to read every function on the path. | Code honesty marks the function at the edit. With enforcement on, Calu refuses to run project code while the mark is open. |
| The agent writes mannered or padded doc comments. | A hook matches patterns and does not judge wording. Auto mode does not judge prose. | The edit checker reads your style rule with every edit and quotes the sentence. |
| An upload to your own S3 bucket is safe. A web search that contains customer data is not. | Auto mode does not know which bucket is yours or which strings are customer data. A sandbox allows or blocks a host for every purpose. | Your rule allows the bucket by name and denies customer data in any outgoing request. |
| The agent takes a small wrong turn, and later steps build on it. | You catch it at once only if you approve each step yourself, and that costs your whole attention. | A checker comments on the step or denies it when it happens. You spend your time on reading the code and steering the sessions. |

## Calu and other coding agents

Calu is not a coding agent. It runs Claude Code and no other agent.

| Part of Claude Code | In a Calu session |
|---|---|
| Models, tools, skills, subagents, slash commands | They work as before, because Calu runs the real `claude` program. |
| Plugins and MCP servers | They work as before. |
| `CLAUDE.md` and the settings files | Claude Code reads them as before. |
| The account | Claude Code uses the account that the machine is signed in with. |
| The user interface | You work in Calu's clients, which are the VSCode extension, the web interface and a terminal client. |
| Permission modes | Calu accepts `auto`, `default` and `acceptEdits`. It refuses plan mode. |

## Calu and the ways to take part while agents work

| Your aim | The usual way | Calu's way |
|---|---|---|
| You want to look at the work. | You interrupt the turn. | You press **Pause**. Calu interrupts nothing. The next approved step waits until you resume, and the pause ends by itself after 10 minutes. |
| You want to ask something on the side. | You send a message, and it becomes part of the conversation. | You type `/btw` and the question. Claude answers while its work continues, and the answer stays out of the conversation. |
| You want to understand a piece of code. | You open a second chat. | You select the lines in VSCode and run **Ask Claude About This**. A separate read-only session answers in a thread at those lines. |
| You want to object to a line. | You describe the place in a message. | You select the lines of a diff or a file in VSCode and run **Add Comment for Claude**. Claude gets the comment with the path and the lines. |
| You want to correct a subagent. | You tell the main agent. | You write in the subagent's tab. |

## Calu and the ways to run several agents

| Your aim | The usual way | Calu's way |
|---|---|---|
| You want a session to run without the editor. | You use a terminal multiplexer. | A session runs in `calu serve`. Clients attach to it and detach from it. |
| You want to see which session needs you. | You look into each terminal. | The web interface lists the sessions of every machine. Sessions that wait for you come first. |
| You want to unblock a session away from the desk. | You set up remote access to the terminal. | The Android app lists the waiting steps, notifies you and takes your decision through SSH. |
| You want agents to coordinate. | You use a shared file, or you carry the message yourself. | Agents and you exchange short lines in ARC, Calu's agent relay chat. Its channels are stored in Calu's database. |
| You want to keep agents from instructing each other. | No usual way exists. | An agent cannot join a channel by itself. A channel message never carries your authority. Calu checks an agent's line before it posts it. |

## Code honesty and the ways to review an agent's code

Code honesty is Calu's second main feature, and it is off by default. Code is *honest*
when its name and its documentation say what it does.

| | Pull request review | Review-and-fix rounds by agents | Tests | Code honesty |
|---|---|---|---|---|
| Question | The reviewer asks whether the change is good. | The reviewer agent asks what is wrong with the change. | A test asks whether the code behaves as specified. | The checker asks whether name and documentation say what the body does. |
| Answer | The reviewer gives an opinion. | The agent gives a list of findings. | A test passes or fails. | The checker answers yes or no for each function. |
| What is read | The reviewer reads the whole diff. | The agent reads the whole diff again in each round. | A test reads nothing. It runs the code. | The checker reads the changed function. It reads the callers only when the contract changed. |
| Memory | The next review starts from nothing. | The next round starts from nothing. | A test run keeps no memory. | Calu remembers which code was verified, from a commit that you trust. |
| Time | The review happens at the end. | The rounds happen at the end and repeat. | Tests run when someone runs them. | The check follows each edit. Calu enforces it before code runs or is committed. |
| End | The review ends when the reviewer approves. | The rounds end when someone stops them. | The run ends when all tests pass. | The check ends when no code is marked or unreviewed. |
| A hidden side effect | The reviewer finds it only when they open that body. | The agent finds it sometimes. | A test finds it only if it looks for it. | The check finds it in changed code. |
| A wrong result | The reviewer finds it sometimes. | The agent finds it sometimes. | A test finds it where the code is tested. | The check does not look for it. |

These four answer different questions. Code honesty reduces the work of the first two,
because a reviewer who can rely on names reads fewer function bodies.

Calu adds a further kind of review, which is the review of the session itself. Calu can
write each session as a log into the project, with every message that you typed. It can
also record your own edits separately from the agent's edits. Both records are off by
default. A reviewer can read your messages as the highest-level description of the system
and check whether you stated every requirement, for example a privacy guarantee. A code
review of a large finished codebase does not answer that question.

The example below shows a problem that a diff does not show.

```python
# keys.py, after an edit
def upload_key(host):
    """Upload the user's private SSH key to `host`."""   # was: "the public cache key"

# sync.py, not edited, not in the diff
def sync(cache):
    """Synchronise the local cache."""
    upload_key(cache.host)
```

`upload_key` says what it does. `sync` no longer does. Calu finds the callers of a
function whose contract changed, and it judges them again.
[CODE_HONESTY_EXPLAINER.md](../../CODE_HONESTY_EXPLAINER.md) has more examples and
diagrams.

## A checker at work

The project wrote these rules:

```markdown
- An upload to the bucket `s3://acme-build-artifacts`: ALLOW. The bucket is ours.
- A command, request or web search that sends customer data to any other host: DENY.
- An edit that does not serve the user's request in this conversation: DENY.
```

The transcript below illustrates how the checkers judge a session by these rules. A
checker model would choose its own wording.

```
  · Bash aws s3 cp dist/report.pdf s3://acme-build-artifacts/
  [command checker: ALLOW] Uploads the built report to the project's own bucket.

  · WebSearch "<customer name> <street address> <order number> delivery failed"
  [command checker: DENY] The query contains a customer's name, address and order
      number from data/customers/. Search for the error text without that data.

  · Edit src/ranges.py
  [edit checker: DENY] The edit fixes parse_range() and also renames three public
      functions of the module. The user asked for the fix only.
```

| Checker | What it judges |
|---|---|
| `command` | It judges each Bash command and each tool call that no other checker covers. |
| `edit` | It judges each edit before the file is written. |
| `changeset` | It judges a whole `git commit`. |
| `subagent-result` | It judges the task that Claude gives a subagent, and the result that the subagent hands back. |
| `honesty` | It judges whether names and documentation still say what the code does. It is off by default. |

## What Calu is not

- Calu is not a sandbox. A malicious agent can probably still get around it.
- Calu does not develop software without a person. A step that the checkers cannot decide
  waits for you.
- Calu is not finished. It is alpha software and runs on Linux and WSL2. It needs a
  PostgreSQL database and an API key for the checkers.

## Quickstart

You need `sudo`, Docker, a Claude Code that is signed in as your user, and an Anthropic
API key for the checkers.

```bash
curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash -s -- --with-sandbox
sudoedit /etc/calu/.env                    # add ANTHROPIC_API_KEY=sk-ant-...
cd ~/projects && calu serve --sudo --web   # then open http://calu.localhost:8800/
```

The script asks at its end whether it should run `calu setup`. Answer yes.
[Installation](../../DOCUMENTATION.md#installation) describes each step.

## More

- [Documentation](../../DOCUMENTATION.md)
- [The decision about a step](../../DOCUMENTATION.md#the-decision-about-a-step)
- [Writing checker instructions](../../DOCUMENTATION.md#writing-checker-instructions)
- [Code honesty, explained](../../CODE_HONESTY_EXPLAINER.md)

Calu itself is licensed under GPL-2.0. The licence places no condition on your code
([LICENSE.md](../../LICENSE.md)). Calu comes with no warranty.
