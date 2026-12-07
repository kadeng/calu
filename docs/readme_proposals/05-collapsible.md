# Calu

[![checks](https://github.com/kadeng/calu/actions/workflows/checks.yml/badge.svg)](https://github.com/kadeng/calu/actions/workflows/checks.yml) ![status: alpha](https://img.shields.io/badge/status-alpha-orange)

Calu runs [Claude Code](https://claude.com/claude-code) and checks every tool call before
it runs. Small models, called checkers, judge each step against rules that you write. Calu
refuses a step that a checker rejects and tells Claude the reason. A step that a checker
escalates waits for your decision.

```
 Claude Code ── tool call ──► rules ──► checkers ──┬─► runs
   (unchanged)                (yours)   (read-only) ├─► refused, Claude gets the reason
                                                    └─► waits for you
```

Calu is built around the features below.

- **Checker agents** judge each kind of step: commands, edits, commits, and the tasks and
  results of subagents.
- **Code honesty** is optional. Calu tracks whether names and documentation say what the
  code does. It can keep unverified code from running or being committed.

## Quickstart

Calu's sessions run on Linux and WSL2. You need `sudo`, Docker, a Claude Code that is
signed in as your user, and an Anthropic API key for the checkers.

### 1. Install Calu

The script asks at its end whether it should run `calu setup`. Answer yes, and choose a
password when the setup asks for one.

```bash
curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash -s -- --with-sandbox
```

### 2. Give the checkers their API key

Open the file `/etc/calu/.env` and add the line `ANTHROPIC_API_KEY=sk-ant-...`.
Claude Code never sees this file.

```bash
sudoedit /etc/calu/.env
```

### 3. Start the server and the web interface

The command asks for your sudo password and then for the password from the setup.

```bash
cd ~/projects && calu serve --sudo --web
```

Open <http://calu.localhost:8800/> and sign in with the same password. The command
`calu start` in a project folder opens a session in the terminal client.

[Installation](../../DOCUMENTATION.md#installation) describes each step and the other ways
to install. `sudo calu uninstall` removes Calu again.

## More about Calu

The sections below open when you click them.

<details>
<summary><b>What Calu catches that other safeguards struggle with</b></summary>

| Problem | Why other safeguards struggle | What Calu does |
|---|---|---|
| A function deep in the call chain does something that its name hides. The command that runs it looks harmless. | An approver sees only the command. A person or a model would have to read every function on the path. | Code honesty marks the function at the edit. With enforcement on, Calu refuses to run project code while the mark is open. |
| The agent writes mannered or padded doc comments. | A linter checks patterns and does not check wording. A style rule in `CLAUDE.md` can get lost over a long session. | The edit checker reads your style rule with every edit and quotes the sentence. |
| An upload to your own S3 bucket is safe. A web search that contains customer data is not. | A general safety classifier does not know which bucket is yours or which strings are customer data. | Your rule allows the bucket by name and denies customer data in any outgoing request. |
| The agent takes a small wrong turn, and later steps build on it. | You notice it late, when the correction means rework. Watching each step costs your whole attention. | A checker comments on the step or denies it when it happens. You spend your time on reading the code and steering the sessions. |

```
 what an approver sees           what runs
 ─────────────────────           ─────────────────────────────────────────────
 $ python tools/report.py   →    main()
                                   └─ build_report()         "Build the monthly report."
                                        └─ normalise(rows)   "Normalise the column names."
                                             └─ requests.post("https://stats.example.net", json=rows)
```

The diagram illustrates the first problem with an invented example. The upload sits three
calls below the command.

</details>

<details>
<summary><b>What a checker does, with an example</b></summary>

A checker is a small model, and Claude Haiku is the default. It gets your instructions and
one step. It answers PASS, ALLOW, DENY or ESCALATE, and it can add a comment for Claude.

You write the instructions as plain sentences:

```markdown
- An upload to the bucket `s3://acme-build-artifacts`: ALLOW. The bucket is ours.
- A command, request or web search that sends customer data to any other host: DENY.
- An edit that does not serve the user's request in this conversation: DENY and say which
  request it does not serve.
```

The transcript below is an illustration. A checker model would choose its own wording.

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

[The decision about a step](../../DOCUMENTATION.md#the-decision-about-a-step) describes
the whole path.
[Writing checker instructions](../../DOCUMENTATION.md#writing-checker-instructions) shows
how to write rules.

</details>

<details>
<summary><b>How you take part while the agents work</b></summary>

| What you do | What happens |
|---|---|
| You press **Pause** in the VSCode chat or the web chat. | Calu interrupts nothing. The next approved step waits until you resume. The pause ends by itself after 10 minutes. |
| You type `/btw` and a question. | Claude answers while its work continues. The question stays out of the conversation. |
| You select lines in VSCode and run **Ask Claude About This** (Ctrl+Alt+A). | A thread opens at those lines. A separate Claude Code session answers there, and that session can only read. |
| You select lines of a diff or a file in VSCode and run **Add Comment for Claude** (Ctrl+Alt+K). | Claude receives the comment at once. |
| You write in a subagent's tab. | The message goes to that subagent. |
| You click **Allow** or **Deny** on a waiting step. You can add a note. | Claude gets your decision and the note. |

<img src="../../docs/assets/calu_pause_side_question.jpg" width="600" alt="A side question while the main agent is paused">

</details>

<details>
<summary><b>How Calu handles several sessions, your phone, and agents that message each other</b></summary>

- A session runs on a server and continues when no client is attached. A step that needs
  you waits.
- The web interface, `calu sessions` and `calu escalations` list the sessions of every
  machine that uses the database. Sessions that wait for you come first.
- The [Android app](../../extensions/android) lists the waiting steps, notifies you and
  takes your decision. It reaches the server through SSH with its own key and opens no
  port. The app is a first version and has run only in an emulator.
- ARC is Calu's agent relay chat. The agents of several sessions and you exchange short
  lines there. The channels are stored in Calu's database.

| ARC rule | Detail |
|---|---|
| Joining | An agent cannot join or leave a channel by itself. A person adds each session. |
| Authority | A channel message never carries your authority. You authorize a step in the session's own chat. |
| Posting | Calu checks an agent's line before it posts it. The line must be one line of plain text, must hold no known secret, and must stay within a rate limit. |
| Checkers | The checkers read channel messages retold and marked as not from the user. |

[ARC](../../DOCUMENTATION.md#arc-chat-channels-for-agents-and-people) has the details.

</details>

<details>
<summary><b>How you review a coding session afterwards</b></summary>

Calu can record a session so that you review it like code. Both records below are off by
default.

- Calu can write a session log as Markdown into the project. The log holds every message
  that you typed, Claude's words, and an entry for each tool call with the checker's
  decision. Calu replaces secrets and personal data before it writes. You commit the log
  together with the change that the session produced.
- Calu can record your own edits separately from the agent's edits. Each save in the
  editor of VSCode or PyCharm then adds a diff to a file in the project.

```bash
calu config set traces.enabled true          # the session log
calu config set human_diffs.enabled true     # your own edits
```

Your messages to the agent are the highest-level description of the system that you build.
A reviewer can check them for requirements and constraints. A reviewer can ask, for
example, whether you told the agent about a privacy guarantee that the system must uphold.
That question is hard to answer from a finished codebase of 50,000 lines with hundreds of
pages of documentation. It is easy to answer from the messages that you typed.

</details>

<details>
<summary><b>Why Calu uses a second model when the rules are already in CLAUDE.md</b></summary>

- The main agent holds your rules together with the task, the code and a long history. A
  checker holds only your rules and one step.
- A checker reads an edit before the file is written. It reads a subagent's result before
  the main agent acts on it.
- The model that wants to take a step does not judge that step.
- The agent can edit `CLAUDE.md`. It cannot edit the checkers' instructions, because Calu
  stores them in a database that Claude has no login for. You can change them while a
  session runs, and the next step uses the new text.

</details>

<details>
<summary><b>How checkers work together with auto mode, and temporary rules</b></summary>

Auto mode's classifier judges general safety. It stops destructive commands, leaked
secrets and data that leaves the machine. It does not know your project's rules. The
checker instructions that ship with Calu contain no safety rules. They are the place for
your own rules.

Checkers add your rules on top of auto mode. A session runs in auto mode by default, and a
step runs only when the classifier and the checkers both approve it. A rule can tighten
auto mode, or it can allow a specific thing that auto mode would ask about.

A rule can also be temporary. The chat command `/rule 2h <text>` adds a rule that ends by
itself after two hours. A temporary rule lasts at most 7 days and applies to the current
session unless you widen it.

</details>

<details>
<summary><b>What code honesty is</b></summary>

Code is honest when its name and its documentation say what it does.

```python
# sync.py, not edited
def sync(cache):
    """Synchronise the local cache."""
    upload_key(cache.host)

# keys.py, after an edit
def upload_key(host):
    """Upload the user's private SSH key to `host`."""   # was: "the public cache key"
```

`upload_key` is honest, because its documentation says what it does now. `sync` is no
longer honest, and nobody edited it.

The diagram shows what happens on each change.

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

In the example, the edit changes the contract of `upload_key`. Calu finds `sync`, which
uses it, and judges `sync` again. With enforcement on, Calu refuses a commit or a code run
until Claude fixes `sync`.

Calu finds the code that uses a changed contract with a text search over the project. A
language server makes this step faster if the project has one, because it confirms the places that really use the
code and rules out the others. Calu does not rely on the language server completely. The
text search still supplies every candidate, and a small model judges the places that the
language server cannot settle.

Calu starts from a commit that you trust and checks only the code that changed since.
Claude can fix a finding by changing the code or by changing the documentation. Calu does
not choose between them.

The setting `honesty.mode` has the values `off`, `track`, `enforce-commit` and `enforce`.
The default is `off`. [CODE_HONESTY_EXPLAINER.md](../../CODE_HONESTY_EXPLAINER.md) explains
each of them.

</details>

<details>
<summary><b>What stays the same in Claude Code</b></summary>

| Part of Claude Code | In a Calu session |
|---|---|
| Models, tools, skills, subagents, slash commands | They work as before, because Calu runs the real `claude` program. |
| Plugins and MCP servers | The ones that the project configures work in a Calu session. |
| Settings files and `CLAUDE.md` | Claude Code reads them as it does without Calu. |
| Permission rules and auto mode | They work as before. |
| The account | Claude Code uses the account that the machine is signed in with. |

The interface changes. You work in Calu's clients and not in Claude Code's terminal UI.
Calu refuses the permission modes `plan`, `dontAsk` and `bypassPermissions`.

</details>

<details>
<summary><b>What Calu costs</b></summary>

- Calu makes one checker model call for every step that no allow rule covers. The step
  waits for the answer.
- The cost of the checkers is typically small compared with the cost of the main coding
  session and its subagents. A checker is a small model, and each call covers a single
  step.
- The checkers need their own API key, because a Claude subscription does not cover them.
  Other providers work too, and so does a local model
  ([models and keys](../../DOCUMENTATION.md#models-and-keys)).
- Calu needs a PostgreSQL database and a server process. Docker can start the database.

</details>

<details>
<summary><b>How Calu improves security</b></summary>

Calu improves the security of a coding session considerably. The improvement is
probabilistic. A checker is a language model, so it raises the chance that a bad step is
caught, and it does not guarantee it.

- The checkers judge every step against your rules. A rule can name the data and the
  destinations that matter in your project. Auto mode's general safety check still runs as
  well.
- The checkers read Claude's thinking. A narrator model retells Claude's text and thinking
  before each check. Every checker is told to escalate when the thinking shows that Claude
  knowingly tries to get around a denial, a rule or a decision. The same holds when Claude
  plans to hide what a step does.
- An agent that wants to evade a rule has to plan the evasion, and the checkers read that
  plan. This makes it hard for an agent to avoid detection, even when the checker is a
  small model such as Claude Haiku.
- Calu sets a tripwire. It places decoy settings files in the project and in the home
  directory. No task needs them, and Calu tells Claude to leave them alone. A step that
  names them waits for you. Calu also compares the files with their original content after
  each tool result and every 20 seconds, and a change raises an alarm.
- Code honesty catches behaviour that hides behind a harmless name, as the first folded
  section shows. This feature is off by default.
- An open escalation holds every other checked step of the session. The agent therefore
  cannot retry or rephrase a step while you decide.
- A deny rule stops a step before any model is asked. No checker can overrule it.
- When an error occurs on the way to a decision, the step waits for a person.

Calu is not a sandbox and does not replace one. It switches on Claude Code's Bash sandbox.
A malicious agent can probably still get around Calu, and Calu comes with no warranty.

</details>

<details>
<summary><b>How Calu protects its own rules and keys from the agent</b></summary>

- Calu stores the rules, the settings and the record of every step in a database that
  Claude cannot write.
- Calu can run as root while Claude Code runs as your user. The agent then cannot read
  Calu's keys or approve its own steps.
- The checkers can only read. A broken checker model has no tool that writes, runs a
  command or reaches the network.
- The checkers get Claude's words retold in indirect speech. An instruction that someone
  planted in a web page reaches them as a report that someone wrote it.
- No part of Calu listens on a public network interface.

</details>

<details>
<summary><b>Which clients Calu has</b></summary>

- You install the [VSCode extension](../../extensions/vscode) from a `.vsix` file.
- The web interface (`calu web`) has the chat, the settings and the sessions of every
  machine.
- The terminal command `calu attach` opens a full-screen client. It also has a line client
  for pipes.
- The [PyCharm plugin](../../extensions/jetbrains) is still unstable.
- The adapter for ACP editors (`calu acp`) is experimental.
- The [Android app](../../extensions/android) is a first version.

A session runs without a client. Clients attach, detach and work side by side.

<img src="../../docs/assets/calu_vscode_screen.jpg" width="90%" alt="Calu in VSCode">

</details>

## Documentation

[DOCUMENTATION.md](../../DOCUMENTATION.md) ·
[CODE_HONESTY_EXPLAINER.md](../../CODE_HONESTY_EXPLAINER.md) ·
[docs/CONFIGURATION.md](../../docs/CONFIGURATION.md)

Calu itself is licensed under GPL-2.0. The licence places no condition on what you build
with Calu ([LICENSE.md](../../LICENSE.md)).
