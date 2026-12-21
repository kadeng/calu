"""Claude Code `Harness` adapter.

Importing this module does not import `claude_agent_sdk`; `SdkRunner` and `question_engine`
are imported lazily when first used.
"""

from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

from calu.config import Config
from calu.harness.adapters.claude.config import CLAUDE_SETTINGS_BRIDGE
from calu.harness.adapters.claude.install import ClaudeInstallation
from calu.harness.adapters.claude.transcripts import ClaudeConversationArchive
from calu.harness.adapters.claude.vocabulary import CLAUDE_VOCABULARY
from calu.harness.api import (
    Capabilities,
    ConversationArchive,
    Installation,
    Runner,
    SessionSpec,
    SettingsBridge,
    ToolVocabulary,
)
from calu.protocol.messages import REFUSED_PERMISSION_MODES, SWITCHABLE_PERMISSION_MODES

CLAUDE_SETUP_HINT = (
    "If Claude Code is not set up for this folder yet, run `claude` once in a terminal in this "
    "folder on this machine: sign in (claude.ai, Bedrock, Vertex, ...) and trust the folder; "
    "then start the session again."
)
"""Guidance appended when a Claude Code session fails or reports a missing login."""

BEDROCK_HINT = (
    "If you use Claude Code through AWS Bedrock and `claude` works in your terminal, set "
    "`claude.use_bedrock = true` in calu's configuration: the terminal may set "
    "CLAUDE_CODE_USE_BEDROCK=1, while calu's environment does not."
)
"""Guidance appended when `claude.use_bedrock` is off and Claude Code fails or lacks a login."""

FORK_REJECTED = "Resume rejected by --resume-drops-turn:"
"""Error prefix Claude Code emits when a fork point does not match the discarded turn (D36)."""

FORK_HINT = (
    "Claude Code refused the fork point: the turn to discard does not start where calu said it "
    "does. Resume the conversation whole (without --fork-before-turn), or pick another turn."
)
"""Guidance shown instead of the authentication hint when Claude Code refuses a fork point."""

LOGIN_ERROR = "please run /login"
"""Lowercase substring Claude Code prints when it has no sign-in."""

CLAUDE_CAPABILITIES = Capabilities(
    side_questions=True,
    usage_report=True,
    context_usage=True,
    rate_limits=True,
    model_switch=True,
    models=("fable", "opus", "sonnet", "haiku"),
    efforts=("low", "medium", "high", "xhigh", "max"),
    modes=SWITCHABLE_PERMISSION_MODES,
    refused_modes=REFUSED_PERMISSION_MODES,
    own_approval=True,
    subagents=True,
    background_subagents=True,
    fork_at_turn=True,
    images=True,
    partial_text=True,
    thinking=True,
    foreign_conversations=True,
    code_questions=True,
    run_as_user=True,
    own_sandbox=True,
    slash_commands=("/compact", "/clear", "/context", "/cost"),
)
"""Baseline capabilities of Claude Code."""


def _open_question_engine(
    project: Path, model: str, effort: str | None, lookup: Any
) -> AbstractAsyncContextManager[Any]:
    """Open a read-only Claude Code question session lazily (`question_engine.open_session`).

    Args:
        project: Project directory to read.
        model: Claude Code model alias or id.
        effort: Reasoning effort, or None for Claude Code's default.
        lookup: Optional editor lookup callable.

    Returns:
        Async context manager yielding a `ClaudeEngine`.
    """
    from calu.harness.adapters.claude.question_engine import open_session

    return open_session(project, model, effort, lookup)


class ClaudeHarness:
    """`Harness` adapter for Claude Code via the Agent SDK."""

    name: str = "claude"
    agent_name: str = "Claude"
    product_name: str = "Claude Code"
    tools: ToolVocabulary = CLAUDE_VOCABULARY
    settings: SettingsBridge = CLAUDE_SETTINGS_BRIDGE
    conversations: ConversationArchive | None = ClaudeConversationArchive()
    installation: Installation | None = ClaudeInstallation()
    open_question_engine: Any | None = staticmethod(_open_question_engine)

    def capabilities(self, config: Config) -> Capabilities:
        """Return Claude Code's capabilities.

        Args:
            config: Session configuration (unused for Claude Code's fixed feature set).

        Returns:
            `CLAUDE_CAPABILITIES`.
        """
        _ = config
        return CLAUDE_CAPABILITIES

    def runner(self, spec: SessionSpec) -> Runner:
        """Build an `SdkRunner` for one Claude Code session run.

        Imports `calu.harness.adapters.claude.sdk_runner` lazily so startup commands pay no
        Agent SDK import cost.

        Args:
            spec: Session launch parameters.

        Returns:
            Configured `SdkRunner` instance.
        """
        from calu.harness.adapters.claude.sdk_runner import SdkRunner

        claude_cfg = spec.config.claude
        updates: dict[str, str] = {}
        if spec.model is not None:
            updates["model"] = spec.model
        if spec.effort is not None:
            updates["effort"] = spec.effort
        if updates:
            claude_cfg = claude_cfg.model_copy(update=updates)
        return SdkRunner(
            spec.workspace,
            claude_cfg,
            set(spec.hidden_env),
            tool_routes=dict(spec.tool_routes),
            run_as=spec.run_as,
            briefing=spec.system_append,
        )

    def failure_hint(self, error: str, config: Config) -> str:
        """Return setup, Bedrock, or fork guidance for a failed Claude Code session.

        Args:
            error: Error string raised by the runner.
            config: Active session configuration.

        Returns:
            Hint text describing how to resolve the failure.
        """
        if FORK_REJECTED in error:
            return FORK_HINT
        hints = CLAUDE_SETUP_HINT
        if not config.claude.use_bedrock:
            hints += f" {BEDROCK_HINT}"
        return hints

    def login_hint(self, text: str, config: Config) -> str:
        """Return a warning if `text` contains Claude Code's missing-login prompt.

        Args:
            text: Assistant text or failed turn result text.
            config: Active session configuration.

        Returns:
            Warning text explaining how to sign in or configure Bedrock, or `""`.
        """
        if LOGIN_ERROR not in text.lower():
            return ""
        bedrock = (
            "Claude Code runs through AWS Bedrock here (use_bedrock is on): check the AWS "
            "credentials and the region on this machine."
            if config.claude.use_bedrock
            else BEDROCK_HINT
        )
        return f"Claude Code is not signed in. {CLAUDE_SETUP_HINT} {bedrock}"

    def start_warnings(
        self,
        config: Config,
        *,
        environ: Mapping[str, str] | None = None,
        workspace: Path | None = None,
        protection: Any = None,
    ) -> list[str]:
        """Return Claude-specific start-up warnings (sandbox, network, settings files).

        Args:
            config: Session configuration.
            environ: Environment mapping; None uses `os.environ`.
            workspace: Optional project directory.
            protection: Optional `LoginProtection` facts.

        Returns:
            Warning strings.
        """
        from calu.harness.adapters.claude import preflight as claude_preflight

        return claude_preflight.start_warnings(
            config, environ=environ, workspace=workspace, protection=protection
        )


CLAUDE_HARNESS = ClaudeHarness()
"""Singleton Claude Code harness instance."""
