# External quirks and empirical measurements

This note distills the load-bearing facts measured against real external programs (Claude Code CLI
2.1.319–2.1.352, Agent SDK 0.2.179, bubblewrap, PostgreSQL, and language servers) that explain
otherwise surprising code in `src/calu/`. The original spike scripts live in git commit `0f3ccaeb`
and `scripts/manual/`.

## 1. Claude Code sandbox and process isolation

- **Without isolation, Bash can hijack Claude Code:** a command in the same PID namespace can read
  `claude`'s `/proc/<pid>/environ`, write forged `stream-json` messages to `/proc/<pid>/fd/0`,
  modify `~/.claude/settings.json` and `.git/hooks`, and leave detached daemons running after exit.
- **Claude Code's built-in sandbox (`--settings`):** uses `bwrap` + `socat` to isolate PID/mount
  namespaces, make `~/.claude` and `.git/{hooks,config}` read-only, filter network egress, kill
  detached processes on exit, and cover `run_in_background` commands too.
- **`socat` is mandatory:** without `socat`, Claude Code silently falls back to running commands
  unsandboxed unless `sandbox.failIfUnavailable: true` is set.
- **`failIfUnavailable` only applies when `enabled: true`:** passing `failIfUnavailable: true` with
  `enabled: false` does *not* refuse startup (verified CLI 2.1.319), so `SandboxConfig.settings`
  can emit every key unconditionally.
- **`denyRead` is required for secrets:** reads are allowed by default inside the sandbox
  (including `~/.claude/.credentials.json` and `~/.ssh/id_rsa`), though the CLI's built-in
  defaults already hide Docker/containerd/podman/buildkit sockets, `/run/dbus`, and `/run/user`.
- **`--settings` vs. project settings:** `--settings` overrides `sandbox.enabled: false` and
  `allowUnsandboxedCommands: true` in `.claude/settings*.json`, **but** extra keys in project/user
  settings files can still widen sandbox allowances—which is why Calu inspects loaded settings
  files at startup and refuses unknown or widening sandbox keys (D191).
- **Inside Docker containers:** bubblewrap needs user namespaces (`seccomp=unconfined`). In
  containers where `/proc` is masked (like the `calu-uitest` desktops), bubblewrap can't mount
  `/proc` and sandboxing must be turned off.
- **WSL2 gotcha:** launching Linux Claude Code from Git Bash via `wsl.exe` with inherited Windows
  env vars makes it look for the Windows sandbox and fail; always run with a clean Linux
  environment.
- **Network policy mapping (D39):** `"none"` emits no `allowedDomains`, `"proxy"` emits the
  configured allow list (unlisted domains fail/ask via the proxy), and `"full"` skips domain
  restriction.
- **`CLAUDE_CODE_SHELL_PREFIX` fallback:** receives the entire generated shell script as `$1`
  (must run via `bash -c "$1"`, not `exec "$@"`), reads `~/.claude/shell-snapshots/`, and writes
  `pwd -P` to `/tmp/claude-<id>-cwd`.

## 2. Hooks, timeouts, and tool execution

- **In-process SDK `PreToolUse` hooks fail closed** (verified CLI 2.1.319, even under
  `bypassPermissions`): when a hook misses its timeout, the tool does *not* run, Claude retries
  once, then gives up. Because each retry pays the full timeout, `HOOK_TIMEOUT_S` is kept at 900 s
  (just above `CHECKER_DEADLINE_S` = 840 s), while human waits happen in `can_use_tool` (no hook
  timeout) or in the 24-hour post-call hooks (`PostToolUse` / `SubagentStop`).
- **Plugin shell hooks fail open:** their timeout discards output and lets the tool continue
  through normal permissions. That's why Calu's gate never moved into a Claude Code plugin.
- **Multi-edit messages arrive sequentially:** when Claude emits several edits in one assistant
  message, SDK `PreToolUse` callbacks arrive one by one rather than as a pre-bundled batch—which
  drove `ChangeQueue`'s `more_coming` debounce instead of trying to batch edits at the hook.
- **`Grep` and `Glob` are gone since CLI 2.1.319:** Claude Code now searches with Bash commands,
  which the command checks see (D149). The next point holds for older CLIs and for other clients
  that still send `Grep`.
