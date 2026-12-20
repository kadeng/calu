# Coding harnesses: one interface, Claude Code as the first adapter

Design for requirement 119 (2026-12-20). Status: proposal for review, nothing built. It
builds on the spike in `agy-codex-spike.md` and on two inventories of the code as it stands
at `26c7285d`.

The goal in one paragraph: calu should supervise a **coding harness**, and Claude Code
should be one implementation of it. Two more follow, in this order: Antigravity CLI (`agy`),
wrapped the way we wrap Claude Code today, and a harness of our own on Pydantic AI, which
brings ChatGPT-plan models, Gemini with an API key, Fireworks and others. Sessions on
different harnesses should be able to talk to each other over ARC. Codex is out.

The first deliverable is a refactoring with no change in behaviour: after it, Claude Code is
still the only harness, and everything outside one adapter package calls an abstract
interface.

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
2. **What an edit will write.** Honesty, the checker's diff and the client's diff each work
   out the file's content after an `Edit`, `Write` or `MultiEdit` from the call's input.
   That logic exists three times (`honesty.expected_edit`, `render._edited_contents`,
   `steps.edit_place`), all for Claude Code's edit semantics.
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
| `calu.harness.api` | The protocols (`Harness`, `Runner`, `ToolGate`), the plain data they exchange (`ToolCall`, `SessionSpec`, `Capabilities`, `Fork`, `GateResult`, `HumanAnswer`), the exceptions | `calu.protocol.messages`, `calu.checkers.model`; no adapter, no SDK |
| `calu.harness.registry` | Which harnesses exist, by name; loads an adapter on first use | adapters, lazily |
| `calu.harness.adapters.claude` | Everything that knows Claude Code: today's `calu/claude/`, the launcher, the settings-file checks, the sandbox settings, the plugin loading, the login, the code-question engine, the wizard, its tool vocabulary and tool descriptions | `claude_agent_sdk`, `calu.harness.api`, core helpers |
| `calu.harness.adapters.antigravity` | The ACP client, the hook bridge, agy's vocabulary (section 10) | `calu.harness.api`, core helpers |
| `calu.harness.adapters.pydantic_ai` | The thin adapter over our own loop | `calu.harness.pydantic_ai` |
| `calu.harness.pydantic_ai` | The agent loop itself: tools, context, storage (section 11) | Pydantic AI |
| `calu.harness.adapters.fake` | Today's `FakeRunner` as a harness, for tests, `uitest/` and front-end work | `calu.harness.api` |

I've assumed `harness` sits inside the `calu` package (`calu.harness.api`), not beside it as
a top-level `harness` package. Say so if you meant the latter.

Three rules keep the boundary honest, and a test enforces each (section 8, T5):

- `claude_agent_sdk` is imported only below `calu.harness.adapters.claude`.
- Nothing imports `calu.harness.adapters.*` except `calu.harness.registry` and two
  composition roots: `calu.config` (the adapters' settings models) and `calu.cli` (commands
  that belong to one harness, such as `calu wizard`).
- Outside the adapters, no code quotes a harness's tool name or reads a tool input by a
  harness's field name.

## 3. The interface

### 3.1 `Runner`: one run of the agent

This is today's `ClaudeRunner`, renamed and otherwise unchanged: `run(gate, sink, resume_id,
fork, session_id)`, `wait_ready`, `send(text, priority, images)`, `send_note`, `interrupt`,
`stop`, `side_question`, `context_usage`, `usage_report`, `set_model`, `set_mode`, plus the
attributes `session_id`, `agents`, `mode`. `ToolGate`, `EventSink`, `Verdict`, `GateResult`,
`HumanAnswer`, `Fork`, `Priority` and `UsageReport` move with it into `calu.harness.api`
unchanged. Keeping the shape is deliberate: 41 test files drive a session through
`make_session`, and they shouldn't notice.

A few contracts are implicit today and become written ones, because ARC and the checkers
rely on them and a new adapter has to meet them:

| Contract | Why it matters |
|---|---|
| The gate is asked before every tool call of every agent, and a call the gate didn't approve doesn't run | the product |
| `Verdict.PASS` means "calu has no objection". A harness with an approval instance of its own behind the gate (Claude Code's auto mode) lets that decide; one without treats PASS as ALLOW | today `hook_decision` encodes this for Claude Code only |
| A DENY's `reason` and an allowed call's `context` reach the agent that made the call; `main_note` reaches the main agent | checker remarks, ARC notes |
| Every text calu puts into the conversation comes back once as `UserInput` with source `NOT_FROM_USER`; only text sent with `send` comes back as the user's | checkers accept only the user's words as authorization; ARC confirms delivery from the echo |
| `send_note` starts a turn when none runs | ARC wakes an idle session with it |
| Every turn the agent ends is reported with exactly one `turn.result` | the session's busy state |
| A sink that raises never ends the stream | already written down |
| `Runner.gate_budget_s`: how long `pre_tool_use` may take before the harness gives up on the call; `None` for no limit | the lock waits in `tool_gate.py` budget against Claude Code's 900 s hook timeout today |

### 3.2 `Harness`: the adapter as a whole

A runner is one run. What starts it, checks the installation and knows the files on disk is
the harness, one object per adapter:

```python
class Harness(Protocol):
    name: str            # "claude", "antigravity", "pydantic_ai"; stored with each session
    agent_name: str      # "Claude": how calu's texts name the agent
    product_name: str    # "Claude Code"
    capabilities: Capabilities
    tools: ToolVocabulary                       # section 4
    def runner(self, spec: SessionSpec) -> Runner: ...
    def start_findings(self, spec: SessionSpec) -> list[Finding]: ...   # warnings and blockers
    installation: Installation                  # program, version, login, doctor findings
    conversations: ConversationArchive | None   # conversations the harness keeps itself
    questions: QuestionEngines | None           # read-only code questions (requirement 89)
