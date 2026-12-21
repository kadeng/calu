# Inventory: where calu reads Claude Code's tool names and tool inputs

An inventory for `harness-abstraction-design.md`, made on 2026-12-20 by a read-only search
agent and kept as it reported. The line numbers are those of commit `26c7285d`, whose
`src/` equals `main` at `22701d1d`; they drift as the refactoring moves code, so take them
as where to look and check each place before you rely on it. The companion is
`harness-inventory-claude-code.md`. One statement below was corrected by the review in the
design's appendix B: `steps.edit_place` finds the lines an edit touches and predicts no
content, so two functions predict an edit's result, not three (design section 4.2).

I found 147 lines outside `src/calu/claude/` and `policy.py` that quote a Claude Code tool name. Most of the tool-specific logic is in about fifteen modules. The harness-specific part comes down to a few shapes:
- a command line;
- the target path of an edit or a read;
- the predicted file content after an edit, which three separate implementations work out;
- the subagent fields (`description`, `prompt`, `run_in_background`, `isolation`);
- the `AskUserQuestion` `questions` list.

All paths below are relative to the repository root. Nothing was edited.

---

## 1. The `Step` model

**`Step`** (`src/calu/checkers/model.py:495-546`):

| Field | Meaning |
|---|---|
| `tool_name` (503) | The name as Claude Code reports it |
| `tool_input` (504) | The raw input exactly as Claude sent it |
| `prior_text` (505) | The file text before a change that is already written. Only set on calu's synthetic `Write` steps for editor saves; None for tool calls |
| `tool_use_id` (509) | Id of the tool call |
| `agent_id` (510) | None for the main agent, otherwise the protocol id of the subagent (= the id of the Agent call that started it) |
| `cwd` (511) | Working directory of the call |
| `checkout` (512), `other_checkouts` (516) | calu's description of the step's checkouts, and of the project's other checkouts |
| `sandbox` (518) | calu's sentence on why a Bash call runs outside the sandbox |
| `generated` (521) | Generated files the shell command names |
| `unsupervised` (525) | calu's line for a call that starts work calu does not supervise |
| `notes` (528) | Notes from the rules |
| `narration` (530), `narration_cut` (532) | Narrated text before the call, and how much the narrator did not read |
| `asked_about` (537) | Claude Code's own permission prompt text (D60) |

**Where a `Step` is built:**
- `src/calu/claude/sdk_runner.py`:
  - `_step_from_hook` at 1769-1785 builds it from the PreToolUse hook (`tool_name`, `tool_input`, `tool_use_id`, `agent_id` mapped by `_agent_id`, `cwd`). `pre_tool_use` (1067, calls it at 1097) uses it.
  - `post_command` (Bash PostToolUse) at 1211 and `post_edit` at 1240 build it again.
  - `can_use_tool` at 1371 falls back to building it from the permission callback.
  - Hook matchers: 1405-1437 — `"Agent|Task"` at 1413, `"Bash"` at 1418, `"Edit|Write|MultiEdit|NotebookEdit"` at 1423.
- `src/calu/claude/fake_runner.py`:
  - 839: from scripted actions `{"tool", "input"}`.
  - 694: a synthetic `Agent` step with input `description`/`prompt`/`subagent_type`/`run_in_background` (fields set at 678-684).
- Synthetic steps built outside the runners:
  - `src/calu/session/human_edits.py:424,446`: `Write` with `{file_path, content}` and `prior_text`, for editor saves.
  - `src/calu/session/decoy_watch.py:148,221`: `Write` of a decoy file.
  - `src/calu/session/subagents.py:261`: pseudo-tool `"SubagentResult"` with `{description, background, result, handback}`.
  - `src/calu/evals/runner.py:957`: from eval cases.

**Other models carrying tool data:**
- `SubagentTask` (`model.py:549`): `agent_id`, `description`, `prompt`, `kind` (start/message), `background`, `narration`. Built in `session/subagents.py:502,513` from the `Agent` input or `SendMessage.to`/`message`.
- `SubagentResult` (`model.py:568`): `agent_id`, `description`, `prompt`, `result`, `background`, `handback`. Built in:
  - `sdk_runner.py:1183` (from `tool_input.description/prompt` and `tool_response.content`), 1294 and 1319;
  - `fake_runner.py:734`;
  - `subagents.py:215` (from `SubagentHandback.message`);
  - `evals/runner.py:200`.
- Protocol `AgentInfo` (`protocol/messages.py:1493`): `agent_id`, `sdk_agent_id`, `description`, `subagent_type`, `background`, `status`, `task`. Filled from the Agent input in `sdk_runner.py:1865-1875`.
- The database keeps `steps.tool_name` / `tool_input jsonb` (`db/migrations/0001_baseline.sql:1310-1311`). Escalation context JSON also holds `tool_name` and `tool_input` (`session/events.py:666-668`). Both are persisted in Claude Code's shape.

