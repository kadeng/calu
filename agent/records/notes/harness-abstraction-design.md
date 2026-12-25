# Coding harnesses: one interface, Claude Code as the first adapter

Design for requirement 119 (2026-12-20). Status: **Phases 1, 2, and 3 are all implemented
and passed Gates 1, 2, and 3** on `feature/harness-abstraction` (Claude Code adapter,
Antigravity CLI adapter, calu's Pydantic AI coding harness, and 3-way mixed-harness ARC; see
`pydantic-ai-harness-design.md` and `test-plan.md` §§AY–BA). It builds on the spike in
`agy-codex-spike.md` and on two inventories of the code at `26c7285d`. A read-only review by
Gemini Neon is worked in; the appendix says what it found.

The goal in one paragraph: calu should supervise a **coding harness**, and Claude Code
should be one implementation of it. Two more follow, in this order: Antigravity CLI (`agy`),
wrapped the way we wrap Claude Code today, and a harness of our own on Pydantic AI, which
brings ChatGPT-plan models, Gemini with an API key, Fireworks and others. Sessions on
different harnesses should be able to talk to each other over ARC. Codex is out.

The first deliverable is a refactoring: after it, Claude Code is still the only harness, and
everything outside one adapter package calls an abstract interface. It changes behaviour in
one small, named place (4.2) and nowhere else.

## 1. What's in the way today

calu already has a seam in the right place. The session talks to Claude Code through the
`ClaudeRunner` protocol (14 methods), `FakeRunner` is a second implementation of it, and
`run.py` takes a `RunnerFactory`. If that were the whole story, a new harness would be a new
runner class.

It isn't, because knowledge of Claude Code leaked past the seam in four ways:

1. **Tool vocabulary.** A tool call reaches the gate as `Step(tool_name, tool_input)` in
   Claude Code's shape, and about fifteen modules interpret that shape. 147 lines outside
   the runner and `policy.py` quote a tool name; `tool_input["command"]` is read in 19
   places and `["file_path"]` in 16. `agy` calls the same things `run_command` with
   `CommandLine` and `edit_file` with `Path`, `Target`, `Replacement`.
2. **What an edit will write.** Honesty and the checker's diff each work out the file's
   content after an `Edit`, `Write` or `MultiEdit` from the call's input
   (`honesty.expected_edit`, `render._edited_contents`), a third function finds the edited
   lines (`steps.edit_place`), and the terminal client has a fourth reading of the same
   fields. All of it is written for Claude Code's edit semantics.
3. **Claude Code as an installed program.** Its settings files, its login, its `~/.claude`
   directory, its sandbox settings, its permission modes, its transcripts and its error
   texts are read in `preflight`, `doctor`, `launch`, `asuser`, `cli`, `wizard`,
   `session/events` ("please run /login") and `session/lifecycle` ("Resume rejected by
   --resume-drops-turn:").
4. **The reverse direction.** `sdk_runner.py` imports Claude-specific helpers that live
   *outside* `calu/claude`: `calu.launch`, parts of `calu.preflight`, `calu.plugins`,
   `calu.context.foreign`, `ClaudeConfig` from `calu.config`.

So the work is less "add an interface" and more "move what belongs to Claude Code behind
the interface that's already there, and give tool calls a description of our own".

## 2. Where we want to end up

    ┌──────────────────────── calu core ─────────────────────────┐
    │ session, gate, checkers, honesty, locks, write sets, ARC,  │
    │ protocol server, store, clients                            │
    │        reads: ToolCall, events, Capabilities               │
    └───────────────┬────────────────────────────────────────────┘
                    │ calu.harness.api  (protocols and plain data, no SDK)
          ┌─────────┼──────────────────┬──────────────────────┐
          ▼         ▼                  ▼                      ▼
    adapters.claude  adapters.antigravity  adapters.pydantic_ai  adapters.fake
    Agent SDK        ACP + hook command    thin, in-process      scripted, for tests
          │                │                     │
       claude            agy acp           calu.harness.pydantic_ai
                                           (our own agent loop)

Packages, as you named them, under `src/calu/`:

| Package | Holds | May import |
|---|---|---|
| `calu.harness.api` | The protocols (`Harness`, `Runner`, `ToolGate`, `ToolVocabulary`, `SettingsBridge`, `Installation`, `ConversationArchive`), the plain data they exchange (`ToolCall`, `SessionSpec`, `Capabilities`, `AgentSettings`, `Fork`, `GateResult`, `HumanAnswer`), the exceptions | standard library only at runtime (`calu.*` types under `TYPE_CHECKING`, except lazy `TurnRecord` in `unwitnessed_turn`); no adapter, no SDK |
| `calu.harness.registry` | Which harnesses exist, by name; loads an adapter on first use | adapters, lazily |
| `calu.harness.adapters.claude` | Everything that knows Claude Code: today's `calu/claude/`, the program's path and environment, the settings-file checks, the sandbox settings, the plugin loading, the login, the code-question engine, the wizard, its tool vocabulary and tool descriptions, its settings model | `claude_agent_sdk`, `calu.harness.api`, core helpers |
| `calu.harness.adapters.antigravity` | The ACP client, the hook bridge, agy's vocabulary (section 10) | `calu.harness.api`, core helpers |
| `calu.harness.adapters.pydantic_ai` | The thin adapter over our own loop | `calu.harness.pydantic_ai` |
| `calu.harness.pydantic_ai` | The agent loop itself: tools, context, storage (section 11) | Pydantic AI |
| `calu.harness.adapters.fake` | Today's `FakeRunner` as a harness, for tests, `uitest/` and front-end work | `calu.harness.api` |

`harness` sits inside the `calu` package (`calu.harness.api`), not beside it as a top-level
package: the wheel keeps one top-level package, and core and adapters import each other
either way.

Three rules keep the boundary honest, and a test enforces each (section 8, T5):

- `claude_agent_sdk` is imported, or looked up by name (`launch.py` does a `find_spec` on
  it today), only below `calu.harness.adapters.claude`.
- Nothing imports `calu.harness.adapters.*` except `calu.harness.registry` and two
  composition roots: `calu.config` (the adapters' settings models) and `calu.cli` (commands
  that belong to one harness, such as `calu wizard`). The `__init__.py` files of
  `calu.harness` and its sub-packages import nothing, so that `import calu.config` doesn't
  pull in an SDK; `test_startup_imports.py` checks that already and gets the new packages.
- Outside the adapters, no code quotes a harness's tool name or reads a tool input by a
  harness's field name.

## 3. The interface

### 3.1 `Runner`: one run of the agent

This is today's `ClaudeRunner` with two names changed, because "permission mode" is Claude
Code's term: `run(gate, sink, resume_id, fork, session_id)`, `wait_ready`, `send(text,
priority, images)`, `send_note`, `interrupt`, `stop`, `side_question`, `context_usage`,
`usage_report`, `set_model`, `set_mode` (was `set_permission_mode`), and the attributes
`session_id`, `agents`, `mode` (was `permission_mode`), `capabilities`. `ToolGate` with its
five methods, `EventSink`, `Verdict`, `GateResult`, `HumanAnswer`, `Fork`, `Priority`,
`UsageReport`, the three runner exceptions and `NOT_FROM_USER` move with it into
`calu.harness.api` unchanged. Keeping the shape is deliberate: 41 test files drive a session
through `make_session`, and they shouldn't notice.

Two helpers that sit beside the protocol today are Claude Code's own and go into its
adapter instead: `hook_decision` (how a verdict becomes a hook answer) and
`runs_in_background` (Claude Code's default for a subagent). `joined_run` stays in
`calu.harness.api` because `session/requests.py` uses it directly to match replayed queued
messages and it has no Claude Code dependency.

Some contracts are implicit today and become written ones, because ARC and the checkers
rely on them and a new adapter has to meet them:

| Contract | Why it matters |
|---|---|
| The gate is asked before every tool call of every agent, and a call the gate didn't approve doesn't run | the product |
| `Verdict.PASS` means "calu has no objection". A harness with an approval instance of its own behind the gate (Claude Code's auto mode) lets that decide; one without treats PASS as ALLOW | today `hook_decision` encodes this for Claude Code only |
| A DENY's `reason` and an allowed call's `context` reach the agent that made the call; `main_note` reaches the main agent | checker remarks, ARC notes |
| When a text calu put into the conversation has reached the agent, the runner reports it once as `UserInput` with source `NOT_FROM_USER`, with the text as calu sent it. Only text sent with `send` is reported as the user's | checkers accept only the user's words as authorization; ARC settles a delivery when it sees its own text come back. Claude Code replays such text itself; an adapter whose program doesn't must report it when it knows the text was delivered |
| `send_note` starts a turn when none runs | ARC wakes an idle session with it |
| The main agent's finished text arrives as `AssistantText` with `agent_id` None | ARC reads the `/arc` lines out of it |
| `session_id` is set before `wait_ready` returns. The `session_id` argument of `run` is a wish: a harness that names its conversations itself ignores it | the session records the id and syncs ARC right after `wait_ready`; `agy` assigns its own ids |
| Every turn the agent ends is reported with exactly one `turn.result` | the session's busy state |
| A sink that raises never ends the stream | already written down |
| `gate_budget_s`: how long `pre_tool_use` may take before the harness gives up on the call; None for no limit | the lock waits in `tool_gate.py` and the cap on `pause_timeout_s` (780 s) are both derived from Claude Code's 900 s hook timeout today |

### 3.2 `Harness`: the adapter as a whole

A runner is one run. What starts it, checks the installation and knows the files on disk is
the harness, one object per adapter:

```python
class Harness(Protocol):
    name: str            # "claude", "antigravity", "pydantic_ai"; stored with each session
    agent_name: str      # "Claude": how calu's texts name the agent
    product_name: str    # "Claude Code"
    tools: ToolVocabulary                       # section 4
    def capabilities(self, config: Config) -> Capabilities: ...   # before a run; a runner reports its own
    def runner(self, spec: SessionSpec) -> Runner: ...
    def start_warnings(
        self,
        config: Config,
        environ: Mapping[str, str] | None = None,
        workspace: Path | None = None,
        store: CredentialStore | None = None,
    ) -> list[str]: ...                                             # preflight warnings
    def failure_hint(self, error: str, config: Config) -> str: ...  # what to do when a run fails
    def login_hint(self, text: str, config: Config) -> str: ...     # missing-login warning
    settings: SettingsBridge                    # the adapter's section of the configuration
    installation: Installation | None           # executable, user home, config env, doctor findings
    conversations: ConversationArchive | None   # conversations the harness keeps itself
    open_question_engine: OpenEngine | None     # read-only code questions (requirement 89)