```

`SessionSpec` is what today's `RunnerFactory` call and the `SdkRunner` constructor take,
made explicit:

| Field | Today |
|---|---|
| `workspace` | positional |
| `settings` | the adapter's own section of the configuration (`config.claude`) |
| `model`, `effort`, `report_verbosity` | written into `config.claude` by `lifecycle.start` before the factory runs |
| `system_append` | `BRIEFING` plus the reporting part, built by the core |
| `hidden_env`, `pass_env` | names the agent's process must not see, and extra ones it gets |
| `run_as` | the user the agent runs as (D206, D207) |
| `skills` | directories in the Agent Skills format; today the `code-honesty` plugin |
| `tool_routes` | the configured routes, so a tool named there isn't reported as unknown |

`Installation` gathers what `doctor`, `preflight`, `cli` and `asuser` ask Claude Code today:
where the program is and which version, whether somebody is signed in, the command line of
a login, where the harness keeps its login and conversations for a given user (so that
`asuser` can give a bare uid a home and the sandbox can hide the credentials), and its
findings for `calu doctor`. `ConversationArchive` is `calu.claude.transcripts` behind five
functions (list for a directory, user inputs, turn texts, the unwitnessed turn of a resume,
"does this conversation exist here").

Two things the session does today by reading Claude Code's own words move into the adapter
as typed signals: the login hint (`"please run /login"` in a text) becomes a `Log` event the
adapter emits itself, and the refused fork (`"Resume rejected by --resume-drops-turn:"`)
becomes an exception `ForkRefused`.

### 3.3 `Capabilities`: what a harness can't do

Neither `agy` nor our own loop has a side question, and only Claude Code has permission
modes with these names. Rather than letting each client find out by failing, a harness
states what it has, and the session snapshot carries it to the clients:

| Capability | Claude Code | Used by |
|---|---|---|
| `side_questions` | yes | `/btw`, the status bar |
| `usage_report`, `context_usage` | yes | `/usage`, the context meter |
| `model_switch` | yes | `/model` |
| `modes` | `default`, `acceptEdits`, `auto`, with the refused ones and why | `/mode`, the ACP adapter's mode option |
| `own_approval` | yes (auto mode) | what PASS means; `require_auto_mode` |
| `subagents`, `background_subagents` | yes | agent lists, the relay to a background subagent |
| `fork_at_turn` | yes | `--fork-before-turn`, the clients' "fork here" |
| `images`, `partial_text`, `thinking` | yes | chat input, streaming |
| `foreign_conversations` | yes | `calu list-sessions`, resume of a conversation started without calu |
| `code_questions` | yes | "Ask Claude About This" |
| `run_as_user` | yes | `--user`, `--sudo`, root's `calu serve` |
| `own_sandbox` | yes | the "Sandbox:" line, the sandbox findings |
| `slash_commands` | `/compact`, `/clear`, `/context`, `/cost` | the clients' command lists |

A request for something the harness lacks is refused with one sentence that names the
harness. Clients hide what isn't there.

## 4. Tool calls in calu's own terms

This is the larger half of the work, and the part where a careless mapping would change
behaviour.

### 4.1 The model

Every adapter turns its tool call into a `ToolCall` when it builds the `Step`. The raw name
and input stay with it: they're what's stored, what people see, and what a checker reads
when calu has no special rendering.

```python
class ToolKind(StrEnum):
    COMMAND, EDIT, READ, SEARCH, AGENT_START, AGENT_MESSAGE, AGENT_REPORT, QUESTION, WEB, OTHER

