"""The turns of calu's own coding agent.

    send("next"), send_note ──► a turn runs?  yes ► into the turn, before the model's next request
                                              no  ► the queue
    send("later")           ──► the queue ──► one turn after another

A turn is one run of a Pydantic AI agent. What a turn did stays in the conversation however it
ends: after an interrupt, an error or the request limit, the model still knows what it read and
changed. Every turn is stored when it is over (`ConversationStore`). A conversation that fills
the model's context window is compacted, also within a turn (`calu.harness.pydantic_ai.compaction`).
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
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

import anyio
from pydantic_ai import Agent, AgentRun, BinaryContent, UsageLimits
from pydantic_ai.capabilities import Caching, Thinking
from pydantic_ai.exceptions import RunCancelled, UserError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolReturnPart,
    UserContent,
    repair_messages,
)
from pydantic_ai.models import Model, infer_model
from pydantic_ai.settings import ModelSettings

from calu.configbase import Effort
from calu.harness.api.runner import (
    NOT_FROM_USER,
    EventSink,
    Fork,
    ModelChangeFailed,
    Priority,
    SideQuestionFailed,
    ToolGate,
)
from calu.harness.pydantic_ai.claude_rules import ClaudeRules
from calu.harness.pydantic_ai.claude_settings import ClaudeSettings, read_claude_settings
from calu.harness.pydantic_ai.compaction import (
    ASSUMED_WINDOW,
    FULL_SHARE,
    compaction_at,
    context_tokens,
    turn_messages,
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

if TYPE_CHECKING:
    from calu.harness.pydantic_ai.mcp_servers import Server

log = logging.getLogger(__name__)

CACHED_FOR = "1h"
"""How long Anthropic and Bedrock keep the conversation in their cache; other providers get their
nearest shorter time or have none to choose. Keeping it for an hour makes a write cost 2 times
the normal input instead of 1.25, but a pause of 5 to 60 minutes no longer means writing the whole
conversation again. One such pause usually pays for the hour, and a conversation with a person
has several. An agent that works without pauses, such as a subagent, is cheaper with "5m"."""


def cache_keys(conversation: str) -> ModelSettings:
    """Name the conversation to the providers that find a cached prompt by a key.

    With one session on Mistral the key made no measurable difference. It is meant for several
    sessions at a time, whose requests a provider may otherwise send to different caches.

    Args:
        conversation: Its id.

    Returns:
        Settings for Mistral and OpenAI; the others pass over them.
    """
    keys = {"mistral_prompt_cache_key": conversation, "openai_prompt_cache_key": conversation}
    return cast(ModelSettings, keys)


COMPACTED = (
    "The conversation was compacted because it had grown long: a summary stands in for the older "
    "part, or old tool results were emptied. calu's record of the session keeps everything."
)
"""What the user is told after a compaction."""

SIDE_QUESTION_TIMEOUT_S = 120.0
"""How long a side question may take."""

SIDE_QUESTION = (
    "The user asks you something beside your work. Answer from this conversation, in this one "
    "reply. No tool will run, so do not call one. Neither the question nor your answer stays in "
    "the conversation, and your work goes on as if nobody had asked."
)
"""What stands before a side question."""


@dataclass(frozen=True)
class LoopSettings:
    """What the agent is started with."""

    model: str | Model
    effort: Effort | None = None
    sandbox: bool = True
    sandbox_network: bool = False
    max_requests_per_turn: int = 60
    compact_at_tokens: int = 600_000
    context_window: int | None = None
    use_claude_settings: bool = False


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
        self._history: list[ModelMessage] = []
        """What the next turn goes on from: the conversation, compacted where it was too long."""
        self._window = 0
        """The context window of the model of the newest turn; 0 before the first."""
        self._claude = ClaudeSettings(ClaudeRules(workspace))
        """What was taken over from Claude Code; nothing unless the settings ask for it."""
        self._servers: list[Server] = []

        self._queue: deque[_Message] = deque()
        self._wake = anyio.Event()
        self._stopped = False
        self._interrupted = False
        self._agent: Agent[None, str] | None = None
        """The Pydantic AI agent; None before `run`."""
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
        self._agent = agent = await anyio.to_thread.run_sync(self._build_agent, gate)
        over = anyio.Event()
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(self._deliver_events, sink)
            for server in self._servers:
                tasks.start_soon(server.hold, over)
            tasks.start_soon(self._report_claude_settings)
            self.ready.set()
            while not self._stopped:
                if self._queue:
                    await self._run_turn(agent, self._queue.popleft())
                else:
                    self._wake = anyio.Event()
                    await self._wake.wait()
            over.set()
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
        self._history = self._store.load(resume_id)
        return resume_id

    def _build_agent(self, gate: ToolGate) -> Agent[None, str]:
        """Build the Pydantic AI agent with its prompt and its tools.

        Side effects: starts bubblewrap once, to see whether it works here. Reads Claude Code's
        settings if the user wants them here, and prepares its MCP servers (`_servers`).

        Args:
            gate: Asked before every tool call.

        Returns:
            The agent, without a model: each turn names it.
        """
        given = self._settings
        network = given.sandbox_network
        problem = sandbox_problem(self._workspace, network=network) if given.sandbox else ""
        environ = clean_shell_env(self._hidden_env)
        if given.use_claude_settings:
            self._claude = read_claude_settings(self._workspace, environ)
        runtime = ToolRuntime(
            workspace=self._workspace,
            gate=gate,
            emit=self._emit,
            note=self.send_note,
            shell_env=environ,
            sandbox=given.sandbox,
            sandbox_problem=problem,
            network=network,
            rules=self._claude.rules,
        )
        if self._claude.servers:
            # Imported here because it takes half a second and few sessions need it.
            from calu.harness.pydantic_ai.mcp_servers import Server

            self._servers = [
                Server(name, spec, environ, runtime) for name, spec in self._claude.servers.items()
            ]
        capabilities: list[Any] = [Caching(CACHED_FOR)]
        if given.effort is not None:
            capabilities.append(Thinking(given.effort))
        agent = Agent(
            instructions=build_system_prompt(self._workspace, self._system_append),
            capabilities=capabilities,
            model_settings=cache_keys(self.session_id or ""),
        )
        register_tools(agent, runtime)
        return agent

    async def _report_claude_settings(self) -> None:
        """Tell the user what was taken over from Claude Code, and what was not and why."""
        if not self._settings.use_claude_settings:
            return
        rules = self._claude.rules
        await self._emit(
            Log(
                message=f"Taken over from Claude Code's settings: {len(rules.deny)} deny rules, "
                f"{len(rules.ask)} ask rules, {len(self._servers)} MCP servers."
            )
        )
        for note in self._claude.notes:
            await self._emit(Log(level="warning", message=note))
        for server in self._servers:
            await server.settled.wait()
            if server.problem:
                failed = f"The MCP server {server.name} is not available: {server.problem}"
                await self._emit(Log(level="warning", message=failed))
            else:
                await self._emit(
                    Log(message=f"MCP server {server.name}: connected, {server.count} tools")
                )

    async def _toolsets(self) -> list[Any]:
        """Wait until every MCP server is connected or has failed, or the turn is interrupted.

        Returns:
            The tools of those that are connected.
        """
        for server in self._servers:
            while not server.settled.is_set() and not self._interrupted:
                with anyio.move_on_after(0.1):
                    await server.settled.wait()
        return [server.tools for server in self._servers if server.tools is not None]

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
        start = compactions = 0
        subtype, result = "success", ""
        try:
            model = infer_model(resolve_model(self._model))
            async with agent.iter(
                message.content(),
                model=model,
                message_history=self._history,
                usage_limits=UsageLimits(request_limit=self._settings.max_requests_per_turn),
                capabilities=compaction_at(self._limit(model), by_itself=self._claude.compacts),
                toolsets=await self._toolsets(),
            ) as run:
                self._run = run
                start = len(run.all_messages()) - len(run.new_messages())
                if self._interrupted:
                    run.cancel()
                async for node in run:
                    await self._report_delivered(run)
                    if len(run.compactions) > compactions:
                        compactions = len(run.compactions)
                        await self._emit(Log(message=COMPACTED))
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
            self._history = repair_messages(run.all_messages())
            added = repair_messages(turn_messages(run, start))
            await self._keep(message, added, compacted=bool(run.compactions))
        await self._emit(
            TurnResult(
                session_id=self.session_id,
                is_error=subtype == "error",
                subtype=subtype,
                result=result,
                num_turns=1,
            )
        )

    def _limit(self, model: Model) -> int:
        """Decide how long the conversation may get, and note the size of the context window.

        The lowest of three numbers counts: calu's setting, `FULL_SHARE` of the window, and
        what Claude Code's settings say if they are used here.

        Args:
            model: The model of the coming turn.

        Returns:
            The number of tokens at which the conversation is compacted.
        """
        self._window = self._settings.context_window or model.context_window or ASSUMED_WINDOW
        theirs = min(self._claude.window or self._window, self._window)
        share = min(self._claude.share or FULL_SHARE, FULL_SHARE)
        return min(self._settings.compact_at_tokens, int(theirs * share))

    def context(self) -> tuple[int, int] | None:
        """Tell how full the context window is.

        Returns:
            The tokens in use, as the provider counted them for the newest answer, and the size
            of the window; None before this process has seen an answer.
        """
        messages = self._run.all_messages() if self._run is not None else self._history
        tokens = context_tokens(messages)
        return (tokens, self._window) if tokens and self._window else None

    async def _keep(
        self, message: _Message, messages: list[ModelMessage], *, compacted: bool
    ) -> None:
        """Add a turn to the conversation's file.

        A file that cannot be written does not stop the session; the user is told.

        Args:
            message: What started the turn.
            messages: What the turn added.
            compacted: Whether the conversation was compacted during the turn. Then the file
                also gets what the next turn goes on from.
        """
        store = partial(
            self._store.append_turn,
            self.session_id or "",
            prompt_uuid=message.uuid,
            source=message.source,
            user_text=message.text,
            messages=messages,
            compacted=self._history if compacted else None,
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

    async def side_question(self, question: str, history: Sequence[tuple[str, str]] = ()) -> str:
        """Answer a question of the user beside the work, also while a turn runs.

        This is one more request on the conversation as it stands, with the same prompt and the
        same tools, so that the provider reads it from its cache. No tool runs, and neither the
        question nor the answer becomes a part of the conversation.

        Args:
            question: The question.
            history: Earlier side questions with their answers, oldest first.

        Returns:
            The answer.

        Raises:
            SideQuestionFailed: If the session has not started, the request fails or takes
                longer than `SIDE_QUESTION_TIMEOUT_S`, or the model answers without text.
        """
        if self._agent is None:
            raise SideQuestionFailed("The session has not started yet.")
        earlier = "".join(f"Asked before: {q}\nYour answer: {a}\n\n" for q, a in history)
        messages = self._history if self._run is None else self._run.all_messages()
        if messages and isinstance(messages[-1], ModelResponse):
            # Every call needs a result, and Pydantic AI's own would say that it was interrupted.
            running = [
                ToolReturnPart(call.tool_name, "This call is still running.", call.tool_call_id)
                for call in messages[-1].tool_calls
            ]
            messages = [*messages, ModelRequest(parts=running)] if running else messages
        text = ""
        try:
            with anyio.fail_after(SIDE_QUESTION_TIMEOUT_S):
                async with self._agent.iter(
                    f"{SIDE_QUESTION}\n\n{earlier}{question}",
                    model=infer_model(resolve_model(self._model)),
                    message_history=messages,
                    toolsets=await self._toolsets(),
                ) as run:
                    async for node in run:
                        if Agent.is_call_tools_node(node):
                            # Leaving before this step runs is what keeps tools from running.
                            text = (node.model_response.text or "").strip()
                            break
        except TimeoutError as exc:
            raise SideQuestionFailed("The model did not answer in time.") from exc
        except Exception as exc:
            raise SideQuestionFailed(str(exc)) from exc
        if not text:
            raise SideQuestionFailed("The model gave no answer. It may have wanted to use a tool.")
        return text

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
