"""`PydanticAiRunner`: `Runner` adapter wrapping `calu.harness.pydantic_ai.loop.CodingAgent`.

Imports `CodingAgent` (and transitively `pydantic_ai`) lazily when `run()` executes so
importing this module never pays Pydantic AI's import cost.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from calu.harness.adapters.pydantic_ai.config import PydanticAiConfig
from calu.harness.api.harness import Capabilities
from calu.harness.api.runner import (
    EventSink,
    Fork,
    ModelChangeFailed,
    PermissionModeChangeFailed,
    Priority,
    SideQuestionFailed,
    ToolGate,
    UsageReport,
)
from calu.protocol.messages import AgentInfo, ChatImage, ContextUsage

if TYPE_CHECKING:
    from calu.harness.pydantic_ai.loop import CodingAgent

PYDANTIC_AI_CAPABILITIES = Capabilities(
    side_questions=False,
    usage_report=False,
    context_usage=False,
    rate_limits=False,
    model_switch=True,
    models=(),
    efforts=(),
    modes=(),
    refused_modes={},
    own_approval=False,
    subagents=False,
    background_subagents=False,
    fork_at_turn=True,
    images=True,
    partial_text=False,
    thinking=True,
    foreign_conversations=False,
    code_questions=False,
    run_as_user=False,
    own_sandbox=True,
    slash_commands=(),
)
"""Baseline capabilities of calu's Pydantic AI coding harness (v1)."""


