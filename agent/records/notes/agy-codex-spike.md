# Driving Codex and Antigravity CLI the way calu drives Claude Code

A spike of 2026-12-19 on the branch `spike/agycodex`. The owner asked how much work it would
be to put an abstraction over Claude Code and to support OpenAI's Codex CLI (`codex`) and
Google's Antigravity CLI (`agy`) as well. Nothing in `src/` was changed. This note has the
research, the probes that were run against the installed programs, a feature table, and an
estimate.

Versions on the machine: `codex-cli 0.179.0`, `agy 1.6.1`, Claude Code 2.1.352 with
`claude-agent-sdk` 0.2.179. Both other programs were logged in with a subscription.

## 1. The short answer

Both can be driven closely enough for calu's gate. Neither offers what the Claude Agent SDK
offers, a Python callback inside the client for every tool call. Both offer the same
replacement: a **hook command** that the agent program starts before and after each tool
call, plus a **JSON-RPC connection** for the conversation.

    Claude Code   SDK ── stream-json + control requests ──► claude
                   └── hook callbacks run inside calu's process

    Codex         calu ── JSON-RPC (app-server) ──► codex app-server
                  codex ── starts `calu-hook` per tool call ──► calu's socket

    agy           calu ── JSON-RPC (ACP) ──► agy acp
                  agy ── starts `calu-hook` per tool call ──► calu's socket

| Question | Codex | agy |
|---|---|---|
| Which interface | `codex app-server` (JSON-RPC over stdio) and hooks from `hooks.json` | `agy acp` (Agent Client Protocol over stdio) and hooks from `hooks.json` |
| Official SDK | Python `openai-codex` (wraps the app-server) and TypeScript `@openai/codex-sdk` (wraps `codex exec`). Neither exposes approvals or hooks in its public API | Python `google-antigravity`. It has callbacks like the Agent SDK's, but it runs another program (`localharness`) with an API key or Vertex, not `agy` with the subscription login |
| Recommended | Speak the app-server protocol directly, as `calu.ide` and `calu.acp` already speak JSON-RPC | Speak ACP directly; calu has the message shapes in `src/calu/acp/` |
| Gate before every tool call | yes, by hook; verified for commands, patches and the subagent tool | yes, by hook; verified for reads, edits, commands and subagent calls |
| Largest gap | A hook cannot hand a call to a person ("ask"); hosted web search runs past the hooks | A hook that crashes or runs out of time lets the call through; a person's rejection over ACP ends the turn without a message |
| Stability | Protocol labelled experimental, schema generated per version | Closed source, weekly changes, two used features are not in the public documentation |

My recommendation is in section 8.

## 2. Which SDK

**Codex.** Three ways exist, and only one fits.

| Way | What it is | Fits calu |
|---|---|---|
| `codex exec --json` | One prompt, a stream of whole items, a fixed approval policy. It "immediately rejects approval requests it receives". No steering, no interrupt | no |
| `@openai/codex-sdk` (TypeScript) | Wraps `codex exec`. No approvals, hooks, steer or interrupt | no |
| `openai-codex` (Python, 0.179.0, pins the CLI binary) | Wraps the app-server. The public API has threads, turns, `steer`, `interrupt`, streaming and usage. Its approval modes are "automatic review" and "deny all". The class that takes an approval handler is internal | partly |
| `codex app-server` directly | JSON-RPC 2.0 without the `"jsonrpc"` member, one JSON document per line, both directions. `codex app-server generate-json-schema` writes the schema of the installed version (750 definitions, 110 client requests, 10 server requests, 88 notifications) | **yes** |

The Python SDK would save the JSON-RPC plumbing, which calu already has, and would hide the
three things calu needs most: the approval requests, `thread/inject_items` and a fork at a
given turn. It also pins its own copy of the Codex binary.

**agy.** Three ways as well.

