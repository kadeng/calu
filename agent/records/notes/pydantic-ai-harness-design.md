# Calu's own coding harness on Pydantic AI

Design for Phase 3 of requirement 119 (2026-12-21). Status: **implemented and passed Gate 3**
on `feature/harness-abstraction` (`9b73dcaf`, `test-plan.md` §BA). It builds on the harness
abstraction in `harness-abstraction-design.md` (which runs Claude Code, Antigravity CLI, and
calu's own Pydantic AI harness behind `calu.harness.api`).

The goal: give calu a coding harness of its own built on Pydantic AI (`calu.harness.pydantic_ai`
wrapped by `calu.harness.adapters.pydantic_ai`), so users can run supervised sessions on models
outside Claude Code and `agy` — Anthropic API, Bedrock, Mistral, Fireworks, OpenAI API, local
Ollama, and (once Q37 settles OAuth storage) `openai-chatgpt` — while keeping calu's supervision
gate in-process.

## 1. Why build this, and what gets simpler

With Claude Code and `agy`, calu sits *outside* the agent's tool loop:

- Claude Code talks over `stream-json` and runs our gate inside SDK hook callbacks with a
  900-second timeout budget.
- `agy` runs an external `calu-hook` subprocess (~68 ms per event) and needs a second ACP
  permission gate (`"toolPermission": "strict"`) because user hooks fail open.

When calu owns the agent loop, every tool is an async Python function inside calu's process.
Before executing a command or touching a file, the tool calls `ToolGate.pre_tool_use` directly:

    calu Session ──► PydanticAiRunner ──► CodingAgent (pydantic_ai.Agent)
         ▲                                       │ calls tool
         │                                       ▼
         └────────── ToolGate (in-process) ◄── Toolset (shell, read_file, edit_file,
                                               write_file, glob_files, grep_files, ask_user)

Three problems disappear immediately:

1. **No hook process, no timeout, no fail-open path.** `gate_budget_s` is `None`. A human can
   take an hour to answer an escalation without timing out a hook, and a bug in a tool raises
   instead of running unapproved work.
2. **Keys never enter the shell's environment.** Because calu's process makes the model API calls
   and `shell` strips `PROVIDER_KEYS`, `CALU_SECRET_ENV`, `ANTHROPIC_API_KEY`, `BASH_ENV`, and
   `config.hidden_env`, supervised commands never see provider API keys.
3. **Exact `fork_at_turn` and neutral tool shapes.** Because we own the conversation history
   and the tool schemas, forking before turn N slices the stored per-turn deltas cleanly, and
   `edit_file` applies `FileChange.result` directly so pre-check diffs and disk writes can
   never disagree.

The tradeoff is real: calu owns the agent loop's ergonomics (prompting, compaction, shell
sandboxing, and tool error messages). To keep v1 simple and auditable, we ship 7 core tools
and defer subagents (`subagents=False`) and background daemon commands to v1.1.

## 2. Package layout and boundaries

Package names are fixed:

| Package | Responsibility | Allowed imports |
|---|---|---|
| `calu.harness.pydantic_ai` | The standalone coding agent: `loop.py` (`CodingAgent`), `tools.py` (7 workspace tools with in-process `ToolGate` + symlink confinement), `sandbox.py` (bubblewrap shell builder & clean env), `storage.py` (JSONL per-turn delta store), `prompts.py` (system prompt + `AGENTS.md` + `honest-code` skill) | `pydantic_ai` (lazily in `loop.py` / `storage.py`), `calu.harness.api`, `calu.plugins`, `calu.paths`, `calu.configbase`, stdlib |
| `calu.harness.adapters.pydantic_ai` | Thin adapter implementing `calu.harness.api`: `config.py` (`PydanticAiConfig`, `PydanticAiSettingsBridge`), `vocabulary.py` (`PydanticAiVocabulary`), `tool_docs.py`, `archive.py` (`PydanticAiArchive`), `runner.py` (`PydanticAiRunner`), `harness.py` (`PydanticAiHarness`) | `calu.harness.api`, `calu.harness.pydantic_ai` (lazily inside `runner.py` so `harness.py`, `config.py`, and `archive.py` never import `pydantic_ai`) |