```

**`SessionSpec`** is what today's `RunnerFactory` call and the `SdkRunner` constructor take,
made explicit:

| Field | Today |
|---|---|
| `workspace` | positional |
| `config` | the whole configuration; the adapter reads its own section from it |
| `model`, `effort` | written into `config.claude` by `lifecycle.start` before the factory runs |
| `system_append` | what calu appends to the system prompt: the briefing and the reporting instruction, built by the core. The adapter may put a fixed sentence of its own in front (Claude Code's `CLAUDE_APPEND`) |
| `hidden_env` | names the agent's process must not see |
| `run_as` | the user the agent runs as (D206, D207) |
| `tool_routes` | the configured routes, so a tool named there isn't reported as unknown |

Two things I first had in the spec don't belong there. `pass_env` is already in the
adapter's settings. And the `code-honesty` skill stays what it is, a Claude Code plugin
directory that the Claude adapter loads; another adapter loads the `SKILL.md` directory
inside it its own way. A neutral "list of skills" in the spec would be an abstraction over
one user.

**`SettingsBridge`** exists because the core reads and writes more of `config.claude` than
it looks like. These are all the places, and what each becomes:

| The core does today | Becomes |
|---|---|
| reads `claude.model`, `effort`, `report_verbosity` for the snapshot, the trace header, the session row | `settings.agent(config) -> AgentSettings(model, effort, report_verbosity)` |
| writes them at a start, on `/model`, on a settings reload | `settings.with_agent(config, model=…, effort=…, report_verbosity=…) -> Config` |
| applies the project's network policy with `claude.sandbox.with_policy(policy)` (`store/config.py`) | `settings.with_network_policy(config, policy) -> Config` |
| reads `require_auto_mode` and stores `permission_mode` for later starts (`session/requests.py`) | the runner's `set_mode` refuses, and `settings.with_mode(config, mode) -> Config` stores |
| holds the conversation's own `claude.effort` and `claude.report_verbosity` (`conversation_settings.py`) | the keys stay as they are, and another harness's conversations use that harness's keys (section 13, Q3); the module reads and writes them through the bridge |
| reads `claude.sandbox.*` for warnings and for `calu setup`'s sandbox choice | `settings.sandbox_enabled(config)`, `Harness.start_warnings(...)`, and `Installation` (`permission_mode_line`, `expected_permission_mode`, `settings_sandbox_findings`) |

**`Installation`** gathers what `doctor`, `preflight`, `cli`, `asuser` and `containers` ask
Claude Code today. It has three kinds of findings, as `doctor` has them now (for the
machine, for a workspace, for a database login), the program's path and version, whether
somebody is signed in, and the login as an action: either a command line to run (Claude
Code: `claude auth …`) or a coroutine (an OAuth flow in our own harness later). It also
says where the harness keeps its login and conversations for a given user. `asuser` uses
that to give a bare uid a home (`/var/lib/calu/claude/<uid>` today) and to point
`CLAUDE_CONFIG_DIR` at it, and the sandbox uses it to hide the credentials file.

**`ConversationArchive`** is `calu.harness.adapters.claude.transcripts` behind an interface
(`list_conversations`, `user_inputs`, `turn_texts`, `normalize_id`; kept synchronous in Phase 1
so `web/start.check_resume` and worker-thread callers keep their shape without restructuring;
async database-backed archives arrive in Phase 3).

Two things the session does today by reading Claude Code's own words move into the adapter:
the login hint (`"please run /login"` in a text) is checked by `Harness.login_hint`, and the
refused fork (`"Resume rejected by --resume-drops-turn:"`) becomes `ForkRefused`. The hint the
session appends to every failed start (`CLAUDE_SETUP_HINT`, `BEDROCK_HINT`) comes from
`failure_hint`. `calu.plugins` stays a small shared package-data helper because both Claude Code
and Antigravity load the `code-honesty` skill directory from it.

### 3.3 `Capabilities`: what a harness can't do

Only Claude Code has permission modes with these names. A harness states what it has. A runner states it again for its run,
because in our own harness some of it depends on the model (no token counting on a
ChatGPT plan, for one).

| Capability | Claude Code | Used by |
|---|---|---|
| `side_questions` | yes, as on the other two | `/btw`, the status bar |
| `usage_report`, `context_usage`, `rate_limits` | yes | `/usage`, the context meter |
| `model_switch`; the models and efforts on offer | yes; the aliases and "low" to "max" that `serve.py`, the TUI and the web hard-code today | `/model`, `/effort`, the start dialogs |
| `modes` | `default`, `acceptEdits`, `auto`, with the refused ones and why | `/mode`, the ACP adapter's mode option |
| `own_approval` | yes (auto mode) | what PASS means; `require_auto_mode` |
| `subagents`, `background_subagents` | yes | agent lists, the relay to a background subagent |
| `fork_at_turn` | yes | `--fork-before-turn`, the clients' "fork here" |
| `images`, `partial_text`, `thinking` | yes | chat input, streaming |
| `foreign_conversations` | yes | `calu list-sessions`, resume of a conversation started without calu |
| `code_questions` | yes | "Ask Claude About This" |
| `own_sandbox` | yes | the "Sandbox:" line, the sandbox findings |
| `slash_commands` | `/compact`, `/clear`, `/context`, `/cost` | the clients' command lists |

In the first phase this is internal: the session asks the runner and refuses, with one
sentence that names the harness, what it doesn't offer. The clients don't change. The
terminal client already has a table of optional functions it derives from `state.get`
(`tui/capabilities.py`); when the second harness arrives the server sends its capabilities
in the snapshot and that table reads them, under the keys it already uses.

## 4. Tool calls in calu's own terms

This is the larger half of the work, and the part where a careless mapping would change
behaviour.

### 4.1 The model

Every tool call gets a `ToolCall`, built by the harness's vocabulary from the raw name and
input. The raw pair stays with it: it's what's stored, what people see, and what a checker
reads when calu has no special rendering.

```python
class ToolKind(StrEnum):
    COMMAND, EDIT, READ, SEARCH, AGENT_START, AGENT_MESSAGE, AGENT_REPORT, QUESTION, WEB, OTHER

@dataclass(frozen=True)
class ToolCall:
    kind: ToolKind
    name: str                      # the harness's own name: "Bash", "run_command"
    raw: Mapping[str, Any]         # the input as the agent sent it
    subject: str                   # one line that names what the call is about
    command: Command | None        # COMMAND
    change: FileChange | None      # EDIT
    read: FileRead | None          # READ, SEARCH
    agent: AgentCall | None        # AGENT_*
    questions: tuple[Question, ...]  # QUESTION
    paths: tuple[PathUse, ...]     # every path the call names
    unsupervised: Literal["remote", "persistent"] | None
    flags: frozenset[Flag]
