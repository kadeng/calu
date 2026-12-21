"""`Harness` protocol, `SessionSpec`, `Capabilities`, and `Finding`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from calu.checkers.policy import Route
    from calu.config import Config
    from calu.harness.api.conversations import ConversationArchive
    from calu.harness.api.runner import Runner
    from calu.harness.api.tools import ToolVocabulary
    from calu.launch import RunAs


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
