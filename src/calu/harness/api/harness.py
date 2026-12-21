"""`Harness` protocol, `SessionSpec`, `Capabilities`, and `Finding`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from calu.checkers.policy import Route
    from calu.config import Config
    from calu.configbase import NetworkPolicy
    from calu.harness.api.conversations import ConversationArchive
    from calu.harness.api.runner import Runner
    from calu.harness.api.tools import ToolVocabulary
    from calu.launch import RunAs


class _UnsetType:
    """Sentinel type distinguishing omitted keyword arguments from explicit `None`."""


UNSET: Any = _UnsetType()
"""Sentinel value for optional keyword parameters in `SettingsBridge.with_agent`."""


@dataclass(frozen=True)
class AgentSettings:
    """Harness-neutral view of a session's agent settings read by calu core."""

    model: str | None = None
    effort: str | None = None
    report_verbosity: str = "default"
    permission_mode: str | None = None
    require_auto_mode: bool = False


class SettingsBridge(Protocol):
    """Per-harness bridge reading and updating that harness's section of `Config`."""

    def agent(self, config: Config) -> AgentSettings:
        """Read neutral agent settings from `config`.

        Args:
            config: Session configuration.

        Returns:
            `AgentSettings` view.
        """
        ...

    def with_agent(
        self,
        config: Config,
        *,
        model: Any = UNSET,
        effort: Any = UNSET,
        report_verbosity: Any = UNSET,
    ) -> Config:
        """Return a copy of `config` with the specified agent fields updated.

        Args:
            config: Session configuration (not mutated).
            model: New model or None, or `UNSET` to keep existing.
            effort: New effort or None, or `UNSET` to keep existing.
            report_verbosity: New reporting verbosity, or `UNSET` to keep existing.

        Returns:
            Updated `Config` copy.
        """
        ...

    def with_network_policy(self, config: Config, policy: NetworkPolicy) -> Config:
        """Return a copy of `config` with the project's network policy applied.

        Args:
            config: Session configuration (not mutated).
            policy: Project network policy.

        Returns:
            Updated `Config` copy.
        """
        ...

    def with_mode(self, config: Config, mode: str) -> Config:
        """Return a copy of `config` with the session's execution/permission mode stored.

        Args:
            config: Session configuration (not mutated).
            mode: Accepted mode name.

        Returns:
            Updated `Config` copy.
        """
        ...

    def apply_conversation_settings(self, config: Config, own: Mapping[str, str]) -> Config:
        """Apply harness-specific conversation-owned keys from `own` onto `config`.

        Args:
            config: Configuration (not mutated).
            own: Valid conversation-owned key/value pairs.

        Returns:
            Updated `Config` copy.
        """
        ...

    def sandbox_enabled(self, config: Config) -> bool | None:
        """Return whether the harness's built-in command sandbox is enabled, or None if N/A.

        Args:
            config: Session configuration.

        Returns:
            True/False for harnesses with a built-in sandbox, else None.
        """
        ...


@dataclass(frozen=True)
class Capabilities:
    """Features a coding harness or a particular running session supports.

    The harness declares baseline capabilities via `Harness.capabilities(config)` before a run
    starts; a runner may refine them for its active run (for instance when model-dependent
    capabilities vary).
    """

    side_questions: bool = False
    usage_report: bool = False
    context_usage: bool = False
    rate_limits: bool = False
    model_switch: bool = False
    models: tuple[str, ...] = ()
    efforts: tuple[str, ...] = ()
    modes: tuple[str, ...] = ()
    refused_modes: Mapping[str, str] = field(default_factory=dict)
    own_approval: bool = False
    subagents: bool = False
    background_subagents: bool = False
    fork_at_turn: bool = False
    images: bool = False
    partial_text: bool = False
    thinking: bool = False
    foreign_conversations: bool = False
    code_questions: bool = False
    run_as_user: bool = False
    own_sandbox: bool = False
    slash_commands: tuple[str, ...] = ()


@dataclass(frozen=True)
class Finding:
    """One start-up diagnostic produced by a harness before starting a session."""

    level: Literal["warning", "blocker"]
    message: str


