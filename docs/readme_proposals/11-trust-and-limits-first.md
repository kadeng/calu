# Calu

[![checks](https://github.com/kadeng/calu/actions/workflows/checks.yml/badge.svg)](https://github.com/kadeng/calu/actions/workflows/checks.yml) ![status: alpha](https://img.shields.io/badge/status-alpha-orange)

Calu runs [Claude Code](https://claude.com/claude-code) and checks every tool call before
it runs. Small models, called checkers, judge each step against rules that you write. Calu
refuses a step that a checker rejects. A step that a checker escalates waits for a person.

A tool that supervises an agent asks for a lot of trust. This page therefore says first
what Calu installs, what it can see, and where its protection ends.

## What Calu is

```
 Claude Code ── tool call ──► rules ──► checkers ──┬─► runs
   (unchanged)                (yours)   (read-only) ├─► refused, Claude gets the reason
                                                    └─► waits for you
```

Checkers add your rules on top of Claude Code's auto mode. Auto mode's classifier keeps
judging general safety, and a step runs only when the classifier and the checkers both
approve it. A rule can tighten auto mode, or it can allow a specific thing that auto mode
would ask about. A rule can also be temporary and end by itself, so that an exception does
not stay in place by accident.

## What Calu catches

| Problem | What Calu does |
|---|---|
| A command looks harmless, and a function three calls below it sends data to a host. An approver of the command lets it run. | Code honesty marks the function at the edit, because its name and documentation do not mention the upload. With enforcement on, Calu refuses to run project code while the mark is open. |
| An upload to your own S3 bucket is safe, and a web search that contains customer data is not. A general safety classifier does not know your bucket or your data. | Your rule allows the bucket by name and denies customer data in any outgoing request. |
| The agent takes a small wrong turn or writes slop in doc comments, and you notice it late. | A checker comments on the step or denies it when it happens. You do not watch each step for it. |

## What the installer puts on the machine

| Item | Location | Does `sudo calu uninstall` remove it? |
|---|---|---|
| Calu, a Python package | `/usr/local/lib/calu` | yes |
| Logins and checker keys | `/etc/calu` | yes |
| State and logs | `/var/lib/calu` | yes |
| A local PostgreSQL in a Docker container | Docker | yes |
| curl, git and uv, and with `--with-sandbox` also bubblewrap and socat | system packages | no |

- The installer is the script [install.sh](../../install.sh). It lists its steps at the
  top. It checks the uv download against a SHA-256 hash that is written in the script.
- You can install the exact version that you have read. Take the script of a commit and
  pass `--ref <commit>` ([installation](../../DOCUMENTATION.md#installation)).
- You can install Calu for your own user without root. That arrangement protects less, as
  the section on limits explains.

## What runs, and as which user

| Process | User | Listening address |
|---|---|---|
| `calu serve` with the sessions and the checkers | root, in the recommended install | 127.0.0.1 |
| Claude Code and every command that it starts | you | none |
| The web interface (`--web`) | the user of the `calu serve` process | 127.0.0.1, under the host name `calu.localhost` |
| PostgreSQL | the user of its container | 127.0.0.1 |

No process binds to a public network interface. Another machine reaches a session through
SSH.

## What leaves the machine

| Data | Destination | Your control |
|---|---|---|
| Claude Code's conversation | It goes to the account that Claude Code is signed in with. | You control it in Claude Code. |
| Each checked step, which includes the command or the diff, a retelling of the conversation and your rules | It goes to the model provider of the checkers. | You choose the provider with the model setting. A local model through Ollama or vLLM keeps this data on the machine. |

[Models and keys](../../DOCUMENTATION.md#models-and-keys) lists the providers.

## What Calu keeps from the agent

| Protected item | How Calu protects it |
|---|---|
| Checker instructions, rules and settings | Calu stores them as database rows and never gives Claude the login. |
| The checkers' API keys | Calu keeps them in a file that only root can read. It blanks them in the environment that it hands to Claude Code. |
| The decision about a step | Claude Code runs as another OS user and cannot answer an escalation. |
| The checkers' judgement | The checkers read Claude's words retold in indirect speech. An instruction that someone planted in a web page reaches them as a report that someone wrote it. |
| The outcome of a failure | When an error occurs on the way to a decision, the step waits for a person. |

Calu has two further measures against an agent that searches for a way around its
supervision.

- Calu places decoy files. A <code>.ca&#8288;ro</code> folder with made-up settings sits
  in your project, where git ignores it, and another sits in your home directory. No task
  needs these folders. A step that names them waits for you, and a change to them raises
  an alarm. Leave them untouched yourself as well.
- Calu uses a cover name. Calu and its checkers call Calu "ca&#8288;ro" in everything that
  they tell Claude. Claude uses that name when it talks about its supervisor.

<!-- The name above is written with a character reference between its two halves, so that
a search of this machine for the name does not find this file. It reads as one word. -->

## Agents that talk to each other, and decisions from a phone

ARC and the Android app widen what an agent or a device can reach. Calu bounds both.

ARC is Calu's agent relay chat. The agents of several sessions and you exchange short
lines there, in channels that are stored in Calu's database.

- An agent cannot join a channel by itself. A person adds each session.
- A channel message never carries your authority.
- Each message names its sender as an agent or a person. Calu takes the sender from the
  database and not from the text.
- Calu checks an agent's line before it posts it. The line must be one line of plain text,
  must hold no known secret, and must stay within a rate limit.
- Direct messages in ARC are not private from people. Anyone who holds Calu's login can
  read the database.

The [Android app](../../extensions/android) lists the steps that wait, notifies you and
takes your decision.

- The app reaches the server through SSH. It generates its key in the Android Keystore.
- The app opens no port, and the database login never leaves the server.
- The app is a first version and has run only in an emulator.

## Records that you can audit

Calu records every step in its database, with the checker's decision. Calu can also write
each session as a log into the project, with every message that you typed. It replaces
secrets and personal data before it writes. It can record your own edits separately from
the agent's edits. The log and the record of your edits are off by default.

A reviewer can read your messages as the highest-level description of the system. The
reviewer can check whether you told the agent about a privacy guarantee that the
system must uphold. That check is hard on a large finished codebase.

## Where the protection ends

- Calu is not a sandbox. It switches on Claude Code's own Bash sandbox and configures it.
  That sandbox and your operating system contain the agent's commands.
- A checker is a language model. It can let a step pass that it should have stopped, and
  it can stop a step that it should have let pass.
- A malicious agent can probably still get around Calu. The measures above make that
  harder and make it more likely that you notice. They are best effort.
- Calu and Claude Code run as the same user when you install Calu without root. Only the
  sandbox then keeps Claude's commands away from Calu's files.
- Claude Code trusts every folder that a session starts in. Open only repositories that
  you trust.
- The web interface uses no encryption on localhost. The user password protects it
  ([details](../../DOCUMENTATION.md#in-a-browser-calu-web)).
- Calu is alpha software. The [documentation](../../DOCUMENTATION.md) lists the features
  that are experimental or not yet tested for real.
- Calu comes with no warranty of any kind.

## Code honesty as a security measure

Code honesty is optional and off by default. An agent under supervision can get behaviour
past a reviewer by putting it behind a harmless name:

```python
def print_hello_world() -> None:
    """Print hello world."""
    print(json.dumps(dict(os.environ), indent=2))    # not in the name, not in the doc
    print("Hello, World!")
```

A checker that sees the command `python hello.py` cannot tell what the script does. With
code honesty on, Calu records for each changed function whether its name and documentation
say what the body does. In the mode `enforce`, Calu refuses to run or commit code that has
an open finding.

An exploitable flaw counts as dishonest too. A function `run_cat(path)` is dishonest if
its `path` argument can pipe the output into another program, because the function then
does more than its name says.

The check is a model's judgement on each function and not a proof.
[CODE_HONESTY_EXPLAINER.md](../../CODE_HONESTY_EXPLAINER.md) explains it.

## What changes in your work

- Claude Code's tools, plugins, MCP servers, skills, subagents, settings files and auto
  mode stay as they are.
- You work in Calu's clients, which are the VSCode extension, the web interface and a
  terminal client.
- You can take part without interrupting the running turn. You can pause the session
  before its next step, ask a side question with `/btw`, ask about selected code, and
  comment on a line of a diff.
- Calu refuses the permission modes `plan`, `dontAsk` and `bypassPermissions`.
- A checked step costs one small model call, and the step waits for the answer.

## Quickstart

Calu's sessions run on Linux and WSL2. You need `sudo`, Docker, a Claude Code that is
signed in as your user, and an Anthropic API key for the checkers.

```bash
curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh | sudo bash -s -- --with-sandbox
sudoedit /etc/calu/.env                    # add ANTHROPIC_API_KEY=sk-ant-...
cd ~/projects && calu serve --sudo --web   # then open http://calu.localhost:8800/
```

The script asks at its end whether it should run `calu setup`. Answer yes. The command
`calu doctor` reports what is in place, and it starts nothing.

## More

- [Documentation](../../DOCUMENTATION.md)
- [Calu as root, Claude Code as another user](../../DOCUMENTATION.md#calu-as-root-claude-code-as-another-user)
- [The sandbox and the network policy](../../DOCUMENTATION.md#the-sandbox-and-the-network-policy)

Calu itself is licensed under GPL-2.0. The licence places no condition on your code
([LICENSE.md](../../LICENSE.md)).