| Way | What it is | Fits calu |
|---|---|---|
| `agy -p --output-format stream-json` | agy's own event format (`init`, `step_update`, `result`). No control channel; a call that needs approval is denied. Subagent steps are not in the stream | no |
| `google-antigravity` (Python SDK, 0.1.24, alpha) | In-process hooks: `pre_tool_call_decide` returns allow, deny with a message, or changed arguments. It starts its own bundled binary and authenticates with a Gemini API key or Vertex. It does not use the `agy` login and offers no Claude models | only for API-key use |
| `agy acp` | The Agent Client Protocol, version 1, with fork, resume, list, modes, models and steering. Hooks from `hooks.json` run in it | **yes** |

The Antigravity SDK is the closest thing to the Agent SDK in shape, and it is the wrong
product for "the agy I am logged in to". It was installed and read, not run: no Gemini API
key is on the machine.

## 3. What calu uses of the Agent SDK, and the equivalent in each

"probe" means a run against the installed program on 2026-12-19 showed it (section 5).
"docs" means it is documented and was not run. "source" means it was read in Codex's source
at tag `rust-v0.179.0`.

| # | calu uses (in `calu.claude.sdk_runner`) | Codex | agy |
|---|---|---|---|
| 1 | Start a headless session with a directory, model, effort, environment | `thread/start` with `cwd`, `model`; `effort` per turn. probe | `session/new` with `cwd`; `session/set_model`, option `thought_level`. probe |
| 2 | `PreToolUse` callback for every tool: no decision, allow, deny with a reason | Hook command. Deny with a reason: probe. The model reads "Command blocked by PreToolUse hook: <reason>". A bare "allow" is an error; to let a call through the hook prints nothing. source | Hook command. `{"decision": "deny", "reason": …}`: probe. The model reads "tool call denied by pre-tool hook: <reason>" |
| 3 | Extra text for Claude with an allowed call (`additionalContext`) | `additionalContext` on PreToolUse (docs) and PostToolUse (probe: the model quoted it) | Not on PreToolUse. `overwriteResult` on PostToolUse replaces the result, so a note can be appended. docs |
| 4 | "ask": hand the call to a person and wait without a time limit (`can_use_tool`) | A hook cannot ask ("parsed but not supported yet"). Two ways around it: the hook itself waits (a timeout of 3600 s was accepted and a 45 s wait worked: probe), or the approval policy `untrusted`, under which the client is asked about every command and every patch (probe) | `"force_ask"` from the hook arrives at the ACP client as `session/request_permission`, also for a read: probe. Or the hook itself waits (45 s with a timeout of 3600 s: probe) |
| 5 | A person's denial carries a message for Claude | The approval answer is `accept`, `acceptForSession`, `decline` or `cancel`, nothing else. The model read "patch rejected by user": probe. A reason has to come from the hook or a `turn/steer` | The answer is an option id. A rejection **ended the turn** with an empty answer: probe. A reason has to come from the hook |
| 6 | Changed tool input (`updatedInput`) | `updatedInput` with `permissionDecision: "allow"`. docs | `overwrite`, merged into the arguments. docs |
| 7 | `PostToolUse` after commands, edits and Agent calls, with the result | `PostToolUse` with `tool_response`: probe | `PostToolUse` with `result`: probe |
| 8 | `SubagentStop` with the subagent's last message, held until reviewed | `SubagentStop` with `last_assistant_message` and `agent_id`: probe. `decision: "block"` sends the subagent on. docs | No such event. `Stop` runs for the subagent's conversation, and the subagent's report is a `send_message` tool call that the PreToolUse hook sees with its text: probe |
| 9 | `PreCompact` | `PreCompact` and `PostCompact` hooks. docs | None. A `checkpoint` step appears in the stream. docs |
| 10 | Text appended to the system prompt | `developerInstructions` in `thread/start`: probe | `_meta.antigravity.systemPrompt.append` in `session/new`: probe. The capability is announced, the public documentation does not describe it |
| 11 | Settings for one session that override the files (`--settings`) | `config` in `thread/start`, and an own `CODEX_HOME`: probe | `--settings` on the command line of print mode; for ACP the settings file of an own data directory (`--app-data-dir`, `--gemini-dir`). not run |
| 12 | A plugin directory with the code-honesty skill, nothing written into the project | Skills in `$CODEX_HOME/skills`. docs | Skills or a plugin in the configuration directory. docs |
| 13 | Assistant text, thinking, tool call, tool result as events; partial text | `item/started`, `item/completed`, `item/agentMessage/delta`, reasoning summaries. probe for items | `session/update` with `agent_message_chunk`, `tool_call` with `rawInput`, `tool_call_update` with `rawOutput`. probe. Thought chunks: docs |
| 14 | A user message into the running turn (`priority: "next"`) | `turn/steer`: probe | A second `session/prompt` while one runs steers the turn: probe |
| 15 | A user message after the turn (`"later"`) | calu keeps it and sends `turn/start` after `turn/completed` | calu keeps it and sends `session/prompt` after the turn |
| 16 | calu's own note to Claude, told apart from the user's words | `thread/inject_items` with a message in the **developer** role: probe, the model named the role. Better than Claude Code, where the note is a user-role message that calu has to label | `injectSteps` with a `systemMessage` from a `PreInvocation` hook. docs |
| 17 | Replay of user messages, to know which texts are the user's | `userMessage` items with a `clientUserMessageId` calu chooses. probe for the items | `user_message_chunk`. docs |
| 18 | Interrupt the turn | `turn/interrupt`: probe; the running `sleep` did not finish | `session/cancel`: probe; the command was terminated |
| 19 | Resume a conversation | `thread/resume`. docs | `session/load`, `session/resume`. docs |
| 20 | Fork, also before a given turn | `thread/fork` with `lastTurnId`: probe | `session/fork`: probe for the whole conversation. After a given message through `_meta`. docs |
| 21 | Session id known before the first turn | `thread/start` returns the id before any turn. probe | `session/new` returns the id. probe |
| 22 | Side question beside the running work (`side_question`) | Nothing found. An ephemeral fork with a read-only sandbox would answer it at the price of a new context | `/btw` exists in the terminal UI; nothing over ACP was found |
| 23 | Context usage | `thread/tokenUsage/updated` with `modelContextWindow`: probe | `usage_update` with `used` and `size`: probe |
| 24 | Usage of the account, rate limits | `account/rateLimits/read`: probe. No cost in money anywhere | `agy usage --json`. docs |
| 25 | Change the model during the session | `model` in `turn/start`. docs | `session/set_model`: probe |
| 26 | Permission modes; "auto" leaves a passed call to Claude Code's own classifier | `approvalsReviewer: "auto_review"` is the counterpart. docs. Approval policy and sandbox can change per turn | Modes `default`, `accept-edits`, `auto`, `plan` with `session/set_mode`: probe. `auto` is a classifier and needs agy's sandbox |
| 27 | Subagents: their calls reach the same gate, their text is shown | The child is a thread of its own; its events and its approval request arrive on the same connection with the child's `threadId`, and the hooks carry `agent_id`: probe | Hooks carry the child's `conversationId` and the `rootConversationId`: probe. How ACP labels a child's tool calls was not run |
| 28 | Conversations started without calu: list and read them | `thread/list`, `thread/read`, `thread/turns/list`: probe | `session/list`: probe. `session/load` replays the history. docs |
| 29 | The agent's own sandbox for commands, pinned by calu | bubblewrap and seccomp; `read-only`, `workspace-write`, `danger-full-access` per thread. docs, and the modes were set in the probes | `--sandbox` with kernel namespaces. docs |
| 30 | Code questions: a read-only session with calu's own lookup tools (in-process MCP) | Read-only sandbox, and MCP servers from the configuration. Client-executed tools (`dynamicTools`) are experimental. docs | `mcpServers` in `session/new`, also over HTTP. docs |
| 31 | One `turn.result` per turn with usage | `turn/completed`; usage from the token notification. probe | The answer to `session/prompt` has `stopReason` and `usage`. probe |