```

| Part | Fields | Which reader needs it |
|---|---|---|
| `Command` | `line`, `description`, `background`, `asks_outside_sandbox`, `watch` (a command that is watched, not just run: Claude Code's `Monitor`), `timeout_ms` | shell parser, rules, checkouts, locks, write sets, commit classification; `watch` keeps today's `Bash`-only checks apart from `Monitor` |
| `FileChange` | `path`, `text_edit` (`True` for text edits, `False` for structured edits like `NotebookEdit` so they always render with tool docs and raw input), and one of: `whole` (the new content), `replacements` (a list of old, new, every-occurrence), or neither for a change calu can't describe (a notebook cell, with `cell`) | edit checker, honesty, diffs, file locks; `whole` is asked for in three places |
| `FileRead` | `paths`, `first_line`, `line_count` (with the tool's own default filled in: 2000 lines for `Read`), and for a search `pattern`, `pattern_is_glob`, `only_files` (a filter such as `Grep`'s `glob`), `reads_contents` | read rules, the directory-search check, `file.read` for the spectator |
| `AgentCall` | `description`, `prompt`, `type`, `background` (with the harness's default filled in), `isolation` (`"worktree"`, `"remote"`, None), `to` (for a message), `report` (for a hand-back) | task review, result review, agent list, checkouts |
| `Question` | `header`, `question`, `options` (each `label`, `description`), `multi_select` | escalations with questions, the clients |
| `PathUse` | `path`, `write`, `recursive`, `include_ignored` | the rule engine; the two flags are what `DesignSync` needs |
| `Flag` | `UNCHECKED_BY_DEFAULT` (today's `READ_ONLY_TOOLS`), `NEVER_EXECUTES`, `WRITES_NO_PROJECT_FILE` (three different sets today), `ROUTE_COMMAND` (routes command-less `Monitor` to `Route.COMMAND` even when `ToolPolicy.default` is `Route.ALLOW`), `SPECIAL_RULES` (tools with dedicated rule logic such as `DesignSync` and `ExitWorktree` that `Rules.evaluate` never auto-allows), `CREATES_WORKTREE` (`EnterWorktree`), `DISCARDS_WORKTREE` (`ExitWorktree` with `discard_changes`) | routing, the "executes project code" default, the write scope, checkouts, the `worktree_force_remove` rule |

| Kind | Claude Code | agy (section 10) | What the core does with it |
|---|---|---|---|
| `COMMAND` | `Bash`, `Monitor` with a command | `run_command`, input to a running command | shell parser, rules for commands, checkouts, locks, write sets, commit classification |
| `EDIT` | `Edit`, `Write`, `MultiEdit`, `NotebookEdit` | `edit_file`, `write_file` | edit checker, honesty, diff for clients, file locks |
| `READ` | `Read`, `NotebookRead` | `read_file` | read rules, `file.read` for the spectator |
| `SEARCH` | `Grep`, `Glob`, `LS` | `grep_search`, `find_by_name`, `list_dir` where a session has them | read rules, the directory-search check |
| `AGENT_START` | `Agent`, `Task` | `invoke_subagent` | task review, agent list, worktree isolation |
| `AGENT_MESSAGE` | `SendMessage` | `send_message` to a child | task review of the message |
| `AGENT_REPORT` | `SubagentHandback` | `send_message` to the parent | result review before the report is handed on |
| `QUESTION` | `AskUserQuestion` | `ask_question` | escalation with questions |
| `WEB` | `WebFetch`, `WebSearch` | `search_web`, `read_url_content` | never executes project code |
| `OTHER` | everything else, MCP tools, `Monitor` without a command | everything else | the command checker reads the raw input with the adapter's description of the tool |

**How a `Step` gets its call.** `Step` keeps `tool_name` and `tool_input`, gains
`harness: str = "claude"`, and has a property `call` that asks that harness's vocabulary
(`vocabulary.call(name, input, cwd)`). So the 211 places in the tests that build a
`Step(tool_name="Bash", …)`, the evaluation cases, the stored steps and the steps calu
builds itself all get a call without being touched, and a stored step is decoded by the
harness it came from. Readers move from `step.tool_name in EDIT_TOOLS` to `step.call.kind is
ToolKind.EDIT`, and from `step.tool_input.get("file_path")` to `step.call.change.path`.

The session also looks at tool calls that never were a `Step`: the `ToolUse` events of the
stream (`events.py` records a subagent when the name is in `AGENT_TOOLS`, and emits
`tool.files` for `Bash`). It asks the same vocabulary.

Steps that calu builds itself (a person's save in an editor, a changed decoy) ask the
vocabulary for the harness's own write: `vocabulary.whole_file(path, content)`. For Claude
Code that's the `Write` these steps are today, so the checkers read the same text as
before. Two names calu invented itself stay in the core: the pseudo tools `SubagentResult`
and `Review`.

The vocabulary has four more jobs that are per program by nature: `describe(name)` (today's
`tool_docs.py`), the unknown-tool list, turning the paths in a raw input relative to the
workspace and back (`steps.workspace_relative_input`, used by the evaluation cases), and
the sentence that tells the main agent how to pass a message on to a background subagent
(`RELAY_TEMPLATE`, which names Claude Code's `SendMessage`).

### 4.2 One function for what an edit leaves

`FileChange` has one method:

```python
def result(self, before: str | None) -> str | None:
    """The file's text after the change, or None if calu can't say."""