@dataclass(frozen=True)
class SessionSpec:
    """Parameters needed by `Harness.runner` to construct one `Runner` instance."""

    workspace: Path
    config: Config
    model: str | None = None
    effort: str | None = None
    system_append: str = ""
    hidden_env: frozenset[str] = frozenset()
    run_as: RunAs | None = None
    tool_routes: Mapping[str, Route] = field(default_factory=dict)


class Installation(Protocol):
    """Host installation details for a coding harness (binary, user home, config env)."""

    def executable(self, configured: str | None = None) -> str:
        """Locate the harness executable on this machine without importing heavy SDKs.

        Args:
            configured: Optional explicit path override.

        Returns:
            Executable path.
        """
        ...

    def user_home(self, state_root: Path, uid: int) -> Path:
        """Return the home directory calu allocates for a bare numeric `uid`.

        Args:
            state_root: Root of calu's state directory.
            uid: Numeric POSIX user id.

        Returns:
            Directory path for that user's harness state and login.
        """
        ...

    def config_env(self, home: Path) -> dict[str, str]:
        """Return environment variables pointing the harness at `home`.

        Args:
            home: Target user's home directory.

        Returns:
            Mapping of environment variable name to value.
        """
        ...

    def permission_mode_line(
        self, config: Config, home: Path | None = None, workspace: Path | None = None
    ) -> tuple[bool, str]:
        """Describe the expected approval/permission mode for `calu doctor`.

        Args:
            config: Session configuration.
            home: Optional user home directory override.
            workspace: Optional workspace directory.

        Returns:
            `(is_auto, human_readable_line)`.
        """
        ...

    def expected_permission_mode(
        self, config: Config, home: Path | None = None, workspace: Path | None = None
    ) -> tuple[str, str]:
        """Return `(mode, source_phrase)` expected for a new session.

        Args:
            config: Session configuration.
            home: Optional user home directory override.
            workspace: Optional workspace directory.

        Returns:
            `(mode_name, source_description)`.
        """
        ...

    def settings_sandbox_findings(
        self, config: Config, home: Path | None = None, workspace: Path | None = None
    ) -> list[tuple[str, list[str]]]:
        """List harness settings-file sandbox entries exceeding calu's configuration.

        Args:
            config: Session configuration.
            home: Optional user home directory override.
            workspace: Optional workspace directory.

        Returns:
            `(file_label, entry_descriptions)` pairs.
        """
        ...


class Harness(Protocol):
    """One coding-harness adapter (Claude Code, Antigravity CLI, Pydantic AI, or fake).

    A `Harness` object describes the adapter as a whole, creates `Runner` instances for
    individual session runs, and exposes optional harness capabilities such as its
    conversation archive, installation helpers, and read-only code-question engine.
    """

    name: str
    agent_name: str
    product_name: str
    tools: ToolVocabulary
    settings: SettingsBridge
    conversations: ConversationArchive | None
    installation: Installation | None
    open_question_engine: Any | None

    def capabilities(self, config: Config) -> Capabilities:
        """Return the baseline capabilities of this harness under `config`.

        Args:
            config: Session configuration.

        Returns:
            Declared capabilities before a runner is started.
        """
        ...

    def runner(self, spec: SessionSpec) -> Runner:
        """Create a fresh `Runner` for one session run.

        Args:
            spec: Workspace, configuration, overrides, hidden env names, and run-as user.

        Returns:
            A runner ready for `Runner.run`.
        """
        ...

    def failure_hint(self, error: str, config: Config) -> str:
        """Return user-facing guidance appended when a session run fails.

        Args:
            error: Error text raised by the runner.
            config: Active session configuration.

        Returns:
            Guidance text, or `""` when the harness has no extra hint.
        """
        ...

    def login_hint(self, text: str, config: Config) -> str:
        """Return a warning message if `text` indicates the harness is not signed in.

        Args:
            text: Assistant text or failed turn result text.
            config: Active session configuration.

        Returns:
            Warning text to emit once per session, or `""` if `text` is not a login error.
        """
        ...

    def start_warnings(
        self,
        config: Config,
        *,
        environ: Mapping[str, str] | None = None,
        workspace: Path | None = None,
        protection: Any = None,
    ) -> list[str]:
        """Return harness-specific start-up warnings for a session.

        Args:
            config: Session configuration.
            environ: Optional environment mapping; None uses `os.environ`.
            workspace: Optional project directory.
            protection: Optional login protection facts.

        Returns:
            Warning strings to show before a session starts.
        """
        ...
