"""`AntigravityRunner`: supervises an Antigravity CLI session over ACP and calu's hooks.

Architecture (`45923e43:agent/records/notes/harness-abstraction-design.md` §10.3):

    agy acp ── stdio, JSON-RPC ──► Peer ──► one queue ──► events for the session, in order
       └── a hook command per tool call and model call ──► HookServer ──► the gate, the notes

- `HookServer` listens on a private Unix socket; `agy acp --gemini-dir DIR` runs with
  `"toolPermission": "strict"` and gets the socket's address and token in its environment.
- **Two gates:**
  1. The `PreToolUse` hook asks the gate. A refusal goes back with its reason, which the model
     reads; an approval is remembered under the id the call has in ACP (`<call_id>` for the
     main agent, `<child_cid>:<call_id>` for a subagent).
  2. `session/request_permission` lets a remembered call run once and refuses one the gate
     refused or a cancelled one. A call it doesn't know was never seen by the hook, so the gate
     is asked here (`agy` runs a call whose hook failed).
- The `PostToolUse` hook reviews what a command wrote, tells the gate that an edit succeeded,
  and learns the conversation id of a subagent that was started.
- The `PreInvocation` hook, which runs before every model call, hands over calu's notes, each
  once. A note that arrives after the last model call of a turn starts a turn of its own.
- A side question goes to a fork of the conversation in the same process, beside the running
  turn. ACP does not know `agy`'s own `/btw`: as a prompt it steers the turn. The fork gets no
  tool, its messages carry its own `sessionId`, and it is closed and deleted afterwards.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import subprocess
from collections import deque
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import anyio
from anyio import BrokenResourceError, ClosedResourceError
from anyio.abc import Process

from calu import asuser
from calu.acp.peer import Peer
from calu.checkers.model import Step
from calu.harness.adapters.antigravity import mcp_tools, rules
from calu.harness.adapters.antigravity.config import AntigravityConfig
from calu.harness.adapters.antigravity.gemini_dir import (
    PRE_TOOL_TIMEOUT_S,
    default_gemini_dir,
    delete_conversation,
    prepare_gemini_dir,
)
from calu.harness.adapters.antigravity.hook_server import HookServer
from calu.harness.adapters.antigravity.install import agy_cli_path, agy_start, is_version_tested
from calu.harness.api.harness import Capabilities
from calu.harness.api.runner import (
    NOT_FROM_USER,
    EventSink,
    Fork,
    ForkRefused,
    ModelChangeFailed,
    PermissionModeChangeFailed,
    Priority,
    SideQuestionFailed,
    StartRefused,
    ToolGate,
    UsageReport,
    Verdict,
    refuse_hidden_names,
    side_prompt,
)
from calu.harness.api.tools import ToolDefinition, ToolKind
from calu.harness.stdio import StdioChild
from calu.paths import INSIDE_SESSION_ENV
from calu.protocol.messages import (
    AgentInfo,
    AgentsUpdate,
    AssistantDelta,
    AssistantText,
    AssistantThinking,
    ChatImage,
    ContextUsage,
    Event,
    Log,
    ToolResult,
    ToolUse,
    TurnResult,
    UserInput,
)

log = logging.getLogger(__name__)

MAX_TRACKED_CALLS = 1024
"""Maximum pending `PreToolUse` decisions kept in `_approved` or `_refused` at once."""

ANTIGRAVITY_CAPABILITIES = Capabilities(
    calls_carry_definitions=True,
    usage_report=True,
    context_usage=True,
    model_switch=True,
    efforts=("low", "medium", "high", "xhigh", "max"),
    subagents=True,
    background_subagents=True,
    images=True,
    partial_text=True,
    thinking=True,
    side_questions=True,
)
"""Baseline capabilities of `AntigravityRunner`. The models are known once a session is open."""

GATE_MARGIN_S = 3600
"""Seconds of the `PreToolUse` hook's time that calu leaves unused (`gate_budget_s`)."""

SIDE_QUESTION_TIMEOUT_S = 180.0
"""How long a side question may take."""

SIDE_CLOSE_TIMEOUT_S = 10.0
"""How long the end of a side question waits for `agy` to close the fork."""

NO_SIDE_TOOLS = "This is a side question, and no tool runs for it. Answer from the conversation."
"""What a tool call in the fork of a side question gets as its reason."""

CHECKER_KEY = "ANTHROPIC_API_KEY"
"""The checkers' key, hidden from `agy` also when it comes from calu's own environment."""

_CHILD_ID = re.compile(r'"conversationId"\s*:\s*"([^"]+)"')
"""Where the result of the tool that starts a subagent names the subagent's conversation."""


def _acp_id(conversation: str, root: str, call_id: str) -> str:
    """Return the id a tool call has in ACP, from the ids a hook gets.

    Args:
        conversation: Hook `conversationId`: the agent that makes the call.
        root: Hook `rootConversationId`: the main agent.
        call_id: Hook `toolCall.id`.

    Returns:
        `<call_id>` for the main agent, `<conversation>:<call_id>` for a subagent (measured
        with `agy` 1.6.1).
    """
    return f"{conversation}:{call_id}" if conversation and conversation != root else call_id


