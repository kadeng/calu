# Calu's own coding harness on Pydantic AI

Design for Phase 3 of requirement 119 (2026-12-21). Status: **implemented** on
`feature/harness-abstraction`. The review of the branch (`harness-review-2026-12-21.md`) changed
parts of it; sections 1 to 7 say what the code does now. It builds on the harness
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
- `agy` starts a hook program of ours for every event (about 70 ms) and needs a second ACP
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
sandboxing, and tool error messages). To keep v1 simple and auditable, we shipped 7 core tools
and left out background daemon commands; the todo list and subagents came later.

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
- Resolve every link and reject a path that leaves the project or lands in one of calu's own
  directories (`confine_path`).
- **A search reads exactly the files the rules were shown.** The rule engine lists the files a
  search reads without the ones git ignores. When `grep_files` walked everything instead, it
  printed a `.env` that `read_file` has to ask for. So `glob_files` and `grep_files` take their
  files from the same function (`calu.checkers.search.searched_files`) and skip symbolic links.
- Reads are bounded: 256,000 characters of a file, 500 names, 200 matching lines. A file that
  isn't UTF-8 text is refused.
- `grep_files` matches in a small program of its own (`grep_child.py`) that's killed after 10 s,
  so a regular expression that backtracks forever can't freeze calu.

## 4. Sandboxing shell commands (`sandbox.py`)

`shell` runs `/bin/bash --noprofile --norc -c <command>` (never `-l`, which would source login
profiles and re-export stripped API keys!). Environment construction strips
`PROVIDER_KEYS | CALU_SECRET_ENV | {"ANTHROPIC_API_KEY", "BASH_ENV"} | hidden_env` and always
sets `CALU_INSIDE_SESSION=1`. AWS credentials stay, as they do for Claude Code; `hidden_env`
takes them out.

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

calu tries the real prefix once per runner. If `bwrap` can't start, every command is refused
with the reason, and the agent is told to tell the user. There's no setting for "run without a
sandbox if it doesn't work": with one, a session ran unprotected while the checkers were told
otherwise. `sandbox = false` is the way to run without it, and the checkers then read that there
is none. A Docker container that masks `/proc` is a place where `bwrap` can't start.

A command has a process group of its own, which is killed as a whole when its time is up or the
turn is interrupted. Of its output calu keeps the first 8 KB and the last 24 KB, however much it
prints.

**The project's network policy.** "full" opens the network, "none" and "proxy" close it, and
without a policy `sandbox_network` decides. "proxy" can't be done here, because this harness has
no filtering proxy, and closing is the safe reading of it.

## 5. Agent loop, notes, steering, compaction, and interrupts (`loop.py`)

    send("next"), send_note ──► a turn runs?  yes ► into the turn, before the model's next request
                                              no  ► the queue
    send("later")           ──► the queue ──► one turn after another

- **Steering.** A message for now goes into the running turn with Pydantic AI's
  `AgentRun.enqueue`, and is reported as `UserInput` once the turn has taken it. If the turn ends
  first, the message opens the next one. Waiting for the end of the turn would be useless here: a
  turn can be 60 requests long.
- **calu's notes** take the same way, framed as an automatic note and reported with
  `NOT_FROM_USER`, never as the user's words. ARC's delivery check rests on that report.
- **Whatever a turn did stays in the conversation**, however it ended: finished, interrupted,
  failed, or at the request limit. The files it wrote are still there, so an agent that has
  forgotten the turn answers "go on" with "what was I doing?". An interrupt can leave a tool call
  without a result, which Pydantic AI refuses before a new prompt; `repair_messages` closes those
  before the turn is kept. The interrupted call itself is reported with a result ("Interrupted."),
  because the session holds its locks until it hears one.
- **Events.** Each text is an `AssistantText` with an id, which a fork needs. Each turn ends with
  one `TurnResult`, whose `result` is the agent's last text: that's the answer the checkers read.
- **Prompt cache.** Every request sends the whole conversation, so its price depends on how much
  of it the provider has cached. The agent asks Anthropic and Bedrock for a cache of one hour
  (`CACHED_FOR`, appendix A), and gives Mistral and OpenAI the conversation's id as the cache
  key. The system prompt and the tools never change within a session, because either change
  would invalidate everything after it. `scripts/manual/measure_prompt_cache.py` measures the
  result.