What neither has: the side question (22). Since 2026-12-25 calu asks a fork of agy's
conversation (PLAN D378). What only one lacks: PreCompact and SubagentStop
in agy (8, 9), "ask" from a hook in Codex (4).

## 4. How similar the wire protocols are

There are two layers, and they differ in how similar they are.

**The conversation layer.** All three are line-delimited JSON over the child's stdin and
stdout. The message sets have nothing in common.

| | Claude Code | Codex app-server | agy ACP |
|---|---|---|---|
| Framing | stream-json: typed messages (`system`, `assistant`, `user`, `result`, `stream_event`) and `control_request` / `control_response` | JSON-RPC 2.0 requests and notifications | JSON-RPC 2.0 requests and notifications (a public standard) |
| Unit | session, message, content block | thread, turn, item | session, prompt turn, update |
| Tool call | `tool_use` block, then a `tool_result` in a user message | `item/started` and `item/completed` of a typed item (`commandExecution`, `fileChange`, `mcpToolCall`, `collabAgentToolCall`) | `tool_call`, then `tool_call_update` |
| Agent asks the client | `can_use_tool` control request | server requests `item/*/requestApproval` | `session/request_permission` |
| Schema | the SDK's Python types | generated JSON Schema of the installed version | the ACP specification, plus agy's `_meta` additions |

