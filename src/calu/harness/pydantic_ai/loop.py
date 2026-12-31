"""The turns of calu's own coding agent.

    send("next"), send_note ──► a turn runs?  yes ► into the turn, before the model's next request
                                              no  ► the queue
    send("later")           ──► the queue ──► one turn after another
    an open goal            ──► a check after each turn ──► not met: a note into the queue

A turn is one run of a Pydantic AI agent. What a turn did stays in the conversation however it
ends: after an interrupt, an error or the request limit, the model still knows what it read and
changed. Every turn is stored when it is over (`ConversationStore`). A conversation that fills
the model's context window is compacted, also within a turn (`calu.harness.pydantic_ai.compaction`).
The rules of goals are in `calu.harness.pydantic_ai.goals`.
"""

from __future__ import annotations

import base64
import logging
import math
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

import anyio
from pydantic_ai import Agent, AgentRun, BinaryContent, UsageLimits
from pydantic_ai.capabilities import Caching, Thinking
from pydantic_ai.exceptions import RunCancelled, UsageLimitExceeded, UserError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ThinkingPart,
    ToolCallPart,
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
    side_prompt,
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
from calu.harness.pydantic_ai.goals import ENDS, MAX_CONDITION_CHARS, Goal, goal_command
from calu.harness.pydantic_ai.prompts import build_system_prompt
from calu.harness.pydantic_ai.sandbox import clean_shell_env, sandbox_problem
from calu.harness.pydantic_ai.storage import ConversationStore
from calu.harness.pydantic_ai.tools import Caller, Outcome, ToolRuntime, register_tools
from calu.models import resolve_model
from calu.protocol.messages import (
    AgentInfo,
    AgentsUpdate,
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
has several."""

SUBAGENT_CACHED_FOR = "5m"
"""The same for a subagent, which works without pauses. What it shares with the main agent, the
tools and the system prompt, it reads from the main agent's cache."""

PARALLEL_SUBAGENTS = 8
"""How many subagents work at the same time; the next one waits. Each has a request to the model's
provider open nearly all the time."""

SUBAGENT_TASK = (
    "You are a subagent. Another agent works on something larger and gives you the task below. "
    "Do this task only. You do not see that agent's conversation, and it sees nothing of your "
    "work but your last message: that is your report. Say in it what you did and found, with the "
    "files and lines, and what is left open.\n\n# Your task\n\n"
)
"""What stands before the task of a subagent."""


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
"""What the user is told after a compaction, in the chat: every client shows it there."""


def without_foreign_thinking(messages: list[ModelMessage], model: Model) -> list[ModelMessage]:
    """Leave out what models of other providers thought, so that the conversation can go on.

    Only its own provider can take a model's thinking back. Pydantic AI hands the thinking of
    another provider to a model as text, and Anthropic refused such a conversation as an attempt
    to copy a model's reasoning. What the models said and did stays.

    Args:
        messages: The conversation.
        model: The model that reads it next.

    Returns:
        The conversation; an answer that was nothing but such thinking is left out.
    """
    kept: list[ModelMessage] = []
    for message in messages:
        if isinstance(message, ModelResponse) and message.provider_name not in (None, model.system):
            parts = [part for part in message.parts if not isinstance(part, ThinkingPart)]
            if not parts:
                continue
            message = replace(message, parts=parts)
        kept.append(message)
    return kept


SIDE_QUESTION_TIMEOUT_S = 120.0
"""How long a side question may take."""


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
    prompt: str = ""
    """What the model reads instead of `text`; "" if it reads `text`."""

    def content(self) -> list[UserContent]:
        """Give the message as Pydantic AI takes it.

        Returns:
            The text and the images.
        """
        return [
            self.prompt or self.text,
            *(
                BinaryContent(base64.b64decode(i.data), media_type=i.media_type)
                for i in self.images
            ),
        ]


@dataclass
class _Stored:
    """What the conversation's file has of the running turn."""

    message: _Message
    """What started the turn."""
    start: int
    """How many messages the history had before it."""
    count: int = 0
    """How many of the turn's messages the file has in their last form."""


@dataclass(frozen=True)
class _TurnEnd:
    """How a turn ended."""

    subtype: Literal["success", "interrupted", "error"]
    result: str
    acted: bool
    """Whether the agent called a tool."""
    at_limit: bool
    """Whether it ended because it had made `max_requests_per_turn` requests."""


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
        """The context window of the model of the newest turn or subagent; 0 before the first."""
        self._claude = ClaudeSettings(ClaudeRules(workspace))
        """What was taken over from Claude Code; nothing unless the settings ask for it."""
        self._servers: list[Server] = []

        self._queue: deque[_Message] = deque()
        self._wake = anyio.Event()
        self._stopped = False
        self._interrupted = False
        self._agent: Agent[Caller, str] | None = None
        """The Pydantic AI agent; None before `run`."""
        self._run: AgentRun[Caller, str] | None = None
        """The running turn."""
        self._steering: dict[str, _Message] = {}
        """What the running turn was given and has not taken in, by Pydantic AI's id."""
        self._held_notes: list[_Message] = []
        """Notes of calu's that an interrupted turn did not take in; the next turn gets them."""
        self._goal: Goal | None = None
        self._check: anyio.CancelScope | None = None
        """The running check whether the goal is met."""
        self.agents: dict[str, AgentInfo] = {}
        """The subagents of this run of the session, by the id of the call that started each."""
        self._subagents = anyio.CapacityLimiter(PARALLEL_SUBAGENTS)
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

        Side effects: creates or copies the conversation's file, adds to it at every step, after
        every turn and when the goal changes, sends requests to the model's provider, and does
        what the approved tool calls do.
        With the sandbox on, starts bubblewrap once as a test. With `use_claude_settings`, reads
        Claude Code's settings, and starts or connects to its MCP servers until the end of the
        session; they run outside the sandbox, and the gate is not asked about their start.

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
            if self._goal is not None:
                tasks.start_soon(self._pause_goal, self._goal, "the session was started again")
            self.ready.set()
            while not self._stopped:
                if self._queue:
                    await self._take_up(agent, self._queue.popleft())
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
        condition = self._store.goal(resume_id)
        self._goal = Goal(condition) if condition else None
        return resume_id

    def _build_agent(self, gate: ToolGate) -> Agent[Caller, str]:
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
            subagent=self.run_subagent,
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
        agent: Agent[Caller, str] = Agent(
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

    async def _take_up(self, agent: Agent[Caller, str], message: _Message) -> None:
        """Carry out one message: a turn and, while there is a goal, the check after it.

        The turn's end is reported after the check, so that the session does not look idle in
        between. A `/goal` command that sets no goal is answered without the model.

        Args:
            agent: The agent.
            message: The message.
        """
        given = goal_command(message.text) if message.source == "user" else None
        if given is not None and (not given or given in ENDS or len(given) > MAX_CONDITION_CHARS):
            await self._answer_goal_command(message, given)
            return
        if given:
            self._goal = Goal(given)
            message = replace(message, prompt=self._goal.start())
        end = await self._run_turn(agent, message)
        if given:
            # After the turn's line, so that a fork before this turn doesn't have the goal.
            await self._save_goal()
        if self._goal is not None:
            await self._check_goal(self._goal, end)
        await self._report_end(end)

    async def _answer_goal_command(self, message: _Message, given: str) -> None:
        """Say how the goal stands, end it, or refuse a condition that is too long.

        To the session this is a turn.

        Args:
            message: The command.
            given: What followed `/goal`: nothing, a word of `ENDS`, or a condition that is too
                long.
        """
        text = self._goal.status() if self._goal else "There is no goal. `/goal <text>` sets one."
        if given in ENDS:
            text = "The goal is cleared." if self._goal else "There is no goal."
            self._goal = None
        elif given:
            text = f"A goal may have {MAX_CONDITION_CHARS} characters; this one has {len(given)}."
        await self._report_input(message)
        await self._say(text)
        await self._keep(message, [], compacted=False)
        if given in ENDS:
            await self._save_goal()
        await self._report_end(_TurnEnd("success", text, acted=False, at_limit=False))

    async def _check_goal(self, goal: Goal, end: _TurnEnd) -> None:
        """Let the model judge after a turn whether the goal is met, and go on if it is not.

        Nothing is checked while the goal is paused or another message waits. An interrupt since
        the turn began pauses the goal, also one that came after the turn's last request.

        Args:
            goal: The goal.
            end: How the turn ended.
        """
        goal.had_turn(acted=end.acted)
        if goal.paused or self._stopped:
            return
        if self._interrupted or end.subtype == "interrupted":
            await self._pause_goal(goal, "you interrupted the work")
            return
        if end.subtype == "error" and not end.at_limit:
            await self._pause_goal(goal, "the turn failed")
            return
        if self._queue:
            return
        if end.at_limit:
            goal.reason = "The last turn was cut off after its largest number of requests."
        else:
            answer = ""
            try:
                with anyio.CancelScope() as self._check:
                    answer = await self._ask(goal.question())
            except SideQuestionFailed as exc:
                await self._pause_goal(goal, f"the check whether it is met failed: {exc}")
                return
            finally:
                self._check = None
            if not answer:
                await self._pause_goal(goal, "you interrupted the check whether it is met")
                return
            verdict = goal.judge(answer)
            if verdict == "waiting":
                await self._pause_goal(goal, f"the work waits for you: {goal.reason}")
                return
            if verdict != "not met":
                self._goal = None
                await self._save_goal()
                how = "is met" if verdict == "met" else "is given up, because it can't be met"
                await self._say(f"**The goal {how}.** {goal.reason}")
                return
        if why := goal.stuck():
            await self._pause_goal(goal, why)
        elif not self._queue:
            self._queue.append(_Message(goal.note(), NOT_FROM_USER))

    async def _pause_goal(self, goal: Goal, why: str) -> None:
        """Leave the goal until the user's next message, and say so.

        Args:
            goal: The goal.
            why: The reason, as the end of a sentence with "because".
        """
        goal.paused = True
        await self._say(
            f"**The goal is paused**, because {why.rstrip('.')}. It goes on with your next "
            f"message, and `/goal clear` ends it. The goal: {goal.condition}"
        )

    async def _run_turn(self, agent: Agent[Caller, str], message: _Message) -> _TurnEnd:
        """Run one turn, and store what it added to the conversation.

        Args:
            agent: The agent.
            message: What starts the turn.

        Returns:
            How it ended, which is not reported yet.
        """
        self._interrupted = False
        await self._report_input(message)
        run: AgentRun[Caller, str] | None = None
        start = 0
        end = _TurnEnd("success", "", acted=False, at_limit=False)
        try:
            model = infer_model(resolve_model(self._model))
            self._history = without_foreign_thinking(self._history, model)
            async with agent.iter(
                message.content(),
                model=model,
                message_history=self._history,
                usage_limits=UsageLimits(request_limit=self._settings.max_requests_per_turn),
                capabilities=compaction_at(self._limit(model), by_itself=self._claude.compacts),
                toolsets=await self._toolsets(),
            ) as run:
                self._run = run
                for note in self._held_notes:
                    self._take(note, steer=True)
                self._held_notes.clear()
                start = len(run.all_messages()) - len(run.new_messages())
                if self._interrupted:
                    run.cancel()
                await self._follow(run, stored=_Stored(message, start))
            end = replace(end, result=run.result.output if run.result else "")
        except RunCancelled:
            end = replace(end, subtype="interrupted")
        except Exception as exc:
            limit = isinstance(exc, UsageLimitExceeded)
            end = replace(end, subtype="error", result=str(exc), at_limit=limit)
        finally:
            self._run = None
        if run is not None:
            # The request that was cut off may have taken messages in.
            await self._report_delivered(run)
        # What the turn did not take in any more opens the next one. After an interrupt only the
        # user's messages do: a note of calu's must not set the agent to work again.
        left = list(self._steering.values())
        self._steering.clear()
        self._queue.extendleft(reversed(left))
        if end.subtype == "interrupted":
            waiting = list(self._queue)
            self._held_notes += [one for one in waiting if one.source == NOT_FROM_USER]
            self._queue = deque(one for one in waiting if one.source != NOT_FROM_USER)
        if run is not None:
            self._history = repair_messages(run.all_messages())
            added = repair_messages(turn_messages(run, start))
            acted = any(isinstance(part, ToolCallPart) for one in added for part in one.parts)
            end = replace(end, acted=acted)
            await self._keep(message, added, compacted=bool(run.compactions))
        return end

    async def _follow(
        self,
        run: AgentRun[Caller, str],
        agent_id: Caller = None,
        stored: _Stored | None = None,
    ) -> None:
        """Carry a run out to its end, and report what happens in it.

        Args:
            run: The run, just begun.
            agent_id: The subagent whose run it is; None for the main agent.
            stored: For a turn of the main agent: what its file has of it. Each step is added
                to the file before it is carried out. None stores nothing.
        """
        compactions = 0
        async for node in run:
            if agent_id is None:
                await self._report_delivered(run)
            if len(run.compactions) > compactions:
                compactions = len(run.compactions)
                await self._say(f"*{COMPACTED}*", agent_id)
            if stored is not None:
                coming: list[ModelMessage] = (
                    [node.request] if Agent.is_model_request_node(node) else []
                )
                await self._keep_part(run, stored, coming)
            if Agent.is_call_tools_node(node):
                await self._report_response(node.model_response, agent_id)

    async def run_subagent(self, call_id: str, description: str, task: str) -> Outcome:
        """Let a copy of the agent carry out a task in a conversation of its own.

        It has the tools, the prompt and the limits of the main agent, and the model that is set
        when it starts: after `set_model` that can be another one than the running turn's. Its
        conversation is not stored; its calls are in calu's record. An interrupt of the turn
        ends it.

        Side effects: lists the subagent and its end in `agents` and reports both; does what its
        approved calls do. Waits first while `PARALLEL_SUBAGENTS` others work.

        Args:
            call_id: The call that starts it, which is its id.
            description: What it does, in a few words.
            task: Its task.

        Returns:
            Whether it came to an end, and its last message or why it has none.
        """
        assert self._agent is not None
        async with self._subagents:
            info = AgentInfo(agent_id=call_id, description=description, task=task)
            await self._list_subagent(info)
            status: Literal["completed", "failed", "stopped"] = "stopped"
            try:
                model = infer_model(resolve_model(self._model))
                async with self._agent.iter(
                    SUBAGENT_TASK + task,
                    deps=call_id,
                    model=model,
                    usage_limits=UsageLimits(request_limit=self._settings.max_requests_per_turn),
                    capabilities=[
                        Caching(SUBAGENT_CACHED_FOR),
                        *compaction_at(self._limit(model), by_itself=self._claude.compacts),
                    ],
                    toolsets=await self._toolsets(),
                ) as run:
                    await self._follow(run, call_id)
                status = "completed"
                return True, run.result.output if run.result else ""
            except Exception as exc:
                status = "failed"
                return False, f"The subagent failed before it could report: {exc}"
            finally:
                with anyio.CancelScope(shield=True):
                    await self._list_subagent(info.model_copy(update={"status": status}))

    async def _list_subagent(self, info: AgentInfo) -> None:
        """Note what a subagent does now, and report the list.

        Args:
            info: The subagent.
        """
        self.agents[info.agent_id] = info
        await self._emit(AgentsUpdate(agents=list(self.agents.values())))

    def _limit(self, model: Model) -> int:
        """Decide how long the conversation may get, and note the size of the context window.

        The lowest of three numbers counts: calu's setting, `FULL_SHARE` of the window, and
        what Claude Code's settings say if they are used here.

        Args:
            model: The model of the coming turn or subagent.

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
            of the window; None before this process has begun a turn, or while no answer in the
            conversation has a count.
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
        await self._write(store, "This turn could not be stored and will be missing after a resume")

    async def _keep_part(
        self, run: AgentRun[Caller, str], stored: _Stored, coming: list[ModelMessage]
    ) -> None:
        """Add what a running turn has gained to the file, so that a crash does not lose it.

        A failure is only logged: `_keep` writes the whole turn at its end, and tells the user
        if that fails too.

        Args:
            run: The turn.
            stored: What the file has of it; brought up to date by this.
            coming: The request that is about to be sent, with the results of the last calls.
                It is written again once it is part of the run, because a message of the user
                can still be added to it.
        """
        have = turn_messages(run, stored.start)
        fresh = [*have[stored.count :], *coming]
        if not fresh:
            return
        write = partial(
            self._store.append_part,
            self.session_id or "",
            prompt_uuid=stored.message.uuid,
            source=stored.message.source,
            user_text=stored.message.text,
            start=stored.count,
            messages=fresh,
        )
        try:
            await anyio.to_thread.run_sync(write)
            stored.count = len(have)
        except OSError:
            log.exception("a step of the running turn could not be written")

    async def _save_goal(self) -> None:
        """Record in the conversation's file which goal there is now."""
        condition = self._goal.condition if self._goal else ""
        store = partial(self._store.append_goal, self.session_id or "", condition)
        await self._write(store, "The goal could not be stored, so a resume will not know it")

    async def _write(self, store: Callable[[], None], lost: str) -> None:
        """Write to the conversation's file, and tell the user if that fails.

        Args:
            store: Writes.
            lost: What a failure means, for the user.
        """
        try:
            await anyio.to_thread.run_sync(store)
        except OSError as exc:
            log.exception("the conversation's file could not be written")
            await self._emit(Log(level="error", message=f"{lost}: {exc}"))

    # ------------------------------------------------------------------ Events

    async def _emit(self, event: Event) -> None:
        """Hand an event to the sink and wait until it has taken it.

        An interrupt cancels the waiting and not the sink, which may be writing to the
        database.

        Args:
            event: The event.
        """
        taken = anyio.Event()
        try:
            self._events_in.send_nowait((event, taken))
        except anyio.ClosedResourceError, anyio.BrokenResourceError:
            return  # the session is over, and nobody takes events any more
        await taken.wait()

    async def _deliver_events(self, sink: EventSink) -> None:
        """Give the sink one event after another; what it raises is logged.

        Args:
            sink: Gets the events.
        """
        try:
            async for event, taken in self._events:
                try:
                    await sink(event)
                except Exception:
                    log.exception("the event sink failed on %s", event.method)
                finally:
                    taken.set()
        finally:
            # Cancelled with the session. A tool call that is being cancelled too still reports
            # its result, shielded, and must not wait for a sink that is gone.
            with self._events:
                while self._events.statistics().current_buffer_used:
                    self._events.receive_nowait()[1].set()

    async def _report_input(self, message: _Message) -> None:
        """Report that the agent has taken a message in; one of the user's continues the goal.

        Args:
            message: The message.
        """
        by_user = message.source == "user" and goal_command(message.text) is None
        if by_user and self._goal is not None:
            self._goal.user_wrote()
        await self._emit(
            UserInput(
                text=message.text,
                source=message.source,
                images=list(message.images),
                uuid=message.uuid,
            )
        )

    async def _report_delivered(self, run: AgentRun[Caller, str]) -> None:
        """Report the messages that the running turn has taken in since the last step.

        Args:
            run: The turn.
        """
        waiting = {pending.enqueue_id for pending in run.pending_messages}
        for key in [key for key in self._steering if key not in waiting]:
            await self._report_input(self._steering.pop(key))

    async def _report_end(self, end: _TurnEnd) -> None:
        """Report that a turn is over, and why if it failed: a client shows only that it did.

        Args:
            end: How it ended.
        """
        if end.subtype == "error":
            await self._emit(Log(level="error", message=f"The turn failed: {end.result}"))
        await self._emit(
            TurnResult(
                session_id=self.session_id or "",
                is_error=end.subtype == "error",
                subtype=end.subtype,
                result=end.result,
                num_turns=1,
            )
        )

    async def _say(self, text: str, agent_id: Caller = None) -> None:
        """Show a text in the chat.

        Args:
            text: The text; the model's, or one it did not write as its answer.
            agent_id: The subagent in whose chat it belongs; None for the main agent.
        """
        await self._emit(AssistantText(text=text, uuid=str(uuid.uuid4()), agent_id=agent_id))

    async def _report_response(self, response: ModelResponse, agent_id: Caller = None) -> None:
        """Report what the model wrote and thought, before its tool calls run.

        Args:
            response: The model's answer to one request.
            agent_id: The subagent that wrote it; None for the main agent.
        """
        for part in response.parts:
            if isinstance(part, TextPart) and part.content:
                await self._say(part.content, agent_id)
            elif isinstance(part, ThinkingPart) and part.content:
                await self._emit(AssistantThinking(text=part.content, agent_id=agent_id))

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
                "later" gets a turn of its own, as every `/goal` command does.
            images: Images the user attached.
        """
        steer = priority == "next" and goal_command(text) is None
        self._take(_Message(text, "user", tuple(images)), steer=steer)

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
        return await self._ask(side_prompt(question, history))

    async def _ask(self, prompt: str) -> str:
        """Put a question to the model at the end of the conversation, and leave no trace of it.

        Args:
            prompt: What the model reads.

        Returns:
            The answer.

        Raises:
            SideQuestionFailed: As for `side_question`.
        """
        if self._agent is None:
            raise SideQuestionFailed("The session has not started yet.")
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
            model = infer_model(resolve_model(self._model))
            with anyio.fail_after(SIDE_QUESTION_TIMEOUT_S):
                async with self._agent.iter(
                    prompt,
                    model=model,
                    message_history=without_foreign_thinking(messages, model),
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
        """End the running turn or the check of the goal after it, if there is one.

        Between the two it keeps the check from starting, and the goal is paused.
        """
        self._interrupted = True
        if self._run is not None:
            self._run.cancel()
        if self._check is not None:
            self._check.cancel()

    def stop(self) -> None:
        """End the running turn and let `run` return."""
        self._stopped = True
        self.interrupt()
        self._wake.set()

    def set_model(self, model: str | Model) -> None:
        """Use another model from now on; only the running turn and running subagents keep theirs.

        Side questions, checks of the goal and subagents that start later in the running turn
        use the new one already.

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