```

It's pure: the caller supplies `before`, read the way that caller reads today (honesty with
its bounded, symlink-refusing read; the renderer with its own, or from `Step.prior_text`).
"Can't say" already has a meaning in calu: an edit whose result isn't known in advance is
checked after its write (`changes.check_edits` "after") and counts as unreviewed for
honesty until then. So an adapter maps its edit tool onto `replacements` **only if the
tool's matching rules are the same**, and otherwise leaves the change undescribed. That
keeps a harness with a different edit tool correct at the price of later checks, instead of
wrong.

`honesty.expected_edit` and `render._edited_contents` both collapse into this.
`steps.edit_place` doesn't: it names the lines an edit touches for a checker's note, by
searching the file for the old or the new text, and stays a separate function over the same
`FileChange`.

The two that merge don't agree today. `expected_edit` is strict, because calu verifies a
file only at exactly that content. `_edited_contents` is lenient, because it only draws a
diff for a checker:

| Input | `honesty.expected_edit` | `render._edited_contents` |
|---|---|---|
| `old_string` is `""` and the file isn't empty | no result | inserts `new_string` at the start; with `replace_all`, between every two characters |
| `old_string` is `""` and there's no file | `new_string` | no result |
| `content`, `old_string` or `new_string` isn't a string | no result | converted with `str()` |
| `replace_all` is a truthy non-boolean | first occurrence only | every occurrence |
| a `MultiEdit` with an empty `edits` list | no result | the file unchanged |
| an `edits` entry that isn't an object | no result | raises |
| `old_string` occurs more than once, no `replace_all` | first occurrence | first occurrence |

`FileChange.result` takes the strict rules, and the vocabulary builds `replacements` only
from a well-formed input. In the rows where the two differ, the checker is then shown the
raw input (as it is today for an edit that doesn't apply) instead of a diff of something
the tool wouldn't do. That's the one intended change of the first phase, in malformed cases
only. A test pins each row before and after (section 8, T6), with the two old functions
kept in the test tree as oracles.

### 4.3 What stays per harness, on purpose

| Thing | Where it goes | Why |
|---|---|---|
| Which tools run without a checker (`READ_ONLY_TOOLS`) | the flag `UNCHECKED_BY_DEFAULT` from the vocabulary | It's a judgement about each tool of one program |
| Tool descriptions for the command checker (`tool_docs.py`, 274 lines) | `vocabulary.describe(name)` | Text about one program's tools |
| Unknown-tool warning (`KNOWN_TOOLS`, `unknown_tools`) | the vocabulary | Its tool list |
| Rules for single tools (`DesignSync`, `ExitWorktree`, the `Grep` glob) | the vocabulary states `paths` and flags; the rule engine reads those | One program's tools |
| Where the harness puts worktrees (`.claude/worktrees`) and scheduled tasks (`.claude/scheduled_tasks.json`) | the vocabulary; a write to the second marks the call `unsupervised` | Path conventions |
| The "Sandbox:" sentence for a command | `vocabulary.isolation_note(call, config)`, so it also works where no runner exists (evaluations, unit tests) | Depends on that harness's sandbox settings |
| The literal texts of a harness's results (`HANDBACK_POINTER`, the interrupted-tool text) | the adapter | Its wording |
| `tool_routes` in the configuration | keyed by the harness's tool names, as today | The user names tools as they see them |
| Stored steps, escalation contexts, evaluation cases | raw name and input, as today, plus the harness's name | History stays readable; a case is decoded by its harness's vocabulary |

### 4.4 The clients

Clients switch on tool names too: the VSCode extension and the shared Kotlin view model
each have their own `EDIT_TOOLS`, the terminal client has `TOOL_SHORT`, `herd.py` reads
`tool_input->>'command'` in SQL. For Claude Code all of that keeps working untouched, and
the first phase leaves it alone. When the second harness arrives, the events that carry a
tool get `kind`, `subject` and `path` from the `ToolCall`, and the clients read those.

The `questions` shape (`header`, `question`, `options`, `multiSelect`) is already a client
contract, implemented in every client and in `protocol/answers.py`. It's calu's neutral
question shape as it is; `header` and an option's `description` may be empty.

## 5. Configuration, login, files

**Selecting a harness.** A new setting `harness` (default `"claude"`) names the harness of
new sessions; `calu run --harness NAME` and the start dialogs override it. A conversation is
bound to the harness it started on: `sessions.harness` (a new column, default `'claude'`)
records it, and a resume or fork uses it. Resuming a Claude Code conversation on `agy` isn't
a thing.

**Settings.** `ClaudeConfig` and `SandboxConfig` move into the Claude adapter and stay the
`claude` section, with every key as it is, so stored settings, `docs/CONFIGURATION.md`, the
web form and `calu config` don't change. There's a catch: `ClaudeConfig` uses `ConfigModel`
and the lists of secret variable names, which live in `calu.config`, and `calu.config`
would import `ClaudeConfig` back. So those shared pieces (`ConfigModel`, `Effort`,
`ReportVerbosity`, `PROVIDER_KEYS`, `CALU_SECRET_ENV`) first move into a small module
without dependencies, `calu.configbase`, which both import. Each later harness adds a
section of its own (`antigravity`, `pydantic_ai`).

One coupling needs a decision of its own rather than a move: `claude.use_bedrock` also picks
the *checkers'* default model in nine places. That's a statement about which provider the
machine has credentials for, and it happens to live under `claude`. In the first phase it
stays, read through one function (`calu.config.use_bedrock_default(config)`); what it becomes
is decided with the second harness (section 13, Q4).

**Login and environment.** calu doesn't authenticate Claude Code; it builds the process
environment (`_claude_env`), hides its own keys, and for another user starts Claude Code
through the `calu-claude` launcher. The launcher's mechanics are generic (build an
environment from an empty one, switch user, `execve`), and three things in it are Claude
Code's: the kept variables (`ANTHROPIC_*`, `CLAUDE_*`), `CLAUDE_CONFIG_DIR`, and the search
for the `claude` binary. The mechanics become `calu.harness.launch`, and the three come
from the adapter. The console script keeps its name, because existing sudo arrangements
name it. `calu login` asks the harness for the login action.

**Things that stay Claude-only and say so.** `calu wizard` is Claude Code's own UI with a
plugin, not a session; it moves into the adapter and stays a Claude Code command. The code
questions run a throwaway Claude Code session; the engine moves into the adapter, the
editor bridge gets it from the harness, and a harness without one doesn't offer the feature.

## 6. Names

`claude_session_id` is a database column, a parameter of four SQL functions and a protocol
field, on 295 lines in `src`, 84 in tests and 71 in the extensions. With a second harness it
holds an `agy` conversation id, which is exactly the kind of name this project's honesty
rule objects to. Renaming it (`conversation_id` fits; ARC and the temporary rules already
call it `conversation`) is mechanical but wide, and the extensions are installed separately
from calu, so the protocol would send both names for a while.

It buys nothing while Claude Code is the only harness, so it isn't in the first phase. It's
done with the second harness, as a commit series of its own (section 13, Q2). Until then
the docstrings say what the field holds. The same goes for `claude_usage` in the usage
panel and `set_claude_session` in the store.

Texts are a different matter. calu says "Claude" to the checkers (`render.py`: "What Claude
thought…"), to people, to the agent itself (`arc_link.py`: "Claude, this session's agent,"),
and in 12 of the 26 checker instruction files. In the first phase none of that changes: the
checker prompts stay byte-identical, and a test proves it. With the second harness, code
that composes text takes `agent_name` from the harness. Instruction files are code here, so
they change in two moves: first a placeholder that renders to today's exact text for Claude
Code (provably no change), then an evaluation run for the other harness's wording.

The briefing tells Claude how calu's messages reach it ("through Claude Code's hooks").
That paragraph differs per harness, so with the second harness the core builds the briefing
from a fixed part and one paragraph the adapter supplies; for Claude Code the result is
today's text.

## 7. What the first phase leaves out

Everything in this list has a place in the design and no user while there's one harness, so
building it now would be guessing:

- capabilities and `kind` / `subject` / `path` in the protocol, and the clients that read
  them (3.3, 4.4);
- the renames of section 6;
- the agent's name in composed texts and the placeholders in the instruction files;
- the settings sections of other harnesses (Q3);
- anything in `SessionSpec` for a harness that keeps its conversations in our database
  (section 11 says what that will be).

## 8. Tests: what keeps this from breaking things

You asked for extensive tests. The plan is to build the net before moving anything, then
turn on the boundary checks step by step.

| | Test | What it pins | When |
|---|---|---|---|
| T1 | **Golden checker prompts.** The system instructions and the rendered step each checker would be sent, as text files. For the 187 built-in evaluation cases (the 13 auto-mode cases aren't in the built-in set and are added), and for a hand-written table of steps that the cases don't have: `MultiEdit`, `NotebookEdit`, `Monitor`, a hand-back, a background command, an edit that doesn't apply, a `Step` with `prior_text`, paths outside the workspace, every tool `tool_docs.py` describes, and each optional `Step` field set (`sandbox`, `generated`, `unsupervised`, `notes`, `narration_cut`, `asked_about`, `agent_id`) | Rendering, tool descriptions, instruction composition: byte for byte | before any move |
| T2 | **Golden session runs.** New scenarios written for this, driven through the real `Session` with `make_session` and the rule-based fake checkers: sequential, without sleeps, with a fixed id prefix, so that the event stream and the stored rows can be compared with a snapshot. One scenario per subsystem the refactoring touches: write sets, call locks, edits checked after the write, per-unit honesty, unsupervised work, a changed decoy, a person's save, the ARC note round trip, a hand-back, a subagent task and result, a question, a pause, a settings reload, a resume and a fork | The session's behaviour end to end: events, decisions, escalations, honesty marks | before any move |
| T3 | **Golden hook exchanges.** Recorded inputs of Claude Code's `PreToolUse`, `PostToolUse` and `SubagentStop` hooks and of `can_use_tool`, fed to the adapter's callbacks: the `Step` each one builds and the answer each one returns for every verdict and mode | The seam between the Agent SDK and the gate, which `test_sdk_runner.py` covers only in part | before any move |
| T4 | **The harness contract suite.** One parametrised suite of the contracts in 3.1, run against every adapter with a scripted backend: the fake harness now, `agy` with a scripted ACP server and the real hook command later, our loop with Pydantic AI's test model later. `test_runner_contract.py` is its seed, but 14 of its 18 tests assert `SdkRunner` internals; those go to the adapter's own tests | That an adapter is a harness | with S1 |
| T5 | **Boundary tests** over the syntax tree: SDK imports and look-ups by name, adapter imports, quoted tool names, tool-input field names, `config.claude` | That the abstraction doesn't erode | each rule turns from "report" to "fail" when its step is done |
| T6 | **Vocabulary tests.** A table of (name, input) for every tool Claude Code is known to have, with the expected `ToolCall`. And the two old edit functions kept as oracles in the test tree, compared with `FileChange.result` on generated edits and on the rows of 4.2 | The mapping, and the merge in 4.2 | with the vocabulary |
| T7 | **Stored settings.** A fixture with every setting as the database holds it today loads to the same `Config`, and `docs/CONFIGURATION.md` comes out identical except for the new `harness` setting | Configuration compatibility | with the config move |
| T8 | **Migration test** for `sessions.harness` | The column and its default | with the migration |
| T9 | **Real runs.** The live runner test, `scripts/manual/smoke_session.py`, a UI scenario run in the test desktop against the scripted server and one against a real Claude Code on Haiku, and the root box for the `--user` path | What no double shows | at the end of the phase |

The existing suite (4106 unit tests, the database and browser layers, the extension tests)
has to stay green after every step. T1 and T2 are what make "no change in behaviour" a
claim we can check instead of a hope: a refactoring step that changes one character of a
checker prompt or one event of a scenario fails.

Two things I'd rather say than hide. The scripted scenarios of `uitest/fake_server.py`
can't serve as T2: they sleep for up to a minute, wait for a person, and run steps in
parallel, so their event order isn't stable. And I'm not building a stand-in `claude` binary
that speaks the Agent SDK's control protocol: `SdkRunner` isn't rewritten in this phase,
the protocol has private requests we'd have to imitate, and T3 with T9 covers the seam at a
fraction of the cost.

## 9. Order of work for the first phase

Each step leaves every test green and is committed on its own. No step changes behaviour,
except S5 (d) in the malformed-edit cases of 4.2.

| Step | What | Size and risk |
|---|---|---|
| S0 | The net: T1, T2, T3, the oracles for T6. No change in `src/` | new tests only |
| S1 | `calu.harness.api` with the protocol types; `calu/claude/` moves to `calu.harness.adapters.claude`, `FakeRunner` to `calu.harness.adapters.fake`. The core's two imports from `sdk_runner` go in the same step (`HOOK_TIMEOUT_S` becomes `gate_budget_s`, `AGENT_TOOLS` a core-side constant until S5). Imports in 52 test files and `uitest/` follow. T4 is split off | mechanical |
| S2 | `Harness`, `SessionSpec`, the registry. `RunnerFactory` goes; `run.py` and `serve.py` ask the registry; the fakes in the tests, `uitest/fake_server.py` and `uitest/rootbox/fakecalu.py` become a fake harness. Setting `harness` (and the regenerated reference), column `sessions.harness`, `harness` in the start requests | small; one migration |
| S3 | Pull Claude Code's helpers behind the adapter, one per commit: the program's path and environment out of `launch.py`, `asuser`'s home and `CLAUDE_CONFIG_DIR`, the settings-file and sandbox findings, plugin loading, the skill and cross-session filters, the login and the doctor findings, the transcripts behind `ConversationArchive` with the resumable check and the fork point, the question engine, the wizard, the parsed error texts and the failure hints | many files, each move small |
| S4 | `ToolCall`, Claude Code's vocabulary, `Step.harness` and `Step.call`. Nothing reads it yet. T6 | additive |
| S5 | Move the readers, one group per commit: (a) routing and the tool sets, (b) paths and the rule engine, (c) commands, (d) the two edit predictions into one, (e) subagents, (f) questions, (g) unsupervised work, worktrees, the sandbox line, (h) rendering and tool descriptions, (i) the `ToolUse` readers in `events.py` | the core of the work; (d) is the one with a planned change, (b), (g) and (h) the ones where a silent one is likeliest |
| S6 | `Capabilities` inside the session: it asks the runner instead of assuming; modes and slash commands come from the harness | small |
| S7 | `calu.configbase`; the settings models move; the core reads and writes through `SettingsBridge`. T7 | the import order needs care |
| S8 | Boundary rules all on "fail"; `AGENTS.md`, the documentation; the real runs of T9 | |

After S8 the answer to "what would a second harness need" is a package under `adapters/`,
a settings section, and a pass through T4.

## 10. Antigravity

What follows rests on probes against `agy` 1.6.1; `agy-codex-spike.md` has each one in its
section 5, and the scripts are in `scripts/manual/spike_agycodex/`. The shape:

    calu session ── ACP: JSON-RPC over stdio ──► agy acp --gemini-dir <calu's directory>
         ▲                                            │ starts, per tool call and model call
         └── Unix socket ◄── hook program ◄───────────┘ (PreToolUse, PostToolUse, PreInvocation, Stop)

### 10.1 What calu uses of the Agent SDK, and what `agy` has for it

This is the spike's feature table with the Codex column dropped and the later probes worked
in; the spike note (section 3) has the original with both programs. "probe" means a run
against `agy` 1.6.1 showed it, "docs" that it's documented and wasn't run.

| # | calu uses (in `sdk_runner.py`) | `agy` | Status | In the adapter |
|---|---|---|---|---|
| 1 | Start a headless session with a directory, model, effort, environment | `agy acp`; `session/new` with `cwd`; `session/set_model`; option `thought_level` | probe | as is |
| 2 | `PreToolUse` callback for every tool: no decision, allow, deny with a reason | Hook command from `hooks.json`; `{"decision": "deny", "reason": …}`. The model reads "tool call denied by pre-tool hook: <reason>" | probe, for reads, edits, commands and a subagent's calls | first gate |
| 3 | Extra text for Claude with an allowed call (`additionalContext`) | Not on `PreToolUse`. A `PreInvocation` hook can inject a system message before the next model call. `overwriteResult` on `PostToolUse` replaces the whole tool result | docs | the next `PreInvocation` |
| 4 | "ask": hand the call to a person, wait without a time limit (`can_use_tool`) | The hook waits itself (45 s with a limit of 3600 s), or returns `force_ask`, which arrives at the ACP client as `session/request_permission` | probe, both | the hook waits, so the answer can carry a message |
| 5 | A person's denial carries a message for Claude | Over ACP the answer is an option id; a rejection ends the turn without text. From the hook, `reason` carries it | probe | deny from the hook |
| 6 | Changed tool input (`updatedInput`) | `overwrite`, merged into the arguments; the model is told which keys changed | docs | not needed at first |
| 7 | `PostToolUse` after commands, edits and Agent calls, with the result | `PostToolUse` with `error`, and in 1.6.1 with `result` (the documentation on disk still says the hook doesn't get the result) | probe | write-set review, edit success |
| 8 | `SubagentStop` with the subagent's last message, held until reviewed | No such event. The child's report is a `send_message` tool call the hook sees with its text, and `Stop` runs for the child's conversation | probe | review at `send_message` |
| 9 | `PreCompact` | None; a `checkpoint` step shows in the stream | docs | a log line after the fact |
| 10 | Text appended to the system prompt | `_meta.antigravity.systemPrompt.append` in `session/new`; announced as a capability, not in the public docs | probe | with a `SessionStart` hook as fallback |
| 11 | Settings for one session that override the files (`--settings`) | The settings file of a directory given with `--gemini-dir` | probe | calu's own directory |
| 12 | A plugin directory with the code-honesty skill, nothing written into the project | Skills in that directory's `config/skills` | docs | the `SKILL.md` directory of the plugin |
| 13 | Assistant text, thinking, tool call, tool result as events; partial text | `session/update`: `agent_message_chunk`, `agent_thought_chunk`, `tool_call` with `rawInput`, `tool_call_update` with `rawOutput` | probe, except thought chunks (docs) | event translation |
| 14 | A user message into the running turn ("next") | A second `session/prompt` while one runs steers the turn | probe | as is |
| 15 | A user message after the turn ("later") | calu holds it and sends `session/prompt` after the turn | n/a | in the runner |
| 16 | calu's own note to Claude, told apart from the user's words | In a turn: `injectSteps` with a `systemMessage` from a `PreInvocation` hook. In an idle session: only a prompt starts a turn | docs | two paths, see 10.3 |
| 17 | Replay of user messages, to know which texts are the user's | calu sends every prompt itself; `user_message_chunk` exists | docs | the runner keeps its own record |
| 18 | Interrupt the turn | `session/cancel`; the running command was terminated | probe | as is |
| 19 | Resume a conversation | `session/load` (replays the history), `session/resume` | docs | as is |
| 20 | Fork, also before a given turn | `session/fork` for the whole conversation; after a given message through `_meta` | probe for the whole; docs for the rest | `fork_at_turn` off at first |
| 21 | Session id known before the first turn | `session/new` returns it; the caller can't choose it | probe | the runner sets `session_id` from it |
| 22 | Side question beside the running work | `/btw` in the terminal UI only: over ACP it is a prompt that steers the turn. `session/fork` works while a turn runs, and the fork answers beside it | probe (1.6.4) | a fork without tools, closed and deleted after the answer |
| 23 | Context usage | `usage_update` with `used` and `size`, and the turn's token counts | probe | as is |
| 24 | Usage of the account, rate limits | `agy usage --json` | docs | a subprocess call |
| 25 | Change the model during the session | `session/set_model` | probe | as is |
| 26 | Permission modes; "auto" leaves a passed call to Claude Code's classifier | Modes `default`, `accept-edits`, `auto`, `plan` with `session/set_mode`; `auto` is a classifier and needs `agy`'s sandbox | probe for the switch | none at first; "strict" asks every time |
| 27 | Subagents: their calls reach the same gate, their text is shown | Hooks carry the child's `conversationId` and the `rootConversationId`. How ACP labels a child's tool calls, and whether "strict" asks for them, wasn't run | probe for the hooks | to be probed (A0) |
| 28 | Conversations started without calu: list and read them | `session/list` and `session/load`, but only for the directory `agy` runs with | probe | capability off with calu's own directory |
| 29 | The agent's own sandbox for commands, pinned by calu | `--sandbox`, kernel namespaces; a command can ask to leave it | docs | later |
| 30 | Code questions: a read-only session with calu's own lookup tools (in-process MCP) | `mcpServers` in `session/new`, also over HTTP | docs | not planned |
| 31 | One `turn.result` per turn with usage | The answer to `session/prompt` has `stopReason` and `usage` | probe | as is |

`PreCompact` (9) and `SubagentStop` (8) are missing as events, and for the second there's another
place to stand.

### 10.2 How the wire protocols compare

There are two layers, and they differ in how alike they are.

**The conversation.** Both are one JSON document per line over the child's stdin and stdout,
and that's where the likeness ends.

| | Claude Code | `agy acp` |
|---|---|---|
| Framing | stream-json: typed messages (`system`, `assistant`, `user`, `result`, `stream_event`) and `control_request` / `control_response` | JSON-RPC 2.0 requests and notifications; the Agent Client Protocol, a public standard |
| Unit | session, message, content block | session, prompt turn, update |
| A tool call | a `tool_use` block, then a `tool_result` in a user message | `tool_call`, then `tool_call_update` |
| The agent asks the client | `can_use_tool` control request | `session/request_permission` |
| What's specified | the SDK's Python types | the ACP specification, plus `agy`'s `_meta` additions |
| Who speaks it for us | the Agent SDK | our own client. `src/calu/acp/peer.py` is a JSON-RPC peer over newline-delimited JSON that doesn't care which side it is, and `messages.py` has the shapes |

`agy` also has a print mode with `--output-format stream-json`. Despite the name it isn't
Claude Code's format (`init`, `step_update` and `result` events), it has no control channel,
a call that needs approval is denied, and a subagent's steps don't appear. We don't use it.

None of this reaches calu's clients. A runner turns its program's messages into calu's own
events (`calu.protocol.messages`), which is what `FakeRunner` already does from a script.
So the two formats meet in exactly one place each, and the protocol difference costs one
translation module per adapter.

**The hooks.** Here the difference is in the field names and in one behaviour.

| | Claude Code | `agy` |
|---|---|---|
| Input | `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `permission_mode`, `tool_name`, `tool_input`, `tool_use_id`, `agent_id` | camelCase: `conversationId`, `rootConversationId`, `hookEventName`, `cwd`, `toolCall {id, name, args}`, `stepIdx` |
| Answer | `hookSpecificOutput` with `permissionDecision` allow, deny or ask, `permissionDecisionReason`, `additionalContext`, `updatedInput` | `decision` allow, deny, ask or force_ask, `reason`, `overwrite` |
| Events | PreToolUse, PostToolUse, SubagentStop, PreCompact and more | SessionStart, PreToolUse, PostToolUse, PreInvocation, PostInvocation, Stop |
| Where it runs | in calu's process, as an SDK callback | a command `agy` starts for each event, with a time limit |
| If the hook fails | calu's own code decides | the call runs |