def _pick_option(options: Sequence[Any], kind_prefix: str) -> str | None:
    """Select the first ACP permission option whose `kind` starts with `kind_prefix`.

    Args:
        options: Option dicts from `session/request_permission`.
        kind_prefix: `"allow"` or `"reject"`.

    Returns:
        The matching `optionId`, or None if no option matched.
    """
    for opt in options:
        if isinstance(opt, dict) and str(opt.get("kind", "")).startswith(kind_prefix):
            oid = opt.get("optionId")
            if isinstance(oid, str):
                return oid
    return None


def _output_text(raw_output: Any) -> str:
    """Turn an ACP `tool_call_update.rawOutput` value into plain text for `ToolResult`.

    Args:
        raw_output: Raw output field from ACP (string, dict, list, or None).

    Returns:
        String representation.
    """
    if raw_output is None:
        return ""
    if isinstance(raw_output, str):
        return raw_output
    if isinstance(raw_output, dict):
        for key in ("output", "text", "content", "error", "message"):
            val = raw_output.get(key)
            if isinstance(val, str):
                return val
    return json.dumps(raw_output, ensure_ascii=False)


def _blocks(text: str, images: Sequence[ChatImage]) -> list[dict[str, Any]]:
    """Build the content blocks of a prompt.

    Args:
        text: The message.
        images: Images attached to it.

    Returns:
        ACP content blocks.
    """
    return [
        {"type": "text", "text": text},
        *({"type": "image", "mimeType": i.media_type, "data": i.data} for i in images),
    ]


