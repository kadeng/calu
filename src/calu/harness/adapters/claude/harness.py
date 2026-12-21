"""Claude Code `Harness` adapter.

Importing this module does not import `claude_agent_sdk`; `SdkRunner` is imported inside
`ClaudeHarness.runner` when a session actually starts.
"""

from calu.config import Config
from calu.harness.api import Capabilities, Runner, SessionSpec
from calu.protocol.messages import REFUSED_PERMISSION_MODES, SWITCHABLE_PERMISSION_MODES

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


class ClaudeHarness:
    """`Harness` adapter for Claude Code via the Agent SDK."""

    name: str = "claude"
    agent_name: str = "Claude"
    product_name: str = "Claude Code"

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


CLAUDE_HARNESS = ClaudeHarness()
"""Singleton Claude Code harness instance."""
