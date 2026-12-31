# Coding harnesses: architecture and why each adapter works this way

Calu supervises three coding harnesses behind one interface: **Claude Code**, **Antigravity CLI
(`agy`)**, and **Calu's own Pydantic AI coding agent**. The code lives under `src/calu/harness/`
(`api/`, `registry.py`, `stdio.py`, `choices.py`, `project_docs.py`, `adapters/{claude,antigravity,pydantic_ai,fake}/`,
and `pydantic_ai/`).

## 1. Why the abstraction exists (and what keeps it honest)

Originally Calu had a `ClaudeRunner` protocol, yet Claude Code assumptions still leaked into ~15
core modules: tool names (`Bash`, `Edit`, `Write`), field names (`tool_input["command"]`,
`tool_input["file_path"]`), edit prediction, `~/.claude` paths, and SDK imports.

```
┌──────────────────────────── calu core ────────────────────────────┐
│ session, gate, checkers, honesty, locks, write sets, ARC, clients │
│         reads only: ToolCall, events, Capabilities                │
└───────────────────────────────┬───────────────────────────────────┘
                                │ calu.harness.api (stdlib-only protocols & data)
        ┌───────────────────────┼───────────────────────┬───────────────┐
        ▼                       ▼                       ▼               ▼
 adapters.claude      adapters.antigravity     adapters.pydantic_ai   adapters.fake
 Agent SDK callbacks  agy acp + hook binary    in-process / child     scripted tests
                                                        │
                                               calu.harness.pydantic_ai
```

Three rules—enforced by `tests/unit/test_harness_boundaries.py` and
`tests/unit/test_startup_imports.py`—stop the boundary from eroding:

1. `claude_agent_sdk` is imported or referenced only under `calu.harness.adapters.claude`.
2. Nothing imports `calu.harness.adapters.*` except `calu.harness.registry` (lazily on first use)
   and the composition roots `calu.config` and `calu.cli`. All `calu/harness/**/__init__.py`
   files stay empty so CLI startup doesn't pay SDK or Pydantic AI import time.
3. Outside adapters, core code never switches on a harness's tool names or raw input keys—it reads
   the normalized `ToolCall` (`ToolKind`, `Flag`, `Command`, `FileChange`, `FileRead`, `PathUse`)
   produced once by `Harness.tools` (`ToolVocabulary`).

### Load-bearing `Runner` contracts

Every adapter must satisfy these contracts because ARC, checkers, locks, and replay rely on them:

- **Every tool call of every agent** passes through `ToolGate.pre_tool_use` before running.
  `Verdict.PASS` lets a harness's own approval layer (Claude Code's auto mode) decide; harnesses
  without one treat `PASS` as `ALLOW`.
- **Pre-`ToolResult` ordering:** `review_write_set` (for commands) and `tool_succeeded` (for
  edits) must run *before* emitting `ToolResult`, because `Session` releases call locks and takes
  post-command snapshots on `ToolResult`.
- **User vs. system input provenance:** only messages sent via `send()` appear as user input.
  Notes injected by Calu (`send_note`, checker remarks, ARC messages) must be reported with
  `source = NOT_FROM_USER` once delivered; checkers only accept genuine user text as authorization,
  and ARC marks deliveries settled when it sees its note echo back.