- **`Grep` reads hidden files (D146):** Claude Code's `Grep` respects `.gitignore`, so ignored
  `.env` files stay hidden, but non-ignored hidden files (`.env`, `.hid/conf`, `server.key`) and
  anything outside git *are* searched—even in `files_with_matches` mode (which still leaks secrets
  character by character). That's why `calu.checkers.search.searched_files` enumerates the files a
  search can touch before the read-deny check.
- **`AskUserQuestion`:** handled as an escalation via `can_use_tool` returning a denial with the
  human's answer text; Claude reads the answer and continues.
- **Subagent `run_in_background`:** a subagent runs in the background when the parameter is omitted
  (measured with CLI 2.1.319: the result is `async_launched`). Only an explicit `false` keeps it in
  the foreground. `helpers.runs_in_background` follows this rule, and the test
  `test_only_an_explicit_false_keeps_a_subagent_in_the_foreground` holds it.
- **Permission modes at runtime (D247):** a headless SDK session starts in `"default"` unless
  configured otherwise, and supports live switching across `default`, `acceptEdits`, and `auto`
  (Calu does not offer `plan`, `dontAsk`, or `bypassPermissions`).
- **User-role message provenance:** Claude Code echoes queued/injected notes and tool-related
  wrappers as `user`-role messages; `SdkRunner._user_source` only labels a text as genuine user
  input if the session actually sent that exact text for a human.
- **Images in user messages (D220):** the replayed user message contains only the `TextBlock`
  (no image block), so matching replayed prompts compares text only.
- **Headless `/usage` and `/btw` (D248):** typing `/usage` as chat text creates a zero-cost turn
  that pollutes history, so `SdkRunner.usage_report` reads usage out of band. Headless sessions
  also support out-of-band side questions without interrupting an active turn.
- **Choosing session IDs & forking:** `calu run` can pass a session UUID. It forks a conversation
  before an earlier turn with `calu run --resume <id> --fork-before-turn <n>`, which uses the SDK's
  `resume`, `fork_session` and `resume_session_at`. calu does not use the SDK's `rewind_files`
  (Q14, D46): it restores only files that Claude Code's edit tools changed, not what Bash wrote, so
  it would leave a half-reverted tree.
- **Closing stdin on `claude -p`:** headless `claude -p` blocks for 3 s waiting for stdin unless
  stdin is closed (`< /dev/null`).

## 3. Root / multi-user privilege mechanics (D206, D211, D215)

- **SDK `user` option is insufficient:** Claude Agent SDK's built-in `user` option only changes
  UID, leaving supplementary groups, `HOME`, and environment wrong. That's why `calu-claude`
  (`src/calu/launch.py`) drops privileges cleanly and builds a clean environment.
- **Bare UIDs (no `/etc/passwd` entry):** Claude Code runs fine without a username as long as it
  has a writable `HOME` (`/var/lib/calu/state/<uid>`).
- **Root file access (`asuser.py`):** switching effective UID/GID once in the main thread before
  spawning worker threads covers subsequent file access cleanly, while a root-owned `0600` Unix
  socket inside a `0700` directory created beforehand stays unreachable by the unprivileged user
  (`localsocket.py`).

## 4. Packaging, database, and reference-index spikes

- **Single-file binary rejected (Q15, D41):** freezing Calu with package data (`defaults/`,
  migrations, static assets, plugins, `codalu` binary) broke packaging simplicity; `uv tool install`
  wheel installation won.
- **PostgreSQL hardening & RLS (Q3, D163, D205):** official `postgres` containers default to
  `trust` auth over local sockets and in-container loopback; `calu db up` enforces `scram-sha-256`
  (`local.harden`). Row-level security was prototyped against per-session roles and replaced by
  session keys + scoped SQL functions (`calu_client_decision`, `calu_client_token_ok`).
- **Why Codalu replaced LSP-based reference indexing (D294, D344):** benchmarking 50 real symbols
  showed word search + LLM judge was complete but noisy, while language servers had inconsistent
  readiness signals and poor cross-file/unsaved-view semantics—leading to the dedicated Rust
  indexer in `lib/codalu/` backed by targeted type-checker oracles (`ty`, `tsc`, `rust-analyzer`).