Two import invariants keep startup fast and boundary checks green:
- `calu/harness/pydantic_ai/__init__.py` and `calu/harness/adapters/pydantic_ai/__init__.py` stay
  empty; `PydanticAiHarness.runner()` imports `PydanticAiRunner` lazily, and `storage.py`
  imports `ModelMessagesTypeAdapter` lazily inside turn save/load so `PydanticAiArchive` stays
  stdlib-only. Both packages are added to `test_startup_imports.py`.
- `tools.py` takes typed Python function parameters directly (never `.get("old_string")` dict
  lookups) so `test_harness_boundaries.py` stays clean without weakening AST rules.

## 3. Toolset, vocabulary flags, and in-process gate contract

Every tool maps 1:1 onto `calu.harness.api.tools.ToolCall` with explicit `Flag`s and `PathUse`:

| Tool | Parameters | `ToolKind` & `Flag`s | `PathUse` / Payload |
|---|---|---|---|
| `shell` | `command: str`, `description: str = ""`, `timeout_s: int = 120` | `COMMAND` | `Command(line=command, description=description, timeout_ms=timeout_s*1000)` |
| `read_file` | `path: str`, `offset: int = 1`, `limit: int = 500` | `READ`; `UNCHECKED_BY_DEFAULT \| NEVER_EXECUTES \| WRITES_NO_PROJECT_FILE` | `FileRead(paths=(path,), first_line=offset, line_count=limit, reads_contents=True)`, `PathUse(path, write=False)` |
| `edit_file` | `path: str`, `old_string: str`, `new_string: str`, `replace_all: bool = False` | `EDIT` | `FileChange(path=path, replacements=(Replacement(old_string, new_string, every=replace_all),), text_edit=True)`, `PathUse(path, write=True)` |
| `write_file` | `path: str`, `content: str` | `EDIT` | `FileChange(path=path, whole=content, text_edit=True)`, `PathUse(path, write=True)` |
| `glob_files` | `pattern: str`, `path: str = "."` | `SEARCH`; `UNCHECKED_BY_DEFAULT \| NEVER_EXECUTES \| WRITES_NO_PROJECT_FILE` | `FileRead(paths=(path,), pattern=pattern, pattern_is_glob=True, reads_contents=False)`, `PathUse(path, write=False, recursive=True)` |
| `grep_files` | `pattern: str`, `path: str = "."`, `glob: str = ""` | `SEARCH`; `UNCHECKED_BY_DEFAULT \| NEVER_EXECUTES \| WRITES_NO_PROJECT_FILE` | `FileRead(paths=(path,), pattern=pattern, only_files=glob or None, reads_contents=True)`, `PathUse(path, write=False, recursive=True)` |
| `ask_user` | `questions: list[{question, header?, options?, multi_select?}]` | `QUESTION`; `NEVER_EXECUTES \| WRITES_NO_PROJECT_FILE` | `questions=tuple[Question, ...]` |

`PydanticAiVocabulary.whole_file(path, content)` returns `("write_file", {"path": path, "content": content})`,
and `isolation_note(call, config)` describes whether `shell` runs inside bubblewrap or directly
as the OS user.

### Exact in-process gate & post-hook sequence

Getting the ordering right prevents lock races and spurious chat messages:

1. Construct `Step(tool_name=..., tool_input=..., cwd=str(workspace), tool_use_id=call_id, harness="pydantic_ai")` and emit `ToolUse`.
2. Call `decision = await gate.pre_tool_use(step)`. If `decision.main_note` is set, queue it as a
   `NOT_FROM_USER` note for the next model request.
3. On `Verdict.DENY`: emit `ToolResult(is_error=True, content=decision.reason)` and return a
   refusal message to Pydantic AI without running the tool.
4. On `Verdict.ASK`: await `answer = await gate.ask(step)`.
   - **Special case for `ask_user` (`ToolKind.QUESTION`)**: `EscalationDesk` returns human
     question answers with `allow=False, answer=<text>`. So when `tool_name == "ask_user"`,
     check `if not answer.cancelled and answer.answer:` -> emit `ToolResult(is_error=False, content=answer.answer)`
     and return `answer.answer` directly to the model.
   - For every other tool: if `answer.cancelled or not answer.allow`, emit
     `ToolResult(is_error=True, content=reason)` and return the denial without running.