- **`gate_budget_s`:** exposes how long `pre_tool_use` can wait before the harness aborts the call
  (900 s for Claude Code's SDK hook; `None` for Pydantic AI). Lock waits and pause caps derive
  from this rather than hardcoding 900 s.
- **Session IDs:** `runner.session_id` must be populated before `wait_ready()` returns; harnesses
  that mint their own conversation IDs (like `agy`) ignore the requested ID.

## 2. How the three harnesses compare

| Aspect | Claude Code (`adapters.claude`) | Antigravity CLI (`adapters.antigravity`) | Calu Pydantic AI (`harness.pydantic_ai`) |
|---|---|---|---|
| Transport | Claude Agent SDK (`stream-json` + control requests) | `agy acp` (JSON-RPC/ACP over stdio) | In-process `CodingAgent`, or child process via `StdioChild` when `calu` runs as root (`--user`) |
| Gate mechanism | In-process SDK hooks (fail-closed; 900 s `PreToolUse` timeout) | Stdlib-only hook script (`hook.py`) over Unix socket **plus** strict ACP permission gate (because `agy` user hooks fail open) | Direct async `await gate.pre_tool_use(step)` in Python; no timeout, no fail-open path |
| Isolation | Claude Code's own bubblewrap + network proxy via pinned `--settings` | `agy`'s own runtime + calu-owned `GEMINI_CLI_HOME` symlinked to user's login token | `sandbox.py` bubblewrap wrapper (`/bin/bash --noprofile --norc`), env scrubbing, `confine_path` for file tools, subprocess `grep_child.py` with 10 s ReDoS timeout |
| `AGENTS.md` truncation | Reads full file | `agy` only reads the first 24,000 bytes; `rules.py` passes the rest | Loaded explicitly in `prompts.py` |
| Side questions & forks | Headless side question + native `--fork-session` | Side questions supported via ACP; conversation IDs owned by `agy` | Native in-process side questions + exact per-turn JSONL delta slicing for `fork_at_turn` |

Codex CLI is not built because the owner decided against it: "We don't need Codex at all"
(requirement 119). The spike of 2026-12-19 found no technical obstacle. Codex's hooks fail closed
with `onFailure: "block"`, and their format is close to Claude Code's
(`45923e43:agent/records/notes/agy-codex-spike.md`).

## 3. Why Antigravity CLI (`agy`) needs two gates and a private config dir

Two empirical findings from probing `agy 1.6.1` shaped `adapters/antigravity/`:

1. **User hooks fail open.** Unlike Claude Code's in-process SDK hook, an `agy` shell hook that
   crashes or times out lets the tool call proceed. So Calu runs `agy` with
   `"toolPermission": "strict"` on ACP *in addition* to the `hooks.json` Unix-socket bridge
   (`hook.py` -> `hook_server.py`). Every tool call has to be matched and cleared through Calu's
   gate.
2. **Private `GEMINI_CLI_HOME` per OS user.** `gemini_dir.py` creates a Calu-owned settings
   directory with Calu's hooks and symlinks only the user's login token into it, so we don't mutate
   the user's own `agy` config and the agent can't tamper with its own hook registration.
3. **MCP tool definitions.** `mcp_tools.py` reads the tool schemas `agy` writes to disk so the
   command checker sees real parameter descriptions instead of opaque MCP names.

## 4. Design choices in Calu's own Pydantic AI harness

Owning the loop removes hook timeouts, fail-open hooks, and API key exposure to shells (provider
keys stay in Calu's process; `sandbox.py` strips `PROVIDER_KEYS`, `CALU_SECRET_ENV`,
`ANTHROPIC_API_KEY`, `BASH_ENV`, and `hidden_env`, and runs `/bin/bash --noprofile --norc`, never
`-l`). Key implementation choices:

- **Privilege separation (`process.py`, D363):** when `calu` runs as root for an unprivileged user
  (`--user`), the entire Pydantic AI agent runs in a child process owned by that user over
  `StdioChild` JSON-RPC, so tools and MCP servers never run with root privileges.
- **Mount order in `sandbox.py`:** `--ro-bind / /`, `--dev /dev`, `--proc /proc`, `--tmpfs /tmp`,
  then `--bind <workspace> <workspace>` *after* `--tmpfs /tmp` (so workspaces under `/tmp` stay
  writable), then hide mounts (`--tmpfs` for dirs, `--ro-bind /dev/null` for files) *after* the
  workspace bind so secrets in `/etc/calu`, `~/.ssh`, `~/.claude`, etc. are always masked. If
  `bwrap` fails to start, commands are refused rather than silently running unsandboxed.
- **Search matches rules:** `glob_files` and `grep_files` enumerate files through the exact same
  `calu.checkers.search.searched_files` helper that the read-deny rules inspect, so a search can't
  leak a gitignored `.env` that `read_file` would escalate.
- **Cache-preserving compaction (`compaction.py`):** when approaching the context limit, we first
  ask the model to summarize *at the end* of the conversation (reading the full prefix from the
  provider's prompt cache instead of invalidating 600k cached tokens by mutating early tool
  results). Only if that fails do we strip old tool outputs, summarize the prefix separately, or
  drop oldest messages. The turn's starting user prompt and any unfinished `write_todos` list are
  repeated after the summary so smaller models don't prematurely stop.
- **In-conversation todo list (`todos.py`):** todos live inside message history rather than an
  external sidecar store, so resumes and `fork_at_turn` automatically get the exact todo state of
  that turn.
- **Claude Code compatibility (`claude_settings.py`, `claude_rules.py`, `mcp_servers.py`):** with
  `pydantic_ai.use_claude_settings`, the agent inherits existing Claude Code MCP servers and
  `deny`/`ask` rules instead of asking users to configure them twice.
- **Deferred (Q37):** `openai-chatgpt` OAuth token caching is deferred past the initial release;
  API keys, Bedrock, SubQ Savant, Mistral, Fireworks, OpenAI API, and Ollama work today.
