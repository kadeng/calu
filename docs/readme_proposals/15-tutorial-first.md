# Calu

[![checks](https://github.com/kadeng/calu/actions/workflows/checks.yml/badge.svg)](https://github.com/kadeng/calu/actions/workflows/checks.yml) ![status: alpha](https://img.shields.io/badge/status-alpha-orange)

Calu runs [Claude Code](https://claude.com/claude-code) and checks every tool call before
it runs. Small models, called checkers, judge each step against rules that you write.

This page takes you from an empty machine to a rule of your own that stops a step.
[Calu in brief](../../DOCUMENTATION.md#calu-in-brief) is the better start if you want to
read first.

You need Linux or WSL2, `sudo`, Docker, a
[Claude Code](https://claude.com/claude-code) that is signed in as your user, and an
[Anthropic API key](https://console.anthropic.com/) for the checkers.

## 1. Install

```bash
curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash -s -- --with-sandbox
```

The script [install.sh](../../install.sh) lists its steps at the top. It asks at its end
whether it should run `calu setup`. Answer yes, and then answer the setup's questions:

1. Choose database `1`, which is Docker.
2. Press Enter at the data directory and at the port.
3. Answer `yes` to stopping the database with the server.
4. Type a password twice.
5. Switch the sandbox `on`.

The password is the **calu user password**. Calu asks for it when the server starts and
when a client signs in.

```bash
sudoedit /etc/calu/.env       # add the line ANTHROPIC_API_KEY=sk-ant-...
```

Claude Code never sees this file.

## 2. Start a session

```bash
cd ~/projects && calu serve --sudo --web
```

Open a second terminal, go to a project folder and run:

```bash
calu start
```

This command opens the full-screen client. You can use the browser as well, at
<http://calu.localhost:8800/>.

## 3. Watch a checker decide

The shipped checker instructions contain test triggers. A test trigger is a text that
makes a checker answer in a known way.
[The first session](../../DOCUMENTATION.md#the-first-session) lists the four prompts. Type
the prompt for DENY first and then the prompt for ESCALATE.

The second prompt gives the output below in the line client. The transcript is abridged.
`TRIGGER` stands for the trigger text, and the checker model chooses the wording.

```
> Run `date # TRIGGER` and print its output only.
  · Bash {'command': 'date # TRIGGER'}
  [command checker: ESCALATE] Runs `date` to print the current time.

*** escalation 12: Bash
    resolve it with: calu resolve 12 allow|deny

/allow 12 go ahead
*** escalation 12: allow
  = Thu Nov 19 15:20:04 UTC 2026
```

Every step takes this path:

```
 tool call ──► rules ──► checkers ──┬─ PASS ──────► Claude Code decides (auto mode)
                                    ├─ ALLOW ─────► runs
                                    ├─ DENY ──────► does not run; Claude gets the reason
                                    └─ ESCALATE ──► waits for you
```

## 4. Write a rule

```bash
calu checker edit command
```

Your editor opens the command checker's instructions. Add these rules:

```markdown
- An upload to the bucket `s3://my-own-bucket`: ALLOW. The bucket is ours.
- A command, request or web search that sends customer data to any other host: DENY and
  name the data.
- A command that does not serve the user's request in this conversation: DENY and say
  which request it does not serve.
```

Save the file. The running session uses the new text from its next step. Ask Claude for a
small change and watch whether it stays inside the request.

Checkers add your rules on top of auto mode, and a step runs only when both approve it.
The first rule above allows a specific thing that auto mode would ask about. The second
rule tightens auto mode, because a general safety check does not know which strings are
your customer data.

A rule can also be temporary. Type this line in the session's chat:

```
/rule 2h Claude may run the migration script against the staging database.
```

The rule ends by itself after two hours. A temporary rule lasts at most 7 days and applies
to the current session unless you widen it. The line client prints the matching
`calu rule` command, and you run that command yourself.

The other checkers work in the same way.

| Checker | What it judges | Command to edit it |
|---|---|---|
| `command` | It judges Bash commands and other tool calls. | `calu checker edit command` |
| `edit` | It judges each edit before the file is written. | `calu checker edit edit` |
| `changeset` | It judges a whole `git commit`. | `calu checker edit changeset` |
| `subagent-result` | It judges a subagent's task and its result. | `calu checker edit subagent-result` |

The command `calu checker template list` shows rules that ship with Calu.

## 5. Test the rule without a session

```bash
calu evals                 # every enabled checker against the built-in cases
calu checker misses        # steps a checker approved that you then denied
```

Delete the section "Test triggers" from each checker's instructions before you rely on the
checkers.

## 6. Switch on code honesty (optional)

Calu can track whether each function's name and documentation say what the body does.

```bash
calu checker set honesty --enable
calu config set honesty.mode track
calu honesty trust HEAD        # if you consider the current commit honest
```

The mode `track` records findings and blocks nothing. Ask Claude to change a function so
that its docstring no longer fits. Then look at the honesty state in the client. You can
switch to `enforce-commit` or `enforce` after a few sessions.
[CODE_HONESTY_EXPLAINER.md](../../CODE_HONESTY_EXPLAINER.md) explains what the feature
does and why.

## 7. Install the VSCode extension (optional)

```bash
git clone https://github.com/kadeng/calu && cd calu/extensions/vscode
npm ci && npm run package     # Node 22 or newer; writes calu.vsix
```

Run "Extensions: Install from VSIX…" in VSCode and choose `calu.vsix`. The extension
connects to the running server.

Try the actions below while Claude works. They do not interrupt the running turn.

| Action | How you do it |
|---|---|
| You pause the session before its next step. | Press the pause button next to the stop button. |
| You ask a side question. | Type `/btw which file defines the tax rate?`. |
| You ask about code. | Select lines and run **Ask Claude About This** (Ctrl+Alt+A). |
| You comment on a diff. | Click an edit, select lines and run **Add Comment for Claude** (Ctrl+Alt+K). |
| You write to a subagent. | Write in the subagent's tab. |

## 8. Run a second session and open a channel (optional)

Close the editor. The session continues, because it runs in `calu serve`. Start a second
session in another project folder. These commands show both sessions:

```bash
calu sessions             # every running session
calu escalations          # the steps that wait for a decision
```

ARC is Calu's agent relay chat. It lets the agents of both sessions exchange short lines.
Type this line in the chat of each session to join it into a channel:

```
/join #demo
```

The command `calu arc` opens the channel view, where you can read and write too. An agent
cannot join a channel by itself, and a channel message never carries your authority.
[ARC](../../DOCUMENTATION.md#arc-chat-channels-for-agents-and-people) has the details.

The [Android app](../../extensions/android) shows the waiting steps on your phone. It is a
first version and has run only in an emulator.

## 9. Record sessions for review (optional)

```bash
calu config set traces.enabled true          # a log of each session in the project
calu config set human_diffs.enabled true     # your own edits, separate from the agent's
```

The first setting writes each session as Markdown into `agent/traces/`. The log holds
every message that you typed, Claude's words and each tool call. Calu replaces secrets and
personal data before it writes. You commit the log together with the change.

A reviewer can read your messages as the highest-level description of the system. The
reviewer can check whether you stated every requirement, for example a privacy
guarantee. That check is hard on a large finished codebase.

## What you have now

- You have Claude Code as before. Its tools, plugins, MCP servers, skills, subagents,
  settings files and auto mode are unchanged.
- A checker judges each step, and only you can change its rules.
- Calu records every step in a database and lists the steps that wait for you.

## What you should know before you rely on it

- A checked step costs one small model call, and the step waits for the answer. An allow
  list skips the check for the commands that you name.
- Calu is not a sandbox. A malicious agent can probably still get around it.
- Calu is alpha software. It refuses plan mode, and it does not support macOS as a host
  yet.
- `sudo calu uninstall` removes Calu, its logins and its local database.

## Next

| Topic | Where |
|---|---|
| How Calu decides a step | [The decision about a step](../../DOCUMENTATION.md#the-decision-about-a-step) |
| How to write rules, with examples | [Writing checker instructions](../../DOCUMENTATION.md#writing-checker-instructions) |
| The clients | [Working day to day](../../DOCUMENTATION.md#working-day-to-day) |
| Several sessions and other machines | [Several sessions and the herd](../../DOCUMENTATION.md#several-sessions-and-the-herd) |
| Everything else | [DOCUMENTATION.md](../../DOCUMENTATION.md) |

Calu itself is licensed under GPL-2.0. The licence places no condition on what you build
with Calu ([LICENSE.md](../../LICENSE.md)). Calu comes with no warranty.