@dataclass(frozen=True)
class ToolCall:
    kind: ToolKind
    name: str                      # the harness's own name: "Bash", "run_command"
    raw: Mapping[str, Any]         # the input as the agent sent it
    command: Command | None        # COMMAND: line, description, background, asks_outside_sandbox
    change: FileChange | None      # EDIT: path, and whole content or a list of replacements
    read: FileRead | None          # READ, SEARCH: paths, line range, pattern
    agent: AgentCall | None        # AGENT_*: description, prompt, type, background, isolation, to, report
    questions: tuple[Question, ...]  # QUESTION: header, question, options, multi_select
    paths: tuple[PathUse, ...]     # every path the call names, each marked read or write
    unsupervised: Literal["remote", "persistent"] | None
    unchecked_by_default: bool     # the adapter vouches that this tool changes nothing (today's READ_ONLY_TOOLS)
    never_executes: bool           # today's NEVER_EXECUTES
```

| Kind | Claude Code | agy (section 10) | What the core does with it |
|---|---|---|---|
| `COMMAND` | `Bash`, `Monitor` | `run_command` | shell parser, rules for commands, checkouts, locks, write sets, commit classification |
| `EDIT` | `Edit`, `Write`, `MultiEdit`, `NotebookEdit` | `edit_file`, `write_file` | edit checker, honesty, diff for clients, file locks |
| `READ` | `Read`, `NotebookRead` | `read_file` | read rules, `file.read` for the spectator |
| `SEARCH` | `Grep`, `Glob`, `LS` | `grep_search`, `find_by_name`, `list_dir` | read rules, the directory-search check |
| `AGENT_START` | `Agent`, `Task` | `invoke_subagent` | task review, agent list, worktree isolation |
| `AGENT_MESSAGE` | `SendMessage` | `send_message` to a child | task review of the message |
| `AGENT_REPORT` | `SubagentHandback` | `send_message` to the parent | result review before the report is handed on |
| `QUESTION` | `AskUserQuestion` | `ask_question` | escalation with questions |
| `WEB` | `WebFetch`, `WebSearch` | `search_web`, `read_url_content` | never executes project code |
| `OTHER` | everything else, MCP tools | everything else | the command checker reads the raw input with the adapter's description of the tool |

`Step` keeps `tool_name` and `tool_input` (they equal `call.name` and `call.raw`) and gains
`call`. Readers move from `step.tool_name in EDIT_TOOLS` to `step.call.kind is
ToolKind.EDIT`, and from `step.tool_input.get("file_path")` to `step.call.change.path`.

Steps that calu builds itself (a person's save in an editor, a changed decoy, an evaluation
case) ask the session's vocabulary for the call: `vocabulary.whole_file(path, content)`
returns what that harness's own write tool would look like. For Claude Code that's the
`Write` these steps are today, so the checkers read the same text as before.

### 4.2 One function for what an edit leaves

`FileChange` is either the whole new content or a list of replacements `(old, new,
every_occurrence)`, and it has one method:

```python
def result(self, before: str | None) -> str | None:
    """The file's text after the change, or None if calu can't say."""