5. On `Verdict.ALLOW`, `Verdict.PASS` (PASS == ALLOW here), or allowed `ASK`:
   - Execute the tool.
   - **BEFORE emitting `ToolResult`** (matching `SdkRunner`, `FakeRunner`, and `AntigravityRunner`,
     because `Session` releases call locks and runs `snapshot_after` on `ToolResult`!):
     - For `shell` (even on non-zero exit, since a failing command can still write files): call
       `note = await gate.review_write_set(step)`. If `note`, emit `UserInput(text=note, source=NOT_FROM_USER)`
       and include `note` in the tool return so the model sees it immediately.
     - For `edit_file` / `write_file` when execution succeeded: call `await gate.tool_succeeded(step)`.
   - Emit `ToolResult(tool_use_id=call_id, content=output, is_error=failed)`.
   - Append any silent per-call context (`decision.context`, `answer.note`) to the tool return
     string **without** emitting `UserInput(source=NOT_FROM_USER)` (matching Claude Code's
     `additionalContext` and preventing chat spam).

### In-process file confinement & ReDoS safety

Because the 5 file tools run inside calu's process (outside `bwrap`), every path is confined to
`workspace.resolve()` before opening:
- Resolve symlinks on existing paths (and on the deepest existing ancestor for `write_file`) and
  reject any path escaping `workspace.resolve()` or landing inside `calu_private_dirs()`.
- Enforce bounded reads (`MAX_READ_BYTES = 256 KiB`, `MAX_GLOB_RESULTS = 500`, `MAX_GREP_HITS = 200`)
  and reject non-UTF-8 binary files cleanly.