The last row is why the adapter has two gates (10.3). The row above it is why it needs a
small hook program (`adapters/antigravity/hook.py`) and a socket to the session: the hook isn't
in our process.

### 10.3 How the adapter works

**A directory of calu's own.** `agy acp --gemini-dir DIR` takes its settings from
`DIR/antigravity-cli/settings.json` and its hooks from `DIR/config/hooks.json`, and with the
user's login token linked into `DIR/antigravity-cli/` it runs without a new sign-in. So
nothing is written into the project or into the user's own `agy` configuration, and the
agent's conversations live in that directory. calu keeps one such directory per OS user,
below its state directory, shared by all of that user's sessions on Antigravity (section
13, Q6). The price: conversations the user started in their own `agy` aren't visible there,
so `foreign_conversations` is off for this harness.

**Two gates, and why both.** A hook alone would be enough to decide, but `agy` lets a tool
call run when a user's hook crashes or times out. With `"toolPermission": "strict"` in our
settings file, `agy` also asks the ACP client before every tool call, after the hook, and
also when the hook failed. A question nobody answers lets nothing run. So:

| Moment | What happens |
|---|---|
| `PreToolUse` hook | the hook program passes the call to the session's socket; the session asks the gate. DENY returns `{"decision": "deny", "reason": …}`, and the model reads the reason. ASK waits for the person inside the hook (its timeout is ours to set; 45 s was probed, we'd set a day) and then answers allow, or deny with the person's message. ALLOW and PASS answer allow and record the call's id as approved |
| `session/request_permission` | Answered "allow once" if the id is recorded as approved. If the id is unknown, the hook didn't do its job: the gate runs now, on the raw input the request carries. A refusal here ends the turn, so calu follows it with the reason as a note. A request for a call the gate refused, or for a turn that was cancelled, is refused without a second question to anybody |
| `PostToolUse` hook | `review_write_set` or `tool_succeeded`; a note for the agent is queued for the next model call |
| `PreInvocation` hook | hands over the queued notes, each exactly once: the socket marks a note as taken when it answers the hook, since this hook runs before every model call of a turn |
| a child's `send_message` to its parent | `review_subagent_result` before the report is delivered; `agy` has no SubagentStop |