- **Long conversations** are compacted, also in the middle of a turn (`compaction.py`). The
  limit is the lowest of `compact_at_tokens`, 85% of the context window, and Claude Code's own
  limit if we take over its settings.

      over the limit ──► 1. the model sums up, asked at the end of the conversation
                              │ no usable summary, or the request was already too long
                              ▼
                         2. old tool results are emptied ──► at most half the limit? done
                              │ no
                              ▼
                         3. the model sums up the older part, in a request of its own
                              │ no summary
                              ▼
                         4. the oldest messages are left out

  Why ask at the end first? Emptying old results looks cheaper, but it changes the beginning of
  the conversation, so the provider has nothing cached, and at 600,000 tokens that's the most
  expensive request of the session. Way 1 reads the conversation from the cache and pays only
  for the summary. It isn't a tier of the package's `TieredCompaction`, because that class
  judges a tier by an estimate, and when the estimate was too high it summed up again.

  Behind a summary stands the message that started the turn, word for word. Without it Claude
  Haiku 5.5 reported on the newest tool result and ended the turn. The system prompt announces
  the request for a summary; otherwise Haiku often refused to write one in the middle of a task.
- **The stored conversation keeps everything.** A turn's line gets a field `compacted` with the
  messages the model goes on from, and a resume starts from the last one of these.
- **The todo list** (`todos.py`, tool `write_todos`) is kept in the conversation and nowhere
  else: the newest list the model wrote is the one that counts. So a resume has it, and a fork
  before a turn has the list of that moment. A compaction repeats an unfinished list behind the
  summary. The package's `Planning` keeps the plan in a store beside the conversation, and
  that store would be empty after a resume and wrong after a fork. No checker judges the tool,
  because nothing outside the conversation changes.
- **A side question** (`CodingAgent.side_question`, `/btw`) is one more request on the
  conversation as it stands, with the same system prompt and the same tools, so the provider
  reads it from its cache. We leave the run as soon as the model has answered, which is before
  any tool could run. If the model wanted a tool instead of answering, the question fails.
- **Goals** (`goals.py`, `/goal`) have Claude Code's commands. Without them an agent that ends its
  turn too early waits for the user, also at night. After each turn the model is asked, as in a
  side question, whether the conversation shows that the goal is met:

      a turn ends ──► the check ──► MET, IMPOSSIBLE ──► the goal is over, the user reads why
          ▲                   │
          │                   ├──► WAITING ──► paused until the user's next message
          └── a note with ◄───┴──► NOT MET
              what is missing

  | Rule | Why |
  |---|---|
  | The agent's own model judges, not a small one as in Claude Code. | It is the one model for which the provider has the conversation in its cache. The question tells it to count only what the conversation shows. |
  | WAITING pauses. | In a live test Haiku waited for permission to write outside the project, and was told to go on six times. A harness that repeats "go on" pushes the agent past a refusal. |
  | Three turns without a tool call, or 50 turns without a message from the user, pause the goal. | Nothing else would end a loop that gets nowhere. |
  | A turn that ends at `max_requests_per_turn` goes on without a check. | The limit is there to end a turn, not the work. |
  | An interrupt, a failed turn and a failed check pause the goal. Only a message from the user continues it, not a note of calu's. | The user has stopped the work, or the provider is down. |
  | `/goal` commands wait for the end of a running turn, and run before the check. | `/goal clear` then ends the goal in every case. |
  | The conversation's file has a line `{"type": "goal"}` for each change. | A resume finds the goal and pauses it, and a fork before a turn has the goal of that moment. |

  The package's `Goal` isn't used: it puts the goal into the system prompt, which invalidates the
  prompt cache, and its check runs inside the turn, so a turn would never end.
- **Subagents** (`CodingAgent.run_subagent`, D364). `start_subagent` runs the same agent once more
  with an empty conversation, inside the tool call, and returns its last message:

      main agent ── start_subagent(description, task) ──► the gate: the subagent checker reads the task
                                                             │ PASS
           ▲                                                 ▼
           │                         agent.iter(task, deps=<id of this call>)   up to 8 side by side
           │                             every call ──► the gate, with that id as `agent_id`
           │                                                 │ last message
           └── report, or the note alone if refused ◄── the gate: review_subagent_result

  | Rule | Why |
  |---|---|
  | A run's `deps` is the subagent's id, None for the main agent. | Every tool, MCP tools included, then knows who calls, and calu's record and the clients show it. |
  | It has the main agent's prompt and tools, `start_subagent` included. | The provider reads both from the main agent's cache. A subagent that calls `start_subagent` is told that it can't. |
  | Compaction, the MCP servers and the request limit are passed for its run too. | Each agent counts its own requests. A subagent at its limit is a failed call, not a failed turn. |
  | Its conversation is cached for 5 minutes, the main agent's for an hour. | It works without pauses, and a write for an hour costs 60 percent more. |
  | Reading, changing and writing a file happens under one lock. | Two subagents may edit the same file at once, although they are told not to; without the lock one edit vanished. |
  | A refused report is not in the tool's result. | The agent would act on what the user refused. |
  | An interrupt ends all of them, each call with a result. | The session holds a call's locks until its result comes. |
  | The main agent waits; there are no background subagents. | The simplest form that keeps work out of the conversation and does parts side by side. A background one would need a way to be stopped and written to in every client. |

  The package's `SubAgents` isn't used: what we pass per run doesn't reach its copies, the gate
  doesn't learn which of them calls, and its 7,500 lines do much that we'd have to switch off.