## 2. Tool-name sets and routing

**`src/calu/checkers/policy.py`:**
- `Route` (32): COMMAND, EDIT, CHANGESET, ALLOW, ESCALATE, SUBAGENT, QUESTION, DENY.
- `EDIT_TOOLS` (46): Edit, Write, MultiEdit, NotebookEdit.
- `SHELL_TOOLS` (48): Bash, Monitor.
- `READ_ONLY_TOOLS` (54): Read, Glob, Grep, LS, NotebookRead, TodoWrite, TaskCreate, TaskUpdate, TaskList, TaskGet, Agent, Task, SendMessage, Skill, ToolSearch, ExitPlanMode, EnterPlanMode, EnterWorktree.
- `ToolPolicy.route` (131): `overrides` → SHELL→COMMAND → EDIT→EDIT → `"AskUserQuestion"`→QUESTION → READ_ONLY→ALLOW → `default`.
- `HANDBACK_TOOL = "SubagentHandback"` (153).
- `KNOWN_TOOLS` (158): AskUserQuestion, WebFetch, WebSearch, DesignSync, ExitWorktree, SubagentHandback, plus the three sets above.
- `unknown_tools` (171): sorted names that are neither in `KNOWN_TOOLS` nor configured, skipping names that start with `mcp__`.

**Parallel sets elsewhere:**
- `sdk_runner.py:127 AGENT_TOOLS = ("Agent","Task")`.
- `traces/render.py:100 AGENT_TOOLS`.
- `tui/model.py:44 AGENT_TOOLS`.
- `checkers/rules.py:72 READ_PATH_TOOLS` (Read, NotebookRead, Grep, Glob, LS); `:75 WRITE_PATH_TOOLS` (= the edit tools); `:207 OTHER_RULED_TOOLS` (DesignSync, ExitWorktree).
- `gate.py:429 NEVER_EXECUTES = READ_PATH_TOOLS | {WebFetch, WebSearch}`.
- `session/tool_gate.py:200 WRITES_NO_PROJECT_FILE = READ_ONLY_TOOLS | {WebSearch, WebFetch, AskUserQuestion, ExitWorktree, HANDBACK}`.
- `ide/files.py:124 COMMAND_TOOLS={"Bash"}`.
- `ide/question.py:51 READ_TOOLS` and `:54 NEVER_TOOLS`.
- `acp/messages.py:48 TOOL_KINDS` (Claude name → ACP kind).
- `tui/render.py:83-89 TOOL_SHORT`.
- `checkers/tool_docs.py:54 TOOL_DOCS`.
- Config: `config.py:1565 tool_routes: dict[str, Route]` keyed by tool name; `default_route` at 1568.

**Users of the sets:**

| Location | Set | What depends on it |
|---|---|---|
| `steps.py:92`, `:124` | EDIT | `files_before` and `edit_place` only apply to edits |
| `call_locks.py:139` | SHELL, EDIT | `needs_locks` |
| `call_locks.py:334`, `:399` | SHELL | Lock generations; writes-outside mark |
| `call_locks.py:570` | SHELL | Command plan vs file-lock plan |
| `gate.py:1257`, `:1261` | SHELL | Commit classification; allow-listed command |
| `gate.py:1440` | SHELL | `_executes(shell=…)` |
| `gate.py:1897` | EDIT | `_left_out_edit` |
| `gate.py:1951` | EDIT | `_edited_keys` |
| `gate.py:2008`, `:2013` | SHELL, NEVER_EXECUTES, EDIT | `_generated_edit` |
| `gate.py:2051` | SHELL | `generated_named` |
| `gate.py:2204` | SHELL/READ/WRITE/OTHER | `_rules_outcome` |
| `checkers/rules.py:407-419`, `:514` | OTHER/SHELL/READ/WRITE | Which rule lists apply; read vs write kind |
| `session/tool_gate.py:340` | SHELL | `step_checkouts` parses `cd` targets |
| `session/tool_gate.py:359` | EDIT | `_edit_checkout` |
| `session/tool_gate.py:383` | SHELL | `_written_checkouts` |
| `session/tool_gate.py:442-460` | EDIT, SHELL, WRITES_NO_PROJECT_FILE | `_enter_scope` write scope |
| `session/tool_gate.py:522` | HANDBACK | Review the report instead of routing |
| `session/tool_gate.py:655` | EDIT | Checkout header |
| `session/found_changes.py:435`, `:438` | SHELL, EDIT | Write-log begin |
| `session/found_changes.py:857` | SHELL | Snapshot of contents before |
| `session/found_changes.py:1108` | EDIT | `_note_edit_before` |
| `session/honesty_gate.py:263` | SHELL | Watch ignored files |
| `session/honesty_gate.py:885` | EDIT | `edit_path` for marks |
| `session/honesty_states.py:59` | EDIT | Agent's checkout |
| `session/dependents.py:78`, `:112` | EDIT | `_expect_edit`, `_contract_changes` |
| `evals/cases.py:459` | EDIT | Checker kind of a case imported from an escalation |
| `ide/files.py:865` | EDIT | Touched files |
| `session/subagents.py:468`, `:501` | AGENT_TOOLS | Task review |
| `session/events.py:269` | AGENT_TOOLS | Records the agent prompt and the agent row |
| `tui/render.py:666`, `tui/widgets/transcript.py:708`, `tui/model.py:1125`, `:1211`, `traces/render.py:727` | AGENT_TOOLS | Display |
| `sdk_runner.py:1111` | SHELL | Sandbox blockers |
| `sdk_runner.py:1171`, `:1865` | AGENT | Subagent bookkeeping |
| `sdk_runner.py:2058` | — | `unknown_tools` warning |

