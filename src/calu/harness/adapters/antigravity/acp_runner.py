"""`AntigravityRunner`: supervises an Antigravity CLI (`agy acp`) session via ACP + `calu-hook`.

Architecture (`agent/records/notes/harness-abstraction-design.md` §10.3):
- Starts a private `HookServer` on a Unix domain socket and launches `agy acp --gemini-dir DIR`
  with `"toolPermission": "strict"` and `CALU_AGY_HOOK_SOCKET` / `CALU_AGY_HOOK_TOKEN` in env.
- Speaks ACP JSON-RPC 2.0 over stdio using `calu.acp.peer.Peer`.
- **Two gates:**
  1. `PreToolUse` hook calls `ToolGate.pre_tool_use` (and `ToolGate.ask` for ASK). Denials
     return `{"decision": "deny", "reason": ...}` so the model reads the reason; approvals
     record `acp_key` (`<call_id>` for main agent, `<child_cid>:<call_id>` for subagents).
  2. `session/request_permission` allows an already-approved `acp_key` once, refuses a
     previously denied or cancelled call without re-asking, and runs `ToolGate` directly if
     the hook missed the call (fail-closed second gate!).
- `PostToolUse` calls `review_write_set` (for commands) or `tool_succeeded` (for edits).
- `PreInvocation` delivers queued notes once-only via `injectSteps` (`systemMessage`) and
  emits `UserInput(text=..., source=NOT_FROM_USER)` on delivery.
- `send_note` injects into the next `PreInvocation` when a turn is running, or starts a turn
  via `session/prompt` (emitting `UserInput(..., source=NOT_FROM_USER)`) when idle.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, NoReturn

import anyio
from anyio.abc import ByteReceiveStream, ByteSendStream, Process

from calu.acp.peer import Peer
from calu.checkers.model import Step, SubagentResult
from calu.harness.adapters.antigravity.config import AntigravityConfig
from calu.harness.adapters.antigravity.gemini_dir import prepare_gemini_dir
from calu.harness.adapters.antigravity.hook_server import HookServer
from calu.harness.adapters.antigravity.install import agy_cli_path, is_version_tested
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
)
from calu.harness.api.tools import ToolKind
from calu.paths import INSIDE_SESSION_ENV
from calu.protocol.messages import (
    AgentInfo,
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

ANTIGRAVITY_CAPABILITIES = Capabilities(
    side_questions=False,
    usage_report=True,
    context_usage=True,
    rate_limits=False,
    model_switch=True,
    models=(),
    efforts=("low", "medium", "high", "max"),
    modes=(),
    refused_modes={},
    own_approval=False,
    subagents=True,
    background_subagents=True,
    fork_at_turn=False,
    images=True,
    partial_text=True,
    thinking=True,
    foreign_conversations=False,
    code_questions=False,
    run_as_user=False,
    own_sandbox=False,
    slash_commands=(),
)
"""Baseline capabilities of `AntigravityRunner`."""


def _acp_key(cid: str, root_cid: str, call_id: str) -> tuple[str, str | None]:
    """Return `(acp_tool_call_id, agent_id)` matching `agy acp` 1.6.1's subagent convention.

    A0 probes showed that main-agent calls use `<call_id>` in both hooks and ACP, whereas
    subagent calls (`cid != root_cid`) use `<call_id>` in hooks and `<cid>:<call_id>` in ACP.

    Args:
        cid: Hook `conversationId`.
        root_cid: Hook `rootConversationId` (may be empty or equal to `cid` for main agent).
        call_id: Hook `toolCall.id`.

    Returns:
        `(acp_tool_call_id, agent_id_or_None)`.
    """
    if cid and root_cid and cid != root_cid:
        return f"{cid}:{call_id}", cid
    return call_id, None


def _agent_from_acp_id(tool_call_id: str) -> str | None:
    """Extract the subagent conversation ID from an ACP `toolCallId`, or None for main agent.

    Args:
        tool_call_id: ACP `toolCallId` (either `call_...` or `<child_cid>:call_...`).

    Returns:
        Child conversation ID if `tool_call_id` has a prefix before `:`, else None.
    """
    if ":" in tool_call_id:
        prefix, _, _rest = tool_call_id.partition(":")
        if prefix:
            return prefix
    return None


def _pick_option(options: Sequence[dict[str, Any]], kind_prefix: str) -> str | None:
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


def _extract_output_text(raw_output: Any) -> str:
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


class _LineReader:
    """Line-delimited UTF-8 reader over an anyio `ByteReceiveStream`."""

    def __init__(self, stream: ByteReceiveStream) -> None:
        """Create a reader over `stream`.

        Args:
            stream: Child process stdout byte stream.
        """
        self._stream = stream
        self._buf = bytearray()
        self._eof = False

    async def read_line(self) -> str:
        """Read one line without its trailing newline, or `""` at EOF.

        Returns:
            Decoded line or `""` on EOF.
        """
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                line = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                return line.decode("utf-8", errors="replace").rstrip("\r")
            if self._eof:
                if self._buf:
                    line = bytes(self._buf)
                    self._buf.clear()
                    return line.decode("utf-8", errors="replace").rstrip("\r")
                return ""
            try:
                chunk = await self._stream.receive(65536)
            except anyio.EndOfStream:
                chunk = b""
            if not chunk:
                self._eof = True
                continue
            self._buf.extend(chunk)


class AntigravityRunner:
    """`Runner` implementation driving `agy acp` with `calu-hook` and fail-closed strict ACP."""

    def __init__(
        self,
        workspace: Path,
        config: AntigravityConfig,
        *,
        system_append: str = "",
        hidden_env: frozenset[str] = frozenset(),
        command: Sequence[str] | None = None,
        gemini_dir_override: Path | None = None,
        hook_command: str | None = None,
        check_version: bool = True,
    ) -> None:
        """Create an `AntigravityRunner` for one session run.

        Args:
            workspace: Project directory for `agy acp`.
            config: Antigravity section of the session configuration.
            system_append: Text appended to the system prompt via
                `_meta.antigravity.systemPrompt.append`.
            hidden_env: Environment variable names blanked in `agy`'s environment.
            command: Optional explicit command argv replacing `agy acp --gemini-dir ...`
                (used by unit and contract tests with a scripted ACP server).
            gemini_dir_override: Optional override for the prepared `--gemini-dir`.
            hook_command: Optional override for the hook shell command in `hooks.json`.
            check_version: When True and running the real CLI (`command is None`), verify
                the reported version matches `TESTED_VERSION_PREFIXES`.
        """
        self._workspace = workspace
        self._config = config
        self._system_append = system_append
        self._hidden_env = hidden_env
        self._custom_command = list(command) if command is not None else None
        self._gemini_dir_override = gemini_dir_override
        self._hook_command = hook_command
        self._check_version = check_version and command is None

        self.session_id: str | None = None
        self.agents: dict[str, AgentInfo] = {}
        self._capabilities = Capabilities(
            **{
                **ANTIGRAVITY_CAPABILITIES.__dict__,
                "own_sandbox": bool(config.sandbox),
            }
        )
        self._ready = anyio.Event()
        self._wake = anyio.Event()
        self._stopped = False
        self._busy = False
        self._turn_cancelled = False

        self._gate: ToolGate | None = None
        self._sink: EventSink | None = None
        self._peer: Peer | None = None
        self._proc: Process | None = None
        self._hook_server: HookServer | None = None
        self._run_tg: anyio.abc.TaskGroup | None = None

        self._later_queue: deque[
            tuple[str, Literal["user", "cross_session", "system"], Sequence[ChatImage]]
        ] = deque()
        self._pending_notes: dict[str, list[tuple[str, bool]]] = {}
        self._approved: set[str] = set()
        self._denied: dict[str, str] = {}
        self._tool_names: dict[str, str] = {}
        self._text_buf: list[str] = []
        self._msg_seq = 0
        self._msg_id = "agy-msg-0"
        self._context_usage: ContextUsage | None = None
        self._available_models: tuple[str, ...] = ()

    @property
    def capabilities(self) -> Capabilities:
        """Capabilities supported by this Antigravity run.

        Returns:
            `Capabilities` instance (with `models` populated after `session/new`).
        """
        return self._capabilities

    @property
    def mode(self) -> str | None:
        """Execution mode (`"strict"`; calu enforces strict tool gating on `agy`).

        Returns:
            `"strict"`.
        """
        return "strict"

    @property
    def gate_budget_s(self) -> float | None:
        """Hook wait budget in seconds (23 hours, matching `PRE_TOOL_TIMEOUT_S`).

        Returns:
            `82800.0`.
        """
        return 82800.0

    def _build_env(self, hook_env: dict[str, str]) -> dict[str, str]:
        """Build the child process environment for `agy acp`.

        Blanks `hidden_env` names (matching Claude's runner), sets `CALU_INSIDE_SESSION=1`,
        and adds the hook socket and bearer token variables.

        Args:
            hook_env: `CALU_AGY_HOOK_SOCKET` and `CALU_AGY_HOOK_TOKEN` from `HookServer`.

        Returns:
            Environment dictionary for `anyio.open_process`.
        """
        env = dict(os.environ)
        for name in self._hidden_env:
            if name not in self._config.pass_env:
                env[name] = ""
        env[INSIDE_SESSION_ENV] = "1"
        env.update(hook_env)
        return env

    async def _emit(self, event: Event) -> None:
        """Deliver one event to `sink`; never propagate sink exceptions (§3.1 contract).

        Args:
            event: Protocol event to deliver.
        """
        sink = self._sink
        if sink is None:
            return
        try:
            await sink(event)
        except Exception:
            log.exception("AntigravityRunner event sink raised on %s", type(event).__name__)

    async def _flush_text(self) -> None:
        """Emit any buffered main-agent text chunks as one `AssistantText` event."""
        if not self._text_buf:
            return
        full = "".join(self._text_buf)
        self._text_buf.clear()
        msg_id = self._msg_id
        self._msg_seq += 1
        self._msg_id = f"agy-msg-{self._msg_seq}"
        if full:
            await self._emit(AssistantText(text=full, agent_id=None, message_id=msg_id))

    def _queue_note(self, text: str, *, cid: str = "", emit_input: bool = True) -> None:
        """Queue a note to be injected on the next `PreInvocation` for `cid` (or main agent).

        Args:
            text: Note text from calu or a checker.
            cid: Target conversation ID (`""` targets the main agent).
            emit_input: True to emit `UserInput(source=NOT_FROM_USER)` upon delivery (for
                ARC/write-set/subagent notes); False for silent per-call hook context such as
                `decision.context` and `answer.note`.
        """
        if not text:
            return
        key = cid or (self.session_id or "")
        self._pending_notes.setdefault(key, []).append((text, emit_input))

    def _pop_notes(self, cid: str) -> list[tuple[str, bool]]:
        """Pop all queued notes for `cid` (plus any unkeyed main-agent notes), once only.

        Args:
            cid: Hook `conversationId`.

        Returns:
            List of `(text, emit_input)` pairs to inject, or empty list.
        """
        notes: list[tuple[str, bool]] = []
        if cid and cid in self._pending_notes:
            notes.extend(self._pending_notes.pop(cid))
        if (not cid or cid == self.session_id) and "" in self._pending_notes:
            notes.extend(self._pending_notes.pop(""))
        return notes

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
            fork: Fork options; `before_turn` raises `ForkRefused` because `agy acp` only
                supports full-conversation `session/fork` in this adapter.
            session_id: Ignored (`agy` assigns its own conversation IDs).

        Raises:
            ForkRefused: If `fork.before_turn` is set.
            StartRefused: If `agy` is an untested version or fails ACP handshake.
        """
        _ = session_id
        if fork is not None and fork.before_turn is not None:
            raise ForkRefused("Antigravity CLI does not support forking before a specific turn.")
        self._gate = gate
        self._sink = sink
        self._stopped = False

        gdir: Path | None = None
        if self._custom_command is None:

            def _prep() -> Path:
                """Prepare or refresh the per-user `--gemini-dir` on a worker thread.

                Returns:
                    Path to the prepared directory.
                """
                target = (
                    self._gemini_dir_override
                    if self._gemini_dir_override is not None
                    else (
                        Path(self._config.gemini_dir).expanduser()
                        if self._config.gemini_dir
                        else None
                    )
                )
                return prepare_gemini_dir(target, hook_command=self._hook_command)

            gdir = await anyio.to_thread.run_sync(_prep)

        hook_server = HookServer(self._on_hook)
        self._hook_server = hook_server

        try:
            async with anyio.create_task_group() as tg:
                self._run_tg = tg
                tg.start_soon(hook_server.serve)
                await hook_server.wait_ready()

                argv: list[str]
                if self._custom_command is not None:
                    argv = list(self._custom_command)
                else:
                    assert gdir is not None
                    argv = [agy_cli_path(self._config.cli_path), "acp", "--gemini-dir", str(gdir)]
                    if self._config.sandbox:
                        argv.append("--sandbox")

                env = self._build_env(hook_server.env())
                try:
                    proc = await anyio.open_process(
                        argv,
                        cwd=str(self._workspace),
                        env=env,
                    )
                except OSError as exc:
                    await hook_server.close()
                    raise StartRefused(
                        f"could not start Antigravity CLI ({argv[0]}): {exc}"
                    ) from exc

                self._proc = proc
                assert (
                    proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
                )

                reader = _LineReader(proc.stdout)
                stdin: ByteSendStream = proc.stdin

                async def write_line(line: str) -> None:
                    """Write one JSON-RPC line to `agy acp`'s stdin.

                    Args:
                        line: Serialized JSON-RPC line without trailing newline.
                    """
                    await stdin.send((line + "\n").encode("utf-8"))

                peer = Peer(reader.read_line, write_line, self._on_acp_inbound)
                self._peer = peer
                tg.start_soon(peer.serve)
                tg.start_soon(self._drain_stderr, proc.stderr)

                try:
                    await self._handshake(peer, resume_id=resume_id, fork=fork)
                    self._ready.set()
                    await self._turn_loop(peer)
                finally:
                    await self._shutdown_process(proc)
                    await hook_server.close()
                    self._run_tg = None
                    self._peer = None
                    self._proc = None
                    self._hook_server = None
                    tg.cancel_scope.cancel()
        except* StartRefused as group:
            raise group.exceptions[0] from None
        except* Exception as group:
            if len(group.exceptions) == 1:
                raise group.exceptions[0] from None
            raise

    async def _drain_stderr(self, stream: ByteReceiveStream) -> None:
        """Read child stderr so the pipe never fills and log lines at debug level.

        Args:
            stream: Child stderr byte stream.
        """
        reader = _LineReader(stream)
        while True:
            line = await reader.read_line()
            if not line:
                break
            log.debug("agy stderr: %s", line)

    async def _handshake(
        self,
        peer: Peer,
        *,
        resume_id: str | None,
        fork: Fork | None,
    ) -> None:
        """Run ACP `initialize`, version check, and `session/new` / `load` / `fork`.

        Args:
            peer: Connected ACP `Peer`.
            resume_id: Optional conversation ID to resume or fork.
            fork: Optional `Fork` descriptor.

        Raises:
            StartRefused: If `agy` fails handshake or reports an untested version.
        """
        init = await peer.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
                "clientInfo": {"name": "calu", "version": "0.1.0"},
            },
        )
        if self._check_version and isinstance(init, dict):
            info = init.get("agentInfo") or {}
            ver = str(info.get("version") or "")
            if ver and not is_version_tested(ver):
                raise StartRefused(
                    f"Antigravity CLI version {ver!r} has not been tested with this version of "
                    "calu (hook behavior changes frequently between releases)."
                )

        meta: dict[str, Any] = {}
        if self._system_append:
            meta["antigravity"] = {"systemPrompt": {"append": self._system_append}}

        if resume_id is not None and fork is not None:
            params: dict[str, Any] = {
                "sessionId": resume_id,
                "cwd": str(self._workspace),
                "mcpServers": [],
            }
            if meta:
                params["_meta"] = meta
            opened = await peer.request("session/fork", params)
        elif resume_id is not None:
            params = {
                "sessionId": resume_id,
                "cwd": str(self._workspace),
                "mcpServers": [],
            }
            opened = await peer.request("session/load", params)
        else:
            params = {"cwd": str(self._workspace), "mcpServers": []}
            if meta:
                params["_meta"] = meta
            opened = await peer.request("session/new", params)

        if not isinstance(opened, dict) or not opened.get("sessionId"):
            raise StartRefused("Antigravity CLI did not return a sessionId on session open.")
        self.session_id = str(opened["sessionId"])

        models_info = opened.get("models") or {}
        avail = models_info.get("availableModels") or []
        model_ids = tuple(
            str(m["modelId"]) for m in avail if isinstance(m, dict) and m.get("modelId")
        )
        if model_ids:
            self._available_models = model_ids
            self._capabilities = Capabilities(
                **{**self._capabilities.__dict__, "models": model_ids}
            )

        if self._config.model:
            try:
                await peer.request(
                    "session/set_model",
                    {"sessionId": self.session_id, "modelId": self._config.model},
                )
            except Exception as exc:
                await self._emit(
                    Log(level="warning", message=f"Antigravity could not set model: {exc}")
                )

    async def _turn_loop(self, peer: Peer) -> None:
        """Dispatch queued turns one after another until `stop()` or child EOF.

        Args:
            peer: Connected ACP `Peer`.
        """
        while not self._stopped and not peer.closed.is_set():
            if not self._later_queue:
                self._wake = anyio.Event()
                if self._stopped or peer.closed.is_set() or self._later_queue:
                    continue
                async with anyio.create_task_group() as wait_tg:

                    async def _on_close() -> None:
                        """Wake the turn loop when the ACP peer closes."""
                        await peer.closed.wait()
                        self._wake.set()

                    wait_tg.start_soon(_on_close)
                    await self._wake.wait()
                    wait_tg.cancel_scope.cancel()
                continue

            text, source, images = self._later_queue.popleft()
            await self._run_turn(peer, text, source, images)

    async def _run_turn(
        self,
        peer: Peer,
        text: str,
        source: Literal["user", "cross_session", "system"],
        images: Sequence[ChatImage],
    ) -> None:
        """Send one `session/prompt` turn, emit `UserInput` and `TurnResult`.

        Args:
            peer: Connected ACP `Peer`.
            text: Prompt text.
            source: `"user"` for human messages, `NOT_FROM_USER` for calu notes.
            images: Attached images (if any).
        """
        assert self.session_id is not None
        self._busy = True
        self._turn_cancelled = False
        self._text_buf.clear()
        await self._emit(UserInput(text=text, source=source))

        blocks: list[dict[str, Any]] = [{"type": "text", "text": text}]
        for img in images:
            blocks.append(
                {
                    "type": "image",
                    "mimeType": img.media_type,
                    "data": img.data,
                }
            )

        is_error = False
        result_text = ""
        try:
            answer = await peer.request(
                "session/prompt",
                {"sessionId": self.session_id, "prompt": blocks},
            )
            if isinstance(answer, dict):
                stop_reason = str(answer.get("stopReason") or "")
                is_error = stop_reason == "refusal"
        except Exception as exc:
            is_error = True
            result_text = str(exc)
        finally:
            await self._flush_text()
            self._busy = False
            self._turn_cancelled = False
            await self._emit(TurnResult(is_error=is_error, num_turns=1, result=result_text))

    async def _shutdown_process(self, proc: Process) -> None:
        """Close child stdin and wait briefly before terminating `agy acp`.

        Args:
            proc: Running child process.
        """
        if proc.stdin is not None:
            try:
                await proc.stdin.aclose()
            except OSError:
                pass
        with anyio.move_on_after(3.0):
            await proc.wait()
            return
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        with anyio.move_on_after(2.0):
            await proc.wait()
            return
        try:
            proc.kill()
        except ProcessLookupError:
            pass

    # ------------------------------------------------------------------ Hook callbacks

    async def _on_hook(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Dispatch one authenticated `calu-hook` payload from `HookServer`.

        Args:
            payload: Parsed hook JSON from `agy`.

        Returns:
            JSON response object printed to stdout by `calu-hook`.
        """
        event = str(payload.get("hookEventName") or "")
        if event == "PreToolUse":
            return await self._on_pre_tool_use(payload)
        if event == "PostToolUse":
            return await self._on_post_tool_use(payload)
        if event == "PreInvocation":
            return await self._on_pre_invocation(payload)
        return {}

    async def _on_pre_tool_use(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Gate one tool call from `PreToolUse`, recording approvals for the ACP second gate.

        Args:
            payload: `PreToolUse` hook JSON from `agy`.

        Returns:
            `{"decision": "allow"}` or `{"decision": "deny", "reason": ...}`.
        """
        gate = self._gate
        if gate is None:
            return {"decision": "deny", "reason": "calu gate is not active"}
        tc = payload.get("toolCall") or {}
        tool_name = str(tc.get("name") or "")
        call_id = str(tc.get("id") or "")
        raw_args = tc.get("args")
        args: dict[str, Any] = dict(raw_args) if isinstance(raw_args, dict) else {}
        cid = str(payload.get("conversationId") or "")
        root_cid = str(payload.get("rootConversationId") or self.session_id or "")
        cwd = str(payload.get("cwd") or self._workspace)
        acp_key, agent_id = _acp_key(cid, root_cid, call_id)
        if acp_key and tool_name:
            self._tool_names[acp_key] = tool_name

        # A child's `send_message` to its parent is its final report (no SubagentStop in agy).
        if agent_id is not None and tool_name == "send_message":
            recipient = str(args.get("Recipient") or "")
            if not root_cid or recipient == root_cid:
                report_text = str(args.get("Message") or "")
                agent_info = self.agents.get(agent_id)
                review_note = await gate.review_subagent_result(
                    SubagentResult(
                        agent_id=agent_id,
                        description=agent_info.description if agent_info else "",
                        prompt="",
                        result=report_text,
                        handback=True,
                    )
                )
                if review_note:
                    self._queue_note(review_note)

        step = Step(
            tool_name=tool_name,
            tool_input=args,
            cwd=cwd,
            tool_use_id=acp_key,
            agent_id=agent_id,
            harness="antigravity",
        )
        decision = await gate.pre_tool_use(step)
        if decision.main_note:
            self._queue_note(decision.main_note)

        if decision.verdict is Verdict.DENY:
            reason = decision.reason or "Denied by calu."
            if acp_key:
                self._denied[acp_key] = reason
            return {"decision": "deny", "reason": reason}

        if decision.verdict is Verdict.ASK:
            answer = await gate.ask(step)
            if answer.cancelled:
                if acp_key:
                    self._denied[acp_key] = "Cancelled."
                return {"decision": "deny", "reason": "Cancelled."}
            if not answer.allow:
                reason = answer.message or answer.note or "Denied by user."
                if acp_key:
                    self._denied[acp_key] = reason
                return {"decision": "deny", "reason": reason}
            if answer.note:
                self._queue_note(answer.note, cid=cid, emit_input=False)
            if acp_key:
                self._approved.add(acp_key)
            return {"decision": "allow"}

        # PASS and ALLOW both permit execution (agy has no separate classifier behind calu).
        if decision.context:
            self._queue_note(decision.context, cid=cid, emit_input=False)
        if acp_key:
            self._approved.add(acp_key)
        return {"decision": "allow"}

    async def _on_post_tool_use(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Run post-command write-set review or post-edit success notification.

        Args:
            payload: `PostToolUse` hook JSON from `agy`.

        Returns:
            Empty JSON object `{}`.
        """
        gate = self._gate
        if gate is None:
            return {}
        tc = payload.get("toolCall") or {}
        tool_name = str(tc.get("name") or "")
        call_id = str(tc.get("id") or "")
        raw_args = tc.get("args")
        args: dict[str, Any] = dict(raw_args) if isinstance(raw_args, dict) else {}
        cid = str(payload.get("conversationId") or "")
        root_cid = str(payload.get("rootConversationId") or self.session_id or "")
        cwd = str(payload.get("cwd") or self._workspace)
        acp_key, agent_id = _acp_key(cid, root_cid, call_id)

        step = Step(
            tool_name=tool_name,
            tool_input=args,
            cwd=cwd,
            tool_use_id=acp_key,
            agent_id=agent_id,
            harness="antigravity",
        )
        if step.call.kind is ToolKind.COMMAND:
            note = await gate.review_write_set(step)
            if note:
                self._queue_note(note, cid=cid)
        elif not payload.get("error"):
            await gate.tool_succeeded(step)
        return {}

    async def _on_pre_invocation(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Hand over queued notes once-only before a model call and report delivery.

        Args:
            payload: `PreInvocation` hook JSON from `agy`.

        Returns:
            `{"injectSteps": [...]}` if notes were queued, else `{}`.
        """
        cid = str(payload.get("conversationId") or "")
        notes = self._pop_notes(cid)
        if not notes:
            return {}
        for note, emit_input in notes:
            if emit_input:
                await self._emit(UserInput(text=note, source=NOT_FROM_USER))
        return {
            "injectSteps": [{"systemMessage": {"systemMessage": note}} for note, _ in notes],
        }

    # ------------------------------------------------------------------ ACP inbound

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
        if method == "session/update":
            await self._on_session_update(params)
            return None
        return {}

    async def _on_permission_request(self, params: dict[str, Any]) -> dict[str, Any]:
        """Answer ACP `session/request_permission` (fail-closed second gate).

        Args:
            params: Parameters of `session/request_permission`.

        Returns:
            ACP outcome selecting an allow or reject option.
        """
        tc = params.get("toolCall") or {}
        tc_id = str(tc.get("toolCallId") or "")
        options = params.get("options") or []
        allow_id = _pick_option(options, "allow")
        reject_id = _pick_option(options, "reject")

        def _select(option_id: str | None) -> dict[str, Any]:
            """Format an ACP `session/request_permission` outcome for `option_id`.

            Args:
                option_id: Chosen ACP option ID, or None to cancel.

            Returns:
                ACP outcome dictionary.
            """
            if option_id is None:
                return {"outcome": {"outcome": "cancelled"}}
            return {"outcome": {"outcome": "selected", "optionId": option_id}}

        if tc_id and tc_id in self._approved:
            self._approved.discard(tc_id)
            return _select(allow_id)

        if self._turn_cancelled or (tc_id and tc_id in self._denied):
            self._denied.pop(tc_id, None)
            return _select(reject_id)

        # Hook did not run or failed: run the gate directly (fail-closed second gate!).
        gate = self._gate
        if gate is None:
            return _select(reject_id)
        tool_name = str(
            tc.get("name") or self._tool_names.get(tc_id) or tc.get("title") or "unknown"
        )
        raw_input = tc.get("args") if isinstance(tc.get("args"), dict) else tc.get("rawInput")
        args = raw_input if isinstance(raw_input, dict) else {}
        agent_id = _agent_from_acp_id(tc_id)
        step = Step(
            tool_name=tool_name,
            tool_input=args,
            cwd=str(self._workspace),
            tool_use_id=tc_id,
            agent_id=agent_id,
            harness="antigravity",
        )
        decision = await gate.pre_tool_use(step)
        if decision.main_note:
            self._queue_note(decision.main_note)
        if decision.verdict is Verdict.DENY:
            if decision.reason:
                self._queue_note(f"Tool call denied by calu: {decision.reason}")
            return _select(reject_id)
        if decision.verdict is Verdict.ASK:
            answer = await gate.ask(step)
            if answer.cancelled or not answer.allow:
                reason = answer.message or answer.note
                if reason:
                    self._queue_note(f"Tool call denied: {reason}")
                return _select(reject_id)
            if answer.note:
                self._queue_note(answer.note, cid=agent_id or "", emit_input=False)
            return _select(allow_id)
        if decision.context:
            self._queue_note(decision.context, cid=agent_id or "", emit_input=False)
        return _select(allow_id)

    async def _on_session_update(self, params: dict[str, Any]) -> None:
        """Translate one ACP `session/update` notification into calu protocol events.

        Args:
            params: Parameters of `session/update`.
        """
        update = params.get("update")
        if not isinstance(update, dict):
            return
        kind = str(update.get("sessionUpdate") or "")
        if kind == "agent_message_chunk":
            content = update.get("content") or {}
            text = content.get("text") if isinstance(content, dict) else ""
            if isinstance(text, str) and text:
                self._text_buf.append(text)
                await self._emit(AssistantDelta(message_id=self._msg_id, text=text))
        elif kind == "agent_thought_chunk":
            content = update.get("content") or {}
            text = content.get("text") if isinstance(content, dict) else ""
            if isinstance(text, str) and text:
                await self._emit(AssistantThinking(text=text))
        elif kind == "tool_call":
            await self._flush_text()
            tc_id = str(update.get("toolCallId") or "")
            tool_name = str(
                update.get("name")
                or self._tool_names.get(tc_id)
                or update.get("title")
                or "unknown"
            )
            raw_in = update.get("rawInput") or update.get("args") or {}
            tool_input = dict(raw_in) if isinstance(raw_in, dict) else {}
            agent_id = _agent_from_acp_id(tc_id)
            await self._emit(
                ToolUse(
                    tool_use_id=tc_id,
                    name=tool_name,
                    input=tool_input,
                    agent_id=agent_id,
                )
            )
        elif kind == "tool_call_update":
            status = str(update.get("status") or "")
            if status in ("completed", "failed"):
                tc_id = str(update.get("toolCallId") or "")
                agent_id = _agent_from_acp_id(tc_id)
                content = _extract_output_text(update.get("rawOutput"))
                await self._emit(
                    ToolResult(
                        tool_use_id=tc_id,
                        content=content,
                        is_error=(status == "failed"),
                        agent_id=agent_id,
                    )
                )
        elif kind == "usage_update":
            used = update.get("used")
            size = update.get("size")
            if isinstance(used, int) and isinstance(size, int) and size > 0:
                self._context_usage = ContextUsage(
                    tokens=used,
                    max_tokens=size,
                    percent=round(100.0 * used / size, 1),
                )

    # ------------------------------------------------------------------ Runner control methods

    async def wait_ready(self) -> None:
        """Wait until `session/new` (or load/fork) finished and `session_id` is set."""
        await self._ready.wait()

    async def send(self, text: str, priority: Priority, images: Sequence[ChatImage] = ()) -> None:
        """Send a human user message to the main agent.

        Args:
            text: Message text.
            priority: `"next"` steers a running turn via a concurrent `session/prompt`;
                `"later"` queues the message for the next turn.
            images: Optional attached images.
        """
        if priority == "next" and self._busy and self._peer is not None and self.session_id:
            await self._emit(UserInput(text=text, source="user"))
            blocks: list[dict[str, Any]] = [{"type": "text", "text": text}]
            for img in images:
                blocks.append({"type": "image", "mimeType": img.media_type, "data": img.data})
            if self._run_tg is not None:
                self._run_tg.start_soon(self._send_steer, self._peer, self.session_id, blocks)
            return
        self._later_queue.append((text, "user", tuple(images)))
        self._wake.set()

    async def _send_steer(self, peer: Peer, session_id: str, blocks: list[dict[str, Any]]) -> None:
        """Send a concurrent `session/prompt` to steer an active turn.

        Args:
            peer: Connected ACP `Peer`.
            session_id: Active ACP session ID.
            blocks: Content blocks to send.
        """
        try:
            await peer.request("session/prompt", {"sessionId": session_id, "prompt": blocks})
        except Exception as exc:
            log.warning("Antigravity steering prompt failed: %s", exc)

    async def send_note(self, text: str) -> None:
        """Send a calu-authored note to the main agent (never attributed to `"user"`).

        During an active turn, queues `text` for the next `PreInvocation` hook (which reports
        `UserInput(..., source=NOT_FROM_USER)` upon delivery). When idle, starts a turn with
        `session/prompt` and emits `UserInput(..., source=NOT_FROM_USER)`.

        Args:
            text: Note text from calu or ARC.
        """
        if self._busy:
            self._queue_note(text)
            return
        self._later_queue.append((text, NOT_FROM_USER, ()))
        self._wake.set()

    async def interrupt(self) -> None:
        """Interrupt the active turn with `session/cancel`."""
        self._turn_cancelled = True
        if self._peer is not None and self.session_id is not None:
            try:
                await self._peer.notify("session/cancel", {"sessionId": self.session_id})
            except Exception:
                log.debug("session/cancel notification failed", exc_info=True)

    async def stop(self) -> None:
        """End the session cleanly so `run()` returns promptly."""
        self._stopped = True
        self._turn_cancelled = True
        if self._busy:
            await self.interrupt()
        self._wake.set()
        if self._proc is not None:
            await self._shutdown_process(self._proc)

    async def side_question(
        self, question: str, history: Sequence[tuple[str, str]] = ()
    ) -> NoReturn:
        """Raise `SideQuestionFailed` (`agy acp` does not support side questions).

        Args:
            question: Unused.
            history: Unused.

        Raises:
            SideQuestionFailed: Always.
        """
        _ = (question, history)
        raise SideQuestionFailed("Antigravity CLI does not support side questions.")

    async def context_usage(self) -> ContextUsage | None:
        """Return the last context usage reported by `usage_update`, or None.

        Returns:
            Last `ContextUsage`, or None before any update arrived.
        """
        return self._context_usage

    async def usage_report(self) -> UsageReport:
        """Query `agy usage --json` without starting a turn.

        Returns:
            `UsageReport` populated from `agy usage --json`, or a `problem` description.
        """
        exe = agy_cli_path(self._config.cli_path)

        def _query() -> UsageReport:
            """Run `agy usage --json` synchronously on a worker thread.

            Returns:
                Parsed `UsageReport` or an error report on failure.
            """
            try:
                proc = subprocess.run(
                    [exe, "usage", "--json"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return UsageReport(problem=f"could not run `{exe} usage --json`: {exc}")
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout).strip() or f"exit status {proc.returncode}"
                return UsageReport(problem=f"`{exe} usage --json` failed: {err}")
            return UsageReport(text=proc.stdout.strip())

        return await anyio.to_thread.run_sync(_query)

    async def set_model(self, model: str | None) -> None:
        """Switch the running Antigravity session's model via `session/set_model`.

        Args:
            model: Model ID to switch to (must be non-empty).

        Raises:
            ModelChangeFailed: If no session is running, `model` is None, or ACP refuses it.
        """
        if self._peer is None or self.session_id is None:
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
        """Raise `PermissionModeChangeFailed` (calu enforces strict tool gating on `agy`).

        Args:
            mode: Requested mode name.

        Raises:
            PermissionModeChangeFailed: Always.
        """
        raise PermissionModeChangeFailed(
            f"Antigravity CLI does not support switching permission mode to {mode!r} while calu "
            'enforces toolPermission "strict".'
        )