class PydanticAiRunner:
    """`Runner` implementation driving `calu.harness.pydantic_ai.loop.CodingAgent`."""

    def __init__(
        self,
        workspace: Path,
        config: PydanticAiConfig,
        *,
        effective_model: str,
        system_append: str = "",
        hidden_env: frozenset[str] = frozenset(),
        storage_root: Path | None = None,
        model_override: Any = None,
    ) -> None:
        """Create a runner for one Pydantic AI coding session.

        Args:
            workspace: Project workspace directory.
            config: Pydantic AI harness settings.
            effective_model: Resolved Pydantic AI model string (never blank unless
                `model_override` is provided).
            system_append: Extra instructions appended by calu (e.g. ARC briefing, check mode).
            hidden_env: Environment variable names stripped from `shell` commands.
            storage_root: Optional conversation store directory override (primarily for tests).
            model_override: Optional `pydantic_ai.models.Model` object (e.g. `FunctionModel` /
                `TestModel`) used instead of `effective_model`.
        """
        self.workspace = workspace
        self.config = config
        self._effective_model = effective_model
        self._system_append = system_append
        self._hidden_env = hidden_env
        self._storage_root = storage_root
        self._model_override = model_override

        self.session_id: str | None = None
        self.agents: dict[str, AgentInfo] = {}
        self._agent: CodingAgent | None = None

    @property
    def capabilities(self) -> Capabilities:
        """Capabilities of this runner, reflecting `config.sandbox`.

        Returns:
            `Capabilities` instance for this session.
        """
        return Capabilities(
            **{
                **PYDANTIC_AI_CAPABILITIES.__dict__,
                "own_sandbox": bool(self.config.sandbox),
            }
        )

    @property
    def mode(self) -> str | None:
        """Approval mode, always None (calu's Pydantic AI harness has no separate approval mode).

        Returns:
            None.
        """
        return None

    @property
    def gate_budget_s(self) -> float | None:
        """Pre-tool hook timeout budget, always None (in-process `ToolGate` calls have no timeout).

        Returns:
            None.
        """
        return None

    def _ensure_agent(self) -> CodingAgent:
        """Lazily construct and return the underlying `CodingAgent`.

        Returns:
            `CodingAgent` instance.
        """
        if self._agent is None:
            from calu.harness.pydantic_ai.loop import CodingAgent, LoopSettings
            from calu.harness.pydantic_ai.storage import ConversationStore, default_storage_root

            root = self._storage_root if self._storage_root is not None else default_storage_root()
            model_arg: Any = (
                self._model_override if self._model_override is not None else self._effective_model
            )
            settings = LoopSettings(
                model=model_arg,
                effort=self.config.effort,
                report_verbosity=self.config.report_verbosity,
                sandbox=self.config.sandbox,
                sandbox_fail_if_unavailable=self.config.sandbox_fail_if_unavailable,
                sandbox_network=self.config.sandbox_network,
                max_requests_per_turn=self.config.max_requests_per_turn,
                compact_after_messages=self.config.compact_after_messages,
                pass_env=tuple(self.config.pass_env),
            )
            self._agent = CodingAgent(
                self.workspace,
                settings,
                system_append=self._system_append,
                hidden_env=self._hidden_env,
                store=ConversationStore(root),
            )
        return self._agent

    async def run(
        self,
        gate: ToolGate,
        sink: EventSink,
        resume_id: str | None = None,
        fork: Fork | None = None,
        session_id: str | None = None,
    ) -> None:
        """Run the coding agent event loop until `stop()` is called.

        Args:
            gate: `ToolGate` asked before every tool call.
            sink: `EventSink` receiving normalized session events.
            resume_id: Optional conversation UUID to resume.
            fork: Optional fork point (requires `resume_id`).
            session_id: Optional requested UUID for a new or forked conversation.

        Raises:
            StartRefused: If required sandbox protection is unavailable.
            ForkRefused: If `fork` references a missing conversation or invalid turn.
        """
        agent = self._ensure_agent()
        try:
            await agent.run(
                gate,
                sink,
                resume_id=resume_id,
                fork=fork,
                session_id=session_id,
            )
        finally:
            self.session_id = agent.session_id

    async def wait_ready(self) -> None:
        """Wait until the coding agent is accepting `send()` calls and `session_id` is set."""
        agent = self._ensure_agent()
        await agent.wait_ready()
        self.session_id = agent.session_id

    async def send(self, text: str, priority: Priority, images: Sequence[ChatImage] = ()) -> None:
        """Queue a human user message for the coding agent.

        Args:
            text: Message text.
            priority: `"next"` (front of queue) or `"later"` (back of queue).
            images: Optional attached images.
        """
        await self._ensure_agent().send(text, priority, images)

    async def send_note(self, text: str) -> None:
        """Queue an automatic calu/ARC note, starting a turn when idle.

        Args:
            text: Automatic note text.
        """
        await self._ensure_agent().send_note(text)

    async def interrupt(self) -> None:
        """Cancel the active turn while keeping the session alive."""
        if self._agent is not None:
            await self._agent.interrupt()

    async def stop(self) -> None:
        """Stop the coding agent cleanly."""
        if self._agent is not None:
            await self._agent.stop()

    async def side_question(
        self, question: str, history: Sequence[tuple[str, str]] = ()
    ) -> NoReturn:
        """Refuse side questions (unsupported in v1 of the Pydantic AI harness).

        Args:
            question: Ignored question text.
            history: Ignored prior Q&A history.

        Raises:
            SideQuestionFailed: Always.
        """
        _ = (question, history)
        raise SideQuestionFailed("Pydantic AI harness does not support side questions.")

    async def context_usage(self) -> ContextUsage | None:
        """Return None (context-window reporting is unsupported in v1).

        Returns:
            None.
        """
        return None

    async def usage_report(self) -> UsageReport:
        """Return an empty usage report noting that usage reporting is unsupported in v1.

        Returns:
            `UsageReport` with explanatory `problem`.
        """
        return UsageReport(problem="Usage reporting is not available for the Pydantic AI harness.")

    async def set_model(self, model: str | None) -> None:
        """Switch the active model string for subsequent turns.

        Args:
            model: New Pydantic AI model string, or None to revert to the startup default.

        Raises:
            ModelChangeFailed: If no session is running or no non-empty model string is available.
        """
        if self._agent is None:
            raise ModelChangeFailed("Pydantic AI session is not running.")
        target = self._effective_model if model is None else model.strip()
        if not target:
            raise ModelChangeFailed("Model string may not be empty.")
        await self._agent.set_model(target)

    async def set_mode(self, mode: str) -> NoReturn:
        """Refuse permission-mode changes (the Pydantic AI harness has no separate modes).

        Args:
            mode: Requested mode name.

        Raises:
            PermissionModeChangeFailed: Always.
        """
        raise PermissionModeChangeFailed(
            f"Pydantic AI harness has no execution mode {mode!r}; every tool call is gated by calu."
        )