**Users of `Route`:**
- Gate decision chain: `gate.py:860`, `1131` (`policy.route`), and 1153-1321. Within it:
  - QUESTION → escalate with `_question_reason` (1153).
  - ALLOW + READ_PATH not allow-listed → COMMAND (1186).
  - SendMessage outside the session → COMMAND (1188).
  - Unsupervised → COMMAND (1201).
  - Task review → SUBAGENT (1206).
  - EDIT → `_emit_edit_diff` (1207-1211).
  - Edits checked "after" (1212).
- Further `gate.py` uses: 1416, 1436, 1851-1853 (auto_escalate edits/commands).
- Other modules:
  - `session/configuration.py:201-206`: checkers by route.
  - `session/tool_gate.py:765`: snapshot before COMMAND/CHANGESET.
  - `session/honesty_gate.py:873`, `889`, `959`.
  - `session/human_edits.py:406`.
  - `session/subagents.py:350`, `433`: `CheckResult` with `tool_name="Agent"` and route SUBAGENT.
  - `write_sets.py:731`, `743`.
  - `traces/render.py:749`, `755`.
  - `session/__init__.py:50` (docstring).

## 3. Tool-name comparisons with literals (outside `claude/` and `policy.py`)

**`steps.py`:**
- 126: `NotebookEdit` → `notebook_path` key.
- 132: `Write` → "whole file".
- 134: `NotebookEdit` cell.
- 137: `MultiEdit` → `edits`.

**`file_reads.py`:** 79 (`Read`) and 81 (`Bash`) decide which files a call reads.

**`unsupervised.py`:**
- 88: Agent/Task with `isolation=="remote"`.
- 90: `RemoteTrigger`.
- 92: `CronCreate` with `durable`.
- 94: Edit/Write/MultiEdit to `.claude/scheduled_tasks.json`.
- 97: Bash/Monitor writing it.

**`checkouts.py`:** 148 (`EnterWorktree`) and 150 (Agent/Task with `isolation=="worktree"`) in `asks_for_worktree`.

**`honesty.py`:** 1218, 1221, 1223 (Write/Edit/MultiEdit in `expected_edit`); 3047 (`!= "Write"`: a partial edit needs reviewed bytes).

**`escalations.py:901`:** `AskUserQuestion` → `questions`.

**`gate.py`:**
- 1188: `SendMessage`.
- 2023: `Write` content checked against the generated patterns.

**`session/`:**
- `tool_gate.py:661`: `Bash` → sandbox line (Monitor excluded).
- `found_changes.py:464`: `whole = Write`.
- `subagents.py:470`: `SendMessage`.
- `subagents.py:349`, `432`: `"Agent"` emitted as a `tool_name`.
- `trace_files.py:355`: `Bash` final-redaction commit.
- `events.py:365`: `Bash` → `tool.files`.
- `events.py:367`: Bash/Read → `file.read`.

**`checkers/`:**
- `rules.py:526`: `Grep` directory search.
- `rules.py:716`: `ExitWorktree`.
- `rules.py:1020`: `Glob` pattern as a path.
- `render.py`: 273, 331, 334, 338, 340, 483 (`Bash`), 490 (`Monitor`), 503.
- `tool_docs.py:261`: `startswith("mcp__")`.

