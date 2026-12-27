"""`Runner` over calu's own coding agent (`calu.harness.pydantic_ai.loop.CodingAgent`).

This module imports neither Pydantic AI nor the agent; making a `PydanticAiRunner` does.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, get_args

from calu.configbase import Effort
from calu.harness.adapters.pydantic_ai.config import PydanticAiConfig
from calu.harness.api.harness import Capabilities
from calu.harness.api.runner import (
    EventSink,
    Fork,
    PermissionModeChangeFailed,
    Priority,
    ToolGate,
    UsageReport,
)
from calu.harness.api.tools import ToolDefinition
from calu.protocol.messages import AgentInfo, ChatImage, ContextUsage

if TYPE_CHECKING:
    from pydantic_ai.models import Model

PYDANTIC_AI_CAPABILITIES = Capabilities(
    calls_carry_definitions=True,
    side_questions=True,
    context_usage=True,
    model_switch=True,
    efforts=get_args(Effort),
    subagents=True,
    fork_at_turn=True,
    images=True,
    thinking=True,
    slash_commands=("/goal",),
)
"""What a session on this harness can do; `own_sandbox` depends on the settings."""


class PydanticAiBase:
    """What a session of calu's own agent answers without asking the agent."""

    def __init__(self, config: PydanticAiConfig) -> None:
        """Remember the settings that the answers need.

        Args:
            config: The harness's settings.
        """
        self.agents: dict[str, AgentInfo] = {}
        self._sandbox = config.sandbox

    @property
    def capabilities(self) -> Capabilities:
        """What this session can do.

        Returns:
            `PYDANTIC_AI_CAPABILITIES`, and whether commands run in the sandbox.
        """
        return replace(PYDANTIC_AI_CAPABILITIES, own_sandbox=self._sandbox)

    @property
    def mode(self) -> None:
        """This harness has no approval modes.

        Returns:
            None.
        """
        return None

    @property
    def gate_budget_s(self) -> None:
        """Nothing limits how long the gate may take: the agent waits for it.

        Returns:
            None.
        """
        return None

    async def usage_report(self) -> UsageReport:
        """Say that there is no usage report.

        Returns:
            A report with only a `problem`.
        """
        return UsageReport(problem="The Pydantic AI harness has no usage report.")

    async def tool_definitions(self, name: str) -> dict[str, ToolDefinition]:
        """Tell nothing: a step of calu's own agent carries the definition (`Step.definition`).

        Args:
            name: Unused.

        Returns:
            {}.
        """
        _ = name
        return {}

    async def set_mode(self, mode: str) -> NoReturn:
        """Refuse a change of the approval mode.

        Args:
            mode: The mode.

        Raises:
            PermissionModeChangeFailed: Always.
        """
        raise PermissionModeChangeFailed(
            f"The Pydantic AI harness has no approval modes, so it cannot switch to {mode!r}."
        )


class PydanticAiRunner(PydanticAiBase):
    """One session of calu's own coding agent, in this process."""

    def __init__(
        self,
        workspace: Path,
        config: PydanticAiConfig,
        model: str | Model,
        *,
        system_append: str = "",
        hidden_env: frozenset[str] = frozenset(),
        storage_root: Path | None = None,
    ) -> None:
        """Prepare a session; `run` starts it.

        Args:
            workspace: The project directory.
            config: The harness's settings; `model` is used in place of the one in them.
            model: The model, by name or as an object of Pydantic AI.
            system_append: What calu adds to the system prompt.
            hidden_env: Names of variables the shell commands don't get.
            storage_root: Where conversations are kept; None uses the default directory.
        """
        from calu.harness.pydantic_ai.loop import CodingAgent, LoopSettings
        from calu.harness.pydantic_ai.storage import ConversationStore

        super().__init__(config)
        self._first_model = model
        self._agent = CodingAgent(
            workspace,
            LoopSettings(
                model=model,
                effort=config.effort,
                sandbox=config.sandbox,
                sandbox_network=config.sandbox_network,
                max_requests_per_turn=config.max_requests_per_turn,
                compact_at_tokens=config.compact_at_tokens,
                context_window=config.context_window,
                use_claude_settings=config.use_claude_settings,
            ),
            ConversationStore(storage_root),
            system_append=system_append,
            hidden_env=hidden_env,
        )
        self.agents = self._agent.agents

    @property
    def session_id(self) -> str | None:
        """The conversation's id.

        Returns:
            The id; None before the session has started.
        """
        return self._agent.session_id

    async def run(
        self,
        gate: ToolGate,
        sink: EventSink,
        resume_id: str | None = None,
        fork: Fork | None = None,
        session_id: str | None = None,
    ) -> None:
        """Run the session until `stop` (`CodingAgent.run`).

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
        await self._agent.run(gate, sink, resume_id, fork, session_id)

    async def wait_ready(self) -> None:
        """Return once the session takes messages and `session_id` is set."""
        await self._agent.ready.wait()

    async def send(self, text: str, priority: Priority, images: Sequence[ChatImage] = ()) -> None:
        """Send a message of the user.

        Args:
            text: The text.
            priority: "next" reaches the running turn, "later" gets a turn of its own.
            images: Images the user attached.
        """
        await self._agent.send(text, priority, images)

    async def send_note(self, text: str) -> None:
        """Send a message of calu's own; it starts a turn if none runs.

        Args:
            text: The text.
        """
        await self._agent.send_note(text)

    async def interrupt(self) -> None:
        """End the running turn; the session goes on."""
        self._agent.interrupt()

    async def stop(self) -> None:
        """End the session."""
        self._agent.stop()

    async def side_question(self, question: str, history: Sequence[tuple[str, str]] = ()) -> str:
        """Ask the model a question beside the work (`CodingAgent.side_question`).

        Args:
            question: The question.
            history: Earlier side questions with their answers, oldest first.

        Returns:
            The answer.

        Raises:
            SideQuestionFailed: If there was none.
        """
        return await self._agent.side_question(question, history)

    async def context_usage(self) -> ContextUsage | None:
        """Report how full the model's context window is.

        Returns:
            The tokens of the newest answer and of the request before it, as the provider
            counted them; None before the first answer.
        """
        measured = self._agent.context()
        if measured is None:
            return None
        tokens, window = measured
        return ContextUsage(
            tokens=tokens, max_tokens=window, percent=min(100.0, 100 * tokens / window)
        )

    async def set_model(self, model: str | None) -> None:
        """Use another model from the next turn on.

        Args:
            model: A Pydantic AI model string; None for the one the session started with.

        Raises:
            ModelChangeFailed: If the model cannot be used, for example without its key.
        """
        self._agent.set_model(model or self._first_model)
