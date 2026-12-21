"""Scripted `FakeHarness` adapter for tests, `uitest/`, and front-end development."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from calu.config import Config
from calu.harness.adapters.claude.config import CLAUDE_SETTINGS_BRIDGE
from calu.harness.adapters.claude.vocabulary import CLAUDE_VOCABULARY
from calu.harness.adapters.fake.runner import FAKE_CAPABILITIES as FAKE_CAPABILITIES
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.harness.api import (
    Capabilities,
    ConversationArchive,
    Installation,
    Runner,
    SessionSpec,
    SettingsBridge,
    ToolVocabulary,
)


class FakeHarness:
    """`Harness` adapter backed by a scripted runner builder."""

    name: str = "fake"
    agent_name: str = "Claude"
    product_name: str = "Fake"
    tools: ToolVocabulary = CLAUDE_VOCABULARY
    settings: SettingsBridge = CLAUDE_SETTINGS_BRIDGE
    conversations: ConversationArchive | None = None
    installation: Installation | None = None
    open_question_engine: Any | None = None

    def __init__(
        self,
        factory: Callable[[SessionSpec], Runner],
        *,
        capabilities: Capabilities = FAKE_CAPABILITIES,
        tools: ToolVocabulary = CLAUDE_VOCABULARY,
        product_name: str = "Fake",
    ) -> None:
        """Create a fake harness delegating `runner(spec)` to `factory`.

        Args:
            factory: Callable taking a `SessionSpec` and returning a `Runner`.
            capabilities: Capabilities reported by `capabilities(config)`.
            tools: Tool vocabulary used to decode calls; defaults to `CLAUDE_VOCABULARY`.
            product_name: Human-facing product name used in capability error messages.
        """
        self._factory = factory
        self._capabilities = capabilities
        self.tools = tools
        self.product_name = product_name

    @classmethod
    def from_script(
        cls,
        script: FakeScript,
        *,
        capabilities: Capabilities = FAKE_CAPABILITIES,
        product_name: str = "Fake",
    ) -> FakeHarness:
        """Create a fake harness whose runners each replay `script`.

        Args:
            script: Scripted turns for every started runner.
            capabilities: Capabilities reported by both the harness and each started runner.
            product_name: Human-facing product name.

        Returns:
            A `FakeHarness` instance.
        """
        return cls(
            lambda spec: FakeRunner(script, spec.workspace, capabilities=capabilities),
            capabilities=capabilities,
            product_name=product_name,
        )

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

    def start_warnings(
        self,
        config: Config,
        *,
        environ: Mapping[str, str] | None = None,
        workspace: Path | None = None,
        protection: Any = None,
    ) -> list[str]:
        """Return no harness-specific start-up warnings for scripted fake runs.

        Args:
            config: Session configuration.
            environ: Unused.
            workspace: Unused.
            protection: Unused.

        Returns:
            Empty list.
        """
        _ = (config, environ, workspace, protection)
        return []
