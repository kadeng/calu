"""`Harness` protocol, `SessionSpec`, `Capabilities`, and `Finding`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from calu.checkers.policy import Route
    from calu.config import Config
    from calu.harness.api.runner import Runner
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


class Harness(Protocol):
    """One coding-harness adapter (Claude Code, Antigravity CLI, Pydantic AI, or fake).

    A `Harness` object describes the adapter as a whole and creates `Runner` instances for
    individual session runs.
    """

    name: str
    agent_name: str
    product_name: str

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
