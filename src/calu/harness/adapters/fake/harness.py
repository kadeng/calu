"""Scripted `FakeHarness` adapter for tests, `uitest/`, and front-end development."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from calu.config import Config
from calu.harness.adapters.claude.config import CLAUDE_SETTINGS_BRIDGE
from calu.harness.adapters.claude.harness import CLAUDE_TERMS
from calu.harness.adapters.claude.vocabulary import CLAUDE_VOCABULARY
from calu.harness.adapters.fake.runner import FAKE_CAPABILITIES as FAKE_CAPABILITIES
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.harness.api import (
    BriefingTerms,
    Capabilities,
    ConversationArchive,
    Installation,
    Runner,
    SessionSpec,
    SettingsBridge,
    ToolVocabulary,
)


class FakeHarness:
    """Claude Code played by a scripted runner.

    Its scripts use Claude Code's tools, so it carries Claude Code's name as well: the steps
    of a session, its stored row and its settings are read as Claude Code's.
    """

    name: str = "claude"
    agent_name: str = "Claude"
    product_name: str = "Fake"
    terms: BriefingTerms = CLAUDE_TERMS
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
        product_name: str = "Fake",
    ) -> None:
        """Create a fake harness delegating `runner(spec)` to `factory`.

        Args:
            factory: Callable taking a `SessionSpec` and returning a `Runner`.
            capabilities: Capabilities reported by `capabilities(config)`.
            product_name: Human-facing product name used in capability error messages.
        """
        self._factory = factory
        self._capabilities = capabilities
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

    def missing(self, config: Config, environ: Mapping[str, str] | None = None) -> list[str]:
        """Return nothing: a scripted run needs no program and no login.

        Args:
            config: Unused.
            environ: Unused.

        Returns:
            Empty list.
        """
        _ = (config, environ)
        return []

    def unread_instructions(self, workspace: Path, config: Config) -> str:
        """Check the instruction files as Claude Code's adapter does, whose name this one has.

        Args:
            workspace: The project directory.
            config: Session configuration.

        Returns:
            As `calu.harness.adapters.claude.preflight.unread_instructions`.
        """
        from calu.harness.adapters.claude.preflight import unread_instructions

        return unread_instructions(config, workspace)

    def start_warnings(
        self,
        config: Config,
        *,
        environ: Mapping[str, str] | None = None,
        workspace: Path | None = None,
    ) -> list[str]:
        """Return no harness-specific start-up warnings for scripted fake runs.

        Args:
            config: Unused.
            environ: Unused.
            workspace: Unused.

        Returns:
            Empty list.
        """
        _ = (config, environ, workspace)
        return []
