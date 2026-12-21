"""`CodingAgent`: sequential turn loop, compaction, and interrupt rollback on Pydantic AI.

Design (`agent/records/notes/pydantic-ai-harness-design.md` §5):
- Imports `pydantic_ai` lazily inside `run()` so importing this module at startup is cheap.
- Runs turns sequentially: `"later"` appends to the queue, `"next"` prepends to the front.
- `send_note(text)` delivers framed automatic calu notes in a `UserPromptPart` (compatible
  with Anthropic/Bedrock/Gemini strict alternation) while emitting
  `UserInput(..., source=NOT_FROM_USER)`.
- `interrupt()` cancels the active turn's `CancelScope` and rolls back the partial turn from
  `message_history` so no dangling `ToolCallPart` corrupts subsequent turns.
- Between-turn structural compaction (`compact_history`) keeps Turn 1 through its final
  non-tool `ModelResponse` plus the most recent complete turns with strict alternation.
"""

from __future__ import annotations

import base64
import logging
import os
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

import anyio

from calu.harness.api.runner import (
    NOT_FROM_USER,
    EventSink,
    Fork,
    ModelChangeFailed,
    Priority,
    ToolGate,
)
from calu.harness.pydantic_ai.prompts import build_system_prompt
from calu.harness.pydantic_ai.sandbox import clean_shell_env, probe_sandbox
from calu.harness.pydantic_ai.storage import ConversationStore
from calu.harness.pydantic_ai.tools import ToolRuntime, register_tools
from calu.protocol.messages import (
    AssistantText,
    AssistantThinking,
    ChatImage,
    Event,
    TurnResult,
    UserInput,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class LoopSettings:
    """Plain runtime settings for `CodingAgent` (decoupled from `calu.config`)."""

    model: Any = "anthropic:claude-haiku-5-5"
    """Pydantic AI model string or `pydantic_ai.models.Model` instance (e.g. `FunctionModel`)."""
    effort: str | None = None
    report_verbosity: str = "default"
    sandbox: bool = True
    sandbox_fail_if_unavailable: bool = True
    sandbox_network: bool = False
    max_requests_per_turn: int = 40
    compact_after_messages: int = 60
    pass_env: tuple[str, ...] = ()


def _is_user_turn_start(msg: Any) -> bool:
    """Return True if `msg` is a `ModelRequest` starting a new user/note turn (no tool returns).

    Args:
        msg: Pydantic AI `ModelMessage`.

    Returns:
        True when `msg` has kind `"request"` and contains no `tool-return` / `retry-prompt` parts.
    """
    if getattr(msg, "kind", None) != "request":
        return False
    parts = getattr(msg, "parts", ()) or ()
    return not any(getattr(p, "part_kind", "") in ("tool-return", "retry-prompt") for p in parts)


def compact_history(messages: list[Any], max_messages: int) -> list[Any]:
    """Compact `messages` between turns while preserving alternation and tool-call pairs.

    Groups `messages` into complete turns (each starting at a non-tool-return `ModelRequest`
    and ending at its final `ModelResponse`). When `len(messages) > max_messages`, keeps Turn 1
    and as many most-recent complete turns as fit within `max_messages`.

    Args:
        messages: Current Pydantic AI `message_history`.
        max_messages: Threshold above which older middle turns are dropped.

    Returns:
        Compacted message list (or `messages` unchanged if already within budget).
    """
    if max_messages <= 0 or len(messages) <= max_messages:
        return messages

    turns: list[list[Any]] = []
    for msg in messages:
        if _is_user_turn_start(msg) or not turns:
            turns.append([msg])
        else:
            turns[-1].append(msg)

    if len(turns) <= 2:
        return messages

    first = turns[0]
    budget = max(0, max_messages - len(first))
    kept_tail: list[list[Any]] = []
    used = 0
    for turn in reversed(turns[1:]):
        if used + len(turn) > budget and kept_tail:
            break
        kept_tail.append(turn)
        used += len(turn)
    kept_tail.reverse()

    compacted: list[Any] = list(first)
    for turn in kept_tail:
        compacted.extend(turn)
    return compacted


def _extract_reply_parts(new_messages: Sequence[Any]) -> tuple[list[str], list[str]]:
    """Extract assistant text blocks and thinking blocks from `result.new_messages()`.

    Args:
        new_messages: Messages produced during one `agent.run()` call.

    Returns:
        `(assistant_texts, thinking_blocks)`.
    """
    texts: list[str] = []
    thinking: list[str] = []
    for msg in new_messages:
        if getattr(msg, "kind", None) != "response":
            continue
        for part in getattr(msg, "parts", ()) or ():
            kind = getattr(part, "part_kind", "")
            content = getattr(part, "content", "")
            if kind == "text" and isinstance(content, str) and content:
                texts.append(content)
            elif kind == "thinking" and isinstance(content, str) and content:
                thinking.append(content)
    return texts, thinking


class CodingAgent:
    """In-process Pydantic AI coding agent driving turns, history, and gated tools."""

    def __init__(
        self,
        workspace: Path,
        settings: LoopSettings,
        *,
        system_append: str = "",
        hidden_env: frozenset[str] = frozenset(),
        store: ConversationStore | None = None,
    ) -> None:
        """Create a `CodingAgent` (call `run(...)` to start its turn loop).

        Args:
            workspace: Project directory.
            settings: `LoopSettings` controlling model, sandbox, limits, and compaction.
            system_append: Extra instructions appended to the system prompt.
            hidden_env: Environment variable names stripped from `shell`.
            store: Optional `ConversationStore`; defaults to `ConversationStore()`.
        """
        self._workspace = workspace
        self._settings = settings
        self._system_append = system_append
        self._hidden_env = hidden_env
        self._store = store if store is not None else ConversationStore()

        self.session_id: str | None = None
        self._model: Any = settings.model
        self._history: list[Any] = []
        self._turn_count = 0

        self._ready = anyio.Event()
        self._wake = anyio.Event()
        self._stopped = False
        self._turn_scope: anyio.CancelScope | None = None
        self._queue: deque[
            tuple[str, Literal["user", "cross_session", "system"], tuple[ChatImage, ...]]
        ] = deque()
        self._sink: EventSink | None = None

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
            log.exception("CodingAgent event sink raised on %s", type(event).__name__)

    async def run(
        self,
        gate: ToolGate,
        sink: EventSink,
        *,
        resume_id: str | None = None,
        fork: Fork | None = None,
        session_id: str | None = None,
    ) -> None:
        """Initialize history and sandbox, signal ready, and process turns until stopped.

        Args:
            gate: In-process `ToolGate` asked before every tool call.
            sink: Event sink receiving normalized `calu.protocol.messages` events.
            resume_id: Existing conversation UUID to resume or fork, or None.
            fork: Optional `Fork` (supports exact `before_turn`).
            session_id: Optional preferred UUID for a new or forked conversation.

        Raises:
            FileNotFoundError: If `resume_id` does not exist.
            ForkRefused: If `fork.before_turn` is out of range.
        """
        self._sink = sink
        self._stopped = False

        if resume_id is not None and fork is not None:
            cid, msgs, kept = await anyio.to_thread.run_sync(
                lambda: self._store.fork(
                    resume_id,
                    self._workspace,
                    before_turn=fork.before_turn,
                    new_id=session_id,
                )
            )
            self.session_id = cid
            self._history = msgs
            self._turn_count = kept
        elif resume_id is not None:
            msgs, kept = await anyio.to_thread.run_sync(
                lambda: self._store.load_messages(resume_id)
            )
            self.session_id = resume_id
            self._history = msgs
            self._turn_count = kept
        else:
            self.session_id = await anyio.to_thread.run_sync(
                lambda: self._store.create(self._workspace, conversation_id=session_id)
            )
            self._history = []
            self._turn_count = 0

        sandbox_ok = False
        sandbox_reason = ""
        if self._settings.sandbox:
            sandbox_ok, sandbox_reason = await anyio.to_thread.run_sync(
                lambda: probe_sandbox(self._workspace, network=self._settings.sandbox_network)
            )

        shell_env = clean_shell_env(
            hidden_env=self._hidden_env,
            pass_env=self._settings.pass_env,
        )
        rt = ToolRuntime(
            workspace=self._workspace,
            gate=gate,
            emit=self._emit,
            shell_env=shell_env,
            sandbox_available=sandbox_ok,
            sandbox_requested=self._settings.sandbox,
            sandbox_fail_if_unavailable=self._settings.sandbox_fail_if_unavailable,
            sandbox_reason=sandbox_reason,
            sandbox_network=self._settings.sandbox_network,
            on_main_note=self._enqueue_note_sync,
        )

        system_prompt = await anyio.to_thread.run_sync(
            lambda: build_system_prompt(
                self._workspace,
                system_append=self._system_append,
                report_verbosity=self._settings.report_verbosity,
            )
        )

        os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
        from pydantic_ai import Agent
        from pydantic_ai.capabilities import Caching, Thinking

        caps: list[Any] = [Caching()]
        if self._settings.effort in ("low", "medium", "high", "max"):
            caps.append(Thinking(cast(Any, self._settings.effort)))
        agent: Any = Agent(
            model=self._resolve_model(self._model),
            instructions=system_prompt,
            capabilities=caps,
        )
        register_tools(agent, rt)

        self._ready.set()
        while not self._stopped:
            if not self._queue:
                self._wake = anyio.Event()
                if self._stopped or self._queue:
                    continue
                await self._wake.wait()
                continue
            text, source, images = self._queue.popleft()
            await self._run_turn(agent, text, source, images)

    def _resolve_model(self, model: Any) -> Any:
        """Resolve a string model specification via `calu.models.resolve_model` or pass `Model`.

        Args:
            model: Model string or already-instantiated `pydantic_ai.models.Model`.

        Returns:
            Model object or string accepted by `pydantic_ai.Agent`.
        """
        if not isinstance(model, str):
            return model
        from calu.models import resolve_model

        return resolve_model(model)

    def _enqueue_note_sync(self, text: str) -> None:
        """Queue a `NOT_FROM_USER` note synchronously from a tool callback.

        Args:
            text: Note text from calu.
        """
        if not text:
            return
        self._queue.appendleft((text, NOT_FROM_USER, ()))
        self._wake.set()

    async def _run_turn(
        self,
        agent: Any,
        text: str,
        source: Literal["user", "cross_session", "system"],
        images: tuple[ChatImage, ...],
    ) -> None:
        """Execute one `agent.run(...)` turn with interrupt rollback and JSONL persistence.

        Args:
            agent: Configured `pydantic_ai.Agent`.
            text: Prompt or note text.
            source: `"user"` for human input, `NOT_FROM_USER` for calu/ARC notes.
            images: Attached images (if any).
        """
        from pydantic_ai import Agent, BinaryContent, UsageLimits

        prompt_uuid = str(uuid.uuid4())
        await self._emit(UserInput(text=text, source=source, uuid=prompt_uuid))

        prompt_text = (
            text
            if source == "user"
            else f"[Automatic message from calu, not from the user]\n{text}"
        )
        prompt: Any
        if images:
            items: list[Any] = [prompt_text]
            for img in images:
                items.append(
                    BinaryContent(
                        data=base64.b64decode(img.data),
                        media_type=img.media_type,
                    )
                )
            prompt = items
        else:
            prompt = prompt_text

        saved_history = list(self._history)
        is_error = False
        result_text = ""
        result: Any = None
        emitted_texts: list[str] = []
        emitted_thinking: list[str] = []
        scope = anyio.CancelScope()
        self._turn_scope = scope
        try:
            with scope:
                async with agent.iter(
                    prompt,
                    model=self._resolve_model(self._model),
                    message_history=saved_history,
                    usage_limits=UsageLimits(request_limit=self._settings.max_requests_per_turn),
                ) as agent_run:
                    async for node in agent_run:
                        if Agent.is_call_tools_node(node):
                            step_texts, step_thinking = _extract_reply_parts([node.model_response])
                            for block in step_thinking:
                                emitted_thinking.append(block)
                                await self._emit(AssistantThinking(text=block))
                            for block in step_texts:
                                emitted_texts.append(block)
                                await self._emit(AssistantText(text=block, agent_id=None))
                    result = agent_run.result
            if scope.cancelled_caught or result is None:
                self._history = saved_history
                result_text = "Interrupted."
            else:
                new_msgs = list(result.new_messages())
                if not emitted_texts and isinstance(result.output, str) and result.output:
                    emitted_texts.append(result.output)
                    await self._emit(AssistantText(text=result.output, agent_id=None))

                self._turn_count += 1
                self._history = compact_history(
                    list(result.all_messages()),
                    self._settings.compact_after_messages,
                )
                assert self.session_id is not None
                cid = self.session_id
                turn_num = self._turn_count
                assistant_joined = "\n\n".join(emitted_texts)
                await anyio.to_thread.run_sync(
                    lambda: self._store.append_turn(
                        cid,
                        turn=turn_num,
                        prompt_uuid=prompt_uuid,
                        source=source,
                        user_text=text,
                        assistant_text=assistant_joined,
                        thinking=emitted_thinking,
                        new_messages=new_msgs,
                    )
                )
        except Exception as exc:
            self._history = saved_history
            is_error = True
            result_text = str(exc)
        finally:
            self._turn_scope = None
            await self._emit(TurnResult(is_error=is_error, num_turns=1, result=result_text))

    # ------------------------------------------------------------------ Control methods

    async def wait_ready(self) -> None:
        """Wait until conversation storage is initialized and `session_id` is set."""
        await self._ready.wait()

    async def send(self, text: str, priority: Priority, images: Sequence[ChatImage] = ()) -> None:
        """Queue a human user message (`"next"` to front, `"later"` to back).

        Args:
            text: Message text.
            priority: `"next"` or `"later"`.
            images: Optional attached images.
        """
        item: tuple[str, Literal["user", "cross_session", "system"], tuple[ChatImage, ...]] = (
            text,
            "user",
            tuple(images),
        )
        if priority == "next":
            self._queue.appendleft(item)
        else:
            self._queue.append(item)
        self._wake.set()

    async def send_note(self, text: str) -> None:
        """Queue a calu-authored note (`NOT_FROM_USER`), waking the loop if idle.

        Args:
            text: Note text from calu or ARC.
        """
        self._queue.appendleft((text, NOT_FROM_USER, ()))
        self._wake.set()

    async def interrupt(self) -> None:
        """Cancel the active turn and roll back its partial history, keeping the session alive."""
        if self._turn_scope is not None:
            self._turn_scope.cancel()

    async def stop(self) -> None:
        """Stop the agent cleanly so `run()` returns promptly."""
        self._stopped = True
        if self._turn_scope is not None:
            self._turn_scope.cancel()
        self._wake.set()

    async def set_model(self, model: str | None) -> None:
        """Switch the model used from the next turn onward.

        Args:
            model: Non-empty Pydantic AI model string.

        Raises:
            ModelChangeFailed: If `model` is empty or None.
        """
        if not model:
            raise ModelChangeFailed("Pydantic AI harness requires an explicit model string.")
        self._model = model