The call's id in the hook input (`toolCall.id`) matches the `toolCallId` of the permission
request for main-agent calls, and `<conversationId>:<toolCall.id>` for subagent calls
(measured in A0 on `agy` 1.6.1), which is what makes the second row possible for both main
and subagent calls. PASS is ALLOW here: in this arrangement `agy` has no approval of its
own behind ours.

A0 probes against `agy` 1.6.1 also confirmed:
- Declared tools in `agy acp` 1.6.1: `run_command`, `manage_task`, `read_file`, `write_file`,
  `edit_file`, `ask_question`, `update_steps`, `define_subagent`, `invoke_subagent`,
  `manage_subagents`, `send_message`, `schedule`, `search_web`, `run_workflow`, `swarm`.
- `edit_file` with a single `Target`/`Replacement` replaces every occurrence (`all=True`);
  multi-entry `Edits` match simultaneously against the original file, so multi-entry calls
  stay undescribed (checked after the write per 4.2).
- `PreInvocation` `injectSteps` with `systemMessage` is delivered to the model.
- `session/cancel` while a `PreToolUse` hook waits terminates the hook immediately and ends
  the turn with `stopReason: "cancelled"` in ~10 ms.
- A colliding workspace `.agents/hooks.json` disables a hook of the same name, and
  `"toolPermission": "strict"` still sends `session/request_permission` to our ACP client.
  Using a per-directory random hook name plus denying writes to `.agents/hooks.json` gives
  defense in depth.
- Login token file: `~/.gemini/antigravity-cli/antigravity-oauth-token-unified` (mode 0600).

The review measured four more things on the real `agy` 1.6.1 that the adapter rests on. The
scripted server of the tests behaves the same way:
- `session/load` sends the old conversation again as ordinary updates; `session/resume` doesn't.
  So calu resumes with `session/resume`, or it would record the old turns as new ones.
- A tool call's update "completed" comes after its `PostToolUse` hook has returned.
- A second prompt during a turn makes `agy` answer the first one at once. The turn isn't over
  then; it's over when no prompt is left without an answer.
- The result of `invoke_subagent` names the subagent's conversation, and a `Stop` hook with that
  conversation runs when the subagent is done. That's how calu lists subagents.

**calu's own notes.** There are two paths, because a hook only runs inside a turn. During a
turn, a note waits for the next `PreInvocation` and goes in as a system message, which
keeps it out of the user role. In an idle session nothing but a prompt starts a turn, so
`send_note` sends one, and the runner remembers that this prompt was calu's. In both cases
the runner reports the note as `UserInput` with source `NOT_FROM_USER` once it's delivered
(when the hook took it, or when the prompt was accepted), which is the contract of 3.1 that
ARC's delivery check rests on.

**Tool vocabulary.** The names below are what the hook and ACP reported in the probes, and
the arguments are partly from `agy`'s documentation, which disagrees with the probes in
places (it lists `Subagents[]` for `invoke_subagent`; the probe saw a single `Prompt`,
`Role`, `TypeName`). So the first job of A0 is to record the tool list and the argument
shapes a session really announces, and the table is a starting point:

| agy tool | Kind | Notes |
|---|---|---|
| `run_command` (`CommandLine`, `IsDaemon`, `BypassSandbox`) | `COMMAND` | `BypassSandbox` maps to `asks_outside_sandbox` |
| input to a running command (`manage_task` with `send_input`; a session also listed `send_command_input`) | `COMMAND` | New compared with Claude Code: text typed into a shell that passed its check earlier. It's checked as a command, with the running command as context |
| `edit_file` (`Path`, `Target`, `Replacement`; reportedly also a list of edits applied at once against the file as it was) | `EDIT` | not described (so checked after the write) until A0 shows its matching rule. If one call's edits are all matched against the original file, that isn't `MultiEdit`'s one-after-another, and `replacements` can't express it |
| `write_file` (`Path`, `Content`, `Overwrite`, `Append`) | `EDIT` | `whole` for an overwrite; an append isn't one, and is left undescribed |
| `read_file` (`Path`, `StartLine`, `EndLine`) | `READ` | |
| `grep_search`, `find_by_name`, `list_dir` | `SEARCH` | not in every session; the agent then searches with `run_command` |
| `invoke_subagent` | `AGENT_START` | |
| `send_message` | `AGENT_MESSAGE` or `AGENT_REPORT` | by direction |
| `ask_question` (`question`, `options` as plain strings, `is_multi_select`) | `QUESTION` | no header and no option descriptions; arrives as an ACP elicitation |
| `search_web`, `read_url_content` | `WEB` | |
| `schedule`, `run_workflow` (runs a script that calls tools and starts agents), `swarm` | `OTHER`, a person decides by default (`Flag.ASKS_PERSON`) | work calu doesn't see step by step |
| `define_subagent`, `manage_subagents` | `OTHER`, the command checker | they start nothing by themselves; a defined subagent's calls are checked one by one |
| `browser_*`, `call_mcp_tool` and the rest | `OTHER` | each needs a description for the command checker |

