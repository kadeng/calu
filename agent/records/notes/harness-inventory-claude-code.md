# Inventory: everything outside `src/calu/claude/` that knows something Claude-specific

An inventory for `harness-abstraction-design.md`, made on 2026-12-20 by a read-only search
agent and kept as it reported. The line numbers are those of commit `26c7285d`, whose
`src/` equals `main` at `22701d1d`; they drift as the refactoring moves code, so take them
as where to look and check each place before you rely on it. The companion is
`harness-inventory-tool-vocabulary.md`. The review in the design's appendix B found
couplings this list missed; its findings 8 and 9 name them.

All paths are relative to the repository root. Nothing was changed. Tool names (Bash, Edit, …) are left out except where they are part of a runner contract.

---

## 1. Imports of `calu.claude.*` and `claude_agent_sdk` outside `src/calu/claude/`

### Package entry `src/calu/claude/__init__.py`
It re-exports `FakeRunner`, `FakeScript`, `ClaudeRunner`, `EventSink`, `GateResult`, `HumanAnswer`, `Priority`, `ToolGate` and `Verdict`. In `src/`, no module imports `from calu.claude import ...`. Only `uitest/` does.

### Importers in `src/`
| Module:line | Names | Used for |
|---|---|---|
| `src/calu/run.py:70` | `ClaudeRunner`, `Fork` | `RunnerFactory` type (`run.py:205`); `Fork(...)` built by `_fork_point` (`run.py:1621`, `run.py:1658`) |
| `src/calu/run.py:71` | `transcripts.turn_texts`, `user_inputs` | Passed into `Session(transcript_inputs=..., transcript_texts=...)` (`run.py:1238`, `run.py:1241`) |
| `src/calu/run.py:73` | `calu.config.ClaudeConfig` | `RunnerFactory = Callable[[Path, ClaudeConfig, set[str]], ClaudeRunner]` (`run.py:205`) |
| `src/calu/run.py:1202` | `calu.claude.sdk_runner.SdkRunner` (lazy import) | The default runner |
| `src/calu/session/core.py:31` | `ClaudeRunner`, `EventSink`, `Fork`, `GateResult`, `HumanAnswer` | `runner_factory: Callable[[], ClaudeRunner]` (`core.py:141`); `self.runner: ClaudeRunner \| None` (`core.py:216`); the return types of `pre_tool_use` (`core.py:1420`), `ask` (`core.py:1437`) and `start(fork=...)` (`core.py:1108`) |
| `src/calu/session/core.py:32` | `transcripts.TurnText` | The `TranscriptTexts` protocol (`core.py:100-125`) |
| `src/calu/session/lifecycle.py:20` | `ClaudeRunner`, `Fork` | Parameter types of `start` and `_run` |
| `src/calu/session/lifecycle.py:21` | `transcripts.unwitnessed_turn` | A resume of a conversation calu never saw (`lifecycle.py:743`) |
| `src/calu/session/events.py:26` | `ClaudeRunner` | Return type of `_require_running` |
| `src/calu/session/events.py:27` | `sdk_runner.AGENT_TOOLS` | `case ToolUse() if event.name in AGENT_TOOLS` records a subagent (`events.py:269`) |
| `src/calu/session/subagents.py:27` | `GateResult`, `Verdict`, `runs_in_background` | Builds gate results (`:227-235`); `background=runs_in_background(step.tool_input)` (`:507`) |
| `src/calu/session/subagents.py:28` | `sdk_runner.AGENT_TOOLS` | `step.tool_name in AGENT_TOOLS` (`:468`, `:501`); a docstring cites `SUBAGENT_RESULT_CHARS` (`:91`) |
| `src/calu/session/tool_gate.py:27` | `GateResult`, `HumanAnswer`, `Verdict` | Gate verdicts (`:545`, `:797-800`, `:821`); human answers (`:1259`, `:1263`, `:1290`) |
| `src/calu/session/tool_gate.py:28` | `sdk_runner.HOOK_TIMEOUT_S` | Lock-wait budget inside the PreToolUse hook (`:154`, `:716`, `:725`, `:733`, `:741`, `:756`) |
| `src/calu/session/requests.py:23-29` | `ModelChangeFailed`, `PermissionModeChangeFailed`, `SideQuestionFailed`, `UsageReport`, `joined_run` | Translates the exceptions into `SessionError` (`:534`, `:625`, `:777`); fallback `UsageReport(problem=...)` (`:583`); `joined_run` matches Claude Code's replayed user text against the queue (`:1111`) |
| `src/calu/session/arc_link.py:18` | `NOT_FROM_USER_LABEL` | Turn-entry label for messages that are not the user's (`:302`) |
| `src/calu/escalations.py:36` | `HumanAnswer` | Escalation answers (`:452`, `:617`, `:637`, `:684`, `:752`, `:760`, `:839`, `:865`) |
| `src/calu/herd.py:35` | `Transcript`, `transcripts`, `user_inputs` | `with_transcripts` (`:765`); `stored_conversations` reads the transcripts (`:813`, `:848`) and calls `user_inputs` (`:862`) |
| `src/calu/cli.py:107` | `transcripts`, `user_inputs` | `cmd_list_sessions` (`:5967`, `:5979`) |
| `src/calu/web/start.py:33` | `transcripts` | `check_resume` checks that the conversation exists for the folder (`:182`) |
| `src/calu/ide/question_engine.py:26-38` | `claude_agent_sdk`: `AssistantMessage`, `ClaudeAgentOptions`, `ClaudeSDKClient`, `ClaudeSDKError`, `CLINotFoundError`, `ResultMessage`, `SdkMcpTool`, `StreamEvent`, `ToolUseBlock`, `create_sdk_mcp_server`, `tool` | Its own read-only Claude Code session (see group 7) |
| `src/calu/launch.py:273` | `importlib.util.find_spec("claude_agent_sdk")` | Finds the bundled `_bundled/claude` binary; nothing is imported |

Docstring-only references, no import: `preflight.py:7`, `gate.py:211` (`HOOK_TIMEOUT_S`, 900 s), `protocol/messages.py:878`, `protocol/messages.py:887` (`transcripts.MAX_TEXT_CHARS`), `traces/render.py:100-101`. The last one keeps its own copy, `AGENT_TOOLS = ("Agent", "Task")`.

### Reverse dependencies
`sdk_runner.py` imports Claude-specific helpers that live outside `calu/claude`:
- `calu.config`: `ClaudeConfig`, `PermissionMode`, `claude_cli_path`.
- `calu.launch`: `LAUNCH_ENV`, `RunAs`, `claude_path`, `launcher_path`.
- `calu.preflight`: `launch_permission_mode`, `settings_permission_mode`, `settings_file_sandbox_blockers`.
- `calu.plugins`: `HONESTY`, `plugin_dir`.
- `calu.context.foreign`: `SkillContentFilter`, `skill_directory`, `user_message_source`.
- `calu.reporting.system_prompt_part`.
- `calu.paths.INSIDE_SESSION_ENV`.
- `calu.checkers.policy.SHELL_TOOLS`, `unknown_tools`.

These should probably move into the adapter.