## 6. Conversation storage, resume, and exact `fork_at_turn` (`storage.py`, `archive.py`)

Each conversation writes an append-only JSONL file at
`$XDG_STATE_HOME/calu/pydantic_ai/conversations/<uuid>.jsonl` (mode `0600`, conversation IDs
validated as UUIDs via `normalize_id` to prevent path traversal):

- Line 1 (header): `{"type": "header", "workspace": ..., "created_at": ...}`
- Per turn: `{"type": "turn", "prompt_uuid": ..., "source": "user"|"system", "user_text": ..., "messages": [...]}`,
  and `"compacted": [...]` if the conversation was compacted during the turn

Each turn stores only the messages it added, so the file grows with the conversation and not
with its square, and a compaction takes nothing out of it:
- **Resume**: the newest `compacted` and the messages of the turns after it, or the messages of
  all turns.
- **Fork**: a copy of all turns in a new conversation.
- **Fork before a turn**: the turns before the one whose `prompt_uuid` calu names. We don't count
  turns, because calu and this file count differently as soon as one of them skips one. An
  unknown id is refused (`ForkRefused`).
- **`PydanticAiArchive`** implements `ConversationArchive` using stdlib `json` only (never
  importing `pydantic_ai`), returning `user_inputs()` filtered to `source == "user"` and
  `turn_texts()` keyed by `prompt_uuid`.

## 7. Configuration and capabilities (`config.py`, `harness.py`)

New `Config.pydantic_ai` section (`PydanticAiConfig`), added alongside `claude` and
`antigravity` in `Config`, with `HarnessName = Literal["claude", "antigravity", "pydantic_ai"]`:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `model` | `str \| None` | `None` | Pydantic AI model string (`anthropic:...`, `bedrock:...`, `mistral:...`, `fireworks:...`, `openai:...`, `ollama:...`); `None` uses calu's default model |
| `effort` | `Effort \| None` | `None` | How much the model thinks, where the provider supports it |
| `report_verbosity` | `ReportVerbosity` | `"default"` | `"default"`, `"technical"`, or `"detailed"` |
| `sandbox` | `bool` | `True` | Run `shell` commands inside bubblewrap; refuse them where it can't start |
| `sandbox_network` | `bool` | `False` | Let sandboxed commands reach the network, unless the project has a network policy |
| `max_requests_per_turn` | `int` | `60` | The most requests to the model in one turn |
| `compact_at_tokens` | `int` | `600_000` | From how many tokens on the conversation is compacted |
| `context_window` | `int \| None` | `None` | The size of the model's context window, where Pydantic AI doesn't know it; without it we assume 128,000 tokens |
| `use_claude_settings` | `bool` | `False` | Take over Claude Code's MCP servers, `deny` and `ask` rules, and compaction limit (section 7.1) |

The harness switches models live, takes images, shows thinking, forks at any turn, answers side
questions and says how full the context window is. It has no modes, no approval of its own
(`own_approval=False`, so the checkers get `only-judge.md`) and no usage report. While calu runs as
root for a user, the whole agent is a process of that user
(`calu.harness.adapters.pydantic_ai.process`, D363).

### 7.1 Claude Code's settings (`claude_settings.py`, `claude_rules.py`, `mcp_servers.py`)

Someone who has set up Claude Code has MCP servers and permission rules already, and shouldn't
have to write them down a second time. With `use_claude_settings` the agent reads them once, when
a session starts.

    a call ──► a deny rule matches? ──► the gate refuses it, no checker runs
                 │ no
                 ▼
               the gate, as for every call ──► refused, or a person decided ──► done
                 │ passed by the checkers
                 ▼
               an ask rule matches? ──► a person is asked
                 │ no
                 ▼
               the call runs