**The rest of the mapping.** A second `session/prompt` during a turn steers it ("next");
"later" is held by calu. `session/cancel` interrupts. `session/fork` copies the whole
conversation; a fork at a given message exists through a `_meta` field we haven't probed,
so `fork_at_turn` starts as off. The system prompt append goes into `session/new` as
`_meta.antigravity.systemPrompt.append`, which works and isn't documented; the fallback is
a `SessionStart` hook that injects a system message.

**What we don't get:** `PreCompact`, permission modes in the first version,
conversations started outside calu.

**What could bite us:**

- `agy` changes hook behaviour often, so the adapter checks the version it's talking to and
  refuses one it hasn't been tested with.
- A project's own `.agents/hooks.json` is merged with ours and wins where the hook names
  collide, so a file in the workspace could switch our hook off. The second gate still
  holds then. We give our hook a name nobody guesses, and calu's rules refuse a write to
  that file.
- The link to the login token has to survive a token refresh; if `agy` writes a new file
  and renames it over the link, our copy and the user's drift apart.
- The terms: Google's revised terms forbid Antigravity's credentials in third-party
  software and allow running "the unmodified harness through a third-party interface built
  on the agent client protocol" and extending it with hooks, which is what this is.

**Order.** A0, the open probes: the announced tool list and argument shapes; the edit
tool's matching rule; a subagent's calls under "strict" and how ACP labels them;
`session/cancel` while the hook waits for a person; a workspace hook file that collides
with ours; the token refresh; notes through `PreInvocation`; `agy` as another user. A1: the
hook command and its socket. A2: the ACP client and the runner against a scripted ACP
server, through T4. A3: the vocabulary and tool descriptions. A4: evaluation runs of the
checkers on `agy`-shaped cases, and the instruction wording. A5: settings, `calu doctor`,
the documentation, a real scenario run.

## 11. Our own harness on Pydantic AI

Only the outline, since it comes last. The appeal is that the tools are calu's functions:
each one asks the gate before it acts, in the same process, so there's no hook, no timeout
(`gate_budget_s` is None) and no second gate, and the vocabulary needs no mapping. The cost
is that calu becomes the agent: a shell tool in a bubblewrap sandbox (the launcher codalu
uses is a start), read, edit and search tools, compaction, subagents, background commands,
the loading of `AGENTS.md` and skills, and a system prompt per model family.

What the interface above already settles for it:

- Its capabilities depend on the model, which is why a runner reports its own (3.3).
- `ConversationArchive` is async and owns resumability and fork points (3.2), so an archive
  that is a few database queries fits, and `fork_at_turn` is exact.
- Models are Pydantic AI model strings: `openai-chatgpt` for a ChatGPT plan (OpenAI's
  "Sign in with ChatGPT" allows that for a locally run open-source app), `fireworks:…`,
  `google-gla:…` with an API key, `anthropic:…` with an API key. The agent's keys never
  enter a tool's environment, because calu's process makes the model calls.
- It needs a settings section of its own (`pydantic_ai`: model, tools, limits, prompt
  profiles), which is the "config system" you mentioned.

What it will add to the interface, and deliberately isn't built now:

- `SessionSpec` gets a handle to the session's store, for the conversation's messages.
- `SessionSpec` gets access to stored credentials with a way to write a refreshed token
  back. Today `calu run` and `calu serve` forget the user password once the database is
  open, and the key store accepts only `ANTHROPIC_API_KEY` and the checkers' provider keys.
- `Installation`'s login is then the coroutine form (3.2).

## 12. Mixed sessions over ARC

ARC is already neutral where it counts: channels and members are database rows, and
`ArcLink` takes callables and knows no runner. A session needs three things from its
harness, and they're three of the contracts in 3.1: the main agent's finished text (calu
reads the `/arc` lines out of it), `send_note` that starts a turn in an idle session, and
the report of calu's own text as delivered, from which the link settles a note.

So a channel with a Claude Code session, an `agy` session on Gemini and a session of our own
loop on a ChatGPT-plan model works once each adapter passes T4. What we add, with the
second harness:

- one `calu serve` runs sessions of different harnesses side by side. The start request,
  the relay's start, the session rows and the snapshot carry the harness's name, and the
  server checked per request whether the agent can run as another user, until all of them could
  (D363);
- ARC's run and member rows show each member's harness and model;
- the member key stays the conversation id; the texts that say "another Claude session"
  and "Claude, this session's agent," take the agent's name from the harness.

One thing to be aware of rather than to build: a line one agent writes is delivered to the
others, so text crosses from one model provider to another. The link's leak check runs as
it does today.

## 13. What you decided

Six questions were open when this was first written. You answered them on 2026-12-20:

| | Question | Decision |
|---|---|---|
| Q1 | Where the harness packages live | Inside calu: `calu.harness.api`, `calu.harness.adapters.claude`, … under `src/calu/harness/` |
| Q2 | Whether and when `claude_session_id` (database, protocol, clients), `claude_usage` and `set_claude_session` are renamed | With the second harness, as its own commit series. Not in the refactoring phase; until then the docstrings say what the field holds |
| Q3 | Where model, effort and report verbosity live once there are several harnesses | In per-harness sections. `claude.model`, `claude.effort` and `claude.report_verbosity` stay where they are, and each new harness gets its own (`antigravity.model`, `pydantic_ai.model`, …). A conversation's own override is stored under its harness's name |
| Q4 | `claude.use_bedrock` as the switch for the checkers' default provider | Left as it is in the first phase, read through one function. The split is decided when the second harness lands |
| Q5 | `calu wizard` and the code questions | Claude Code-only for now. The code questions are offered when a harness provides an engine, and only the Claude adapter does |
| Q6 | The configuration directory for `agy` | One calu-owned directory per OS user, with a link to that user's login token, shared by all of the user's calu sessions on Antigravity |

## 14. If you're the one implementing this

This section is for somebody who wasn't there when the design was written, a person or an
agent, and has to start from the repository alone.

**Where things stand.** The branch is `feature/harness-abstraction`. Phase 1 (steps S0–S8)
is implemented, with all five AST boundary rules enforced in `tests/unit/test_harness_boundaries.py`.
`agent/records/HANDOFF.md` has a "NOW" section for this work; keep it current, it's what the
next session reads first.

**What to read before you touch anything, in this order:**

| File | Why |
|---|---|
| `AGENTS.md` | the layout of the code, the commands, the coding rules |
| `README.md` | what calu is for, from a user's side |
| `CODE_HONESTY_EXPLAINER.md` | what code honesty means here; it's also a rule for the code you write (the skill `honest-code`) |
| `agent/records/notes/working-here.md` | the owner's working rules, what's off limits on this machine, how things are run |
| this note | the plan |
| `harness-inventory-claude-code.md`, `harness-inventory-tool-vocabulary.md` (beside this note) | every place the design talks about, with file and line as of `26c7285d`. These are your work lists for S3 and S5 |
| `agy-codex-spike.md` | only for section 10 |
| `docs/TESTING.md` | the test layers and how each is run |

**The rules this work leans on hardest.** They're all in the files above; these are the
ones a refactoring of this size breaks first.

- The first phase doesn't change behaviour, except in 4.2. If a step seems to need another
  change, write down why before you make it, and if it takes something away from what calu
  does today, it's the owner's call.
- A golden file changes only in a commit whose message says why, and never as a side effect
  of making a test pass.
- Checker instruction files are code. Don't reword one; the golden prompts will catch it if
  you do.
- Source for test scenarios goes into `test-scenarios/` as real files, not into strings
  inside a test.
- Every new module in `src/` gets a row in `AGENTS.md`, and every function a docstring with
  its contract. A name has to say what the thing does: when you move `ClaudeRunner` to
  `Runner`, the docstrings that say "Claude" move with the meaning, not with the letters.
- One step, one commit (or a short series), with every layer green.

**S0 in concrete terms.** It adds tests and data and touches nothing in `src/`.

| Test | Build it from | Where the data goes |
|---|---|---|
| T1, golden checker prompts | `calu.evals.cases.builtin_cases()` plus the auto-mode cases loaded with the same loader; the `Step` of a case as `calu.evals.runner` builds it; `calu.checkers.render.render_step_cut`; `calu.defaults.instructions.compose_instructions`. For the hand-written steps, a YAML file in the cases' own format | `test-scenarios/harness/prompts/`: one text file per case and checker, in a form a person can read in a diff |
| T2, golden session runs | `tests/unit/helpers.make_session` with scripts for `FakeRunner`. The runner draws a random id prefix at construction (`_id_prefix`); give the scenarios a fixed one, and replace times and generated ids in the recorded stream by placeholders | `test-scenarios/harness/runs/`: per scenario the script, the event stream and the stored rows |
| T3, golden hook exchanges | the hook callables `SdkRunner._options` builds (`pre_tool_use`, `post_tool_use`, `post_command`, `post_edit`, `subagent_stop`, `pre_compact`, `can_use_tool`), called with recorded inputs. `tests/unit/test_sdk_runner.py` shows how to get at them without a `claude` process | `test-scenarios/harness/hooks/` |
| T6 oracles | copies of `honesty.expected_edit` and `render._edited_contents` as they are at `22701d1d`, in the test tree, named as what they are | `tests/unit/` |

