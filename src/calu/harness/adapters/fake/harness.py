"""Scripted `FakeHarness` adapter for tests, `uitest/`, and front-end development."""

from collections.abc import Callable
from typing import Any

from calu.config import Config
from calu.harness.adapters.claude.vocabulary import CLAUDE_VOCABULARY
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.harness.api import (
    Capabilities,
    ConversationArchive,
    Installation,
    Runner,
    SessionSpec,
    ToolVocabulary,
)

FAKE_CAPABILITIES = Capabilities(
    side_questions=True,
    usage_report=True,
    context_usage=True,
    rate_limits=True,
    model_switch=True,
    models=("fable", "opus", "sonnet", "haiku"),
    efforts=("low", "medium", "high", "xhigh", "max"),
    modes=("default", "acceptEdits", "auto"),
    own_approval=True,
    subagents=True,
    background_subagents=True,
    fork_at_turn=True,
    images=True,
    partial_text=True,
    thinking=True,
    foreign_conversations=False,
    code_questions=False,
    run_as_user=True,
    own_sandbox=False,
    slash_commands=("/compact", "/clear", "/context", "/cost"),
)
"""Baseline capabilities reported by `FakeHarness`."""


class FakeHarness:
    """`Harness` adapter backed by a scripted runner builder."""

    name: str = "fake"
    agent_name: str = "Claude"
    product_name: str = "Fake"
    tools: ToolVocabulary = CLAUDE_VOCABULARY
    conversations: ConversationArchive | None = None
    installation: Installation | None = None
    open_question_engine: Any | None = None

    def __init__(
        self,
        factory: Callable[[SessionSpec], Runner],
        *,
        capabilities: Capabilities = FAKE_CAPABILITIES,
        tools: ToolVocabulary = CLAUDE_VOCABULARY,
    ) -> None:
        """Create a fake harness delegating `runner(spec)` to `factory`.

        Args:
            factory: Callable taking a `SessionSpec` and returning a `Runner`.
            capabilities: Capabilities reported by `capabilities(config)`.
            tools: Tool vocabulary used to decode calls; defaults to `CLAUDE_VOCABULARY`.
        """
        self._factory = factory
        self._capabilities = capabilities
        self.tools = tools

    @classmethod
    def from_script(cls, script: FakeScript) -> FakeHarness:
        """Create a fake harness whose runners each replay `script`.

        Args:
            script: Scripted turns for every started runner.

        Returns:
            A `FakeHarness` instance.
        """
        return cls(lambda spec: FakeRunner(script, spec.workspace))

    def capabilities(self, config: Config) -> Capabilities:
        """Return the fake harness's configured capabilities.

        Args:
            config: Session configuration (unused).

        Returns:
            Configured `Capabilities`.
        """
        _ = config
        return self._capabilities

    def runner(self, spec: SessionSpec) -> Runner:
        """Build a scripted runner for `spec`.

        Args:
            spec: Session launch parameters.

        Returns:
            Runner returned by the configured factory.
        """
        return self._factory(spec)

    def failure_hint(self, error: str, config: Config) -> str:
        """Return no extra guidance for scripted test runs.

        Args:
            error: Error text raised by the fake runner.
            config: Session configuration.

        Returns:
            Empty string.
        """
        _ = (error, config)
        return ""

    def login_hint(self, text: str, config: Config) -> str:
        """Return no login hint for scripted test runs.

        Args:
            text: Assistant or turn-result text.
            config: Session configuration.

        Returns:
            Empty string.
        """
        _ = (text, config)
        return ""