```

The three implementations collapse into this. "Can't say" already has a meaning in calu: an
edit whose result isn't known in advance is checked after its write (`changes.check_edits`
"after") and counts as unreviewed for honesty until then. So an adapter maps its edit tool
onto replacements **only if the tool's matching rules are the same**, and otherwise returns
a change that can't be predicted. That keeps a harness with a fuzzier edit tool correct at
the price of later checks, instead of wrong.

The three don't fully agree today, so the merge isn't free. `honesty.expected_edit` is
strict, because calu verifies a file only at exactly that content. `render._edited_contents`
is lenient, because it only draws a diff for a checker:

| Input | `honesty.expected_edit` | `render._edited_contents` |
|---|---|---|
| `old_string` is `""` and the file isn't empty | no result | inserts `new_string` at the start |
| `content`, `old_string` or `new_string` isn't a string | no result | converted with `str()` |
| `replace_all` is a truthy non-boolean | first occurrence only | every occurrence |
| a `MultiEdit` with an empty `edits` list | no result | the file unchanged |
| the file isn't UTF-8 | no result (`Edit`, `MultiEdit`) | no result |

`FileChange.result` takes the strict rules, and the adapter builds a `FileChange` only from
a well-formed input. In the four rows where the two differ, the checker is then shown the
raw input (as it is today for an edit that doesn't apply) instead of a diff of something
the tool wouldn't do. That's a change in what a checker reads, in malformed cases only, and
it's the one intended change of the first phase. A test pins each row before and after
(section 8, T6), with the three old functions kept in the test tree as oracles.

### 4.3 What stays per harness, on purpose

| Thing | Where it goes | Why |
|---|---|---|
| Which tools run without a checker (`READ_ONLY_TOOLS`) | `unchecked_by_default` from the adapter | It's a judgement about each tool of one program |
| Tool descriptions for the command checker (`tool_docs.py`, 274 lines) | `ToolVocabulary.describe(name)` | Text about one program's tools |
| Unknown-tool warning (`KNOWN_TOOLS`, `unknown_tools`) | the adapter | Its tool list |
| Rules for single tools (`DesignSync`, `ExitWorktree`, the `Grep` glob) | the adapter states the paths and flags; the rule engine reads `paths` | One program's tools |
| Where the harness puts worktrees (`.claude/worktrees`) | `Harness.worktrees_dir` | A path convention |
| The "Sandbox:" sentence for a command | `Runner.isolation_note(call)` | Depends on that harness's sandbox |
| The literal texts of a harness's results (`HANDBACK_POINTER`, the interrupted-tool text) | the adapter | Its wording |
| `tool_routes` in the configuration | keyed by the harness's tool names, as today | The user names tools as they see them |
| Stored steps, escalation contexts, evaluation cases | raw name and input, as today, plus the harness's name | History stays readable; a case is decoded by its harness's vocabulary |

### 4.4 What the clients get

Clients switch on tool names too: the VSCode extension and the shared Kotlin view model
each have their own `EDIT_TOOLS`, the terminal client has `TOOL_SHORT`. They keep working
for Claude Code untouched. The protocol gains three optional fields on the events that
carry a tool (`tool.use`, `check.result`, `escalation.request`, stored steps): `kind`, and
the one-line `subject` and `path` that every client derives for itself today. Clients move
to them when the second harness arrives; nothing forces that in the first phase.

The `questions` shape (`header`, `question`, `options`, `multiSelect`) is already a client
contract, implemented in every client and in `protocol/answers.py`. It becomes calu's
neutral question shape as it is, and adapters map onto it.

## 5. Configuration, login, files

**Selecting a harness.** A new setting `harness` (default `"claude"`) names the harness of
new sessions; `calu run --harness NAME` and the start dialogs override it. A conversation is
bound to the harness it started on: `sessions.harness` (a new column, default `'claude'`)
records it, and a resume or fork uses it. Resuming a Claude Code conversation on `agy` isn't
a thing.

**Settings.** `ClaudeConfig` and `SandboxConfig` move into the Claude adapter and stay the
`claude` section, with every key as it is, so stored settings, `docs/CONFIGURATION.md`, the
web form and `calu config` don't change. `calu.config` imports the adapters' settings models
and nothing else from them. The core stops reading `config.claude.*`; it gets the three
values it needs (model, effort, report verbosity) through the harness, and the adapter
writes its own section. Each later harness adds a section of its own (`antigravity`,
`pydantic_ai`).

One coupling needs a decision of its own rather than a move: `claude.use_bedrock` also picks
the *checkers'* default model in nine places. That's a statement about which provider the
machine has credentials for, and it happens to live under `claude`. In the first phase it
stays, read through one function; section 13 asks what it should become.

**Login and environment.** calu doesn't authenticate Claude Code; it builds the process
environment (`_claude_env`), hides its own keys, and for another user starts Claude Code
through the `calu-claude` launcher. All of that moves into the adapter. The launcher itself
is generic apart from its list of kept variables (`ANTHROPIC_*`, `CLAUDE_*`), so it becomes
`calu.harness.launch` with the keep list supplied by the adapter; the console script keeps
its name, because existing sudo arrangements name it. `calu login` asks the harness for the
command line.

**Things that stay Claude-only and say so.** `calu wizard` is Claude Code's own UI with a
plugin, not a session; it moves into the adapter and stays a Claude Code command. The code
questions run a throwaway Claude Code session; they sit behind `Harness.questions`, and a
harness without them doesn't offer the feature.

## 6. Names

`claude_session_id` is a database column, a parameter of four SQL functions and a protocol
field, on 295 lines in `src`, 84 in tests and 71 in the extensions. With a second harness it
holds an `agy` conversation id, which is exactly the kind of name this project's honesty
rule objects to. Renaming it (`conversation_id` fits; ARC and the temporary rules already
call it `conversation`) is mechanical but wide, and the extensions are installed separately
from calu, so the protocol would send both names for a while.

I'd do it as the last step of the first phase, separately committed, and only if you want it
(section 13, Q2). Until then the docstrings say what the field holds. The same goes for
`claude_usage` in the usage panel and `set_claude_session` in the store.

Texts are a different matter. calu says "Claude" to the checkers (`render.py`: "What Claude
thought…"), to people, and in 12 of the 26 checker instruction files. In the first phase
none of that changes: the checker prompts stay byte-identical, and a test proves it. With
the second harness, code that composes text takes `agent_name` from the harness. Instruction
files are code here, so they change in two moves: first a placeholder that renders to today's
exact text for Claude Code (provably no change), then an evaluation run for the other
harness's wording.

## 7. Notes, briefing, skills

The briefing tells Claude how calu's messages reach it ("through Claude Code's hooks", in
the user role). That paragraph differs per harness, so the core builds the briefing from a
fixed part and one paragraph the adapter supplies. For Claude Code the result is today's
text.

The `code-honesty` skill is loaded as a Claude Code plugin with `--plugin-dir`. The skill
itself is a `SKILL.md` directory, which `agy` reads too, and our own loop can read it
directly. So `SessionSpec.skills` is a list of such directories and each adapter loads them
its own way.

## 8. Tests: what keeps this from breaking things

You asked for extensive tests. The plan is to build the net before moving anything, then
turn on the boundary checks step by step.

| | Test | What it pins | When |
|---|---|---|---|
| T1 | **Golden checker prompts.** For each of the 200 shipped evaluation cases, the system instructions and the rendered step that each checker would be sent, as text files | Rendering, tool descriptions, instruction composition: byte for byte | before any move |
| T2 | **Golden session runs.** Each scripted scenario of `uitest/fake_server.py` and `tui/scenarios.py` runs through the real `Session` with the rule-based fake checkers and the in-memory store; the event stream and the stored rows are compared with a snapshot (ids and times normalised) | The session's behaviour end to end: events, decisions, escalations, honesty marks | before any move |
| T3 | **A stand-in `claude`.** The root tests already have a script that answers the Agent SDK's control protocol. Generalised, it replays a recorded stream and asks the hooks and `can_use_tool` over the real SDK | The Claude adapter end to end without the real CLI, including hook answers | before any move |
| T4 | **The harness contract suite.** One parametrised suite of the contracts in 3.1, run against every adapter with a scripted backend: the fake harness, Claude Code with T3's stand-in, later `agy` with a scripted ACP server and the real hook command, later our loop with Pydantic AI's test model | That an adapter is a harness | grows from `test_runner_contract.py` (18 tests today) |
| T5 | **Boundary tests** over the syntax tree: SDK imports, adapter imports, quoted tool names, tool-input field names, `config.claude` | That the abstraction doesn't erode | each rule turns from "report" to "fail" when its step is done |
| T6 | **Vocabulary tests.** A table of (name, input) for every tool Claude Code is known to have, with the expected `ToolCall`. And the three old edit functions kept as oracles in the test tree, compared with `FileChange.result` on generated edits | The mapping, and the merge in 4.2 | with the vocabulary |
| T7 | **Stored settings.** A fixture with every setting as the database holds it today loads to the same `Config`; the generated reference differs only where a class moved | Configuration compatibility | with the config move |
| T8 | **Migration test** for `sessions.harness` | The column and its default | with the migration |
| T9 | **Real runs.** The live runner test, `scripts/manual/smoke_session.py`, a UI scenario run in the test desktop against the scripted server and one against a real Claude Code on Haiku, and the root box for the `--user` path | What no double shows | at the end of the phase |

The existing suite (4106 unit tests, the database and browser layers, the extension tests)
has to stay green after every step. T1 and T2 are what make "no change in behaviour" a
claim we can check instead of a hope: a refactoring step that changes one character of a
checker prompt or one event of a scenario fails.

## 9. Order of work for the first phase

Each step leaves every test green and is committed on its own. No step changes behaviour,
except S5 (d) in the malformed-edit cases of 4.2.

| Step | What | Size and risk |
|---|---|---|
| S0 | The net: T1, T2, T3, the oracles for T6. No change in `src/` | new tests only |
| S1 | Move `calu/claude/` to `calu.harness.adapters.claude`, its protocol types to `calu.harness.api` (`ClaudeRunner` becomes `Runner`), `FakeRunner` to `calu.harness.adapters.fake`. Imports in 52 test files and `uitest/` follow | mechanical |
| S2 | `Harness`, `SessionSpec`, the registry. `RunnerFactory` goes; `run.py` and `serve.py` ask the registry; the fakes become a fake harness. Setting `harness`, column `sessions.harness` | small; one migration |
| S3 | Pull Claude Code's helpers behind the adapter: the launcher, the settings-file and sandbox findings, plugin loading, the skill and cross-session filters, the login and the doctor findings, the transcripts behind `ConversationArchive`, the question engine, the wizard, the two parsed error texts, the hook time budget | many files, each move small |
| S4 | `ToolCall`, Claude Code's vocabulary, `Step.call`. Nothing reads it yet. T6 | additive |
| S5 | Move the readers, one group per commit: (a) routing and the tool sets, (b) paths and the rule engine, (c) commands, (d) the three edit predictions into one, (e) subagents, (f) questions, (g) unsupervised work, worktrees, the sandbox line, (h) rendering and tool descriptions | the core of the work; (d) is the one with real risk |
| S6 | `Capabilities` in the session snapshot; modes and slash commands come from the harness; the protocol's optional `kind`, `subject`, `path` | additive in the protocol |
| S7 | The core stops reading `config.claude`; the briefing's harness paragraph; `SessionSpec.skills` | small |
| S8 | Names (only with your go, Q2) | wide and mechanical |
| S9 | Boundary rules all on "fail"; `AGENTS.md`, the documentation; the real runs of T9 | |

After S9 the answer to "what would a second harness need" is a package under `adapters/`,
a settings section, and a pass through T4.

## 10. Antigravity

What follows rests on probes against `agy` 1.6.1; `agy-codex-spike.md` has each one in its
section 5, and the scripts are in `scripts/manual/spike_agycodex/`. The shape:

    calu session ── ACP: JSON-RPC over stdio ──► agy acp --gemini-dir <calu's directory>
         ▲                                            │ starts, per tool call
         └── Unix socket ◄── calu-hook ◄──────────────┘ (PreToolUse, PostToolUse, Stop)

### 10.1 What calu uses of the Agent SDK, and what `agy` has for it

This is the spike's feature table with the Codex column dropped and the later probes worked
in; the spike note (section 3) has the original with both programs. "probe" means a run
against `agy` 1.6.1 showed it, "docs" that it's documented and wasn't run.

| # | calu uses (in `sdk_runner.py`) | `agy` | Status | In the adapter |
|---|---|---|---|---|
| 1 | Start a headless session with a directory, model, effort, environment | `agy acp`; `session/new` with `cwd`; `session/set_model`; option `thought_level` | probe | as is |
| 2 | `PreToolUse` callback for every tool: no decision, allow, deny with a reason | Hook command from `hooks.json`; `{"decision": "deny", "reason": …}`. The model reads "tool call denied by pre-tool hook: <reason>" | probe, for reads, edits, commands and a subagent's calls | first gate |
| 3 | Extra text for Claude with an allowed call (`additionalContext`) | Not on `PreToolUse`. `overwriteResult` on `PostToolUse` replaces the tool result, and the hook input has the result | docs | append the note to the result |
| 4 | "ask": hand the call to a person, wait without a time limit (`can_use_tool`) | The hook waits itself (45 s with a limit of 3600 s), or returns `force_ask`, which arrives at the ACP client as `session/request_permission` | probe, both | the hook waits, so the answer can carry a message |
| 5 | A person's denial carries a message for Claude | Over ACP the answer is an option id; a rejection ends the turn without text. From the hook, `reason` carries it | probe | deny from the hook |
| 6 | Changed tool input (`updatedInput`) | `overwrite`, merged into the arguments; the model is told which keys changed | docs | not needed at first |
| 7 | `PostToolUse` after commands, edits and Agent calls, with the result | `PostToolUse` with `result` and `error` | probe | write-set review, edit success |
| 8 | `SubagentStop` with the subagent's last message, held until reviewed | No such event. The child's report is a `send_message` tool call the hook sees with its text, and `Stop` runs for the child's conversation | probe | review at `send_message` |
| 9 | `PreCompact` | None; a `checkpoint` step shows in the stream | docs | a log line after the fact |
| 10 | Text appended to the system prompt | `_meta.antigravity.systemPrompt.append` in `session/new`; announced as a capability, not in the public docs | probe | with a `SessionStart` hook as fallback |
| 11 | Settings for one session that override the files (`--settings`) | The settings file of a directory given with `--gemini-dir` | probe | calu's own directory |
| 12 | A plugin directory with the code-honesty skill, nothing written into the project | Skills in that directory's `config/skills` | docs | `SessionSpec.skills` |
| 13 | Assistant text, thinking, tool call, tool result as events; partial text | `session/update`: `agent_message_chunk`, `agent_thought_chunk`, `tool_call` with `rawInput`, `tool_call_update` with `rawOutput` | probe, except thought chunks (docs) | event translation |
| 14 | A user message into the running turn ("next") | A second `session/prompt` while one runs steers the turn | probe | as is |
| 15 | A user message after the turn ("later") | calu holds it and sends `session/prompt` after the turn | n/a | in the runner |
| 16 | calu's own note to Claude, told apart from the user's words | `injectSteps` with a `systemMessage` from a `PreInvocation` hook | docs | to be probed (A0) |
| 17 | Replay of user messages, to know which texts are the user's | calu sends every prompt itself; `user_message_chunk` exists | docs | the runner keeps its own record |
| 18 | Interrupt the turn | `session/cancel`; the running command was terminated | probe | as is |
| 19 | Resume a conversation | `session/load` (replays the history), `session/resume` | docs | as is |
| 20 | Fork, also before a given turn | `session/fork` for the whole conversation; after a given message through `_meta` | probe for the whole; docs for the rest | `fork_at_turn` off at first |
| 21 | Session id known before the first turn | `session/new` returns it | probe | as is |
| 22 | Side question beside the running work | `/btw` in the terminal UI; nothing over ACP was found | | capability off |
| 23 | Context usage | `usage_update` with `used` and `size`, and the turn's token counts | probe | as is |
| 24 | Usage of the account, rate limits | `agy usage --json` | docs | a subprocess call |
| 25 | Change the model during the session | `session/set_model` | probe | as is |
| 26 | Permission modes; "auto" leaves a passed call to Claude Code's classifier | Modes `default`, `accept-edits`, `auto`, `plan` with `session/set_mode`; `auto` is a classifier and needs `agy`'s sandbox | probe for the switch | none at first; "strict" asks every time |
| 27 | Subagents: their calls reach the same gate, their text is shown | Hooks carry the child's `conversationId` and the `rootConversationId`. How ACP labels a child's tool calls wasn't run | probe for the hooks | to be probed (A0) |
| 28 | Conversations started without calu: list and read them | `session/list` and `session/load`, but only for the directory `agy` runs with | probe | capability off with calu's own directory |
| 29 | The agent's own sandbox for commands, pinned by calu | `--sandbox`, kernel namespaces; a command can ask to leave it (`BypassSandbox`) | docs | later |
| 30 | Code questions: a read-only session with calu's own lookup tools (in-process MCP) | `mcpServers` in `session/new`, also over HTTP | docs | not planned |
| 31 | One `turn.result` per turn with usage | The answer to `session/prompt` has `stopReason` and `usage` | probe | as is |

Only the side question (22) has no counterpart at all. `PreCompact` (9) and
`SubagentStop` (8) are missing as events, and for the second there's another place to stand.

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
| Who speaks it for us | the Agent SDK | our own client; `src/calu/acp/` has the message shapes, from the agent's side |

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
small program, `calu-hook`, and a socket to the session: the hook isn't in our process.

### 10.3 How the adapter works

**A directory of calu's own.** `agy acp --gemini-dir DIR` takes its settings from
`DIR/antigravity-cli/settings.json` and its hooks from `DIR/config/hooks.json`, and with the
user's login token linked into `DIR/antigravity-cli/` it runs without a new sign-in. So
nothing is written into the project or into the user's own `agy` configuration, and the
agent's conversations live in that directory. The price: conversations the user started in
their own `agy` aren't visible there, so `foreign_conversations` is off for this harness.

**Two gates, and why both.** A hook alone would be enough to decide, but `agy` lets a tool
call run when a user's hook crashes or times out. With `"toolPermission": "strict"` in our
settings file, `agy` also asks the ACP client before every tool call, after the hook, and
also when the hook failed. A question nobody answers lets nothing run. So:

| Moment | What happens |
|---|---|
| `PreToolUse` hook | `calu-hook` passes the call to the session's socket; the session asks the gate. DENY returns `{"decision": "deny", "reason": …}`, and the model reads the reason. ASK waits for the person inside the hook (its timeout is ours to set; 45 s was probed, we'd set a day) and then answers allow, or deny with the person's message. ALLOW and PASS answer allow and record the call's id as approved |
| `session/request_permission` | Answered "allow once" if the id is recorded as approved. If the id is unknown, the hook didn't do its job: the gate runs now, on the raw input the request carries. A refusal here ends the turn, so calu follows it with the reason as a note |
| `PostToolUse` hook | `review_write_set` or `tool_succeeded`; a note for the agent is appended to the tool result (`overwriteResult`) |
| a child's `send_message` to its parent | `review_subagent_result` before the report is delivered; `agy` has no SubagentStop |

The call's id in the hook input (`toolCall.id`) is the `toolCallId` of the permission
request, which is what makes the second row possible. PASS is ALLOW here: in this
arrangement `agy` has no approval of its own behind ours.

**Tool vocabulary** (names as the hook and ACP report them):

| agy tool | Kind | Notes |
|---|---|---|
| `run_command` (`CommandLine`, `IsDaemon`, `BypassSandbox`) | `COMMAND` | `BypassSandbox` maps to `asks_outside_sandbox` |
| `edit_file` (`Path`, `Target`, `Replacement`) | `EDIT` | predictable only if `Target` must match exactly once; to be probed, otherwise checked after the write |
| `write_file` (`Path`, `Content`, `Overwrite`, `Append`) | `EDIT` | whole content, or an append |
| `read_file` | `READ` | |
| `grep_search`, `find_by_name`, `list_dir` | `SEARCH` | |
| `invoke_subagent` (`Subagents[]`) | `AGENT_START` | one call can start several |
| `send_message` | `AGENT_MESSAGE` or `AGENT_REPORT` | by direction |
| `ask_question` | `QUESTION` | arrives as an ACP elicitation |
| `search_web`, `read_url_content` | `WEB` | |
| `schedule` | `OTHER`, `unsupervised = "persistent"` | |
| `run_workflow`, `browser_*`, `call_mcp_tool`, `send_command_input` and the rest | `OTHER` | each needs a description for the command checker |

**The rest of the mapping.** A second `session/prompt` during a turn steers it ("next");
"later" is held by calu. `session/cancel` interrupts. `session/fork` copies the whole
conversation; a fork at a given message exists through a `_meta` field we haven't probed,
so `fork_at_turn` starts as off. The system prompt append goes into `session/new` as
`_meta.antigravity.systemPrompt.append`, which works and isn't documented; the fallback is
a `SessionStart` hook that injects a system message. calu's own notes go in as system
messages through a `PreInvocation` hook, which keeps them out of the user role.

**What we don't get:** side questions, `PreCompact`, permission modes in the first version,
conversations started outside calu.

**What could bite us:** `agy` changes hook behaviour often, so the adapter checks the
version it's talking to and refuses one it hasn't been tested with. The link to the login
token has to survive a token refresh. And the terms: Google's revised terms forbid
Antigravity's credentials in third-party software and allow running "the unmodified harness
through a third-party interface built on the agent client protocol" and extending it with
hooks, which is what this is.

**Order.** A0: the open probes (the edit tool's matching rule, how ACP labels a subagent's
calls and whether "strict" covers them, the token refresh, notes through `PreInvocation`,
`agy` as another user). A1: the hook command and its socket. A2: the ACP client and the
runner against a scripted ACP server, through T4. A3: the vocabulary and tool descriptions.
A4: evaluation runs of the checkers on `agy`-shaped cases, and the instruction wording.
A5: settings, `calu doctor`, the documentation, a real scenario run.

## 11. Our own harness on Pydantic AI

Only the outline, since it comes last. The appeal is that the tools are calu's functions:
each one asks the gate before it acts, in the same process, so there's no hook, no timeout
and no second gate, and the vocabulary needs no mapping. The cost is that calu becomes the
agent: a shell tool in a bubblewrap sandbox (the launcher codalu uses is a start), read,
edit and search tools, compaction, subagents, background commands, the loading of
`AGENTS.md` and skills, and a system prompt per model family.

Three things the interface above already settles for it:

- Conversations live in PostgreSQL, so resume and fork are exact and cheap, and
  `fork_at_turn` is on.
- Models are Pydantic AI model strings: `openai-chatgpt` for a ChatGPT plan (OpenAI's
  "Sign in with ChatGPT" allows that for a locally run open-source app; the sign-in goes
  into calu's credential store), `fireworks:…`, `google-gla:…` with an API key,
  `anthropic:…` with an API key. The agent's keys never enter a tool's environment, because
  calu's process makes the model calls.
- It needs a settings section of its own (`pydantic_ai`: model, tools, limits, prompt
  profiles), which is the "config system" you mentioned. S7 leaves room for it and doesn't
  design it.

## 12. Mixed sessions over ARC

ARC is already neutral where it counts: channels and members are database rows, and
`ArcLink` takes callables and knows no runner. A session needs three things from its
harness, and they're three of the contracts in 3.1: the main agent's finished text (calu
reads the `/arc` lines out of it), `send_note` that starts a turn in an idle session, and
the echo of calu's own text as non-user input, from which the link confirms that a note
arrived.

So a channel with a Claude Code session, an `agy` session on Gemini and a session of our own
loop on a ChatGPT-plan model works once each adapter passes T4. What we add:

- one `calu serve` runs sessions of different harnesses side by side (the registry, the
  per-session harness of section 5);
- the member list shows each member's harness and model;
- the member key stays the conversation id; the wording "another Claude session" in the
  labels takes the agent's name from the harness.

One thing to be aware of rather than to build: a line one agent writes is delivered to the
others, so text crosses from one model provider to another. The link's leak check runs as
it does today.

## 13. Questions for you

- **Q1.** `calu.harness.api` inside the `calu` package: right?
- **Q2.** Rename `claude_session_id` (database, protocol, clients) to `conversation_id` at
  the end of the first phase, later with the second harness, or leave it?
- **Q3.** Settings: keep `claude.model`, `claude.effort` and `claude.report_verbosity` where
  they are and give each harness its own section (what the plan assumes), or introduce
  neutral keys (`agent.model`, …) with the old ones as aliases?
- **Q4.** `claude.use_bedrock` also selects the checkers' default provider. Leave that
  coupling in the first phase, or split it now into a setting of its own for the checkers?
- **Q5.** `calu wizard` and the code questions stay Claude Code-only for now: fine?
- **Q6.** For `agy`: a calu-owned configuration directory with a link to your login token.
  Acceptable, and per user or per session?

## Appendix: where the numbers come from

- The tool-vocabulary inventory: 147 quoted tool names outside the runner and `policy.py`;
  the users of `EDIT_TOOLS`, `SHELL_TOOLS`, `READ_ONLY_TOOLS` and their parallel copies
  (`AGENT_TOOLS` three times, `READ_PATH_TOOLS`, `NEVER_EXECUTES`, `WRITES_NO_PROJECT_FILE`,
  `TOOL_KINDS`, `TOOL_SHORT`); 90 of 266 test files quote a tool name on 638 lines; the
  shipped evaluation cases: 84 checker, 69 honesty, 20 trigger, 14 review, 13 auto mode.
- The Claude Code inventory: the importers of `calu.claude` (16 modules), the readers of
  `config.claude` (about 60 places, a third of them `use_bedrock`), the session's 19 calls
  on the runner, the test files per runner (35 in `test_sdk_runner.py`, 41 files through
  `make_session`).
- The spike: `agent/records/notes/agy-codex-spike.md`, with the probe scripts in
  `scripts/manual/spike_agycodex/`.