### Where the runner is built and how it reaches the session
- **`src/calu/run.py:1213-1226`** (`_run`) passes `Session(...)` a zero-argument lambda as `runner_factory`. It calls `(runner_factory or functools.partial(SdkRunner, tool_routes=session.config.tool_routes, run_as=options.run_as, briefing=BRIEFING))(options.workspace, session.config.claude, hidden | set(session.config.hidden_env))`.
  - So `SdkRunner` is chosen when `runner_factory` is None. The factory is called at every start, after `lifecycle.start` has written model, effort and `report_verbosity` into `session.config.claude` (`lifecycle.py:220-225`).
- **The `runner_factory` path:** `run.run_session` (`:973`) → `run_from` (`:1041`) → `_run` (`:1146`). `serve.Server(runner_factory=...)` (`serve.py:197`, `:217`) passes it to `run_from` (`serve.py:950-955`); `serve.serve` takes it at `:1155`. Tests and `uitest` pass a fake there.
- **`src/calu/session/lifecycle.py:268`:** `runner = session.runner = session.runner_factory()` creates a new runner per run.
- **`lifecycle.py:361-362`:** `runner.run(session, partial(events._on_runner_event, session), resume_id, fork, session_id)`. The **Session object itself is the `ToolGate`**. It implements:
  - `pre_tool_use` (`core.py:1420`)
  - `ask` (`core.py:1437`)
  - `review_write_set` (`core.py:942`)
  - `tool_succeeded` (`core.py:867`)
  - `review_subagent_result` (`core.py:1475`)

---

## 2. Configuration

### `ClaudeConfig` (`src/calu/config.py:516-653`)
| Field | Default | Meaning |
|---|---|---|
| `use_bedrock` (:556) | False | Sets `CLAUDE_CODE_USE_BEDROCK=1` for Claude Code. It also switches the checkers' default model to Bedrock (`default_model`, `default_appeal_model`) |
| `max_concurrent_subagents` (:560) | 30 | Sets `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS`; None leaves the variable alone |
| `permission_mode` (:566) | None | `PermissionMode` literal (`:512`: default/auto/acceptEdits/plan/dontAsk/bypassPermissions). None means the settings-file `defaultMode`, else "auto" |
| `require_auto_mode` (:572) | False | A PASS outside "auto" waits for a human |
| `stream_partial` (:577) | True | `include_partial_messages`, for `assistant.delta` events |
| `thinking_display` (:580) | "summarized" | `--thinking-display` |
| `model` (:583) | "opus" | Claude Code alias or model id |
| `effort` (:586) | None | `Effort` literal low…max (`:504`) |
| `report_verbosity` (:589) | "default" | Reporting instruction appended to the system prompt (`calu.reporting`) |
| `setting_sources` (:601) | user, project, local | Which of Claude Code's settings files it loads |
| `sandbox` (:610) | `SandboxConfig()` | Passed as the `--settings` JSON |
| `pass_env` (:612) | [] | Extra variable names kept by the `calu-claude` launcher. A validator (`:626-653`) refuses `PROVIDER_KEYS` and `CALU_SECRET_ENV` |

### `SandboxConfig` (`config.py:276-480`)
Claude Code's bubblewrap sandbox, sent as `{"sandbox": {...}}` through `settings()`.

| Field | Default | Meaning |
|---|---|---|
| `enabled` (:310) | True | Sandbox on or off |
| `fail_if_unavailable` (:313) | True | Claude Code refuses to start without a sandbox, and calu refuses settings-file sandbox entries |
| `allow_unsandboxed_commands` (:318) | False | Allows `dangerouslyDisableSandbox` |
| `auto_allow_bash` (:323) | False | `autoAllowBashIfSandboxed` |
| `weaker_nested_sandbox` (:327) | False | `enableWeakerNestedSandbox` |
| `excluded_commands` (:333) | [] | `excludedCommands` |
| `deny_read` (:336) | `DEFAULT_DENY_READ`, including `~/.claude/.credentials.json` and `~/.claude.json` (:191-192) | `filesystem.denyRead`, together with `calu_private_paths()` |
| `allowed_domains` (:341) | [] | `network.allowedDomains` |
| `denied_domains` (:346) | [] | `network.deniedDomains` |
| `allow_unix_sockets` (:349) | [] | `network.allowUnixSockets` |

Methods:
- `with_policy(policy)` (:355) maps `NetworkPolicy` none/proxy/full onto `allowed_domains`.
- `outside_reason(command, disable_sandbox)` (:375) writes the checker's "Sandbox:" line and models Claude Code's excluded-command pattern syntax.
- `denied_read_paths()` (:426).
- `settings()` (:439) writes camel-case keys.

`PINNED_SANDBOX_KEYS` is at `:483`.

