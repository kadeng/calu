# Calu

[![checks](https://github.com/kadeng/calu/actions/workflows/checks.yml/badge.svg)](https://github.com/kadeng/calu/actions/workflows/checks.yml) ![status: alpha](https://img.shields.io/badge/status-alpha-orange)

Calu runs [Claude Code](https://claude.com/claude-code) and checks every tool call before
it runs. Small models, called checkers, judge each step against rules that you write.

<p align="center">
<img src="../../docs/assets/calu_vscode_screen.jpg" width="90%" alt="Calu in VSCode">
</p>

[Quickstart](#quickstart) · [Documentation](../../DOCUMENTATION.md) ·
[Code honesty](../../CODE_HONESTY_EXPLAINER.md)

## A checker comments on an edit

<img src="../../docs/assets/calu_slop_correction.jpg" width="100%" alt="The edit checker passes an edit with a remark about a mannered docstring sentence">

The edit checker let this edit pass and added a remark about a mannered docstring
sentence. Claude receives the remark and rewrites the sentence. The project wrote the rule
about prose itself. The link "Edit instructions" opens that rule.

The same mechanism covers other rules of yours. A rule can let an upload to your own S3
bucket run and stop a web search that contains customer data. A rule can deny an edit that
goes beyond your request. Claude then corrects the small wrong turn at once, and later
steps do not build on it.

## A step waits for you

<img src="../../docs/assets/vscode-approval.png" width="90%" alt="An approval card in VSCode: a command that appends to the shell profile">

The card shows the command, the agent that asked for it, and the reason why it waits. In
this picture the checkers had no objection, and Claude Code's own approval asked for a
confirmation. You answer with Allow or Deny, and you can add a note for Claude.

The picture also shows how checkers and auto mode work together. Checkers add your rules
on top of auto mode, and a step runs only when both approve it. A rule can tighten auto
mode, or it can allow a specific thing that auto mode would ask about. A rule can also be
temporary. The chat command `/rule 2h <text>` adds a rule that ends by itself after two
hours.

## Calu checks subagents too

<img src="../../docs/assets/vscode-subagents.png" width="90%" alt="Ten subagents in VSCode; a deploy command of one waits, nine steps are held">

Each subagent has a tab. A `deploy` command of a subagent waits for a decision here. While
it waits, Calu approves no other checked step of the session, so nine steps are held.

## You can pause and ask

<p align="center">
<img src="../../docs/assets/calu_pause_side_question.jpg" width="600" alt="A side question while the main agent is paused">
</p>

The pause button interrupts nothing. The next approved step waits until you resume, and
the pause ends by itself after 10 minutes. You can ask a side question with `/btw` at any
time. The question does not become part of the main conversation.

The editor has two more commands for selected lines.

- **Ask Claude About This** (Ctrl+Alt+A) opens a thread at those lines. A separate Claude
  Code session answers there, and that session can only read.
- **Add Comment for Claude** (Ctrl+Alt+K) sends a comment on lines of a diff or a file to
  Claude at once.

## You edit rules and settings in the chat

<p align="center">
<img src="../../docs/assets/vscode-settings.png" width="70%" alt="The settings dialog of the VSCode extension">
</p>

A checker's instructions are plain text. The session uses a changed text from its next
step. Claude cannot change the text, because Calu stores it in a database that Claude has
no login for.

## Code honesty

<p align="center">
<img src="../../docs/assets/calu_honesty.jpg" width="420" alt="The honesty menu in VSCode: off, track, enforce">
</p>

Code honesty is optional. Calu tracks whether each function's name and documentation say
what the body does.

An approval of a command does not show what the code behind the command does. A harmless
command such as `python tools/report.py` can run a helper three calls down that uploads
data, and the helper's name does not say so. Calu marks that helper at the edit.

In the mode "Enforce", project code runs and commits go through only when no code is
marked or unreviewed.
[CODE_HONESTY_EXPLAINER.md](../../CODE_HONESTY_EXPLAINER.md) explains how it works.

## The same session in other clients

<table>
<tr>
<td width="50%"><img src="../../docs/assets/web-live-subagents.png" alt="The web live view"><br><sub>The web interface shows the live view, the sessions of every machine and the settings.</sub></td>
<td width="50%"><img src="../../docs/assets/pycharm-approval.png" alt="The PyCharm plugin"><br><sub>The PyCharm plugin is still unstable.</sub></td>
</tr>
</table>

A session runs on a server, so it continues when you close the IDE. The VSCode extension,
the browser and the terminal client (`calu attach`) attach to a session and detach from
it. A session accepts several clients at once.

The web interface lists the sessions of every machine, and sessions that wait for you
come first. The [Android app](../../extensions/android) shows the waiting steps and takes
your decision when you are away from the screen.

The agents of several sessions can exchange short lines in ARC, Calu's agent relay chat.
ARC has a panel in VSCode and a tab in the web interface. An agent cannot join a channel
by itself. A person adds each session.

## Facts that the pictures leave out

- Calu starts the real `claude` program. Claude Code's tools, plugins, MCP servers,
  skills, subagents, settings files and auto mode work as before.
- Every step takes this path:

  ```
  tool call ──► rules ──► checkers ──┬─ PASS ──────► Claude Code decides (auto mode)
                                     ├─ ALLOW ─────► runs
                                     ├─ DENY ──────► does not run; Claude gets the reason
                                     └─ ESCALATE ──► waits for you
  ```

- Calu can write each session as a log into the project, with every message that you
  typed. It can also record your own edits separately from the agent's edits. Both records
  are off by default. A reviewer can then check your messages for missing requirements,
  for example a privacy guarantee.
- Calu makes one small model call for every step that no allow rule covers. The checkers
  use their own API key.
- Calu is not a sandbox. It is alpha software, and its sessions run on Linux and WSL2.

## Quickstart

You need `sudo`, Docker, a Claude Code that is signed in as your user, and an Anthropic
API key for the checkers.

```bash
curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash -s -- --with-sandbox
sudoedit /etc/calu/.env                    # add ANTHROPIC_API_KEY=sk-ant-...
cd ~/projects && calu serve --sudo --web   # then open http://calu.localhost:8800/
```

The script asks at its end whether it should run `calu setup`. Answer yes.
[Installation](../../DOCUMENTATION.md#installation) describes each step. You build the
VSCode extension from [extensions/vscode](../../extensions/vscode) and install it from a
`.vsix` file.

Calu itself is licensed under GPL-2.0. The licence places no condition on what you build
with Calu ([LICENSE.md](../../LICENSE.md)). Calu comes with no warranty.
