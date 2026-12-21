"""The turns of calu's own coding agent.

    send("next"), send_note ──► a turn runs?  yes ► into the turn, before the model's next request
                                              no  ► the queue
    send("later")           ──► the queue ──► one turn after another

A turn is one run of a Pydantic AI agent. What a turn did stays in the conversation however it
ends: after an interrupt, an error or the request limit, the model still knows what it read and
changed. Every turn is stored when it is over (`ConversationStore`).
"""

from __future__ import annotations

import base64
import logging
import math
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import partial
from itertools import chain
from pathlib import Path
from typing import Any, Literal

import anyio
from pydantic_ai import Agent, AgentRun, BinaryContent, UsageLimits
from pydantic_ai.capabilities import Caching, Thinking
from pydantic_ai.exceptions import RunCancelled, UserError
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    TextPart,
    ThinkingPart,
    UserContent,
    repair_messages,
)
from pydantic_ai.models import Model, infer_model

from calu.configbase import Effort
from calu.harness.api.runner import (
    NOT_FROM_USER,
    EventSink,
    Fork,
    ModelChangeFailed,
    Priority,
    ToolGate,
)
from calu.harness.pydantic_ai.prompts import build_system_prompt
from calu.harness.pydantic_ai.sandbox import clean_shell_env, sandbox_problem
from calu.harness.pydantic_ai.storage import ConversationStore
from calu.harness.pydantic_ai.tools import ToolRuntime, register_tools
from calu.models import resolve_model
from calu.protocol.messages import (
    AssistantText,
    AssistantThinking,
    ChatImage,
    Event,
    Log,
    TurnResult,
    UserInput,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class LoopSettings:
    """What the agent is started with."""

    model: str | Model
    effort: Effort | None = None
    sandbox: bool = True
    sandbox_network: bool = False
    max_requests_per_turn: int = 60
    compact_after_messages: int = 80


@dataclass(frozen=True)
class _Message:
    """A message for the agent."""

    text: str
    source: Literal["user", "system"]
    images: Sequence[ChatImage] = ()
    uuid: str = field(default_factory=lambda: str(uuid.uuid4()))

    def content(self) -> list[UserContent]:
        """Give the message as Pydantic AI takes it.

        Returns:
            The text and the images.
        """
        return [
            self.text,
            *(
                BinaryContent(base64.b64decode(i.data), media_type=i.media_type)
                for i in self.images
            ),
        ]


def recent_history(turns: Sequence[Sequence[ModelMessage]], limit: int) -> list[ModelMessage]:
    """Choose what the model is sent of the conversation so far.

    Args:
        turns: The messages of each turn, oldest turn first.
        limit: The most messages to send.

    Returns:
        The messages of all turns, or, if those are more than `limit`, of the first turn and
        of as many of the newest as fit beside it. The first and the newest turn are always
        there, so a very long turn can exceed the limit.
    """
    if len(turns) < 3 or sum(map(len, turns)) <= limit:
        return list(chain.from_iterable(turns))
    first, newest = turns[0], turns[-1]
    room = limit - len(first) - len(newest)
    kept = [newest]
    for turn in reversed(turns[1:-1]):
        room -= len(turn)
        if room < 0:
            break
        kept.append(turn)
    return list(chain(first, *reversed(kept)))


class CodingAgent:
    """One conversation with the agent, from `run` to `stop`."""

    def __init__(
        self,
        workspace: Path,
        settings: LoopSettings,
        store: ConversationStore,
        *,
        system_append: str = "",
        hidden_env: frozenset[str] = frozenset(),
    ) -> None:
        """Prepare the agent; `run` starts it.

        Args:
            workspace: The project directory.
            settings: Model, sandbox and limits.
            store: Where the conversation is kept.
            system_append: What to add to the system prompt.
            hidden_env: Names of variables the shell commands don't get.
        """
        self._workspace = workspace
        self._settings = settings
        self._store = store
        self._system_append = system_append
        self._hidden_env = hidden_env

        self.session_id: str | None = None
        self.ready = anyio.Event()
        """Set once `session_id` is known and messages are taken."""
        self._model = settings.model
        self._turns: list[list[ModelMessage]] = []

        self._queue: deque[_Message] = deque()
        self._wake = anyio.Event()
        self._stopped = False
        self._interrupted = False
        self._run: AgentRun[None, str] | None = None
        """The running turn."""
        self._steering: dict[str, _Message] = {}
        """What the running turn was given and has not taken in, by Pydantic AI's id."""
        self._events_in, self._events = anyio.create_memory_object_stream[
            tuple[Event, anyio.Event]
        ](math.inf)

    async def run(
        self,
        gate: ToolGate,
        sink: EventSink,
        resume_id: str | None = None,
        fork: Fork | None = None,
        session_id: str | None = None,
    ) -> None:
        """Open the conversation and run its turns until `stop`.

        Side effects: creates or copies the conversation's file, adds a line to it after every
        turn, sends requests to the model's provider, and does what the approved tool calls do.

        Args:
            gate: Asked before every tool call.
            sink: Gets the session's events.
            resume_id: The conversation to go on with; None starts one.
            fork: Go on with a copy of it, whole or up to a turn.
            session_id: The id of a new conversation or copy.

        Raises:
            FileNotFoundError: If there is no conversation `resume_id`.
            ForkRefused: If it does not have the turn to fork before.
        """
        self.session_id = await anyio.to_thread.run_sync(self._open, resume_id, fork, session_id)
        agent = await anyio.to_thread.run_sync(self._build_agent, gate)
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(self._deliver_events, sink)
            self.ready.set()
            while not self._stopped:
                if self._queue:
                    await self._run_turn(agent, self._queue.popleft())
                else:
                    self._wake = anyio.Event()
                    await self._wake.wait()
            self._events_in.close()

    def _open(self, resume_id: str | None, fork: Fork | None, session_id: str | None) -> str:
        """Start, copy or load the conversation.

        Args:
            resume_id: As for `run`.
            fork: As for `run`.
            session_id: As for `run`.

        Returns:
            The id of the conversation that goes on.
        """
        if resume_id is None:
            return self._store.create(self._workspace, session_id)
        if fork is not None:
            resume_id = self._store.fork(
                resume_id, self._workspace, before=fork.drops_turn, new=session_id
            )
        self._turns = self._store.load(resume_id)
        return resume_id

    def _build_agent(self, gate: ToolGate) -> Agent[None, str]:
        """Build the Pydantic AI agent with its prompt and its tools.

        Side effect: starts bubblewrap once, to see whether it works here.

        Args:
            gate: Asked before every tool call.

        Returns:
            The agent, without a model: each turn names it.
        """
        given = self._settings
        network = given.sandbox_network
        problem = sandbox_problem(self._workspace, network=network) if given.sandbox else ""
        capabilities: list[Any] = [Caching()]
        if given.effort is not None:
            capabilities.append(Thinking(given.effort))
        agent = Agent(
            instructions=build_system_prompt(self._workspace, self._system_append),
            capabilities=capabilities,
        )
        register_tools(
            agent,
            ToolRuntime(
                workspace=self._workspace,
                gate=gate,
                emit=self._emit,
                note=self.send_note,
                shell_env=clean_shell_env(self._hidden_env),
                sandbox=given.sandbox,
                sandbox_problem=problem,
                network=network,
            ),
        )
        return agent

    async def _run_turn(self, agent: Agent[None, str], message: _Message) -> None:
        """Run one turn, store what it added to the conversation, and report its end.

        Args:
            agent: The agent.
            message: What starts the turn.
        """
        assert self.session_id is not None
        self._interrupted = False
        await self._report_input(message)
        run: AgentRun[None, str] | None = None
        subtype, result = "success", ""
        try:
            async with agent.iter(
                message.content(),
                model=resolve_model(self._model),
                message_history=recent_history(self._turns, self._settings.compact_after_messages),
                usage_limits=UsageLimits(request_limit=self._settings.max_requests_per_turn),
            ) as run:
                self._run = run
                if self._interrupted:
                    run.cancel()
                async for node in run:
                    await self._report_delivered(run)
                    if Agent.is_call_tools_node(node):
                        await self._report_response(node.model_response)
            result = run.result.output if run.result else ""
        except RunCancelled:
            subtype = "interrupted"
        except Exception as exc:
            subtype, result = "error", str(exc)
        finally:
            self._run = None
        # What the turn did not take in any more opens the next one.
        self._queue.extendleft(reversed(self._steering.values()))
        self._steering.clear()
        if run is not None:
            await self._keep(message, repair_messages(run.new_messages()))
        await self._emit(
            TurnResult(
                session_id=self.session_id,
                is_error=subtype == "error",
                subtype=subtype,
                result=result,
                num_turns=1,
            )
        )

    async def _keep(self, message: _Message, messages: list[ModelMessage]) -> None:
        """Add a turn to the conversation, here and in its file.

        A file that cannot be written does not stop the session; the user is told.

        Args:
            message: What started the turn.
            messages: What the turn added.
        """
        self._turns.append(messages)
        store = partial(
            self._store.append_turn,
            self.session_id or "",
            prompt_uuid=message.uuid,
            source=message.source,
            user_text=message.text,
            messages=messages,
        )
        try:
            await anyio.to_thread.run_sync(store)
        except OSError as exc:
            log.exception("a turn could not be stored")
            lost = f"This turn could not be stored and will be missing after a resume: {exc}"
            await self._emit(Log(level="error", message=lost))

    # ------------------------------------------------------------------ Events

    async def _emit(self, event: Event) -> None:
        """Hand an event to the sink and wait until it has taken it.

        An interrupt cancels the waiting and not the sink, which may be writing to the
        database.

        Args:
            event: The event.
        """
        taken = anyio.Event()
        self._events_in.send_nowait((event, taken))
        await taken.wait()

    async def _deliver_events(self, sink: EventSink) -> None:
        """Give the sink one event after another; what it raises is logged.

        Args:
            sink: Gets the events.
        """
        async for event, taken in self._events:
            try:
                await sink(event)
            except Exception:
                log.exception("the event sink failed on %s", event.method)
            finally:
                taken.set()

    async def _report_input(self, message: _Message) -> None:
        """Report that the agent has taken a message in.

        Args:
            message: The message.
        """
        await self._emit(
            UserInput(
                text=message.text,
                source=message.source,
                images=list(message.images),
                uuid=message.uuid,
            )
        )

    async def _report_delivered(self, run: AgentRun[None, str]) -> None:
        """Report the messages that the running turn has taken in since the last step.

        Args:
            run: The turn.
        """
        waiting = {pending.enqueue_id for pending in run.pending_messages}
        for key in [key for key in self._steering if key not in waiting]:
            await self._report_input(self._steering.pop(key))

    async def _report_response(self, response: ModelResponse) -> None:
        """Report what the model wrote and thought, before its tool calls run.

        Args:
            response: The model's answer to one request.
        """
        for part in response.parts:
            if isinstance(part, TextPart) and part.content:
                await self._emit(AssistantText(text=part.content, uuid=str(uuid.uuid4())))
            elif isinstance(part, ThinkingPart) and part.content:
                await self._emit(AssistantThinking(text=part.content))

    # ------------------------------------------------------------------ Requests

    def _take(self, message: _Message, *, steer: bool) -> None:
        """Hand a message to the running turn, or queue it for a turn of its own.

        Args:
            message: The message.
            steer: Whether a running turn should get it.
        """
        if steer and self._run is not None:
            try:
                key = self._run.enqueue(*message.content())
            except UserError:
                key = None  # the turn has just ended
            if key is not None:
                self._steering[key] = message
                return
        self._queue.append(message)
        self._wake.set()

    async def send(self, text: str, priority: Priority, images: Sequence[ChatImage] = ()) -> None:
        """Send a message of the user.

        Args:
            text: The text.
            priority: "next" reaches the running turn before the model's next request;
                "later" gets a turn of its own.
            images: Images the user attached.
        """
        self._take(_Message(text, "user", tuple(images)), steer=priority == "next")

    async def send_note(self, text: str) -> None:
        """Send a message of calu's own; it starts a turn if none runs.

        Args:
            text: The text.
        """
        self._take(_Message(text, NOT_FROM_USER), steer=True)

    def interrupt(self) -> None:
        """End the running turn, if there is one."""
        self._interrupted = True
        if self._run is not None:
            self._run.cancel()

    def stop(self) -> None:
        """End the running turn and let `run` return."""
        self._stopped = True
        self.interrupt()
        self._wake.set()

    def set_model(self, model: str | Model) -> None:
        """Use another model from the next turn on.

        Args:
            model: A Pydantic AI model string or object.

        Raises:
            ModelChangeFailed: If Pydantic AI cannot build it, for example without its key.
        """
        try:
            infer_model(resolve_model(model))
        except Exception as exc:
            raise ModelChangeFailed(str(exc)) from exc
        self._model = model