Give the golden tests one switch that rewrites the files (an environment variable), and make
the failure message show a diff. Check the net before you trust it: change one word of a
rendered step in a scratch copy and see T1 fail, reorder two events and see T2 fail.

**When a step is done.** `uv run pytest -q -n 8`, the database layer as
`scripts/db-tests.sh -q` (never with `-n`, never two at once), `uv run pytest -m browser`,
`uv run ruff format .`, `uv run ruff check .`, `uv run pyright`, and for a step that touches
them the extension tests. The goldens are unchanged or changed with a reason. The boundary
rule of that step (T5) is switched from "report" to "fail". Then commit.

**Bigger checkpoints.** After S2, after S5 and at the end of the phase, run the UI tests in
the test desktop (the skill `ui-testing-with-cua`; the scripted backend is enough until the
end, where one run uses a real Claude Code on Haiku), and record each run in
`agent/records/notes/test-plan.md`. The owner also likes a second opinion at milestones: a
read-only review by Gemini Neon through `agy` in a temporary worktree, with every finding
checked against the code before it changes anything. Appendix B shows what such a review
looks like.

**How much of this is fixed.** The goals are: an abstract harness with Claude Code as its
first adapter and no regression, then Antigravity, then our own harness on Pydantic AI, and
mixed sessions over ARC. The steps, their order, the interface details and the test plan in
this note are a recommendation from what was known on 2026-12-21, written from inventories
and a review and not from doing the work. The owner's instruction is that whoever
implements this acts as a senior tech lead: use your own judgement, and when what you learn
says another order or another way of building it makes more sense, take it. Work around a
technical roadblock yourself. Keep the design true as you go: change the section where the
rule lives, in the same commit as the code, without a changelog.

Simplicity is a goal of its own here, beside the features. Not every feature in this note
is worth its price in modularity or simplicity, and that includes features that serve
security; if one isn't, leave it out or build the smaller version, and say so in the note.

Take a decision to the owner first, and put it into `PLAN.md` section 11 until he answers,
when it is one of these:

- a major change of direction, in the goals or in the architecture;
- anything that removes or reduces what calu does today;
- a noteworthy increase in complexity or in scope;
- a noteworthy effect on performance or on security. calu's users are sensitive to latency:
  what a change adds to the time between a tool call and its decision, or to the start of a
  session, is something to measure, not to guess.

**Where this phase ends, and what follows.** S8: the boundary rules all fail on a
violation, the documents are current, the real runs of T9 are recorded. That's the gate the
owner set for going on (2026-12-21): the abstraction with Claude Code as its one adapter
has to pass the unit tests and the UI tests. Once it does, the work continues without
waiting for him:

1. **The Antigravity adapter**, section 10, in the order A0 to A5. A0's probes run `agy` on
   the owner's account: use the cheapest model at low effort and short prompts, as the
   spike did. With this adapter come the things section 7 put off until a second harness
   exists: capabilities and `kind` / `subject` / `path` in the protocol and in the clients,
   the rename of section 6, the agent's name in composed texts, and the placeholders in the
   instruction files with their evaluation runs. Its own gate is the same kind: the
   contract suite (T4) against a scripted ACP server, a real session on `agy`, and a UI
   test run with a session on each harness.
2. **Our own harness on Pydantic AI.** Section 11 is an outline, not a design. Write the
   design first, as a note beside this one, have it reviewed, and put what's the owner's to
   decide to him before building on it. Its tests run on Pydantic AI's test model; a run
   with a real model needs his word on which model and how much.

## Appendix A: where the numbers come from

- The tool-vocabulary inventory: 147 quoted tool names outside the runner and `policy.py`;
  the users of `EDIT_TOOLS`, `SHELL_TOOLS`, `READ_ONLY_TOOLS` and their parallel copies
  (`AGENT_TOOLS` three times, `READ_PATH_TOOLS`, `NEVER_EXECUTES`, `WRITES_NO_PROJECT_FILE`,
  `OTHER_RULED_TOOLS`, `TOOL_KINDS`, `TOOL_SHORT`); 90 of 266 test files quote a tool name
  on 638 lines; the shipped evaluation cases: 84 checker, 69 honesty, 20 trigger, 14
  review, 13 auto mode.
- The Claude Code inventory: the importers of `calu.claude` (16 modules), the readers of
  `config.claude` (about 60 places, a third of them `use_bedrock`), the session's 19 calls
  on the runner, the test files per runner (35 tests in `test_sdk_runner.py`, 41 files
  through `make_session`).
- The spike: `agent/records/notes/agy-codex-spike.md`, with the probe scripts in
  `scripts/manual/spike_agycodex/`.

Both inventories are kept in full beside this note: `harness-inventory-claude-code.md` and
`harness-inventory-tool-vocabulary.md`.

## Appendix B: the review by Gemini Neon

On 2026-12-20 the first version of this note was reviewed read-only by Gemini Neon through
`agy`, in a temporary worktree at `c6e6dfcf`. It confirmed the diagnosis of section 1, the
unchanged `Runner` and `ToolGate` shapes, the typed signals in place of parsed texts, the
raw name and input kept beside the call, and that ARC's storage is neutral. Each finding
was checked against the code before it changed anything here:

| Finding | Checked | What came of it |
|---|---|---|
| 1. `overwriteResult` replaces a tool result and can't append a note | The on-disk documentation says the hook doesn't get the result; the probe of 1.6.1 saw a `result` field. Either way a replaced result loses anything that isn't text | notes go through `PreInvocation` (10.1 rows 3 and 7, 10.3) |
| 2. The `agy` tool table was wrong or thin: `edit_file` matching and its list form, `write_file` append, a single-agent `invoke_subagent`, input to a running command, `run_workflow`, the question shape, search tools | `invoke_subagent` and the tool list match the probes; the edit rules weren't probed by either of us | 10.3's table; undescribed edits until A0; input to a running command is a `COMMAND` |
| 3. Notes through `PreInvocation` can't wake an idle session, don't come back as input, and would repeat | true: the hook runs only in a turn and before every model call; `_arc_arrived` waits for the text | the two paths and the once-only hand-over in 10.3; the contract in 3.1 says the adapter reports delivery |
| 4. `steps.edit_place` doesn't predict content, and the two functions that do differ in seven ways | true (`steps.py:104`); the table was compared with the code | 4.2 |
| 5. T2 couldn't run `tui/scenarios.py` through `Session`, and the `uitest` scenarios aren't deterministic | true: `scenarios.py` feeds `FakeSession`, and `fake_server.py` sleeps and runs in parallel | T2 is new scenarios through `make_session` |
| 6. Risks of the two gates: subagents under "strict", a cancel while the hook waits, a colliding workspace hook file, the token link | the first and last were already open; the other two are new | A0 and "what could bite us" in 10.3 |
| 7. `ToolCall` lacked what ten readers need | checked for `WRITES_NO_PROJECT_FILE`, `OTHER_RULED_TOOLS`, the `Read` default, the `ToolUse` readers | the parts table in 4.1 |
| 8. Couplings the interface missed: the core's other reads and writes of `config.claude`, `find_spec` in `launch.py`, `asuser`'s paths, the failure hints, `RELAY_TEMPLATE`, overlaps in `SessionSpec`, the mode names, the flat `Installation`, the terminal client's own capabilities table | true where checked (`tui/capabilities.py`, `serve.py:720`) | `SettingsBridge`, `failure_hint`, the slimmer `SessionSpec`, `Installation`'s three kinds of findings (3.2), the keys of 3.3 |
| 9. The interface would change again for Pydantic AI and mixed sessions | partly taken now, partly named for later | per-runner capabilities, the async archive that owns resumability, fork points and id rules, two more contracts in 3.1; the store and credential handles are listed in section 11 and not built |
| 10. Moving `ClaudeConfig` makes an import cycle; gaps in the step order | true (`ClaudeConfig` uses `ConfigModel` and the key-name sets of `calu.config`) | `calu.configbase`, empty `__init__` files, the reordered S1, S2, S4 and S7 |
| 11. Too much for one harness: protocol fields, the rename, a stand-in `claude`, a question-engine protocol | agreed, except that the settings models do move (you asked for the configuration behind the abstraction) | section 7; T3 is hook exchanges, not a stand-in binary |

Not verified by anyone yet, and therefore in A0: everything the review says about `agy`'s
tools beyond what the probes saw.