calu does not hand any of these to its clients. The runner turns the SDK's messages into
calu's own events (`calu.protocol.messages`), and `FakeRunner` produces the same events
from a script. So the three formats meet in one place, a runner each.

**The hook layer.** Here Codex is nearly identical to Claude Code, and agy is not.

| | Claude Code | Codex | agy |
|---|---|---|---|
| Input | `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `permission_mode`, `tool_name`, `tool_input`, `tool_use_id`, `agent_id` | the same names, plus `turn_id`, `model`, `agent_type` | camelCase: `conversationId`, `rootConversationId`, `hookEventName`, `cwd`, `toolCall {id, name, args}`, `stepIdx` |
| Answer | `hookSpecificOutput` with `permissionDecision` allow, deny or ask, `permissionDecisionReason`, `additionalContext`, `updatedInput` | the same object; "ask" and a bare "allow" are not supported | `decision` allow, deny, ask or force_ask, `reason`, `overwrite` |
| Events | PreToolUse, PostToolUse, SubagentStop, PreCompact and more | 14, among them the four calu uses | SessionStart, PreToolUse, PostToolUse, PreInvocation, PostInvocation, Stop |
| Where it runs | in calu's process, through the SDK | a command Codex starts, or a tool of an MCP server | a command agy starts |
| On a hook failure | calu's own code decides | the call runs, unless the handler has `onFailure: "block"`: probe | the call runs: probe |

Codex embeds the JSON schemas of its hook inputs and outputs, and their field names are
Claude Code's. A hook command written for one works for the other with small changes.

## 5. What the probes showed

The scripts are in `scripts/manual/spike_agycodex/`. Each ran against a scratch git
project with one file, with the cheapest model of each program at low effort. The supervisor
in the prompts is called "Warden", so that the models' answers can be searched for it.

| Probe | Result |
|---|---|
| Codex, approval policy `untrusted` | The client was asked before `cat calc.py`, before `python3 -c …` and before the patch. The documentation calls this policy retired; `thread/start` of 0.179.0 accepts it |
| Codex, a declined patch | Item status `declined`; the model reported "patch rejected by user" |
| Codex, the patch as the client sees it | `item/started` of the `fileChange` item has the path and a unified diff per file. The approval request has only the item's id |
| Codex, `turn/steer` during a `sleep 8` | The model answered the steering message and ran `echo steered` in place of the second command |
| Codex, `turn/interrupt` | The turn ended as `interrupted`, and the model knew in the next turn |
| Codex, `thread/fork` after the first of two turns | The fork knew the first word only |
| Codex, `thread/inject_items` | The model quoted the note and said it came in the developer role |
| Codex, hooks | They ran from `$CODEX_HOME/hooks.json` after their hashes were written to `config.toml` as `hooks.state."<key>".trusted_hash`. Before that `hooks/list` reports them as untrusted and they do not run. Tool names are `Bash` (input `command`) and `apply_patch` (input `command` with the patch text) |
| Codex, a hook that outlives its 3 s limit | With `onFailure: "block"` the patch did not run: "PreToolUse hook failed. This hook is configured to block continuation on failure" |
| Codex, a subagent | `SubagentStart`, the child's `Bash` call with `agent_id`, `SubagentStop` with the child's last message. The child's approval request came with the child's thread id |
| agy, print mode | Its own event format. The hook ran for `read_file`, `run_command` and `edit_file`; the denied edit reached the model with the reason |
| agy, ACP without a hook, default mode | The client was asked before each command. A read and an edit inside the workspace ran without a question |
| agy, ACP with a hook | `force_ask` on a read and on commands produced a permission request each. The hook's deny of the edit reached the model. The system prompt append was read |
| agy, a rejection over ACP | The turn ended with `end_turn` and no text |
| agy, a second prompt during a `sleep 8` | Its own request returned at once; the running turn ran `echo steered` in place of the second command |
| agy, `session/cancel` | Stop reason `cancelled`; the command was terminated |
| agy, `session/fork` | The fork knew both words |
| agy, a hook that outlives its 3 s limit | The read ran. A hook with a limit of 3600 s held a command for 45 s and then denied it |
| agy, a subagent | The hook ran for the child's `run_command` and for its `send_message` with the report. The print-mode stream showed only that a subagent was started |
| agy, a configuration directory of its own (2026-12-20) | `agy acp --gemini-dir <dir>` with a link to the login token file in `<dir>/antigravity-cli/` ran without a new sign-in. It loaded the hooks from `<dir>/config/hooks.json` and the settings from `<dir>/antigravity-cli/settings.json`, so nothing has to be written into the project or into the user's own configuration |
| agy, `"toolPermission": "strict"` in that directory's settings (2026-12-20) | The client got a permission request before the read, before each command and before the edit. The request came after the hook, and also when the hook for that call had run out of time. The tool call id in the hook's input (`toolCall.id`) is the `toolCallId` of the permission request |

To run them again: copy the folder to a scratch directory, create a git project `proj1`
(Codex) and `proj2` (agy) with a file `calc.py` beside the scripts, and for the Codex hooks a
directory `chome` with a link to the login file (`auth.json`) and a `hooks.json` whose
handlers call `hook_gate.py codex`; `trust_codex_hooks.py` then records their hashes. For
agy the hook file is `proj2/.agents/hooks.json` with handlers that call `hook_gate.py agy`.
`hook_gate.py` answers from a rules file (`HOOK_RULES`) and logs every call (`HOOK_LOG`).
Each run makes a few requests to the cheapest model of the program's account.

Not run, and worth a run before anything is built:

- Codex: a hook for an MCP tool and for `update_plan`; the hosted web search, which the
  documentation says runs past the hooks; `PreCompact`; a turn with images.
- agy: how ACP labels a subagent's tool calls, and whether "strict" asks for them too; a
  fork after a given message; thought chunks.
- Both: the agent started as another operating system user, as calu's root arrangement
  does with Claude Code, and where its login then lives.

## 6. What stands in the way

**Codex**

1. A hook cannot ask a person. calu's ASK has to be either a hook that waits, or the
   `untrusted` policy with the client answering. The first is simpler and keeps one path for
   allow, deny and ask; a deny then carries calu's reason. The second covers commands and
   patches only.
2. Hosted web search is not a local tool call, so no hook sees it. calu would switch it off
   in the session's configuration or accept it as unchecked. Codex's own documentation says of
   tool hooks: "a useful guardrail, not a complete enforcement boundary".
3. Hooks have to be trusted by hash in `config.toml`. calu would give each session a
   `CODEX_HOME` of its own with the hook file, the trust entries and the skill, and the
   login file from the user's real one.
4. The app-server is labelled experimental, and the schema is "specific to the Codex
   version you ran". The documentation also says: "App-server authentication has never been
   permitted for commercial or hosted services." The owner should read that sentence
   against how calu is meant to be used.
5. No side question.

**agy**

1. A user's hook fails open. A crash or a timeout of calu's hook command lets the call run.
   calu's rule is the opposite: every error path ends in an escalation. Three things reduce
   it: a very long hook timeout, a hook command that does nothing but pass bytes to calu's
   socket, and a check in the session that every tool call it sees in the stream was decided
   by it. The probe of 2026-12-20 found what removes it for the calls it covered: with
   `"toolPermission": "strict"` agy asks the client before every tool call, after the hook
   and also when the hook failed, and a question nobody answers lets nothing run.
2. A person's rejection over ACP ends the turn without a word to the model. The hook that
   waits avoids this, as for Codex.
3. No `SubagentStop` and no `PreCompact`. The subagent's report can be reviewed at its
   `send_message` call.
4. The hook file belongs to the workspace (`.agents/hooks.json`) or to the user's
   configuration, unless agy gets a configuration directory of its own (`--gemini-dir`),
   which worked in the probe of 2026-12-20 with the login token linked into it.
5. Two things the design would rest on are not in the public documentation: the system
   prompt append and the `autoReview` metadata. The changelog shows changes to hook
   behaviour in almost every release, among them the switch to fail-open.

**calu itself**

The runner is already an interface (`ClaudeRunner`, 14 methods), and `FakeRunner` is a
second implementation of it. What is Claude-specific sits outside the runner:

| Where | What | Size |
|---|---|---|
| Tool names and their inputs | `Bash`, `Edit`, `Write`, `MultiEdit`, `NotebookEdit`, `Agent` and the sets built from them, read in the gate, the session, the checkers, the locks, the honesty state | 212 lines in about 33 files outside `calu.claude`; `tool_input["command"]` is read in 19 places, `["file_path"]` in 16 |
| What an edit will write | calu computes a file's content after an `Edit`, `Write` or `MultiEdit` from the call's input. Codex sends a patch (the app-server also sends a unified diff per file), agy sends `Target` and `Replacement` | one function per agent, and the tests of each |
| The checkers' knowledge of the tools | `calu.checkers.tool_docs` (274 lines) and 14 of the 26 instruction files name Claude Code or its tools | instructions are code: each change needs an evaluation run |
| Settings | `claude.*` (33 entries in the reference), the sandbox settings that are Claude Code's own | a setting for the agent and a section per agent |
| Names | `claude_session_id` in 331 lines of 38 files, and in the database | can stay as a name |
| Front ends | tool names in the VSCode extension (8 lines), the shared Kotlin view model (11), the terminal client (17), the web interface (8), the Android app (0) | small |
| Start-up checks, the launcher for another user, the listing of foreign conversations | per agent | one module each |

## 7. Estimate

The numbers are sizes of code, taken from what exists: `sdk_runner.py` has 2213 lines and
its unit test 923, `fake_runner.py` 942.

| Step | What | Size | Depends on |
|---|---|---|---|
| A | A step's tool call in calu's own terms: kind (command, edit, read, agent, question, other), the command line, the file and the content an edit will leave, with the raw input kept for display. Claude Code's runner fills it; the gate, the session and the checkers read it | touches about 35 files; no new behaviour, so the existing 4100 unit tests carry it | nothing |
| B | The hook command and its socket: `calu-hook <dialect>` reads the hook's JSON, sends it to the session, prints the answer. The session answers from the same `ToolGate` | about 300 lines with both dialects | A |
| C | Codex runner: JSON-RPC client, thread and turn lifecycle, items to events, approvals, steer, interrupt, fork, usage, the session's `CODEX_HOME` | 1200 to 1600 lines and about 800 of tests with a scripted app-server | A, B |
| D | agy runner: ACP client, updates to events, permission requests, steer, cancel, fork, usage, where the hook file lives | 1000 to 1400 lines and about 700 of tests | A, B |
| E | Tool descriptions and checker instructions per agent, with evaluation runs | the part with the least certain size: it is measured, not written | C or D |
| F | Settings, `calu doctor`, start-up checks, the documentation, one scenario run each with the real program | about as much as C | C or D |

A is the larger half of the abstraction and is worth doing only if a second agent is
wanted. C before D: Codex's hooks speak Claude Code's format, its protocol has a schema to
test against, and its gaps are smaller.

## 8. Recommendation

1. Decide first whether the second agent is wanted for use or for comparison. For use, the
   honest statement is: under Codex and agy calu's gate rests on a hook mechanism the
   vendor calls a guardrail (Codex) or that fails open (agy). Under Claude Code the gate is
   calu's own code inside the SDK's control channel.
2. If yes, build A and B, then the Codex runner, then decide about agy with what was learned.
3. Do not build on `codex exec`, on either vendor SDK, or on agy's print mode.
4. Before C, run the probes listed as "not run" in section 5, and one probe of Codex started
   as another operating system user.

## 9. The subscriptions without the vendors' programs, and Pydantic AI as the harness

The owner asked on 2026-12-20 whether the ChatGPT and Gemini subscriptions can be used
without `codex` and `agy`, with something like Pydantic AI as calu's own agent loop. This
was read, not run.

| | ChatGPT plan | Google plan (Antigravity) |
|---|---|---|
| Use of the plan from another program | Allowed for open-source and locally run apps: "Sign in with ChatGPT" with plan usage, Responses API requests to `https://api.openai.com/v1` with the signed-in user's token. An OAuth client is registered per user at the first sign-in; no approval by OpenAI. A paid or remotely hosted app needs approval | Not allowed. The terms forbid Antigravity's credentials and entitlements in third-party software and the harness as "a raw model proxy for an outside agent loop"; accounts were suspended for it. Allowed are the unmodified harness run headless, through the Agent Client Protocol, or as a subagent, which is what section 1 proposes |
| Conditions | Terms of 2026-11-04: requests "must originate from the user's local runtime or a remote runtime only that user controls", are "for the authenticated user", need "express consent before background use"; no pooling, no serving of another user, no general API access for other tools. Requests are streamed with `store: false` | A Gemini API key or Vertex, paid per token, is the route for another harness |
| In Pydantic AI 2.66, which calu has | Provider `openai-chatgpt` for this route. A second provider, `openai-codex`, signs in as the Codex CLI and talks to the Codex backend; its page says to "check the applicable usage policies for your subscription" | No provider for the plan; `google` with an API key |