- Run regex matching in `grep_files` inside a short-timeout worker subprocess (reusing
  `calu.checkers.tools`'s bounded pattern approach) so catastrophic regex backtracking cannot
  freeze calu's event loop or heartbeats.

## 4. Sandboxing shell commands (`sandbox.py`)

`shell` runs `/bin/bash --noprofile --norc -c <command>` (never `-l`, which would source login
profiles and re-export stripped API keys!). Environment construction strips
`PROVIDER_KEYS | CALU_SECRET_ENV | {"ANTHROPIC_API_KEY", "BASH_ENV"} | hidden_env` (and
validates `pass_env` so secret variable names cannot be passed through) and always sets
`CALU_INSIDE_SESSION=1`.

When `pydantic_ai.sandbox` is True, `sandbox_prefix(workspace, network=...)` builds a bubblewrap
command with mounts in strict order:
1. `--ro-bind / /`, `--dev /dev`, `--proc /proc`, `--tmpfs /tmp`
2. `--bind <ws> <ws>` **after** `--tmpfs /tmp` (so workspaces under `/tmp`, like pytest
   `tmp_path`, stay writable!)
3. Hide sensitive host paths **after** `--bind <ws> <ws>`: every existing path in
   `calu_private_paths()`, `DEFAULT_DENY_READ` (`~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.netrc`,
   `~/.claude/.credentials.json`, etc.), `~/.gemini/antigravity-cli`, and `/etc/calu` — using
   `--tmpfs <dir>` for existing directories and `--ro-bind /dev/null <file>` for existing
   regular files.
4. `--unshare-pid --unshare-ipc --die-with-parent --new-session`, plus `--unshare-net` when
   `sandbox_network` is False, and `--chdir <ws>`.

Probed once per runner with the actual prefix. If `bwrap` cannot start and
`sandbox_fail_if_unavailable` is True, `shell` refuses the command with a clear error. When
running unsandboxed (`sandbox=False` or `sandbox_fail_if_unavailable=False`), the child starts
in its own process group (`start_new_session=True`) and timeout / `interrupt()` kills the entire
process group (`os.killpg`) so no orphan subprocess holds pipes open.

## 5. Agent loop, notes, steering, compaction, and interrupts (`loop.py`)

- **Sequential turn worker** driven by `send(text, priority, images)` and `send_note(text)`:
  - `send(text, "later", images)` appends to the turn queue; `send(text, "next", images)`
    pushes to the front of the turn queue. When dispatched, emits
    `UserInput(text=text, source="user", uuid=prompt_uuid)` and runs `CodingAgent` with the
    current `message_history`.
  - `send_note(text)`: when idle, starts a turn delivering `text` as a framed automatic note in
    a `UserPromptPart` (required by Anthropic/Bedrock/Gemini, which reject requests with no
    trailing user-role message after a `ModelResponse`) and emits
    `UserInput(text=text, source=NOT_FROM_USER)` (never `"user"`!). When busy, queues `text`
    at the front of the turn queue with `source=NOT_FROM_USER` so it delivers immediately after
    the active turn and emits `UserInput(text=text, source=NOT_FROM_USER)` upon delivery —
    satisfying ARC's exact-text delivery check (`arc_link._arc_arrived`).
- **Events & resilience**: each model text block emits `AssistantText(text=..., agent_id=None)`;
  thinking parts emit `AssistantThinking`; each finished turn emits exactly one `TurnResult`.
  Sink exceptions are caught and logged so they never abort the stream.
- **Interrupt safety**: `interrupt()` cancels the active turn's `anyio.CancelScope`, kills any
  running `shell` process group, and rolls back the partial turn from `message_history` (so no
  dangling `ToolCallPart` without a `ToolReturnPart` ever corrupts the next turn), then emits
  one `TurnResult(is_error=False, num_turns=1, result="Interrupted.")`.
- **Between-turn compaction**: after a turn completes, if `len(message_history) > config.compact_after_messages`,
  drop middle turns while preserving Turn 1 through its final non-tool `ModelResponse` and the
  most recent complete turns — guaranteeing strict `ModelRequest`/`ModelResponse` alternation
  and intact tool-call/tool-return pairs.

## 6. Conversation storage, resume, and exact `fork_at_turn` (`storage.py`, `archive.py`)

Each conversation writes an append-only JSONL file at
`$XDG_STATE_HOME/calu/pydantic_ai/conversations/<uuid>.jsonl` (mode `0600`, conversation IDs
validated as UUIDs via `normalize_id` to prevent path traversal):

- Line 1 (header): `{"type": "header", "conversation_id": ..., "workspace": ..., "created_at": ...}`
- Per turn `N`: `{"type": "turn", "turn": N, "prompt_uuid": ..., "source": "user"|"system", "user_text": ..., "assistant_text": ..., "new_messages": <serialized delta>}`

Storing **per-turn `new_messages` deltas** keeps file size $O(N)$ instead of $O(N^2)$ and
decouples storage from in-memory compaction:
- **Resume (`resume_id`)**: concatenates `new_messages` across all stored turns.
- **Fork (`Fork(before_turn=None)`)**: copies all turns into a new UUID conversation.
- **Exact `fork_at_turn` (`Fork(before_turn=N)`)**: loads turns `1 .. N-1` into a new UUID
  conversation, raising `ForkRefused` if `N < 1` or `N > total_turns`.
- **`PydanticAiArchive`** implements `ConversationArchive` using stdlib `json` only (never
  importing `pydantic_ai`), returning `user_inputs()` filtered to `source == "user"` and
  `turn_texts()` keyed by `prompt_uuid`.

## 7. Configuration and capabilities (`config.py`, `harness.py`)

New `Config.pydantic_ai` section (`PydanticAiConfig`), added alongside `claude` and
`antigravity` in `Config`, with `HarnessName = Literal["claude", "antigravity", "pydantic_ai"]`:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `model` | `str` | `"anthropic:claude-haiku-5-5"` | Pydantic AI model string (`anthropic:...`, `bedrock:...`, `mistral:...`, `fireworks:...`, `openai:...`, `ollama:...`) |
| `effort` | `Effort \| None` | `None` | Reasoning effort (`low`, `medium`, `high`, `max`) where supported |
| `report_verbosity` | `ReportVerbosity` | `"default"` | `"default"`, `"technical"`, or `"detailed"` |
| `sandbox` | `bool` | `True` | Run `shell` commands inside bubblewrap |
| `sandbox_fail_if_unavailable` | `bool` | `True` | Refuse `shell` commands when `sandbox=True` and `bwrap` cannot start |
| `sandbox_network` | `bool` | `False` | Allow outgoing network inside `bwrap` (`with_network_policy("none")` forces `False`) |
| `max_requests_per_turn` | `int` | `40` | Pydantic AI `UsageLimits(request_limit=...)` safety cap per turn |
| `compact_after_messages` | `int` | `60` | Between-turn structural compaction threshold |
| `pass_env` | `list[str]` | `[]` | Extra non-secret env variable names preserved for `shell` |

Capabilities declared by `PydanticAiRunner`:
- `side_questions=False`, `usage_report=False`, `context_usage=False`, `rate_limits=False`
- `model_switch=True`, `efforts=("low", "medium", "high", "max")`, `modes=()`, `own_approval=False`
- `subagents=False`, `background_subagents=False` (deferred to v1.1 for simplicity)
- `fork_at_turn=True`, `images=True`, `partial_text=False`, `thinking=True`
- `foreign_conversations=False`, `code_questions=False`, `run_as_user=False`, `own_sandbox=config.sandbox`

## 8. What v1 deliberately leaves out

- **Subagents & background daemon commands**: deferred to v1.1 (`subagents=False`) so v1 ships
  a clean, rock-solid 7-tool loop without nested cancellation or subagent refusal complexity.
- **Interactive `openai-chatgpt` OAuth flow**: Pydantic AI 2.66's `OpenAIChatGPTProvider` has
  no process-global token cache and requires an application-supplied `credential_source`. Until
  Q37 decides where calu persists refreshed OAuth tokens, v1 supports API-key, Bedrock, Ollama,
  and Test/Function models.
- **MCP servers inside the agent** and **context window max-token guessing**: kept out for a
  small trusted tool surface and honest capability reporting.

## 9. Open questions for the owner (`PLAN.md` §11: Q36, Q37)

1. **Q36 — Real-model smoke test & budget**: Automated tests run on Pydantic AI's `TestModel`
   and `FunctionModel`. Which real model and cost cap should we use for the first live run?
2. **Q37 — `openai-chatgpt` OAuth token storage**: Persist/refresh `openai-chatgpt` OAuth
   tokens in calu's encrypted database store (via a `SessionSpec` handle) or a mode-0600 file
   under `$XDG_CONFIG_HOME/calu/`?

## Appendix: Design review findings applied

Reviewed read-only on 2026-12-21 against `harness-abstraction-design.md`, `calu.harness.api`,
`calu.refindex.launch`, `session/`, `gate.py`, and `test_harness_boundaries.py`. All 15
findings were incorporated above before implementation:
1. Run `review_write_set` / `tool_succeeded` **before** emitting `ToolResult` (preserving lock & snapshot ordering).
2. Handle `ask_user` (`HumanAnswer(allow=False, answer=...)`) as a successful answer, not a denial.
3. Add `NEVER_EXECUTES` and `WRITES_NO_PROJECT_FILE` flags to `read_file`/`glob_files`/`grep_files`/`ask_user`, plus explicit `PathUse` and `isolation_note`.
4. Suppress `UserInput(NOT_FROM_USER)` for silent `decision.context`/`answer.note`; deliver idle `send_note` as a framed `UserPromptPart` for strict provider APIs; emit `UserInput(source="user")` on `"next"` steering.
5. Store `prompt_uuid` and `source` per JSONL turn, use UUIDs + `normalize_id`, fix `ReportVerbosity` to `"technical"`, wire `with_network_policy("none")`.
6. Correct §8/§9 about `openai-chatgpt` requiring a calu-owned `credential_source` (Q37).
7. Use `/bin/bash --noprofile --norc -c`, strip `BASH_ENV`, set `CALU_INSIDE_SESSION=1`, hide `DEFAULT_DENY_READ` + `/etc/calu` using `--ro-bind /dev/null` for regular files and `--tmpfs` for dirs, bind workspace after `/tmp` and before hide mounts, and kill process groups on unsandboxed timeout/interrupt.
8. Add workspace symlink confinement on all 5 in-process file tools and bounded subprocess regex execution for `grep_files`.
9. Enforce strict `ModelRequest`/`ModelResponse` alternation in between-turn compaction and roll back partial turns on `interrupt()`.
10–15. Keep `pydantic_ai` imports lazy for startup speed, use typed tool args to satisfy AST boundary checks, store $O(N)$ `new_messages` deltas, defer `spawn_subagent` to v1.1 (`subagents=False`), set `context_usage=False` and `foreign_conversations=False`.