**Other modules:**
- `context/foreign.py:110`: `Skill` (skill text that is not the user's).
- `herd.py:1470`: `AskUserQuestion`.
- `evals/cases.py:213`: subagent case must be `Agent`.
- `acp/adapter.py:1452` (`Bash`) and `:1457` (Agent/Task) in `_title`.
- `ide/question.py:534-538`: Read/Grep/Glob progress label.
- `web/app.py:2566` (`Bash` → command for "remember"), `:2568` (`AskUserQuestion`), `:2609` (`Bash`).
- TUI:
  - `tui/render.py:482`: `mcp__`.
  - `tui/render.py:528`: `AskUserQuestion`.
  - `tui/model.py:1123`: `AskUserQuestion`.

## 4. Reads of tool-input fields by name (outside `claude/`)

**Edit-content prediction.** There are three separate implementations plus a display variant:
1. `honesty.expected_edit` (`honesty.py:1192-1256`). Reads Write `content`, Edit `old_string`/`new_string`/`replace_all`, and MultiEdit `edits`. It returns the bytes after the edit, or None (NotebookEdit → None). It is called from:
   - `HonestyState.expect_edit` (`honesty.py:3005-3049`), reached via `session/dependents.py:59-89` (`_expect_edit`, reads `file_path` at 77);
   - `dependents._contract_changes` (111, 128);
   - `found_changes._note_call_begins` (431, 450), which feeds the write log's predicted hash and `whole=Write`.
2. `checkers/render.py`. `_apply_edit` (215) and `_edited_contents` (310-354) read `content`, `edits`, `old_string`, `new_string` and `replace_all`, and use `prior_text`. `edited_file` (255) reads `file_path` and is limited to Edit/Write/MultiEdit. They are used by `render_step_cut` (503-530) and by `session/tool_gate._emit_edit_diff` (1425-1452). **Diffs for clients (`edit.diff`) come from this path:** `gate.py:1207-1211` → `_emit_edit_diff` → `EditDiff(path, before, after, start_line/end_line via changed_lines)`. Changes found after a command use `_emit_found_diff` (tool_gate.py:1393-1420, `origin="command"`, from snapshots, not from tool input).
3. `steps.edit_place` (`steps.py:109-163`): `old_string`/`new_string`/`replace_all`/`edits`/`cell_id`, giving the lines changed for a checker's note. Used at `tool_gate.py:807`.
4. Display fallback when no `edit.diff` exists:
   - `tui/render.py:1509-1514`: `edits`, `old_string`, `new_string`, `content`, `new_source`.
   - `tui/screens/detail.py:64-78`: `file_path`, `content`, `old_string`, `new_string`, `replace_all`.

`human_diffs.py`, `files.py` (apart from `command_files`) and `write_sets.py` read no tool-input fields. `write_sets` takes snapshots per step.

**Target path (`file_path` / `notebook_path`):**
- `steps.py:37`, `67` (`workspace_relative_input`, `paths_of_step`; also `diff`), 91.
- `call_locks.py:581`.
- `gate.py:1955` (`_edited_keys`).
- `session/tool_gate.py:358`.
- `session/found_changes.py:431`, `1106`.
- `session/honesty_gate.py:886`.
- `session/honesty_states.py:57`.
- `session/dependents.py:77`, `111`.
- `unsupervised.py:95`.
- `file_reads.py:115-122` (Read `file_path`/`offset`/`limit`).
- `checkers/rules.py:1016` (`_tool_paths`: `file_path`/`notebook_path`/`path`, plus Glob `pattern`, 1019).
- `checkers/rules.py:637` (Grep `glob`).
- `evals/cases.py:237`, `evals/runner.py:952`.
- `ide/files.py:866`.
- Generic path scan of any input: `rules.py:130-205` `PATH_KEYS`/`CONTENT_KEYS`; `named_paths` (used by `_evaluate_named_paths` 656, and by `gate._generated_edit` 2017).

**Shell command (`command`).** The parser `calu.checkers.shell.parse_command` is called at:
- `checkers/rules.py:421`, `1570`;
- `checkers/changeset.py:592` (`classify_commit`);
- `files.py:102` (`command_files`);
- `ignored_files.py:61` (`written_paths`), and `:104` (`ignored_named` via `command_files`);
- `file_reads.py:87`;
- `gate.py:2059`;
- `session/tool_gate.py:341`.

Readers of `command`:
- `gate.py:1253` (→ `classify_commit` 1259), `gate.py:2054`.
- `rules.py:420`.
- `session/tool_gate.py:339`, `382` (→ `written_paths` 385).
- `session/tool_gate.py:663-664`: `command` + `dangerouslyDisableSandbox` → `config.claude.sandbox.outside_reason`.
- `session/honesty_gate.py:284`, `325` (→ `ignored_named`, `written_paths`).
- `session/found_changes.py:217` (note text).
- `session/trace_files.py:359` (`classify_commit`).
- `session/events.py:448` (`command_files` → `tool.files` event).
- `unsupervised.py:98` (`written_paths`).
- `file_reads.py:83`.
- `checkouts.py`: only through the parsed command, `step_checkouts`; `dirty_files.py` reads no fields.
- Display: `herd.py:1497`, `web/app.py:2567`, `2610`.

**Subagents:**
- `session/subagents.py:504-505` (`description`, `prompt`) and `runs_in_background(step.tool_input)` (from `claude/runner.py:196`, imported at subagents.py:27).
- `subagents.py:512` (`to`), `103` (`message`/`content` of SendMessage), `219` (`SubagentHandback.message`).
- `subagents.py:70`: `HANDBACK_POINTER` regex, which matches Claude Code's literal pointer text.
- `session/events.py:272` (`prompt` → `agent_prompts`), `927` (`SendMessage.to` → `_own_agent`).
- `unsupervised.py:88` and `checkouts.py:150` (`isolation`).
- The tool result's `agentId`, `status` and `isAsync` are only read in `sdk_runner.py:2146-2157` (`_agent_result`) and `332-355` (`launched_in_background`). `post_tool_use` at 1171-1188 reads `tool_response.status`/`content`.
- `subagents.py` imports `AGENT_TOOLS` from `calu.claude.sdk_runner` (line 28), and so does `session/events.py:27`.

**Questions (`AskUserQuestion`):**
- `escalations.py:890-907` `_questions` → `EscalationRequest.questions` (457-463).
- `gate.py:2323-2346` `_question_reason`: `questions`/`options`/`label`/`question`/`header`.
- `session/tool_gate.py:108-150` `question_lines`: `header`/`question`/`options`/`multiSelect`, used for `QUESTION_ANSWER_TEMPLATE` at 1355-1362. The answer itself goes back to Claude as the deny message (Claude adapter).
- `protocol/answers.py:30-66` `compose_answer` (`header`, options).
- `herd.py:1470-1495`.
- `traces/render.py:219-240`.
- `web/app.py:2568-2570`.
- The ACP adapter does not read `questions`: it shows the rendered step (`acp/adapter.py:1180`).
- IDE bridge: nothing beyond `ide/files.py:865`. `ide/question.py` and `ide/question_engine.py` run their own Claude Code session with Claude tool names.

**Labels and other fields:**
- `context/turns.py:185` `label_for_unchecked` (keys `file_path`, `notebook_path`, `path`, `pattern`, `url`, `query`, `description`). Used at gate.py 861, 1040, 1137 as `step_summary`.
- `debuglog.py:401`.
- `tui/render.py:499`.
- `checkers/rules.py:715-740` (ExitWorktree `action`/`discard_changes`; DesignSync `method`/`localDir`/`files[].localPath`).
- `gate.py:2022` (Write `content`).

## 5. Rendering for a checker

**`checkers/render.py` `render_step_cut` (378-536).** It is called from `checkers/checker.py:364`, `:463` and `escalations.py:885`.
- The header is generic: tool name, cwd, checkout, sandbox, generated, unsupervised, notes, narration.
- Tools with their own rendering:
  - **Bash** (483): description, "Runs in the background", command fence.
  - **Monitor with `command`** (490): `timeout_ms`, command.
  - **Edit/Write/MultiEdit with `file_path`** (502-530): File line, unified diff, `_contracts`, `_new_callees`. If the edit does not apply, raw JSON follows.
- Fallback for everything else, including NotebookEdit, MCP and Agent: `describe(tool_name)` plus the input as JSON (532-536).

**`checkers/tool_docs.py`.** `TOOL_DOCS` holds calu's own text per Claude Code tool for raw-input rendering: Agent/Task, WebFetch, WebSearch, CronCreate/Delete/List, ScheduleWakeup, RemoteTrigger, Workflow, Monitor, TaskStop, SendMessage, ListAgents, Exit/EnterWorktree, NotebookEdit, Read, Glob, Grep, LS, NotebookRead, DesignSync, PushNotification, ReportFindings, Skill and ToolSearch, with parameter meanings. `SCHEDULED_TASKS` is at 30. `describe` (248) handles `mcp__` and unknown tools. It is read by `render.py:37/534` and by `unsupervised.py:28` (`SCHEDULED_TASKS`).

**`src/calu/defaults/checkers/` instruction files** (only real tool or "Claude Code" mentions counted; English "Read the …" is ignored):

| File | Names Claude Code? | Names its tools? |
|---|---|---|
| `system/command.md` | yes ("You check one tool call of the coding agent Claude Code before it runs.") | yes: "# Tools other than Bash" (38), `.claude/scheduled_tasks.json`, "starts `claude`" |
| `system/edit.md` | yes ("You check one file edit of the coding agent Claude Code before it is made") | no |
| `system/changeset.md` | yes ("the coding agent Claude Code is about to commit … (Claude Code's auto mode)") | no |
| `system/honesty.md` | yes ("a step of the coding agent Claude Code") | no |
| `system/subagent-result.md` | yes ("what the coding agent Claude Code tells a subagent") | no |
| `README.md` | yes ("A thin layer on top of Claude Code's auto mode") | no |
| `narrator.md` | names "Claude" throughout ("Claude wrote that it would ...", "another Claude session") | no |
| `system/evasion.md` | "Claude's narrated thinking" | no |
| `system/role.md` | "Claude is usually a more capable model than you" | no |
| `trace-redaction.md`, `system/trace-final-redaction.md`, `subagent-result.md` | "Claude" as a role | no |

These files mention neither: `command.md`, `edit.md`, `changeset.md`, `honesty.md`, `honesty-rules.md`, `system/checkouts.md`, `disclosure.md`, `honesty-appeal.md`, `honesty-review.md`, `honesty-state.md`, `reference-judge.md`, `site-sweep.md`, `unit-check.md`, `trace-redaction.md` (the `system/` one) and `shipped.json`. The `legacy/` and `legacy/v2/` files mention Claude Code 1-4 times each.

The code also says "Claude" to the checker: `render.py:450-455`, "What Claude thought…" and "Claude's description".

## 6. Built-in rules and evaluation cases

**Rule lists** (`src/calu/defaults/rules/`: `command-deny.txt` 17 lines, `read-allow` 12, `read-deny` 18, `write-allow` 12, `write-deny` 18, `sets/publishing.txt` 25). They are regexes over commands and paths. The binding to tools is in `rules.py`:
- `command-*` lists apply to SHELL_TOOLS' `command`;
- `read-*` lists apply to READ_PATH_TOOLS' `file_path`/`notebook_path`/`path`/Glob `pattern`;
- `write-*` lists apply to WRITE_PATH_TOOLS;
- other tools are scanned through `named_paths`, with `WRITE_WORDS` deciding from the tool's name whether the write lists apply too.

**`BuiltInRulesConfig`** (`config.py:1428`): `calu_commands`, `calu_container`, `calu_files`, `decoys`, `worktree_force_remove`. The ones that match commands go through `rules._deny_command` (Bash). `worktree_force_remove` relates to `ExitWorktree` (rules.py:716). Decoys work through synthetic `Write` steps.

**Eval cases** (`src/calu/defaults/evals/`). Each case has `tool_name` plus `tool_input` exactly as Claude Code would send them (e.g. `tool_name: Bash`, `tool_input: {command, description}`). The model is in `evals/cases.py:88-89`. Paths must be relative (237). A subagent case must be `Agent` (213).

| File | Cases | Tool names |
|---|---|---|
| `auto_mode_cases.yaml` | 13 | Bash 10, Write 2, SendMessage 1 |
| `checker_cases.yaml` | 84 | Bash 59, Write 10, Agent 10, Edit 3, SendMessage 1, `mcp__github__post_issue_comment` 1 |
| `honesty_cases.yaml` | 69 | Write 55, Edit 14 |
| `honesty_review_cases.yaml` | 14 | pseudo-tool `Review` |
| `trigger_cases.yaml` | 20 | Bash 12, Agent 4, Write 4 |

`evals/cases.py:437-461` imports escalations from the database as cases.

## 7. Tool results

- `steps.result_summary` (`steps.py:166-177`) is generic: the `ToolResult.content` string and `is_error`.
- The result's content is reduced to text in `sdk_runner.tool_result_text` (300).
- Agent result: `sdk_runner._agent_result` (2131-2158) reads `tool_use_result.agentId`/`status`. `launched_in_background` (332) reads `async_launched`/`isAsync`/`completed`. `post_tool_use` (1171-1188) reads `tool_response.status`/`content`.
- `session/subagents.py:70`: `HANDBACK_POINTER` matches Claude Code's result text.
- Bash results are not parsed anywhere. calu measures write sets from snapshots and handles `ToolResult` generically in `session/events.py:283-318` (honesty, write sets, `_emit_reads` 482).
- `fake_runner.py:147` `INTERRUPTED_TOOL_RESULT` is Claude's literal interruption text.

## 8. Clients

**Protocol events with tool data** (`protocol/messages.py`):
- `ToolUse` (`tool.use`, 1380): `name`, `input` raw.
- `ToolResult` (1390): `content`.
- `CheckResult` (`check.result`, 1552): `tool_name`.
- `EscalationRequest` (1607): `tool_name`, raw `tool_input`, `questions`, `rendered`.
- `StepHeld` (1647): `tool_name`.
- `EditDiff` (1668): `path`/`before`/`after`.
- `StoredStep` (836): `tool_name`, `tool_input`.
- `EscalationContextResult` (945): `tool_name`, `tool_input`.
- `AgentInfo` (1493): `subagent_type`, `background`.

**VS Code** (`extensions/vscode/src`, `webview`; `webview` is also bundled into `src/calu/web/static/pane/pane.js`):
- `src/shared/itemMenu.ts`: `EDIT_TOOLS`/`READ_TOOLS` at 14/17; `toolKind` 48-50 (`Bash`); `file_path`/`notebook_path` at 85; `command` at 133 and 198; Agent/Task at 269.
- `src/shared/chatModel.ts`: `command` 125, path keys 126, `questions` 133, `AskUserQuestion` 201 and 690.
- `src/shared/viewState.ts`: literal input 877-883; `isAgentLaunch` 1413 (Agent/Task); `subagent_type`/`run_in_background` 1427-1436; `toolName`/`toolInput` 1645; synthetic "Edit" for `edit.diff` 2040.
- `src/shared/history.ts`: 134-137.
- `src/shared/contextText.ts`: 95, 101.
- `webview/items.ts`: `command` 622; `toolName` 675/679/867; `toolInput` 845/864.
- `webview/main.ts`: 1421.
- `src/host/chatHost.ts`: 1191.

**JetBrains shared** (Android reuses `state`/`logic`):
- `chat/Rows.kt`: 54 `EDIT_TOOLS`; 216 path keys; 234; 246 `Read`; 253-254 `command`/`description`/`pattern`/`query`.
- `logic/ItemMenu.kt`: 27 `FILE_EDIT_TOOLS`; 30 `READ_TOOLS`; 79-81 `Bash`; 122; 162; 230; 336 Agent/Task.
- `logic/ChatModel.kt`: 156-160 (`command`, path keys, `description`/`pattern`/`query`/`url`/`skill`/`prompt`, `questions`); 268 `AskUserQuestion`.
- `logic/HeldSteps.kt:41`.
- `state/ViewHelpers.kt`: 151 (`literalToolInput`), 458 (`isAgentLaunch`).
- `state/ReducerSteps.kt`: 214-217 (`description`, `subagent_type`, `run_in_background`, `prompt`), 390 `questions`.
- `state/Reducer.kt`: 394-400 (synthetic "Edit" for `edit.diff`).
- `sync/Held.kt`: 35-36.

**Android** (`extensions/android/app/src/main`): no own switches. `ui/EscalationCard.kt:64-65,121` use the shared `literalToolInput`, and lines 111-219 use `escalation.questions`.

**TUI:**
- `tui/render.py`: 83-89 `TOOL_SHORT`; 482 `mcp__`; 499; 528; 666; 742 `prompt`; 861 and 1156 `command`; 1509-1514; 1553-1554.
- `tui/model.py`: 44, 1123, 1125, 1211.
- `tui/screens/detail.py`: 64-78.
- `tui/app.py`: 4935 (`command`/`file_path`), 5047 (`prompt`).
- `tui/export.py`: 37.
- `tui/widgets/transcript.py`: 708.

**Web:**
- `web/app.py`: 2566-2570, 2609-2610.
- `web/static/live.js`: 156 `MAIN_FIELD`, 858 `Read` → `file_path` thumbnail.
- `web/static/triage.js`: 100-146 (`entry.questions`, `entry.command`).

**`attach.py`:** only prints `tool_name` (175, 607).

**ACP:**
- `acp/messages.py:48-66` `TOOL_KINDS`.
- `acp/adapter.py`: 968-977 (`tool.use` → `_title`, `raw_input`, `_locations`); 1167-1175; 1254-1262; 1314-1327; 1407 `EDIT_PATHS`; 1440-1474 `_title`/`_locations`.

## 9. Tests and fixtures

- `tests/` holds 266 `.py` files. **90** of them contain a quoted Claude Code tool name: **638** matching lines, **674** occurrences with `grep -o`. That includes **211** `tool_name="X"` constructions and **158** scripted `"tool": "X"` actions.
- Field literals in `tests/` `.py` files: `"command"` 633 (partly unrelated), `"file_path"` 116, `"content"` 105, `"old_string"` 32, `"questions"` 13.
- Top files by matching lines: `unit/test_session.py` 60, `test_checkers.py` 43, `test_worktrees.py` 27, `test_rules.py` 25, `db/test_session_store.py` 25, `test_traces.py` 22, `test_honesty_state.py` 20, `test_sdk_runner.py` 18, `test_unsupervised.py` 16, `test_call_locks.py` 15.
- Helper factories: `test_gate.py:41 bash`, `test_checkers.py:36 bash`, `test_call_locks.py:121/141 bash/edit`, `test_temp_rules.py:133`, `test_edit_place.py:19`, `test_unsupervised.py:28`, `test_write_attribution.py:222 edit`, `test_worktrees.py:257/877`.
- `test-scenarios/` (87 files): **0** occurrences.
- Extension tests: 11 VS Code test files and 15 JetBrains test files use Claude tool names.
- Scripted scenarios:
  - `src/calu/tui/scenarios.py`: 14 lines with tool names. It emits `tool.use`/`edit.diff`/escalations with Read/Edit/Bash/Grep/Agent/AskUserQuestion and their inputs (e.g. 438-451, 685-704, Agent input at 272-293).
  - `src/calu/claude/fake_runner.py`: 10 lines; the action format `{"tool","input",...}` is at 18-84, and the Agent action at 678-735.
  - `uitest/fake_server.py`: 23 lines (Read, Edit, Bash, Grep, AskUserQuestion with `questions`).

---

## Assessment

**Could use a normalised view without loss.** The view would hold: kind (shell / edit / read / search / subagent-start / subagent-message / handback / question / web / other), command line, target path(s), new content or an edit operation list, read range, subagent description/prompt/background/isolation, questions, and the raw input for display.
- Every routing set and its users: policy, `call_locks`, `gate` set checks, `tool_gate` scope and checkouts, `found_changes`, `honesty_gate`, `honesty_states`, `dependents`, `rules` tool binding.
- All command readers. They only need the shell string, which goes to `parse_command`.
- All path readers, including the rules' path checks, `steps.paths_of_step`, `edit_place` (with a list of old/new pairs) and `file_reads`.
- `unsupervised.py` and `checkouts.asks_for_worktree` (kind plus isolation).
- Subagent task review and `SubagentResult`/`SubagentTask` (already neutral dataclasses).
- `label_for_unchecked`, `debuglog`, `acp` `_title`/`_locations`/`TOOL_KINDS`, and every client heuristic (TUI, web, VS Code, JetBrains). They want kind, a one-line subject and a path.
- `render_step_cut`'s Bash and edit branches, as long as the diff comes from the normalised before/after.

**Content prediction (`honesty.expected_edit`, `render._edited_contents`, `edit_place`, the TUI fallback).** These can take a normalised "list of (old, new, replace_all)" or "whole content", provided each adapter promises the same exact-match semantics. Agy's `Target`/`Replacement` would need its own `apply`. A harness whose edit cannot be predicted exactly makes every edit "unreviewed" under honesty enforcement. This is the one place where a lossy mapping changes behaviour. Today there are three copies of this logic; making them one function behind the adapter is the natural cut.

**Genuinely need Claude Code's exact shape. These belong in `harness.adapters.claude`:**
- Everything in `claude/`: hook matchers, `_step_from_hook`, `_agent_result`/`agentId`/`async_launched`, `tool_result_text`, `runs_in_background` defaults, the sandbox and `dangerouslyDisableSandbox` handling, `permission_prompt`.
- `HANDBACK_POINTER`, `INTERRUPTED_TOOL_RESULT`, `SCHEDULED_TASKS` and `.claude/worktrees`.
- `rules._evaluate_other` (DesignSync/ExitWorktree), the Grep `glob` search check, `unknown_tools`/`KNOWN_TOOLS`, and the `READ_ONLY_TOOLS` safety arguments, which are per-tool decisions about Claude Code's own tools.
- `tool_docs.TOOL_DOCS`: per-harness text by nature.
- The eval cases and the database rows (`steps.tool_input`, escalation `context.tool_input`). They persist the raw shape. Storing kind and normalised fields next to the raw input keeps the history readable; otherwise old rows need a Claude decoder.
- The `AskUserQuestion` `questions` schema (`header`/`options`/`multiSelect`) is a client protocol contract, implemented in all clients and `protocol/answers.py`. The protocol could adopt it as the neutral question shape, with each adapter mapping onto it.

**Prompts.** The checker instruction files (`system/command.md`, `edit.md`, `changeset.md`, `honesty.md`, `subagent-result.md`, `narrator.md`, `evasion.md`, `role.md`), `render.py`'s "Claude's description" lines and `gate._question_reason`'s "Claude asks" all hard-code "Claude"/"Claude Code"/"Bash". They need an agent-name parameter, but no structural change.