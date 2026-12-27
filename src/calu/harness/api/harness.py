"""`Harness` protocol with `SessionSpec`, `Capabilities`, `BriefingTerms` and `Installation`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from calu.checkers.policy import Route
    from calu.config import Config
    from calu.harness.api.conversations import ConversationArchive
    from calu.harness.api.runner import Runner
    from calu.harness.api.settings import SettingsBridge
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
    """Whether the program judges a call itself after calu passed it, as Claude Code's auto
    mode does. Without it a PASS runs the call, and the checkers are told so."""
    subagents: bool = False
    background_subagents: bool = False
    fork_at_turn: bool = False
    images: bool = False
    partial_text: bool = False
    thinking: bool = False
    foreign_conversations: bool = False
    """Whether the harness also runs without calu and keeps those conversations, so that one
    calu has no record of was started outside calu."""
    code_questions: bool = False
    own_sandbox: bool = False
    calls_carry_definitions: bool = False
    """Whether every call brings what its tool says about itself (`Step.definition`) if anyone
    can know it. Then a call without a definition has none, and calu looks no further."""
    slash_commands: tuple[str, ...] = ()


@dataclass(frozen=True)
class BriefingTerms:
    """What calu's briefing says differently for each harness (`calu.briefing.briefing`)."""

    edit_tools: str
    """The names of the tools that change files, for example "Edit and Write"."""
    refusal: str
    """How the reason of a refused call reaches the agent; follows "is refused, "."""
    remarks: str
    """How calu's notes and remarks reach the agent; one phrase without a full stop."""
    channel: str
    """What calu's messages come through; follows "from calu itself, through "."""
    worktrees_on: str = "Git worktrees are allowed."
    """The settings note's sentence while the agent may make git worktrees."""
    worktrees_off: str = (
        "Git worktrees are switched off: a call that would make one is refused. Work in the "
        "project's checkout."
    )
    """The same while it may not."""


@dataclass(frozen=True)
class SessionSpec:
    """Parameters needed by `Harness.runner` to construct one `Runner` instance.

    `run_as` is the user the agent runs as while calu is root, or None. The process has switched
    to that user already (`calu.asuser.enter`), so a runner that starts its programs with
    `calu.asuser.agent` needs nothing more.
    """

    workspace: Path
    config: Config
    system_append: str = ""
    hidden_env: frozenset[str] = frozenset()
    run_as: RunAs | None = None
    tool_routes: Mapping[str, Route] = field(default_factory=dict)


class Installation(Protocol):
    """Where a harness that is a program of its own lives, and what its files say."""

    def executable(self, configured: str | None = None) -> str:
        """Locate the harness executable on this machine without importing heavy SDKs.

        Args:
            configured: Optional explicit path override.

        Returns:
            Executable path.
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
    terms: BriefingTerms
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
            spec: Workspace, configuration, hidden env names, and run-as user. Model, effort
                and report level are those of the harness's section of the configuration.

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

    def missing(self, config: Config, environ: Mapping[str, str] | None = None) -> list[str]:
        """Say what a session on this harness lacks on this machine.

        May run the harness's program, for its version, and wait up to 10 s for it.

        Args:
            config: Session configuration.
            environ: Environment mapping; None uses `os.environ`.

        Returns:
            One sentence per missing thing: the program, a login, a key, a sandbox. Empty if
            a session can work.
        """
        ...

    def unread_instructions(self, workspace: Path, config: Config) -> str:
        """Say what of the project's standing instructions the agent would not get.

        The session asks a person before the agent begins if this is not empty
        (`calu.session.instructions`). It may read files.

        Args:
            workspace: The project directory.
            config: Session configuration.

        Returns:
            Sentences for a person, each with the file and what happens to it; "" if the
            agent gets every instruction file in full.
        """
        ...

    def start_warnings(
        self,
        config: Config,
        *,
        environ: Mapping[str, str] | None = None,
        workspace: Path | None = None,
    ) -> list[str]:
        """Return harness-specific start-up warnings for a session.

        Args:
            config: Session configuration.
            environ: Optional environment mapping; None uses `os.environ`.
            workspace: Optional project directory.

        Returns:
            What a user should know before a session starts, with what is `missing` where the
            failing start would not say it well enough.
        """
        ...
