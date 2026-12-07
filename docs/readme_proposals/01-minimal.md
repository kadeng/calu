# Calu

[![checks](https://github.com/kadeng/calu/actions/workflows/checks.yml/badge.svg)](https://github.com/kadeng/calu/actions/workflows/checks.yml) ![status: alpha](https://img.shields.io/badge/status-alpha-orange)

Calu runs [Claude Code](https://claude.com/claude-code) and checks every tool call before
it runs. Small models, called checkers, judge each command, edit, commit and subagent task
against rules that you write. Calu refuses a step that a checker rejects and tells Claude
the reason. A step that a checker escalates waits for your decision.

```
Claude Code ── tool call ──► your rules ──► checkers ──► runs / refused / waits for you
```

Calu starts the real `claude` program. Claude Code's tools, plugins, MCP servers, skills,
subagents, settings files and auto mode work as they do without Calu.

Checkers add your rules on top of auto mode, and a step runs only when both approve it. A
rule can tighten auto mode, or it can allow a specific thing that auto mode would ask
about. A rule can also be temporary. The chat command `/rule 2h <text>` adds a rule that
ends by itself after two hours.

Calu catches problems that a general safety check does not look for. It marks a function whose
name hides what the body does, even when the command that runs it looks harmless. It
quotes slop in a doc comment. It lets an upload to your own bucket run and stops a web
search that contains customer data. It corrects a small wrong turn at the step, before
later steps build on it.

Calu can also track [code honesty](../../CODE_HONESTY_EXPLAINER.md). It then records
whether each function's name and documentation say what the body does. It can refuse to
run or commit code that is not verified. This feature is off by default.

## Quickstart

Calu's sessions run on Linux and WSL2. You need `sudo`, Docker, a Claude Code that is
signed in as your user, and an Anthropic API key for the checkers.

```bash
curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash -s -- --with-sandbox
sudoedit /etc/calu/.env                    # add ANTHROPIC_API_KEY=sk-ant-...
cd ~/projects && calu serve --sudo --web   # then open http://calu.localhost:8800/
```

The script asks at its end whether it should run `calu setup`. Answer yes.
[Installation](../../DOCUMENTATION.md#installation) describes each step and the other ways
to install. `sudo calu uninstall` removes Calu again.

## While the agents work

The VSCode extension lets you take part without interrupting the running turn.
You can pause the session before its next step. You can ask a side question with `/btw`,
ask about selected code, comment on a line of a diff, and write to a single subagent.

## Reviewing a session

Calu can write each session as a log into the project, with every message that you typed.
You can commit that log with the change. Calu can also record your own edits separately
from the agent's edits. Both records are off by default.

A reviewer can read your messages as the highest-level description of the system. The
reviewer can check whether you stated every requirement, for example a privacy
guarantee. That check is hard on a large finished codebase.

## Several sessions

A session runs on a server and continues when no client is attached. The web interface
lists the sessions of every machine, and sessions that wait for you come first. The
Android app takes your decision on a waiting step when you are away from the screen.

ARC is Calu's agent relay chat. The agents of several sessions and you exchange short
lines there in channels. An agent cannot join a channel by itself. A person adds each
session.

## Clients

Calu has a [VSCode extension](../../extensions/vscode), a web interface and a terminal
client (`calu attach`). It also has a PyCharm plugin, which is still unstable, an adapter
for ACP editors, and a first version of an Android app. Clients attach to a running
session and detach from it.

## More

- [Documentation](../../DOCUMENTATION.md)
- [How a step is decided](../../DOCUMENTATION.md#the-decision-about-a-step)
- [Writing checker instructions](../../DOCUMENTATION.md#writing-checker-instructions)
- [Code honesty, explained](../../CODE_HONESTY_EXPLAINER.md)
- [Every setting](../../docs/CONFIGURATION.md)

Calu itself is licensed under GPL-2.0 ([LICENSE](../../LICENSE)). The licence places no
condition on the code you write with Calu. [LICENSE.md](../../LICENSE.md) explains what it
covers. Calu comes with no warranty.