| Rule | Why |
|---|---|
| `allow` has no effect. | The checkers are the reason to run calu, and a repository can bring an `allow` rule along in its `.claude/settings.json`. |
| Where Claude Code's documentation leaves something open, a `deny` or `ask` rule matches. | A match only ever stops a call or asks about it. |
| A call that a `deny` rule forbids is a step with the decision DENY and the rule as its reason (`Step.forbidden`). | The chat and the record have to show what was refused and why. Calls that Claude Code's own rules refuse are steps too, because its hooks run before its rules. |
| A `deny` rule for `Read` also hides the file from `glob_files` and `grep_files`. | Otherwise a search would show what the rule hides. |
| A server of `.mcp.json` counts only if the user approved it in Claude Code. An approval in the project's own `.claude/settings.json` doesn't count. | A server is a program with the user's rights, outside the sandbox, and the repository brings both files. |
| `${NAME}` in a server's configuration comes from the environment of the agent's commands. | calu's own keys aren't in there. |
| MCP tools run one at a time. | calu can't know which of them writes. |
| A server that doesn't connect within 30 seconds is reported, and the session goes on without it. | One broken server shouldn't stop the work. |

## 8. What v1 deliberately leaves out

- **Background commands and background subagents.**
- **Interactive `openai-chatgpt` OAuth flow**: Pydantic AI 2.66's `OpenAIChatGPTProvider` has
  no process-global token cache and requires an application-supplied `credential_source`. Until
  Q37 decides where calu persists refreshed OAuth tokens, v1 supports API-key, Bedrock, Ollama,
  and Test/Function models.

## 9. Open question (`PLAN.md` §11, Q37)

Where does calu keep and renew the login of `openai-chatgpt`: in its encrypted database store
(handed over in `SessionSpec`), or in a mode-0600 file under `$XDG_CONFIG_HOME/calu/`?

## Appendix A: how long to cache (2026-12-22)

An hour costs more on every write, so it has to earn that back. What the providers charge,
relative to normal input:

| Provider | Lifetimes to choose from | Write | Read | What we get |
|---|---|---|---|---|
| Anthropic | 5 min, 1 h | 1.25, 2 | 0.1; 0.05 on Opus 5.5 and Sonnet 5.5; 0.025 on Fable 5.x | 1 h |
| Claude on Bedrock (4.5 and later) | 5 min, 1 h | 1.25, 2 | as above | 1 h |
| OpenAI, GPT-5.6 and later | 30 min, 12 h | 1.25, 2.5 | 0.1, on some models 0.05 | 30 min |
| OpenAI before that | none in the request | 1 | depends on the model | the provider's default |
| Mistral | none stated | no charge stated | 0.1 | the provider's default |

EU regional endpoints on Bedrock cost 10% more than global ones, on every line, so the relation
stays the same. On every provider with a choice, a read restarts the clock for free. So only
pauses between two requests matter, and only those of 5 to 60 minutes.

We replayed the requests of this project's own Claude Code sessions against these factors: when
each request began, and how long its prompt was.

| | Main conversations (26) | Subagents (1,001) |
|---|---|---|
| Pauses of 5 to 60 minutes | 2.5% of the requests, with prompts of 470,000 tokens on average | 0.4% |
| An hour against 5 minutes, reads at 0.1 | 15% cheaper | 17% more expensive |
| An hour against 5 minutes, reads at 0.05 | 24% cheaper | 24% more expensive |

Few requests come after a pause, but each of them writes the whole conversation again at 1.25.
One pause pays for the hour if the prompt is then at least 65% of everything written so far. The
hour also wins in the shortest third of the conversations, by 9% to 13%. In a single
conversation it can lose: the worst case was 52% to 56% more expensive.

Keeping a 5-minute cache alive with empty requests during a pause cost between 1% less and 5%
more than the hour, for reads at 0.1 and 0.05. That isn't worth the extra code.

The sample is one person's work with Claude Code, not with our agent. Subagents should use
5 minutes once we have them.

## Appendix B: Design review findings applied

Reviewed read-only on 2026-12-21 against `harness-abstraction-design.md`, `calu.harness.api`,
`calu.refindex.launch`, `session/`, `gate.py`, and `test_harness_boundaries.py`. All 15
findings went into the design before it was built. The review of the finished branch replaced the
second half of point 9 (a partial turn is kept now, not rolled back):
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