### Other Claude-related items in `config.py`
- `ANTHROPIC_HAIKU`, `BEDROCK_EU_HAIKU`, `ANTHROPIC_OPUS`, `BEDROCK_EU_OPUS` (:44-57); `default_model(use_bedrock)` and `default_appeal_model(use_bedrock)` (:61-82). The checkers' defaults are keyed on `claude.use_bedrock`.
- `Config._fill_blank_models` (:1638) uses `self.claude.use_bedrock`.
- `Unsupervised` (:1463-1480): `remote` (RemoteTrigger, isolation "remote" in Anthropic's cloud) and `persistent` (CronCreate, `.claude/scheduled_tasks.json`).
- `worktrees` (:1519) refers to Claude Code's `EnterWorktree` tool and the isolation "worktree".
- `hidden_env` (:1558).
- `default_route` (:1567) mentions "tools a newer Claude Code adds".
- `Config.claude` (:1573).
- `PROVIDER_KEYS` (:1768), `CALU_SECRET_ENV` (:1782), `PROVIDER_KEYS_BY_PREFIX["anthropic"]` (:1796), `KEYLESS_PREFIXES` including `claude` (:1804).
- `CLAUDE_PATH_ENV = "CALU_CLAUDE_PATH"` (:1879) and `claude_cli_path()` (:1886).
- `load_secrets` (:1897) returns the names that are hidden from Claude Code.

### Readers of `config.claude.<field>` and the sandbox outside `calu/claude`
| path:line | field | What |
|---|---|---|
| `run.py:1226` | `session.config.claude` (whole) | Passed to the runner factory |
| `conversation_settings.py:121` | `claude.model_copy(report_verbosity)` | Lays the conversation's own settings over the stored ones |
| `store/config.py:219-220` | `claude.sandbox.with_policy(policy)` | Applies the project's network policy |
| `store/config.py:227` | `claude.use_bedrock` | Default model |
| `session/lifecycle.py:220-225` | `report_verbosity`, `model`, `effort` (written) | Start overrides |
| `session/lifecycle.py:368` | `use_bedrock` | Picks the error hint |
| `session/configuration.py:473-475`, `:489` | `report_verbosity` | Reload keeps `claude`; a changed level sends a note |
| `session/requests.py:259-261` | `model`, `effort`, `report_verbosity` | `SessionSnapshot` |
| `session/requests.py:628` | `model` (written) | `set_model` |
| `session/requests.py:648-649` | `report_verbosity`, `effort` | `ConversationSettingsInfo` |
| `session/requests.py:761` | `require_auto_mode` | Refuses a mode other than "auto" |
| `session/requests.py:791` | `permission_mode` (written) | Kept for later starts |
| `session/events.py:157` | `model` | Debug-log line |
| `session/events.py:409` | `model` | `store.set_claude_session(id, model)` |
| `session/events.py:426` | `use_bedrock` | Login hint |
| `session/events.py:637-638` | `model`, `effort` | Session-row metadata |
| `session/trace_files.py:195`, `:384` | `use_bedrock` | Redactor default model |
| `session/trace_files.py:213` | `model` | Trace header `claude_model=` |
| `session/tool_gate.py:662` | `claude.sandbox.outside_reason(...)` | Sandbox line for the command checker |
| `session/dependents.py:425`, `session/codalu_link.py:356`, `session/review_runs.py:1393`, `session/claude_notes.py:272`, `evals/cli.py:186`, `cli.py:7878` | `use_bedrock` | Default model of a role |
| `preflight.py:64`, `:116`, `:326`, `:549`, `:712` | `claude.sandbox.*` | Sandbox and socket warnings |
| `preflight.py:161`, `:166`, `:170` | `use_bedrock` | `configured_models` |
| `preflight.py:749` | `setting_sources` | `setting_source_warnings` |
| `preflight.py:844-845`, `:932-933`, `:961`, `:997`, `:1034` | `sandbox`, `fail_if_unavailable`, `setting_sources` | Settings-file sandbox findings and permission mode |
| `preflight.py:1065-1066` | `permission_mode` | `expected_permission_mode` |
| `preflight.py:1100` | `require_auto_mode` | `permission_mode_line` |
| `doctor.py:770` | `claude.sandbox.enabled` | `stored_sandbox` |
| `doctor.py:797` | `Config({"claude": {"sandbox": {"enabled": False}}})` | `sandbox_off_findings` |
| `cli.py:1580` | `SANDBOX_KEY = "claude.sandbox.enabled"` | `calu setup` sandbox choice (:1612, :1714, :1732, :1773) |
| `cli.py:6712-6720` | `claude.sandbox.allowed_domains` | Project network text |
| `admin.py:133-167` | `claude.sandbox.allowed_domains` | Written by `project add` |
| `ide/database.py:139` | `"claude.model"` | Excluded from the model picker |
| `ide/database.py:231-241` | `claude.model`, `effort`, `use_bedrock` | `ide.models` view |
| `web/settings.py:961-971`, `:1276`, `:1296` | `claude`, `claude.sandbox`, `claude.model` | Settings panes |
| `containers.py:632`, `:640` | `claude.sandbox.enabled` (text) | Advice |

### `src/calu/conversation_settings.py`
A conversation holds two `claude.*` keys:
- `claude.report_verbosity`: applied over the stored config by `apply`.
- `claude.effort` (`EFFORT_KEY`, `:29`): applies only from the next start, because "Claude Code fixes it when a run starts". `DEFAULT_EFFORT = "default"`.

The keys are listed in `KEYS` (:35) and `Key` (:44). They are mirrored in `protocol/messages.py:667` (`ConversationSettingSetParams.key`).

### `src/calu/briefing.py`
`BRIEFING` (:26) is appended to Claude Code's system prompt after `CLAUDE_APPEND`. Its text:
- names "This Claude Code session runs under calu…";
- explains that refusals come from a PreToolUse hook, and notes as "hook context" "through Claude Code's hooks";
- in the checkers' note, says "Claude Code's permission mode decides" (:115).

`WORKTREES` (:147) refers to isolation "worktree" and `EnterWorktree`. `settings_note` (:157) is calu's note to the main agent.

### `src/calu/reporting.py`
`claude.report_verbosity` levels, with the instructions "to Claude":
- `system_prompt_part` (:59) is appended to the system prompt.
- `change_message` (:72) is sent with `runner.send_note`. The "default" level says "Claude Code reports as it does on its own".

### `src/calu/web/settings.py`
- `MODEL_SUGGESTIONS = ("fable", "opus", "sonnet", "haiku")` (:72) are Claude Code aliases for `claude.model` (:1296).
- `MODEL_OPTIONS` (:76-95) holds `anthropic:claude-*` and `bedrock:anthropic.claude-*`. These are checker models (Pydantic AI), not Claude Code.
- `_claude_panes` (:961-975) builds the "Claude Code" sidebar section, with panes "claude" and "sandbox".

### `src/calu/ide/presets.py`
Checker model presets only (Pydantic AI strings), not Claude Code:
- `anthropic:claude-haiku-5-5` and `-sonnet-5-5` (:74-85), with `_ANTHROPIC_NOTE` saying they need `ANTHROPIC_API_KEY`;
- `bedrock:anthropic.claude-*` (:88-99) and `BEDROCK_EU_HAIKU` (:105);
- the text "Haiku through AWS Bedrock when `claude.use_bedrock` is on" (:70).

`ide/bridge.py:1561` returns `{"presets", "roles", "claude": None}`, and `ide/database.py:236` fills the `claude` block.

---

## 3. Authentication and environment of the Claude Code process

### `SdkRunner._claude_env` (`sdk_runner.py:1705-1738`)
1. Every name in `hidden_env` (checker keys, all names of calu's env file, `config.hidden_env`, DB keys) is set to `""`. The SDK cannot remove a variable, only blank it.
2. `CALU_INSIDE_SESSION=1` is set (`paths.INSIDE_SESSION_ENV`).
3. With `use_bedrock`, it sets `CLAUDE_CODE_USE_BEDROCK=1`.
4. It sets `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` (`MAX_SUBAGENTS_ENV`, :137).
5. With `run_as`, it sets `CALU_LAUNCH` to `run_as.spec(claude_path(claude_cli_path()))`, adding `pass_env` to `keep`.

Authentication itself is left alone: claude.ai login, Bedrock, Vertex, Foundry or `ANTHROPIC_API_KEY`, as configured on the machine. Note that `ANTHROPIC_API_KEY` is blanked if it comes from calu's env file (`load_secrets` hides every name in the file) but passes if it is only in the process environment.

`run()` refuses to start (`StartRefused`, :548-555) if `pass_env` names a hidden variable.

### `SdkRunner._cli_path` (:1740-1753)
With `run_as`, it returns the `calu-claude` launcher path (`launch.launcher_path`). Otherwise it returns `claude_cli_path()` (`CALU_CLAUDE_PATH`), and None lets the SDK use its bundled binary.

### Options with Claude-specific meaning (`_options`, :1394-1484)
- `cli_path`, `permission_mode=self._launch_mode`.
- Hooks: PreToolUse; PostToolUse on `Agent|Task`, `Bash` and the edit tools; SubagentStop; PreCompact.
- `system_prompt` preset "claude_code" plus `CLAUDE_APPEND`, briefing and reporting.
- `setting_sources`, `plugins` (local `code-honesty`), `settings=json.dumps(sandbox.settings())`.
- `extra_args`: `replay-user-messages`, `forward-subagent-text`, `thinking-display`.
- `include_partial_messages`, `resume`, `session_id`, `fork_session`, `resume_session_at`, `resume_drops_turn`, `env`, and `stderr` going to the log.

### `src/calu/config.py`
- `claude_cli_path()` / `CALU_CLAUDE_PATH` (:1879-1894) is set in the environment or calu's env file, never in the database (D279).
- `PROVIDER_KEYS` (:1768) are always hidden.
- `PROVIDER_KEYS_BY_PREFIX["anthropic"]` (:1796): `ANTHROPIC_API_KEY` is deliberately not in `PROVIDER_KEYS` "(which Claude Code itself may use)".
- `CALU_SECRET_ENV` (:1782).
- Bedrock defaults (:44-82).

### `src/calu/launch.py` (the `calu-claude` console script, `pyproject.toml:50`)
- Starts Claude Code as another user (D206/D207).
- `LAUNCH_ENV = "CALU_LAUNCH"` (:32).
- `DEFAULT_KEEP` (:36-60) keeps `ANTHROPIC_*`, `CLAUDE_*`, PATH, locale, proxies, certificates, `CALU_INSIDE_SESSION` and `TRACEPARENT`.
- `RunAs.spec(claude)` (:91); `LaunchSpec.claude` (:127).
- `environment()` (:161-199) builds the environment from an empty one. It sets `HOME` to the user's home, drops `CLAUDE_CONFIG_DIR` ("Claude Code's configuration directory is `<home>/.claude`"), and sets `USER`/`LOGNAME`.
- `claude_path(configured)` (:255-284) tries `CALU_CLAUDE_PATH`, then `claude_agent_sdk/_bundled/claude`, then `shutil.which("claude")`.
- `main` runs `execve(spec.claude, ...)` (:306).

### `src/calu/asuser.py`
- `resolve` (:104): the home of a bare uid is `<state_root>/claude/<uid>` (`/var/lib/calu/claude/<uid>`), where "Claude Code keeps its login and its conversations" (:154-155).
- `enter` (:239, :270) sets `os.environ["CLAUDE_CONFIG_DIR"] = <home>/.claude`, so that calu reads that user's transcripts.
- The child environment (:62-64) deliberately keeps no `ANTHROPIC_*` or `CLAUDE_*` for git and other programs.

### `src/calu/keys.py`
- `ACCEPTED_NAMES = {"ANTHROPIC_API_KEY"} | PROVIDER_KEYS` (:48): the database key store accepts the Anthropic key.
- `load` (:425-442) returns the names hidden from Claude Code, which include every database key name, including `ANTHROPIC_API_KEY` when it is stored there.

### `src/calu/wizard.py`
- Starts Claude Code's own TUI, not a session.
- `BEDROCK_ENV = "CLAUDE_CODE_USE_BEDROCK"` (:42).
- `should_ask_bedrock(environment, subscription)` (:48): asks about Bedrock when there is no subscription login, no `ANTHROPIC_API_KEY` and no `BEDROCK_ENV`.
- `LOCKED` (:176) is a `--settings` document with `permissions.defaultMode/disableAutoMode/disableBypassPermissionsMode`.
- `QUIET` (:188) = `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`.
- `command()` (:224-254) builds `claude --plugin-dir <calu-setup> --setting-sources "" --permission-mode manual --settings <LOCKED> --append-system-prompt <context> <request>`.
- `start` (:257) calls `execve`.
- `cli.cmd_wizard` (`cli.py:5250-5300`) uses `claude_path(None)` and `has_subscription`.

### `src/calu/preflight.py`
- `claude_home()` (:37) is the home whose `.claude` Claude Code reads (honours `asuser.active()`).
- `SANDBOX_TOOLS = ("bwrap", "socat")` (:49); `SANDBOX_SOCKET_NAME_LENGTH` uses `/claude-socks-` (:89).
- `bedrock_warnings` (:447) checks boto3 credentials for the checkers.
- `cli_model_warnings` (:501) reports the removed `claude:` model type.
- `setting_source_warnings` (:722-776) reads `~/.claude/settings.json` keys `hooks`, `enabledPlugins` and `env`, plus `~/.claude/CLAUDE.md`, `~/.claude/skills/` and `.claude/settings.local.json`.
- Settings-file sandbox checks: `settings_file_sandbox_findings`, `_blockers` and `_warnings` (:813-972), using `SANDBOX_*_KEYS`.
- `AUTO_MODE` (:974).
- Permission-mode helpers: `settings_permission_mode`, `launch_permission_mode`, `expected_permission_mode`, `permission_mode_line` (:978-1107).
- `user_settings_file` (:1126) honours `$CLAUDE_CONFIG_DIR`.

### `src/calu/doctor.py`
- `claude_executable()` (:92) uses `launch.claude_path(None)`.
- `claude_version()` (:109) runs `claude --version`.
- `tool_findings` (:135-180) says "Install it (https://claude.ai/install.sh) and run `claude` once".
- `sandbox_posture` (:948) runs `claude sandbox status`.
- `user_findings` (:508): "Claude Code keeps its login and its conversations in that user's home".
- `permission_mode_findings` (:840).
- `settings_file_findings` (:1193).
- Key validation `"anthropic": ("ANTHROPIC_API_KEY", "https://api.anthropic.com/v1/models", x-api-key …)` (:1222-1225), with the advice `calu keys set ANTHROPIC_API_KEY` (:1296).
- `:395`: "e.g. ANTHROPIC_API_KEY (an Anthropic subscription …)".

### `src/calu/cli.py`
- `claude_login_command` (:5308-5348) builds `claude auth login|status|logout [--claudeai|--console|--sso] [--text]`, without the checker keys. With `run_as`, it goes through the launcher with `CALU_LAUNCH`.
- `cmd_login` (:5351-5393).
- `cmd_wizard` (:5250-).
- `main` (:9374) mentions `SdkRunner.hidden_env`.

### Other modules
- `src/calu/uninstall.py`: `COMMANDS = ("calu", "calu-claude")` (:51); names Claude Code among the prerequisites it keeps (:16, :406). It does not touch `~/.claude`.
- `src/calu/setup.py`: nothing Claude Code-specific. The docstring at :29 mentions the default checker model (Haiku through Anthropic or Bedrock).
- `src/calu/run.py`:
  - module docstring :17-20 (checker keys blanked, sandbox hides `~/.config/calu`);
  - `harden_process` (:943) protects against processes that Claude Code starts;
  - `run_from` loads keys (`keys.load`, :1021) and calls `asuser.enter` (:1023-1026);
  - the runner gets `hidden | set(config.hidden_env)` (:1226).
- `src/calu/serve.py`: `keys.load` (:1189) gives the hidden names to every session; `user` sets `run_as` for every session (:146); validates `claude_session_id` as a UUID, "is no Claude session id (a UUID)" (:720-731).
- `src/calu/container_tools.py:281` `claude_login` runs `calu login --user U --status` in a container.
- `src/calu/containers.py:66` `CLAUDE_INSTALLER = "https://claude.ai/install.sh"`; `PROGRAM_NAMES["claude"]` (:74); `:198-201` checks `$HOME/.local/bin/claude`; `:476` runs the installer.
- `src/calu/ide/question.py:388-470`: `has_subscription` reads `CLAUDE_CODE_OAUTH_TOKEN` or `$CLAUDE_CONFIG_DIR|~/.claude/.credentials.json` `claudeAiOauth`; `settings_env` reads the `env` block of `~/.claude/settings.json`; `question_env` blanks `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` when a subscription is present.
- `src/calu/session/shared.py:25-38`: `CLAUDE_SETUP_HINT` ("run `claude` once … sign in (claude.ai, Bedrock, Vertex, ...) and trust the folder") and `BEDROCK_HINT` (`claude.use_bedrock`, `CLAUDE_CODE_USE_BEDROCK=1`).
- `session/events.py:111` `LOGIN_ERROR = "please run /login"` and `_hint_on_login_error` (:413-434).

---

## 4. Claude Code's own files and features that calu reads or writes outside the runner

### Settings files
- `preflight.py`: reads `~/.claude/settings.json` (or `$CLAUDE_CONFIG_DIR`), `<ws>/.claude/settings.json` and `<ws>/.claude/settings.local.json` for `permissions.defaultMode`, sandbox entries and `hooks`/`enabledPlugins`/`env`; checks `~/.claude/CLAUDE.md` and `~/.claude/skills/`.
- `doctor.py:856`, `:1166` use the same files.
- `ide/question.py:404`, `:431` read `.credentials.json` and `settings.json`.
- `wizard.LOCKED` is a `--settings` document.
- `SandboxConfig.settings()` is the `--settings` document.

### `.claude/scheduled_tasks.json`
`unsupervised.py:8`, `:63-71` (`is_scheduled_tasks`); `checkers/tool_docs.py:30` `SCHEDULED_TASKS`; `config.Unsupervised.persistent` (:1478).

### Claude Code worktrees `.claude/worktrees/<name>`
`checkouts.py:51` `WORKTREES_DIR`, `:114` `WORKTREES`; `checkers/rules.py:928-966`; `checkers/policy.py:103`; `changes.py:301`; `run_state.py:95`; `traces/finalize.py:311`; `protocol/messages.py:402`, `:571`, `:1089`, `:1692`; `tui/app.py:5345`; `tui/fake.py:697`; `honesty.py:2123`.

### Default rules
- `defaults/rules/write-deny.txt:5-6`: `(^|/)\.claude(/|$)` and `\.claude\.json$`.
- `read-deny.txt:14`: `\.claude/\.credentials\.json$`.
- `read-allow.txt:5`: comment only.

### Transcripts and their callers (D209)
`calu/claude/transcripts.py` uses the SDK's `list_sessions` and `get_session_messages`, the private `_resolve_session_file_path` (:202) and the transcript file.

| Caller | Purpose |
|---|---|
| `cli.cmd_list_sessions` (`cli.py:5967-5986`) | `transcripts(Path(here))`, `user_inputs` and `herd.with_transcripts`: lists conversations started without calu |
| `herd.stored_conversations` (`herd.py:813-880`) | Same merge, for `ide/database.py:551` (IDE session list) and `web/app.py:1740` (web start dialog) |
| `web/start.check_resume` (`web/start.py:152-188`) | Refuses to resume a conversation Claude Code does not keep for the folder |
| `run._run` (`run.py:1238`, `:1241`) | Injects `user_inputs` and `turn_texts` into the Session |
| `session/lifecycle.py:733-743` | `_unwitnessed` resume: `transcript_inputs` plus `unwitnessed_turn` |
| `session/requests.py:370-398` | `history` fills Claude's texts and thinking from `transcript_texts` |
| `session/core.py:100-125`, `:147-203` | `TranscriptTexts` protocol and constructor parameters |

Turn records carry transcript uuids: `turns.prompt_uuid` / `last_entry_uuid` (migration 0001 :1389-1395), and `AssistantText.uuid` / `UserInput.uuid` for forks (`--resume-session-at`, `--resume-drops-turn`).

### Plugins and skills
- `src/calu/plugins.py`: Claude Code plugins in `defaults/plugins/` (`code-honesty`, `calu-setup`), each with `.claude-plugin/plugin.json` (:36-43). They are loaded with `--plugin-dir` / the SDK's `plugins` option.
- `HONESTY` goes into every session; `SETUP` is used only by the wizard.
- `context/foreign.py:80-140`: `SKILL_CONTENT_PREFIX = "Base directory for this skill: "` and `SkillContentFilter` drop SKILL.md text that Claude Code injects after `Skill`. `CROSS_SESSION_MARKER` `<cross-session-message ` recognises Claude Code's cross-session messages. `RELAY_TEMPLATE` relays a message to a background subagent through `SendMessage`.

### Decoys
`src/calu/decoys.py` has no Claude Code dependency, apart from `home_directory()` (:255) = "the home of the user Claude runs as" (`asuser.active()`).

### `session/claude_notes.py`
Notes from calu to Claude: markers `#do-honesty-review` and `#honesty-appeal` in Claude's text, settings notes, and `_tell_reporting` → `runner.send_note` (:336-341). The content is not Claude Code-specific; it reaches Claude through `send_note` or through gate context (hook `additionalContext`). There is no top-level `src/calu/claude_notes.py`.

### CLAUDE.md / AGENTS.md
- `preflight.py:757` checks `~/.claude/CLAUDE.md`.
- `wizard.QUIET` keeps them out.
- `context/builder.py:24` (comment).
- `checkers/rules.py:936`, `:1552` (write rules for `CLAUDE.md`).
- `admin.py:914` (text).

calu does not write them.

### Slash commands
- In the runner: `SLASH_COMMAND` and `LOCAL_COMMAND_STDOUT` (`<local-command-stdout>`) make local commands (`/cost`, `/context`, `/compact`, `/clear`) produce `Log("Claude Code: …")`. The PreCompact hook and `status: compacting` give `COMPACTING_NOTICE`; `ConversationResetMessage` gives `CONVERSATION_CLEARED_NOTICE`.
- `tui/commands.py:440-468`: `CLAUDE_GROUP` / `CLAUDE_COMMANDS` offer `/compact`, `/clear`, `/context` and `/cost` as chat text. Unknown slash words go to Claude Code (`CLAUDE_WORD`, `is_claude_command`).
- calu's own `/model`, `/effort`, `/mode`, `/usage`, `/btw` and `/statusbar` map to protocol requests:
  - `/model` → `model.set` → `runner.set_model`;
  - `/usage` → `usage.panel` → `runner.usage_report`, which reads Claude Code's `/usage` text and the experimental `get_usage` control request;
  - `/btw` → `side.ask` → `runner.side_question`;
  - `/statusbar` → periodic side questions (`statusbar.py:4`, `:418`; `core.py:481` `ask=self.ask_side`).
- `attach.py:107`, `:464-475` (`/mode`), `:595` (`/usage`).

### Permission modes
- `protocol/messages.py:688-729`: `PermissionModeSetParams` (`mode: PermissionMode`); `SWITCHABLE_PERMISSION_MODES = ("default", "acceptEdits", "auto")` (:705, the Shift+Tab order); `REFUSED_PERMISSION_MODES` for plan, dontAsk and bypassPermissions, with Claude-specific reasons such as `~/.claude/plans` and `--dangerously-skip-permissions`.
- `runner.hook_decision(verdict, mode, require_auto_mode)` (`runner.py:167`): PASS in "auto" defers to the classifier.
- Reasoning about modes:
  - `session/requests.py:724-810` (`set_permission_mode`, `_note_permission_mode`); `session/core.py:572-578`, `:1251-1281`; `session/lifecycle.py:267`, `:318-321`; `session/events.py:209-216`.
  - `preflight.py:974-1107`; `doctor.py:840-875`, `:1164-1169`.
  - `acp/modes.py:29`, `:132-172` (`PERMISSION_OPTION_ID = "claude_permission_mode"`, `PERMISSION_CATEGORY = "_claude_permission_mode"`); `acp/adapter.py:189`, `:663`, `:758`, `:790-854`.
  - `attach.py:88`, `:217`, `:469`; `tui/commands.py:28`, `:223-225`, `:516`; `tui/app.py:64`, `:3851-3868`, `:4006`; `tui/model.py:76`, `:984`, `:1327`, `:1591`; `tui/render.py:1292-1294`; `tui/actions.py:259-274`; `tui/capabilities.py:77`, `:143-150`; `tui/fake.py:37-39`, `:482`, `:760-770`.
  - `web/app.py:93`, `:206`, `:1881`; `protocol/server.py:1462-1464`.
  - Prose about the auto mode: `checkers/model.py:18-21`, `gate.py:1284`, `session/tool_gate.py:63`, `defaults/instructions.py:16`, `wizard.py:16`.

---

## 5. Names

### Database
- `sessions.claude_session_id` (0001 :1273; index `sessions_claude_session` :1496; `GRANT UPDATE(claude_session_id)` :1947).
- `session_requests.claude_session_id` (:152; CHECK at :165).
- Function parameters: `calu_conversation_sessions(claude_session_id)` (:372); `calu_fork_point(p_claude_session_id, …)` (:474); `calu_recent_sessions` returns `claude_session_id` (:558); `calu_relay_session_request(…, claude_session_id, …)` (:571).
- 23 lines in `0001_baseline.sql`.
- Columns that hold a Claude session id under another name: `sessions.forked_from` (:1283), `temporary_rules.conversation` (0002 :16), `arc_members.conversation` (0010 :50).
- Columns that hold transcript uuids: `turns.prompt_uuid` and `turns.last_entry_uuid` (:1389-1390).
- Comments naming Claude Code: `sessions.effort` (0005), 0009 (UNJUDGED), 0010.

### Protocol fields in `protocol/messages.py`
- `claude_session_id`: `SessionHistoryParams` :867, `SessionHistoryResult` :909, `SessionSummary` :995, `SessionSnapshot` :1103, `RelaySession` :1244, `RelayStartParams` :1274; also the `session.start` result.
- `UsagePanelResult.claude_usage` :802 and `claude_usage_problem` :804.
- `ConversationSettingSetParams.key` literal with `claude.report_verbosity` and `claude.effort` :667.
- Further Claude Code concepts without "claude" in the name: `RateLimit` (five_hour, seven_day…), `TurnResult.background_tasks`, `cost_usd`, `subtype`, `AgentInfo.sdk_agent_id`, `UserInput.uuid`, `AssistantText.uuid`, `permission_mode`.

### Code-line counts (`grep -w`, `*.py`)
| Name | src | tests + uitest | extensions (ts/kt/js) |
|---|---|---|---|
| `claude_session_id` | 295 (326 as a token) | 84 | 71 |
| `claude_usage` | 9 | 4 | 11 |
| `claude_usage_problem` | 7 | 3 | 6 |
| `set_claude_session` (store method) | 5 | 55 | — |
| `_record_claude_session` | 3 | — | — |
| `claude_model` (trace header) | 3 | 1 | — |
| `ClaudeOutput` / `claude_outputs` (narrator) | 30 / 8 | 23 / 3 | — |
| `ClaudeRunner` | 28 | 0 | — |
| `ClaudeConfig` | 11 | 125 (17 files) | — |
| `claude_home` | 17 | 3 | — |
| `claude_path` / `claude_cli_path` | 9 / 8 | 10 / 3 | — |

Other tokens outside `src/calu/claude`: `claude_id` 36, `claude_notes` 24, `claude_session` 19, `claudes` 9, `claude_as_root` 7, `is_claude_command` 4, `claude_engine` 4.

`claude_session_id` by file in `src`: `store/session.py` 59, `herd.py` 41, `store/memory.py` 29, `tui/app.py` 17, `store/lineage.py` 12, `web/app.py` 11, `session/requests.py` 11, `serve.py` 10, `db/renumber.py` 10, `session_requests.py` 9, `protocol/messages.py` 9, `ide/bridge.py` 8, `traces/render.py` 7, `cli.py` 7, `run.py` 6, and about 1-5 each in 19 more files. Web templates and JS have 7 lines.

### CLI (`src/calu/cli.py`)
- `run` "start a checked Claude Code session" (:8412) with `--resume SESSION_ID` ("Claude session id"), `--continue`, `--fork`, `--fork-before-turn`, `--model` ("Claude model alias or id"), `--effort`, `--user`, `--sudo`.
- `serve` (:8488) and the `-p` first-message variant (:8562-8599) with the same flags, plus `--thinking` ("also print Claude's thinking") at :8592 and :8651.
- `login [claudeai|console|sso] --status --logout --sudo --user` (:8669-8692): Claude Code's own login.
- `wizard [--bedrock] request…` (:8697-8717).
- `list-sessions [N]` (:8801): "the last Claude sessions of this directory".
- `container serve --user` (:9303): "the user Claude Code runs as".

---

## 6. The session's use of the runner (`src/calu/session/`)

The runner is `session.runner` (`core.py:216`), created by `session.runner_factory()`. A local `runner` comes either from that or from `events._require_running(session)` (`events.py:890-903`), which raises `SessionError` when the state is stopped, failed or starting.

### Calls on the runner
| path:line | Call | Context |
|---|---|---|
| `lifecycle.py:268` | `session.runner_factory()` | New runner per start |
| `lifecycle.py:277`, `:361-362` | `runner.run(session, partial(events._on_runner_event, session), resume_id, fork, session_id)` | The run task; gate = session, sink = `_on_runner_event` |
| `lifecycle.py:286` | `runner.wait_ready()` | Start waits up to `START_TIMEOUT_S` |
| `lifecycle.py:300` | `runner.stop()` | Not ready in time |
| `lifecycle.py:434` | `session.runner.stop()` | `stop` |
| `lifecycle.py:462` | `runner.interrupt()` | `interrupt` |
| `requests.py:534` | `runner.side_question(question, history)` | `ask_side` (also the statusbar) |
| `requests.py:552` | `session.runner.context_usage()` | `usage` |
| `requests.py:585` | `session.runner.usage_report()` | `usage_panel` |
| `requests.py:625` | `runner.set_model(model)` | `set_model` |
| `requests.py:777` | `runner.set_permission_mode(mode)` | `set_permission_mode` |
| `requests.py:865` | `runner.send(text, priority, params.images)` | `send_chat` (also relay to a subagent) |
| `requests.py:972` | `runner.send(text, "next", images)` | `send_queued_now` |
| `requests.py:1072` | `runner.send(text, "later", images)` | `_release_held` after a turn (D283) |
| `requests.py:1199` | `runner.send(format_comment(comment), "next")` | `add_comment` |
| `found_changes.py:764` | `runner.send_note(LATE_NOTE.format(...))` | `_tell_late` |
| `claude_notes.py:341` | `runner.send_note(change_message(level))` | `_tell_reporting` |
| `arc_link.py:228` | `runner.send_note(delivery.text)` | `_arc_wake` |

`lifecycle.py:394` also compares identity: `if session.runner is runner`.

### Attribute reads
| path:line | Attribute |
|---|---|
| `lifecycle.py:309` | `runner.session_id` (`_record_claude_session`) |
| `events.py:820` | `session.runner.session_id` (`SessionState`) |
| `lifecycle.py:318`, `:321` | `runner.permission_mode` (initial mode before Claude Code reports one) |
| `requests.py:262` | `session.runner.agents.values()` (snapshot) |
| `requests.py:941-944` | `session.runner.agents.values()` (is a background agent running) |
| `events.py:931` | `session.runner.agents.values()` (matches `agent_id`, `sdk_agent_id` or description for SendMessage) |
| `events.py:952` | `_require_running(session).agents.get(agent_id)` (`_find_agent`) |
| `found_changes.py:271`, `:287` | `session.runner.agents.get(agent)` |
| `subagents.py:214` | `session.runner.agents.get(agent_id)` |

No session code reads `SdkRunner`-only attributes (`background_tasks`, `rate_limits`, `sink_failures`, `hidden_env`).

### The gate and its timing
The ToolGate methods are implemented by Session. Gate results carry `context`, which the hook sends as `additionalContext`, and `main_note`; ARC notes and checker remarks travel this way (`tool_gate.py:833`). `tool_gate.py` budgets against `HOOK_TIMEOUT_S` (the 900 s PreToolUse hook timeout); `gate.py:211` and `config.pause_timeout_s` (≤780 s) do the same.

### Events from the SDK runner that carry Claude-specific meaning
The runner imports `AgentsUpdate`, `AssistantDelta`, `AssistantText`, `AssistantThinking`, `Log`, `PermissionModeChanged`, `ToolFiles`, `ToolResult`, `ToolUse`, `TurnResult`, `UsageUpdate` and `UserInput`.

- **`PermissionModeChanged(mode)`**: from `init` / `status` `permissionMode` and hook inputs (`_mode_events`, :1573-1627). It comes with `Log` lines about the effective mode, including the "started in auto" warning (`_mode_logs`, :1656-1700). The session counts it in `events.py:209-216` and does not mark the session busy.
- **`UsageUpdate(rate_limits)`**: from `RateLimitEvent` (`five_hour`, `seven_day`, …) at sdk :1974-1986. The session stores it in `_rate_limits` (`events.py:332-333`) and does not mark busy (`events.py:349`).
- **`TurnResult`**: `subtype` is Claude Code's (`error_during_execution` becomes "interrupted"); also `cost_usd`, `num_turns`, `session_id`, and `background_tasks` from `background_tasks_changed` (D158). The session uses `cost_usd` and `num_turns` (`events.py:328-330`); `run.py:498` prints the background tasks.
- **`AgentsUpdate`** / `AgentInfo.background`, `sdk_agent_id`, `status`: from the Agent/Task tool call, `TaskStartedMessage` and `TaskNotificationMessage` (:1936-1953).
- **`Log` notices**: `COMPACTING_NOTICE` (PreCompact or `status: compacting`); `CONVERSATION_CLEARED_NOTICE` (`/clear`); "Claude Code: <local-command-stdout>"; the unknown-tools warning from the `init` tool list (`_unknown_tools_warning`).
- **`UserInput(source="system")`** (`NOT_FROM_USER`): task notifications, hook feedback, the interrupt marker and calu's own notes. `source="cross_session"` is a `<cross-session-message>`. The `uuid` is a transcript uuid.
- **`AssistantText.uuid`**: the transcript uuid, the fork point.
- **The `_hint_on_login_error` text match** (`events.py:111`): the session parses Claude Code's "please run /login" in `AssistantText` and `TurnResult`.

---

## 7. Other direct users of the Agent SDK

### `src/calu/ide/question_engine.py`
The editor's read-only question session (requirement 89). `question_options` (:150-196) builds `ClaudeAgentOptions` with:
- `cwd`, `model`, `effort`, `cli_path=claude_cli_path()`;
- `tools=READ_TOOLS` (`("Read", "Grep", "Glob")`), `allowed_tools` = those plus the lookup MCP tools, `disallowed_tools=NEVER_TOOLS`;
- `permission_mode="dontAsk"`;
- `system_prompt` preset "claude_code" with `append=BRIEFING`;
- `setting_sources=[]`, `mcp_servers={"editor": create_sdk_mcp_server(...)}`, `strict_mcp_config=True`;
- `env=question_env(os.environ, Path.home())`;
- `extra_args={"no-session-persistence": None}`, `include_partial_messages=True`, `max_turns=MAX_TURNS`.

`ClaudeEngine.ask` (:221-279) parses `StreamEvent` `text_delta`, `AssistantMessage` with `ToolUseBlock`, and `ResultMessage` (`result`, `subtype`, `duration_ms`, `total_cost_usd`). `interrupt` calls `client.interrupt()`. `open_session` is a context manager.

The SDK-free side is `ide/question.py`:
- constants `READ_TOOLS`, `NEVER_TOOLS` (:54), `LOOKUP_SERVER="editor"`, `DEFAULT_MODEL="opus"` (:72);
- `lookup_tool(kind)` builds the MCP tool name `mcp__editor__…` (:249);
- `has_subscription`, `settings_env`, `question_env` (:388-470);
- `claude_engine` (:580) is the `OpenEngine` default for `QuestionDesk` (:609).

### `src/calu/wizard.py`
Calls `execve` on the `claude` binary directly; there is no SDK (see group 3).

### `src/calu/statusbar.py`
No SDK. It needs only an `ask` callable (`Session.ask_side` → `runner.side_question`, which is Claude Code's `/btw`). `status_prompt` and the schedule are generic.

### Other users
- `src/calu/launch.py:273` only locates the SDK package to find the bundled `claude`.
- `cli.claude_login_command` runs `claude auth`.
- `doctor` runs `claude --version` and `claude sandbox status`.
- `containers` runs Claude's installer.
- `claude/transcripts.py` (inside the package) uses `list_sessions`, `get_session_messages` and private `_resolve_session_file_path`.
- `scripts/manual/smoke_session.py` and `hook_timeout.py` use a real CLI. `scripts/manual/spike_agycodex/` holds the earlier spike probes.

---

## 8. ARC

`src/calu/arc/link.py` (`ArcLink`) knows nothing of the runner. Its constructor (:215-240) takes callables:
- `conversation`: "Claude's session id of the session's conversation". It is the member key, so `arc_members.conversation` holds a Claude session id; a resume keeps it and a fork copies it.
- `settings`, `leaks`, `person`, `default_nick`, `names`.

`store` and `runs` are set by `run.py:1346-1350`, and `arc_changed` is driven by notifications.

The session side, `src/calu/session/arc_link.py`, needs three things:
1. **Reading the agent's `/arc` lines.** `events.py:206` checks `ARC_PREFIX in event.text` on the main agent's `AssistantText` (`agent_id is None`) and calls `_arc_said` → `session.arc.agent_text(text)` (:140-144).
2. **Delivering notes.**
   - Piggy-backed on the next checked tool call of the main agent: `tool_gate.py:833` `_take_arc_note` goes into `GateResult.context` (hook additional context).
   - Or, in an idle session, `_arc_wake` → `runner.send_note(delivery.text)` (:218-228), which starts a turn.
3. **Confirming arrival.** `_arc_arrived` (:166-197) searches the `UserInput` text (`source != "user"`) that the runner reports when Claude Code replays the note, then settles the read cursors.

What is specific to Claude Code:
- the note's round trip depends on the runner replaying `send_note` and hook-context text as `UserInput(source="system")` (Claude Code's `replay-user-messages`);
- the member identity is the Claude session id;
- `NOT_FROM_USER_LABEL` / `CROSS_SESSION_LABEL` wording ("another Claude session");
- the `begin_run`, `sync` and `forked` flow in `lifecycle.py:312-316` depends on Claude Code fork semantics.

The protocol itself (`ArcCommandParams`, `ArcMessage`) is neutral.

---

## 9. Tests

### Construct `SdkRunner` or feed it SDK message objects
| File | Tests |
|---|---|
| `tests/unit/test_sdk_runner.py` | 35 |
| `tests/unit/test_sdk_translation.py` | 15 |
| `tests/unit/test_streaming.py` | 5 |
| `tests/unit/test_runner_contract.py` | 18; 2 parametrized; uses both `SdkRunner` and `FakeRunner`; imports `ResultMessage`, `SystemMessage`, `UserMessage` |
| `tests/unit/test_runner_provenance.py` | 18; both runners |
| `tests/unit/test_credentials.py` | 13; `SdkRunner(...)._claude_env()` at :119, :127 |
| `tests/unit/test_launch.py` | 12; `_claude_env` and `_options` with `run_as`, :128-191 |
| `tests/unit/test_preflight.py` | 46; sandbox blockers at :85, :590 |
| `tests/unit/test_unsandboxed.py` | 6 |
| `tests/root/test_privileges.py` | 13; `_claude_env` with `run_as`, :106-117 |
| `tests/unit/conftest.py` | Sets `SdkRunner.home` to an empty dir (:22) |

Other files that use `claude_agent_sdk` directly: `test_ide_question.py` (26), `test_transcripts.py` (12), `test_doctor.py` (28), `test_startup_imports.py` (8; checks the SDK is not imported at start-up).

### Use `FakeRunner` / `FakeScript`
`tests/unit/helpers.py:12`, `:134-166` define `make_session(...)`, which builds `lambda: FakeRunner(script, workspace)`. 41 test files call `make_session`, 54 import the helpers, and 52 test files reference `calu.claude`.

Direct `FakeRunner` users (test counts):
- unit: `test_session.py` 81, `test_honesty_session.py` 121, `test_protocol_server.py` 41, `test_ide_bridge.py` 18, `test_write_attribution.py` 17, `test_serve_one_per_directory.py` 12, `test_protocol_side_usage.py` 11, `test_permission_mode.py` 10, `test_fake_runner.py` 9, `test_tui_process.py` 7;
- db: `test_run.py` 21, `test_serve.py` 20, `test_web_live.py` 9, `test_protocol_tokens.py` 8, `test_honesty_session.py` 4, `test_run_signals.py` 2, `test_hidden_env.py` 1;
- browser: `test_web_live_ui.py` 12, `test_web_pane_layouts.py` 2;
- plus `test_runner_contract.py` 18 and `test_runner_provenance.py` 18.

The db and browser tests inject through `run.run_session` / `serve(runner_factory=...)`. `ClaudeConfig` appears on 125 test lines in 17 files.

Related tests (counts): `test_login.py` 6, `test_login_hint.py` 2, `test_wizard.py` 14, `test_transcripts.py` 12.

### Live tests (`-m live`, `pyproject.toml:100`: "needs a real `claude` CLI and/or real model API keys")
Only two start a real `claude`:
- `tests/unit/test_runner_live.py`: 1 test, `SdkRunner` plus `Session`, sandbox on, needs `bwrap` and `socat`.
- `tests/unit/test_ide_question_live.py`: 1 test, question engine.

The other live files only call model APIs: `test_checkers.py`, `test_honesty_appeal.py`, `test_honesty_chain_live.py`, `test_subagent_context.py`, `test_privacy_live.py`, `test_instruction_evals_live.py`, `test_codalu_*_live.py`, `test_dependents_live.py`.

`tests/root/test_root_setup_and_serve.py:275-331` (root marker) uses a **stand-in `claude`** script, set through `CALU_CLAUDE_PATH`, that answers the SDK's control protocol and prints "2.1.319 (Claude Code)".

### `uitest`
- `uitest/fake_server.py`: `ScenarioRunner(FakeRunner)` (:1131) and `make_runner(workspace, _config: ClaudeConfig, _hidden)` (:1202). It is passed to `serve(url, options, runner_factory=make_runner, checker_models=fake_models())` (:1279) and imports `EventSink` and `ToolGate` (:132).
- `uitest/rootbox/fakecalu.py`: `make_runner` (:51-68) returns a `FakeRunner(FakeScript.load(...))` for a script file (env `SCRIPT_ENV`), else `fake_server.make_runner`. `main` (:71-83) replaces `calu.cli.serve_sessions` and `calu.cli.run_session` with `functools.partial(..., runner_factory=make_runner, checker_models=fake_models())`.
- `uitest/tui_server.py:44` builds `FakeScript`s.

---

## 10. Claude-specific items that fit none of the groups

- **Agent SDK dependency and project metadata:** `pyproject.toml:25` `claude-agent-sdk>=0.2.164`; the description and keywords (:4, :9).
- **Process hardening:** `run.harden_process` (`run.py:943`) exists because unsandboxed processes started by Claude Code (hooks, MCP servers) run as the same user.
- **Narrator naming:** `context/narrator.ClaudeOutput` and `run_state.claude_outputs` ("Claude's thinking and text before a call") are generic but named after Claude. So are `gate.py:180`, `:459-461` and `arc_link.py:20`.
- **Unknown-tool routing:** `checkers/policy.unknown_tools`, `SHELL_TOOLS`, `tool_routes` and `default_route` assume Claude Code's tool set, including "tools a newer Claude Code adds" (`config.py:1567`). This is the other agent's area, but the runner's `_unknown_tools_warning` depends on it.
- **Relay to background subagents:** `context/foreign.RELAY_TEMPLATE` tells the main agent to use `SendMessage` with Claude Code's `sdk_agent_id` (`requests.py:855-864`).
- **Checker instruction files** in `src/calu/defaults/checkers/**.md`, `defaults/evals/*.yaml` (including `auto_mode_cases.yaml`) and `defaults/instructions.py:16` describe Claude Code, its auto mode, hooks and tools. `defaults/container/Dockerfile` installs Claude Code.
- **`calu.disguise`** treats `calu-claude` as a name variant (:41).
- **Model alias in protocol docstrings:** `SessionStartParams` and `ModelSetParams` (`messages.py:95-99`, `:639-650`) fix `model` as "a Claude Code alias ("fable", "opus", "sonnet", "haiku") or a model id". `effort` "default" means "Claude Code's default".
- **Uncaught Claude-specific errors:**
  - Claude Code's fork rejection text is parsed in `session/lifecycle.py:62` (`FORK_REJECTED = "Resume rejected by --resume-drops-turn:"`) and `:66` (`FORK_HINT`).
  - The "please run /login" text is parsed in `events.py:111`.
- **`run.py` console output** (`:381`, `:498`, `:525`) prints Claude Code's limit, background-task and permission-mode texts.
- **Containers:** `container_tools.claude_login` (:281), plus Claude Code's sandbox namespace checks (`containers.py:610-645`, `container_tools.py:310`, `:512`).
- **ACP adapter** (`acp/adapter.py:361`): "Claude Code does its own" filesystem and terminal work, so it ignores the client's fs and terminal capabilities.
- **Front ends:** `tui` (`_render_claude_status`, `CLAUDE_COMMANDS`), the web templates (`session.html`, `live.html`, `fleet.html`, `pane.js`) and the IDE extensions (71 lines with `claude_session_id`, 11 with `claude_usage`, 7 with `CLAUDE_COMMANDS`) show Claude-specific fields.
- **Model choice:** `models.py:536` (`anthropic.claude` Bedrock check) and `model_choice.py:48`, `:126` (`BEDROCK_FALLBACK_PROFILE`) concern checker models on Bedrock. They are not Claude Code, but they are keyed on `claude.use_bedrock` through `default_model`.