class AntigravityRunner:
    """`Runner` implementation driving `agy acp`, with a hook and ACP's strict mode as gates."""

    def __init__(
        self,
        workspace: Path,
        config: AntigravityConfig,
        *,
        system_append: str = "",
        hidden_env: frozenset[str] = frozenset(),
        command: Sequence[str] | None = None,
    ) -> None:
        """Create an `AntigravityRunner` for one session run.

        Args:
            workspace: Project directory for `agy acp`.
            config: Antigravity section of the session configuration.
            system_append: Text appended to the system prompt of a new conversation via
                `_meta.antigravity.systemPrompt.append`. A resumed one keeps what it was
                started with. The project's instruction files that `agy` would cut off
                follow it (`calu.harness.adapters.antigravity.rules`).
            hidden_env: Environment variable names blanked in `agy`'s environment.
            command: Command line used in place of `agy acp --gemini-dir ...`, by tests with a
                scripted ACP server. No directory is prepared and no version checked then.
        """
        self._workspace = workspace
        self._config = config
        self._system_append = system_append
        self._hidden_env = hidden_env | {CHECKER_KEY}
        self._command = list(command) if command is not None else None

        self.session_id: str | None = None
        self.agents: dict[str, AgentInfo] = {}
        self._capabilities = replace(ANTIGRAVITY_CAPABILITIES, own_sandbox=config.sandbox)
        self._ready = anyio.Event()
        self._wake = anyio.Event()
        self._stopped = False
        self._busy = False
        self._cancelled = False
        self._ended = False  # whether every update of the last turn has been reported

        self._gate: ToolGate
        self._sink: EventSink
        self._peer: Peer
        self._tasks: anyio.abc.TaskGroup
        self._child: StdioChild | None = None
        self._directory: Path | None = None  # what `--gemini-dir` names

        self._turns: deque[tuple[str, Literal["user", "system"], Sequence[ChatImage]]] = deque()
        self._notes: dict[str, list[tuple[str, bool]]] = {}
        """Conversation id -> the notes its next model call gets, and whether each is
        reported as a message (`_queue_note`)."""
        self._approved: dict[str, None] = {}
        self._refused: dict[str, None] = {}
        """Bounded insertion-ordered sets of call ids judged by `PreToolUse` and waiting
        for `session/request_permission` (at most `MAX_TRACKED_CALLS` entries each)."""
        self._children: dict[str, str] = {}
        """Conversation id of a subagent -> its protocol id, the id of the call that started
        it (the key in `agents`)."""
        self._side: dict[str, list[str]] = {}
        """Conversation id of each fork currently answering a side question -> its text."""
        self._updates_in, self._updates = anyio.create_memory_object_stream[
            dict[str, Any] | UserInput | anyio.Event
        ](math.inf)
        self._answered = anyio.Event()
        self._unanswered = 0
        self._failure: str | None = None
        self._answer = ""  # the last text of the turn
        self._text: list[str] = []
        self._messages = 0
        self._context_usage: ContextUsage | None = None

    @property
    def capabilities(self) -> Capabilities:
        """Capabilities supported by this Antigravity run.

        Returns:
            `Capabilities` instance (with `models` filled in once the session is open).
        """
        return self._capabilities

    @property
    def mode(self) -> str | None:
        """Permission mode, always None: calu decides every call, and there is none to choose.

        Returns:
            None.
        """
        return None

    @property
    def gate_budget_s(self) -> float | None:
        """How long the gate may take: the hook's time without `GATE_MARGIN_S`.

        Returns:
            Seconds.
        """
        return float(PRE_TOOL_TIMEOUT_S - GATE_MARGIN_S)

    # ------------------------------------------------------------------ Run

    async def run(
        self,
        gate: ToolGate,
        sink: EventSink,
        resume_id: str | None = None,
        fork: Fork | None = None,
        session_id: str | None = None,
    ) -> None:
        """Start `HookServer` and `agy acp`, open the session, and process turns until stopped.

        Args:
            gate: Tool call gate asked before every tool execution.
            sink: Event sink receiving normalized `calu.protocol.messages` events.
            resume_id: Existing Antigravity conversation ID to resume or fork, or None.
            fork: Fork options; only the whole conversation can be forked.
            session_id: Ignored (`agy` assigns its own conversation IDs).

        Raises:
            ForkRefused: If `fork.before_turn` is set.
            StartRefused: As `_start_process` and `_open`.
            RpcError: If `agy` answered the handshake or the opening of the conversation with an
                error, for example for an unknown `resume_id`.
            RuntimeError: If `agy` ended by itself; the message holds its last error output.
        """
        _ = session_id
        if fork is not None and fork.before_turn is not None:
            raise ForkRefused("Antigravity CLI does not support forking before a specific turn.")
        self._gate = gate
        self._sink = sink
        hooks = HookServer(self._on_hook)
        try:
            async with anyio.create_task_group() as tasks:
                self._tasks = tasks
                tasks.start_soon(hooks.serve)
                await hooks.wait_ready()
                process = await self._start_process(hooks.env())
                child = self._child = StdioChild(process, "Antigravity CLI", self._on_acp_inbound)
                self._peer = child.peer
                tasks.start_soon(child.serve)
                tasks.start_soon(self._report_updates)
                try:
                    try:
                        await self._open(resume_id, fork)
                    except ConnectionError, BrokenResourceError, ClosedResourceError:
                        # `agy` owes an answer, or takes no further request.
                        if self._stopped:
                            return
                        raise await child.ended_by_itself() from None
                    self._ready.set()
                    await self._turn_loop()
                    if not self._stopped:
                        raise await child.ended_by_itself()
                finally:
                    with anyio.CancelScope(shield=True):
                        await child.end()
                    tasks.cancel_scope.cancel()
        except* Exception as group:
            if len(group.exceptions) == 1:
                raise group.exceptions[0] from None
            raise

    async def _start_process(self, hook_env: dict[str, str]) -> Process:
        """Prepare calu's directory for `agy` and start it, as the user the agent runs as.

        Side effects: writes the directory (`prepare_gemini_dir`); starts the process in the
        project directory, with `_hidden_env` blanked. When calu runs as root for a user, the
        process gets only the variables that `calu.launch.BASE_KEEP`, `AGY_KEEP` and
        `antigravity.pass_env` name, the user's `HOME`, `USER` and `LOGNAME`, and as `PATH`
        that of the user's login shell followed by calu's own (`agy_start`).

        Args:
            hook_env: The variables that tell the hook command where calu listens.

        Returns:
            The process.

        Raises:
            StartRefused: If the program cannot be started, or `antigravity.pass_env` names a
                hidden variable.
        """
        passed = self._config.pass_env
        refuse_hidden_names("antigravity", passed, self._hidden_env)
        argv = self._command
        if argv is None:
            own = self._config.gemini_dir
            directory = await anyio.to_thread.run_sync(
                prepare_gemini_dir, Path(own) if own else None
            )
            program = await anyio.to_thread.run_sync(agy_cli_path, self._config.cli_path)
            self._directory = directory
            argv = [program, "acp", "--gemini-dir", str(directory)]
            if self._config.sandbox:
                argv.append("--sandbox")
        hidden = dict.fromkeys(self._hidden_env, "")
        env = {**os.environ, **hidden, **hook_env, INSIDE_SESSION_ENV: "1"}
        started = await anyio.to_thread.run_sync(agy_start, env, passed)
        try:
            return await anyio.open_process(argv, cwd=self._workspace, **started)
        except OSError as exc:
            raise StartRefused(f"could not start Antigravity CLI ({argv[0]}): {exc}") from exc

    async def _open(self, resume_id: str | None, fork: Fork | None) -> None:
        """Do the ACP handshake and open, resume or fork the conversation.

        A resume uses `session/resume`: `session/load` would send the whole old conversation
        again as if it happened now.

        Side effects: sets `session_id`, and the models and thinking levels of
        `capabilities`; sets the model and the thinking level of the configuration, with a
        warning to the clients if `agy` refuses one. Notes in `calu-rules` below calu's directory
        for `agy` which project rules the conversation got (`rules.remember`), also with a
        scripted `command`.

        Args:
            resume_id: Conversation to resume or fork, or None for a new one.
            fork: Given to fork `resume_id`.

        Raises:
            StartRefused: If the version is not a tested one, or `agy`'s answer names no
                conversation.
            RpcError: If `agy` answered the handshake or the opening with an error.
            ConnectionError: If `agy` ended before it answered one of the two.
        """
        init = await self._peer.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
                "clientInfo": {"name": "acp-client", "version": "1"},
            },
        )
        version = str((init.get("agentInfo") or {}).get("version") or "")
        if self._command is None and not is_version_tested(version):
            raise StartRefused(
                f"Antigravity CLI {version or 'of an unknown version'} has not been tested with "
                "this version of calu, and its hooks change between releases. calu runs 1.6.x."
            )
        params: dict[str, Any] = {"cwd": str(self._workspace), "mcpServers": []}
        # `agy` shows its agent only the beginning of a long AGENTS.md, so calu passes it on.
        whole = await anyio.to_thread.run_sync(rules.whole_rules, self._workspace)
        base = (
            self._directory
            if self._directory is not None
            else asuser.expanduser(self._config.gemini_dir)
            if self._config.gemini_dir
            else default_gemini_dir()
        )
        record = base / "calu-rules"
        if resume_id is None:
            method = "session/new"
            told = "\n\n".join(part for part in (self._system_append, whole) if part)
        else:
            method = "session/resume" if fork is None else "session/fork"
            params["sessionId"] = resume_id
            told = await anyio.to_thread.run_sync(rules.for_resume, record, resume_id, whole)
        if told or resume_id is None:
            params["_meta"] = {"antigravity": {"systemPrompt": {"append": told}}}
        opened = await self._peer.request(method, params)
        if not opened.get("sessionId"):
            raise StartRefused("Antigravity CLI opened no conversation.")
        self.session_id = str(opened["sessionId"])
        try:
            await anyio.to_thread.run_sync(rules.remember, record, self.session_id, whole)
        except OSError:
            # The next resume passes the files on again, which costs tokens and loses nothing.
            log.warning("noting which project rules agy has failed", exc_info=True)
        offered = (opened.get("models") or {}).get("availableModels") or []
        levels = [
            str(level["value"])
            for option in opened.get("configOptions") or []
            if option.get("id") == "thought_level"
            for level in option.get("options") or []
        ]
        self._capabilities = replace(
            self._capabilities,
            models=tuple(str(model["modelId"]) for model in offered),
            efforts=tuple(levels) or self._capabilities.efforts,
        )
        chosen = (
            ("model", "session/set_model", {"modelId": self._config.model}),
            (
                "effort",
                "session/set_config_option",
                {"configId": "thought_level", "value": self._config.effort},
            ),
        )
        for name, request, values in chosen:
            value = getattr(self._config, name)
            if value is None:
                continue
            try:
                await self._peer.request(request, {"sessionId": self.session_id, **values})
            except Exception as exc:
                said = f"Antigravity CLI refused {name} {value!r} and keeps its own: {exc}"
                await self._emit(Log(level="warning", message=said))

    # ------------------------------------------------------------------ Turns

    async def _turn_loop(self) -> None:
        """Run the queued turns one after another, until `stop` or the end of the child."""
        closed = self._peer.closed

        async def wake_on_close() -> None:
            """Wake the loop when the connection to the child ends."""
            await closed.wait()
            self._wake.set()

        self._tasks.start_soon(wake_on_close)
        while not self._stopped and not closed.is_set():
            if self._turns:
                await self._run_turn(*self._turns.popleft())
            else:
                self._wake = anyio.Event()
                await self._wake.wait()

    async def _run_turn(
        self, text: str, source: Literal["user", "system"], images: Sequence[ChatImage]
    ) -> None:
        """Send one prompt and wait for the end of its turn.

        Side effects: emits the turn's `UserInput`, everything that happens in it, and one
        `TurnResult`. Notes that no model call of the turn took become the next turn, unless
        the turn was interrupted; they then wait for the user's next message. A remark that
        belongs to one tool call (`shown` False in `_queue_note`) starts no turn; it waits for
        the next model call.

        Args:
            text: Prompt text.
            source: `"user"` for human messages, `NOT_FROM_USER` for calu's notes.
            images: Attached images.
        """
        assert self.session_id is not None
        self._busy = True
        self._cancelled = False
        self._ended = False
        self._answered = anyio.Event()
        self._failure = None
        self._answer = ""
        await self._emit(UserInput(text=text, source=source, images=list(images)))
        self._send_prompt(text, images)
        await self._answered.wait()
        self._busy = False
        # Every update that came before the answer belongs to this turn.
        settled = anyio.Event()
        self._updates_in.send_nowait(settled)
        await settled.wait()
        self._ended = True
        await self._flush_text()
        if not self._cancelled:
            waiting = self._notes.pop(self.session_id, [])
            late = "\n\n".join(note for note, shown in waiting if shown)
            if late:
                self._turns.appendleft((late, NOT_FROM_USER, ()))
            if silent := [entry for entry in waiting if not entry[1]]:
                self._notes[self.session_id] = silent
        running = sum(agent.status == "running" for agent in self.agents.values())
        await self._emit(
            TurnResult(
                is_error=self._failure is not None,
                subtype="interrupted" if self._cancelled else "success",
                num_turns=1,
                result=self._failure or self._answer,
                background_tasks=running,
            )
        )

    def _send_prompt(self, text: str, images: Sequence[ChatImage]) -> None:
        """Send a prompt that belongs to the running turn: its first one, or a steering one.

        `agy` answers a prompt at once when another one steers its turn, and the last one when
        the work is done. So the turn is over when no prompt is left without an answer.

        Side effects: sets `_answered` with the last answer, and `_failure` if `agy` refused
        or failed a prompt.

        Args:
            text: Prompt text.
            images: Attached images.
        """
        self._unanswered += 1

        async def prompt() -> None:
            """Send the prompt and wait for its answer."""
            try:
                answer = await self._peer.request(
                    "session/prompt",
                    {"sessionId": self.session_id, "prompt": _blocks(text, images)},
                )
                if answer.get("stopReason") == "refusal":
                    self._failure = "The model refused to answer."
            except Exception as exc:
                self._failure = str(exc)
            finally:
                self._unanswered -= 1
                if not self._unanswered:
                    self._answered.set()

        self._tasks.start_soon(prompt)

    # ------------------------------------------------------------------ Events

    async def _emit(self, event: Event) -> None:
        """Deliver one event to `sink`; never propagate sink exceptions (§3.1 contract).

        Args:
            event: Protocol event to deliver.
        """
        try:
            await self._sink(event)
        except Exception:
            log.exception("AntigravityRunner event sink raised on %s", type(event).__name__)

    async def _flush_text(self) -> None:
        """Emit the text the main agent has written so far as one `AssistantText`.

        Side effect: the text becomes `_answer`, which the turn's result carries.
        """
        full = "".join(self._text)
        self._text.clear()
        if full:
            self._answer = full
            message_id = f"agy-msg-{self._messages}"
            self._messages += 1
            await self._emit(AssistantText(text=full, agent_id=None, message_id=message_id))

    async def _report_updates(self) -> None:
        """Turn the queued `session/update`s into events, one after another.

        The peer handles every message in a task of its own, so this queue is what keeps the
        order: a tool's result never overtakes its call, however long the session takes to
        store an event. An `anyio.Event` in the queue is set when everything before it is done.
        A message that steers the turn is in the queue too, so that it is reported after `send`
        has returned.
        """
        async for item in self._updates:
            if isinstance(item, anyio.Event):
                item.set()
                continue
            try:
                if isinstance(item, UserInput):
                    await self._emit(item)
                else:
                    await self._report_update(item)
            except Exception:
                log.exception("an update of Antigravity CLI could not be read")

    async def _report_update(self, update: dict[str, Any]) -> None:
        """Translate one ACP `session/update` into calu protocol events.

        Side effects: collects the main agent's text until `_flush_text`, and keeps a
        `usage_update` for `context_usage` without an event. Other updates are ignored, and so
        is text of a cancelled turn that arrives after the turn has ended: it would open the
        answer to the next message.

        Args:
            update: The `update` member of the notification.
        """
        kind = update.get("sessionUpdate")
        content = update.get("content")
        text = str(content.get("text") or "") if isinstance(content, dict) else ""
        call_id = str(update.get("toolCallId") or "")
        cut_off = self._cancelled and self._ended
        if cut_off and kind in ("agent_message_chunk", "agent_thought_chunk"):
            return
        if kind == "agent_message_chunk" and text:
            self._text.append(text)
            message_id = f"agy-msg-{self._messages}"
            await self._emit(AssistantDelta(message_id=message_id, text=text))
        elif kind == "agent_thought_chunk" and text:
            await self._emit(AssistantThinking(text=text))
        elif kind == "tool_call":
            await self._flush_text()
            name, given, _ = await self._decoded(update.get("name"), update.get("rawInput"))
            await self._emit(
                ToolUse(
                    tool_use_id=call_id,
                    name=name,
                    input=given,
                    agent_id=self._agent_of_call(call_id),
                )
            )
        elif kind == "tool_call_update" and update.get("status") in ("completed", "failed"):
            await self._emit(
                ToolResult(
                    tool_use_id=call_id,
                    content=_output_text(update.get("rawOutput")),
                    is_error=update["status"] == "failed",
                    agent_id=self._agent_of_call(call_id),
                )
            )
        elif kind == "usage_update" and update.get("size"):
            used, size = int(update.get("used") or 0), int(update["size"])
            self._context_usage = ContextUsage(
                tokens=used, max_tokens=size, percent=round(100.0 * used / size, 1)
            )

    # ------------------------------------------------------------------ Subagents

    def _agent(self, conversation: str) -> str | None:
        """Return the protocol id of the agent that a conversation belongs to.

        Args:
            conversation: A conversation id of `agy`.

        Returns:
            None for the main agent; for a subagent the id of the call that started it, or
            its conversation id if calu did not see that call.
        """
        if not conversation or conversation == self.session_id:
            return None
        return self._children.get(conversation, conversation)

    def _agent_of_call(self, acp_id: str) -> str | None:
        """Return the protocol id of the agent that made a call, from the call's ACP id.

        Args:
            acp_id: `<call_id>` or `<conversation>:<call_id>` (`_acp_id`).

        Returns:
            As `_agent`.
        """
        conversation, colon, _ = acp_id.partition(":")
        return self._agent(conversation) if colon else None

    async def _subagent_started(self, step: Step, result: str) -> None:
        """List a subagent that a call has just started.

        Args:
            step: The call.
            result: Its result, which names the subagent's conversation.
        """
        named = _CHILD_ID.search(result)
        agent = step.call.agent
        if named is None or agent is None or not step.tool_use_id:
            return
        self._children[named[1]] = step.tool_use_id
        self.agents[step.tool_use_id] = AgentInfo(
            agent_id=step.tool_use_id,
            sdk_agent_id=named[1],
            description=agent.description,
            subagent_type=agent.type or None,
            background=True,
            task=agent.prompt,
        )
        await self._emit(AgentsUpdate(agents=list(self.agents.values())))

    async def _subagent_is(
        self, status: Literal["running", "completed"], conversation: str
    ) -> None:
        """Note that a subagent works or has stopped, and tell the clients if that is new.

        Args:
            status: What it does now.
            conversation: Its conversation id; the main agent's and an unknown one change
                nothing.
        """
        info = self.agents.get(self._children.get(conversation, ""))
        if info is not None and info.status != status:
            self.agents[info.agent_id] = info.model_copy(update={"status": status})
            await self._emit(AgentsUpdate(agents=list(self.agents.values())))

    # ------------------------------------------------------------------ The gate

    def _queue_note(self, text: str, conversation: str = "", shown: bool = True) -> None:
        """Keep a note for an agent's next model call.

        Args:
            text: The note; "" is no note.
            conversation: The agent's conversation; "" is the main agent.
            shown: Whether its delivery is reported as `UserInput` (`NOT_FROM_USER`), as for a
                message of calu's own. False for a remark that belongs to one tool call.
        """
        if text:
            key = conversation or self.session_id or ""
            self._notes.setdefault(key, []).append((text, shown))

    def _remember_call_decision(self, acp_id: str, *, refused: bool) -> None:
        """Record a `PreToolUse` decision for a later `session/request_permission`, bounded.

        Evicts the oldest entry when the target map reaches `MAX_TRACKED_CALLS` so calls
        that never trigger `session/request_permission` cannot grow memory without bound.

        Args:
            acp_id: The call's ACP identifier.
            refused: True to record in `_refused`, False to record in `_approved`.
        """
        target = self._refused if refused else self._approved
        other = self._approved if refused else self._refused
        other.pop(acp_id, None)
        target.pop(acp_id, None)
        target[acp_id] = None
        while len(target) > MAX_TRACKED_CALLS:
            target.pop(next(iter(target)))

    async def _decide(self, step: Step, conversation: str) -> str:
        """Ask the gate, and a person if it says so, whether a call may run.

        Side effect: queues what the agents should hear about it.

        Args:
            step: The call.
            conversation: The conversation of the agent that makes it.

        Returns:
            "" if the call may run; otherwise the reason for the agent. PASS lets it run:
            `agy` has no judge of its own behind calu.
        """
        decision = await self._gate.pre_tool_use(step)
        self._queue_note(decision.main_note)
        if decision.verdict is Verdict.DENY:
            return decision.reason or "The call was refused."
        if decision.verdict is Verdict.ASK:
            answer = await self._gate.ask(step)
            if answer.cancelled:
                return answer.message or "Cancelled."
            if not answer.allow:
                return answer.message or answer.note or "The user refused the call."
            self._queue_note(answer.note, conversation, shown=False)
            return ""
        self._queue_note(decision.context, conversation, shown=False)
        return ""

    async def _decoded(
        self, name: Any, given: Any
    ) -> tuple[str, dict[str, Any], ToolDefinition | None]:
        """Name a call as calu does, which differs from `agy` for the tools of MCP servers.

        Args:
            name: The tool, as `agy` names it; empty or None if it names none.
            given: The input of the call; empty or None if there is none.

        Returns:
            As `mcp_tools.decode`; "unknown" for a call without a name.
        """
        name, given = str(name or "unknown"), dict(given or {})
        if not mcp_tools.is_mcp(name):
            return name, given, None
        return await anyio.to_thread.run_sync(mcp_tools.decode, name, given, self._directory)

    async def _on_hook(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Answer one call of the hook command.

        Args:
            payload: The hook's input from `agy`.

        Returns:
            What the hook prints for `agy`.
        """
        event = payload.get("hookEventName")
        conversation = str(payload.get("conversationId") or "")
        if conversation in self._side or payload.get("rootConversationId") in self._side:
            refusal = {"decision": "deny", "reason": NO_SIDE_TOOLS}
            return refusal if event == "PreToolUse" else {}
        if event == "PreInvocation":
            await self._subagent_is("running", conversation)
            notes = self._notes.pop(conversation, [])
            for note, shown in notes:
                if shown:
                    await self._emit(UserInput(text=note, source=NOT_FROM_USER))
            steps = [{"systemMessage": {"systemMessage": note}} for note, _ in notes]
            return {"injectSteps": steps} if steps else {}
        if event == "Stop":
            await self._subagent_is("completed", conversation)
            return {}
        if event not in ("PreToolUse", "PostToolUse"):
            return {}

        call = payload.get("toolCall") or {}
        root = str(payload.get("rootConversationId") or self.session_id or "")
        acp_id = _acp_id(conversation, root, str(call.get("id") or ""))
        name, given, definition = await self._decoded(call.get("name"), call.get("args"))
        step = Step(
            tool_name=name,
            tool_input=given,
            cwd=str(payload.get("cwd") or self._workspace),
            tool_use_id=acp_id,
            agent_id=self._agent(conversation),
            harness="antigravity",
            definition=definition,
        )
        if event == "PreToolUse":
            refusal = await self._decide(step, conversation)
            self._remember_call_decision(acp_id, refused=bool(refusal))
            return {"decision": "deny", "reason": refusal} if refusal else {"decision": "allow"}
        self._approved.pop(acp_id, None)
        self._refused.pop(acp_id, None)
        kind = step.call.kind
        if kind is ToolKind.COMMAND:
            self._queue_note(await self._gate.review_write_set(step), conversation)
        elif not payload.get("error"):
            if kind is ToolKind.AGENT_START:
                await self._subagent_started(step, str(payload.get("result") or ""))
            await self._gate.tool_succeeded(step)
        return {}

    async def _on_acp_inbound(self, method: str, params: dict[str, Any]) -> Any:
        """Handle inbound ACP requests and notifications from `agy acp`.

        Args:
            method: JSON-RPC method name.
            params: Parameters mapping.

        Returns:
            Result dict for inbound requests, or None for notifications.
        """
        if method == "session/request_permission":
            return await self._on_permission_request(params)
        if method == "session/update" and isinstance(params.get("update"), dict):
            update = params["update"]
            side = self._side.get(str(params.get("sessionId") or ""))
            if side is None:
                self._updates_in.send_nowait(update)
            elif update.get("sessionUpdate") == "agent_message_chunk":
                side.append(str((update.get("content") or {}).get("text") or ""))
        return None

    async def _on_permission_request(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer ACP `session/request_permission`, the second gate.

        Args:
            params: Parameters of `session/request_permission`.

        Returns:
            The ACP outcome that selects an allow or a reject option; "cancelled" if the
            request offers none of the needed kind.
        """
        call = params.get("toolCall") or {}
        acp_id = str(call.get("toolCallId") or "")
        if params.get("sessionId") in self._side:
            allowed = False
        elif acp_id in self._approved:
            self._approved.pop(acp_id, None)
            allowed = True
        elif self._cancelled or acp_id in self._refused:
            self._refused.pop(acp_id, None)
            allowed = False
        else:
            # The hook did not run or failed, so nobody has judged this call yet.
            conversation = acp_id.partition(":")[0] if ":" in acp_id else ""
            name, given, definition = await self._decoded(call.get("name"), call.get("rawInput"))
            step = Step(
                tool_name=name,
                tool_input=given,
                cwd=str(self._workspace),
                tool_use_id=acp_id,
                agent_id=self._agent_of_call(acp_id),
                harness="antigravity",
                definition=definition,
            )
            refusal = await self._decide(step, conversation)
            # A refusal over ACP carries no reason and ends the turn, so the reason follows.
            self._queue_note(refusal and f"The call was refused: {refusal}")
            allowed = not refusal
        chosen = _pick_option(params.get("options") or [], "allow" if allowed else "reject")
        if chosen is None:
            return {"outcome": {"outcome": "cancelled"}}
        return {"outcome": {"outcome": "selected", "optionId": chosen}}

    # ------------------------------------------------------------------ Runner control methods

    async def wait_ready(self) -> None:
        """Wait until the conversation is open and `session_id` is set."""
        await self._ready.wait()

    async def send(self, text: str, priority: Priority, images: Sequence[ChatImage] = ()) -> None:
        """Send a human user message to the main agent.

        Args:
            text: Message text.
            priority: `"next"` steers a running turn with a second `session/prompt`; `"later"`,
                and every message while no turn runs, starts a turn of its own.
            images: Optional attached images.
        """
        if priority == "next" and self._busy:
            self._send_prompt(text, images)
            self._updates_in.send_nowait(UserInput(text=text, images=list(images)))
        else:
            self._turns.append((text, "user", tuple(images)))
            self._wake.set()

    async def send_note(self, text: str) -> None:
        """Send a calu-authored note to the main agent (never attributed to `"user"`).

        Args:
            text: Note text from calu or ARC. During a turn the next model call gets it; while
                no turn runs it starts one.
        """
        if self._busy:
            self._queue_note(text)
        else:
            self._turns.append((text, NOT_FROM_USER, ()))
            self._wake.set()

    async def interrupt(self) -> None:
        """Interrupt the active turn with `session/cancel`."""
        if self._busy:
            self._cancelled = True
            try:
                await self._peer.notify("session/cancel", {"sessionId": self.session_id})
            except Exception:
                log.debug("session/cancel notification failed", exc_info=True)

    async def stop(self) -> None:
        """End the session cleanly so `run()` returns promptly."""
        self._stopped = True
        await self.interrupt()
        self._wake.set()
        if self._child is not None:
            await self._child.end()

    async def side_question(self, question: str, history: Sequence[tuple[str, str]] = ()) -> str:
        """Ask a fork of the conversation, also while a turn runs, and delete the fork.

        The fork has the session's model and knows the conversation up to now, a running call
        included. No tool runs in it. The session's own conversation, its turn and its notes
        stay as they are, and no event is emitted. The provider reads the whole conversation
        for each question, and in the measurements not from its cache.

        Args:
            question: The question.
            history: Earlier side questions with their answers, oldest first.

        Returns:
            The answer.

        Raises:
            SideQuestionFailed: If no conversation is open, `agy` answers with an error, not
                within `SIDE_QUESTION_TIMEOUT_S`, or without a text.
        """
        if not self._ready.is_set() or self._stopped:
            raise SideQuestionFailed("No Antigravity session is running.")
        forked = ""
        chunks: list[str] = []
        try:
            with anyio.fail_after(SIDE_QUESTION_TIMEOUT_S):
                opened = await self._peer.request(
                    "session/fork",
                    {"sessionId": self.session_id, "cwd": str(self._workspace), "mcpServers": []},
                )
                forked = str(opened["sessionId"])
                self._side[forked] = chunks
                prompt = _blocks(side_prompt(question, history), ())
                await self._peer.request("session/prompt", {"sessionId": forked, "prompt": prompt})
        except TimeoutError as exc:
            raise SideQuestionFailed("Antigravity CLI did not answer in time.") from exc
        except Exception as exc:
            raise SideQuestionFailed(
                f"Antigravity CLI did not answer the side question: {exc}"
            ) from exc
        finally:
            if forked:
                try:
                    await self._end_fork(forked)
                finally:
                    self._side.pop(forked, None)
        answer = "".join(chunks).strip()
        if not answer:
            raise SideQuestionFailed(
                "Antigravity CLI gave no answer. The model may have wanted to use a tool."
            )
        return answer

    async def _end_fork(self, conversation: str) -> None:
        """Close and delete the fork of a side question, also when the asker was cancelled.

        A failure is logged: the fork then stays in calu's directory for `agy`.

        Args:
            conversation: The fork's conversation id.
        """
        with anyio.move_on_after(SIDE_CLOSE_TIMEOUT_S, shield=True):
            try:
                await self._peer.request("session/close", {"sessionId": conversation})
            except Exception:
                log.debug("closing the fork of a side question failed", exc_info=True)
                return
            if self._directory is not None:
                await anyio.to_thread.run_sync(delete_conversation, self._directory, conversation)

    async def context_usage(self) -> ContextUsage | None:
        """Return the last context usage reported by `usage_update`, or None.

        Returns:
            Last `ContextUsage`, or None before any update arrived.
        """
        return self._context_usage

    async def usage_report(self) -> UsageReport:
        """Ask `agy usage --json` for the limits of the user's account; starts no turn.

        The command gets the environment of this process with `_hidden_env` blanked. When calu
        runs as root for a user, the command gets only the variables that `BASE_KEEP`,
        `AGY_KEEP` and `antigravity.pass_env` name, with the user's own home and name and the
        `PATH` of the user's login shell (`agy_start`).

        Returns:
            The text of its answer, or why there is none.
        """

        def query() -> UsageReport:
            """Run the command and read its answer.

            Returns:
                As `usage_report`.
            """
            argv = [agy_cli_path(self._config.cli_path), "usage", "--json"]
            env = {**os.environ, **dict.fromkeys(self._hidden_env, "")}
            try:
                done = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=True,
                    **agy_start(env, self._config.pass_env),
                )
                return UsageReport(text=str(json.loads(done.stdout)["response"]).strip())
            except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
                return UsageReport(problem=f"`agy usage --json` gave no answer: {exc}")

        return await anyio.to_thread.run_sync(query)

    async def tool_definitions(self, name: str) -> dict[str, ToolDefinition]:
        """Tell nothing: a call carries its tool's definition (`mcp_tools`, `Step.definition`).

        Args:
            name: Unused.

        Returns:
            {}.
        """
        _ = name
        return {}

    async def set_model(self, model: str | None) -> None:
        """Switch the running Antigravity session's model via `session/set_model`.

        Args:
            model: Model ID to switch to (must be non-empty).

        Raises:
            ModelChangeFailed: If no session is open, `model` is None, or `agy` refuses it.
        """
        if self.session_id is None:
            raise ModelChangeFailed("No Antigravity session is running.")
        if not model:
            raise ModelChangeFailed("Antigravity requires an explicit model ID.")
        try:
            await self._peer.request(
                "session/set_model", {"sessionId": self.session_id, "modelId": model}
            )
        except Exception as exc:
            raise ModelChangeFailed(f"Antigravity refused model {model!r}: {exc}") from exc

    async def set_mode(self, mode: str) -> None:
        """Raise `PermissionModeChangeFailed`: calu decides every call of `agy`.

        Args:
            mode: Requested mode name.

        Raises:
            PermissionModeChangeFailed: Always.
        """
        raise PermissionModeChangeFailed(
            f"Antigravity CLI has no permission mode {mode!r} here: calu decides every call."
        )