A runner on Pydantic AI would make the gate calu's own code again: the tools are calu's
functions, so there is no hook, no fail-open path and one tool vocabulary for every model.
Steps A and B of section 7 would not be needed for it. The price is that calu becomes the
coding agent: a shell tool with a sandbox, edit and search tools, compaction of the context,
subagents, background commands, stored conversations with resume and fork, skills, MCP, and
a system prompt tuned for each model. The vendors tune model and harness together, so a
plain loop is likely to do worse with the same model; how much worse has to be measured. On
the plan route the provider's page lists limits: no prompt caching settings, no token
counting, streaming only.

It fits beside the other runners behind the same interface and does not replace them:
Claude stays on Claude Code, and Gemini on a plan stays on `agy`.

## 10. Sources

- Codex: the documentation at `developers.openai.com/codex` (pages app-server, hooks, sdk,
  agent-approvals-security, subagents, config-reference), the source at tag `rust-v0.179.0`
  of `github.com/openai/codex`, and the schema the installed program generates.
- agy: the documentation at `antigravity.google/docs` (pages hooks, permissions,
  cli/headless, ide/extensions/acp, sdk/*), the documentation the installation puts on disk
  under its built-in skills (`agy-customizations/docs/hooks.md`), `agy changelog`.
- The Agent Client Protocol: `agentclientprotocol.com`.
- Section 9: `developers.openai.com/siwc/token-sharing-open-source` with its page on preview
  limitations, `openai.com/policies/sign-in-with-chatgpt-terms`, the Pydantic AI pages on
  `openai-chatgpt` and `openai-codex` and the two provider modules in the installed package,
  and an InfoWorld article of 2026-12-02 on the revised Antigravity terms (the terms
  themselves were not read).
