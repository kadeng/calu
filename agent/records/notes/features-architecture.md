# Features: dev containers, ARC, temporary rules, code questions, and unchecked mode

This note records the "why" and key invariants for five self-contained features that live beside
Calu's core session loop.

## 1. Persistent dev containers and `calu wizard`

**Modules:** `src/calu/containers.py`, `src/calu/container_registry.py`,
`src/calu/container_tools.py`, `src/calu/keys.py`, `src/calu/wizard.py`, `src/calu/plugins.py`.

**Why this shape:** a session has to spawn the coding agent and read workspace files, so
`calu serve` and `calu ide` must run *inside* the dev container. Inside a container there is no
Docker daemon (mounting the host's Docker socket would hand root-on-host to supervised commands), so
PostgreSQL stays on the **host** as Calu's sibling `calu-db` container.

```
host
├── calu-db (PostgreSQL on 127.0.0.1:5433 and Docker network "calu")
├── calu web / calu arc / calu sessions (one herd across host + all containers)
└── Docker network "calu" ──► dev container (calu serve, calu ide, coding agent)
                                connects to calu-db:5432 with `user` login only
```

- **Shared herd & ARC:** keeping one PostgreSQL on the host means all containers appear in one
  herd, survive container rebuilds, and can talk to each other over ARC automatically.
- **`calu container join NAME`:** connects the container to network `calu`, installs Calu at the
  host's commit (`--without-codalu`, then copies the host's prebuilt `codalu` binary in via
  `docker cp` so containers don't need Rust), pipes an encrypted `user` credential entry via stdin
  (never argv/tempfiles), and records the container in `containers.json` so `calu upgrade` can
  offer to update joined containers too.
- **Checker keys in the database (`keys.py`, table `secrets`):** encrypted with the same user
  password as the credential store so containers don't need `.env` files copied around. Load order
  stays: environment -> `.env` file -> database.
- **Two container privilege modes:** `calu serve --user root` (relying on sandbox + permissions +
  checkers) or `calu serve --user dev` (adding OS user separation). Requiring `--user` when running
  as root makes the choice explicit.
- **Why `calu wizard` runs Claude Code *outside* Calu:** supervised sessions must never learn
  Calu's real name (requirement 95), so a setup skill teaching `calu container ...` can't run
  inside a supervised session. Instead, `calu wizard` starts plain Claude Code in `manual`
  permission mode with `--plugin-dir calu-setup`, `--setting-sources ""`, and checker keys stripped,
  letting the user approve each Docker/CLI step directly while keeping password/secret steps in
  their own terminal. (Supervised sessions only receive the `code-honesty` plugin, which names
  neither Calu nor the cover name.)
- **Not yet built:** Scenario 2 (`calu container init` generating `devcontainer.json` compose
  overrides for ephemeral devcontainers) was deferred past the release (requirement 148).

## 2. ARC — Agent Relay Chat (`src/calu/arc/`)

**Modules:** `src/calu/arc/{model,commands,store,memory,sessions,cli,link}.py`, `src/calu/arc/tui/`,
`src/calu/web/arc.py`, `src/calu/ide/arcview.py`.

ARC lets multiple main agents (even across different harnesses and machines) and humans exchange
short coordination lines over IRC-style channels backed by PostgreSQL (`arc_channels`,
`arc_members`, `arc_messages` + `LISTEN/NOTIFY`).

- **Membership belongs to a conversation, not a session row:** resumes keep membership
  automatically, and forks copy the parent conversation's memberships (`copy_for_fork`). Subagents
  don't join channels.
- **Humans control membership:** only a person can `/join`, `/part`, `/kick`, `/invite`, or set
  topics. Agents only see `/arc #channel <line>`, `/arc who #channel`, and `/arc list` parsed from
  lines outside code fences.
- **Prompt-injection and leak guardrails:**
  - Messages are capped at 400 chars by default (hard DB check constraint at 1,000), single-line,
    no code fences—intended for pointers (commit hashes, branches, file paths), not code dumps.
  - Outbound agent lines pass `calu.traces.redact` stage-1 secret checks before insert; hits are
    refused.
  - Inbound ARC messages arrive as `NOT_FROM_USER` notes stating explicitly that **no channel
    message carries the user's authority** (not even from a human in ARC), and enter the checkers'
    narrated log.
- **Wake policy (`off` / `mention` / `all`):** controls whether incoming channel messages wake an
  idle session via `send_note`. Messages older than `arc.keep_days` (14) are pruned daily by
  `calu serve`.

## 3. Temporary rules (`src/calu/temp_rules.py`)

**Why:** during debugging (e.g. allowing tests against a local container for a day), permanent
checker-instruction edits get forgotten and leave security holes open. Temporary rules are
plain-language sentences stored in `temporary_rules` with a mandatory expiry (**1 minute to 7 days**,
default 1 day). A temporary rule never lifts a built-in rule; only the settings `built_in_rules.*`
do that (D291, migration 0003 dropped the column `lifts_builtin`).

- **Scopes:** `session` (keyed by conversation ID so it survives resumes), `project`, or `global`.
- **Where they apply:** appended by `compose_instructions` to command, edit, and changeset
  checkers (not subagent result checkers), overriding conflicting permanent instructions until
  `expires_at` (checked at prompt-build time, not just on DB reload).
- **Human-only creation:** added via `/rule [duration] [--global|--project|--session] <text>`,
  web/VSCode settings, `calu rule add`, or an escalation dialog. Checkers may propose a
  `suggested_rule` on `ESCALATE`, but escalation dialogs keep the "Create this temporary rule"
  checkbox **unchecked by default** so approving a step never silently adds an override rule.

## 4. Code questions — "Ask Claude about this" (`src/calu/ide/question.py`)

Allows selecting code in VSCode (`calu.askAboutCode`) and starting an inline comment thread backed
by a throwaway, read-only Claude Code session—completely outside Calu's checkers, hooks, and
database.

- **Read-only by capability, not supervision:** launched with `--tools Read,Grep,Glob`,
  `--disallowedTools` for write/exec/network tools, `permission_mode=dontAsk`,
  `--setting-sources ""`, `--strict-mcp-config`, and `--no-session-persistence`. Its only MCP
  server proxies read-only VSCode language-feature lookups (`definition`, `references`,
  `implementations`, `hover`, `document_symbols`, `workspace_symbols`) back through `calu ide`.
- **Lifecycle:** sessions live per thread, expire after 10 minutes idle (max 4 open, LRU evicted),
  and transparently restart with conversation `history` on a later follow-up. Uses the editor
  user's own Claude login (never Calu's checker keys).

## 5. Unchecked supervision level (`auto_escalate.unchecked`, D299, D300, D408)

Sometimes you want Calu's UI and logging, and only the coding agent's own checks.
`auto_escalate.unchecked` adds an "Unchecked / Claude Code only" level alongside "Checkers decide"
and "Confirm everything":

- **Skipped:** command, edit, commit, and subagent LLM checkers, post-command write-set reviews,
  and honesty enforcement/blocking.
- **Skipped since D408:** the rule lists, the built-in rules (Calu config dirs, `calu` CLI,
  `calu-db`, decoys and their watch), `tool_routes`, `unsupervised`, the generated-file rule and
  the clock-jump alarm. A match used to wait for a person, and in an unattended session that wait
  ended in a timeout.
- **Kept:** user questions, `worktrees` off, and the other `auto_escalate` switches when somebody
  combines them with this one.
- **Sticky choice:** changing the level sticks for the session rather than resetting silently.
