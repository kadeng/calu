"""Settings of calu's own coding harness on Pydantic AI, and the core's bridge to them.

Kept free of `pydantic_ai` imports so `calu.config` can import `PydanticAiConfig` at CLI
startup without pulling in heavy dependencies.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import Field

from calu.configbase import AgentConfig, Effort, NetworkPolicy, ReportVerbosity
from calu.harness.api.settings import SettingsBridge

if TYPE_CHECKING:
    from calu.config import Config


class PydanticAiConfig(AgentConfig):
    """Settings for calu's own Pydantic AI coding harness (`calu.harness.pydantic_ai`)."""

    model: str | None = None
    """Pydantic AI model string of the coding agent, for example `subq:subq-savant-latest`,
    `mistral:mistral-5-flash`, `openai:gpt-6.2-sol` or `anthropic:claude-sonnet-5-5`. The
    provider's key (`SUBQ_API_KEY`, `MISTRAL_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`)
    belongs in calu's key file: `/etc/calu/.env` if calu was installed as root, otherwise
    `~/.config/calu/.env`. None uses calu's default model."""

    effort: Effort | None = None
    """How much the model thinks (`low`, `medium`, `high`, `xhigh`, `max`), for providers that
    support it; None keeps the model's default."""

    report_verbosity: ReportVerbosity = "default"
    """How much the agent reports while it works: `default`, `technical`, or `detailed`."""

    sandbox: bool = True
    """Run the agent's shell commands in a bubblewrap (`bwrap`) sandbox: the project directory
    is writable, the rest of the machine is read-only, and calu's own directories and the usual
    places of credentials are hidden. Where bubblewrap cannot start, commands are refused.
    False runs them with the full rights of your user."""

    sandbox_network: bool = False
    """Let sandboxed commands reach the network. A project's network policy decides instead
    where there is one: "full" allows it, "none" and "proxy" don't (this harness has no
    filtering proxy)."""

    max_requests_per_turn: int = Field(default=60, ge=1, le=500)
    """Maximum LLM requests (tool-call round trips) in a single turn. A turn that reaches it
    ends with an error, and the conversation goes on from there."""

    compact_at_tokens: int = Field(default=600_000, ge=10_000)
    """Compact the conversation once it is this many tokens long: the model sums it up and goes
    on from its summary. If it writes no usable summary, calu empties old tool results or leaves
    the oldest messages out. A model with a smaller context window gets there earlier, at 85% of
    its window. Every request sends the whole conversation, so a lower limit makes long sessions
    cheaper and forgets details sooner."""

    context_window: int | None = Field(default=None, ge=10_000)
    """Size of the model's context window in tokens. Set it only if a session says that it doesn't
    know the size; calu then assumes 128,000. It applies to every model of this harness, also to
    those whose larger window calu knows, such as SubQ Savant's 4 million."""

    use_claude_settings: bool = False
    """Take over what you have set up for Claude Code: its MCP servers, the `deny` and `ask`
    rules of its permissions, and its compaction limit. An `allow` rule has no effect, because
    calu's checkers judge every call. MCP servers of a project's `.mcp.json` count only if you
    approved them in Claude Code; a server runs with your rights, outside the sandbox. The files
    are read when a session starts."""


class PydanticAiSettingsBridge(SettingsBridge):
    """The `pydantic_ai` section, with its bubblewrap sandbox and all-or-nothing network."""

    def with_network_policy(self, config: Config, policy: NetworkPolicy) -> Config:
        """Switch the sandbox's network on for "full" and off for every other policy.

        Args:
            config: Session configuration (not mutated).
            policy: Project network policy.

        Returns:
            The copy.
        """
        return self._with(config, sandbox_network=policy == "full")

    def network_gap(self, config: Config, policy: NetworkPolicy) -> str:
        """Say what the sandbox makes of a policy it cannot carry out as written.

        Args:
            config: Session configuration.
            policy: The project's network policy.

        Returns:
            A warning while the sandbox is off (nothing limits the network then) and for
            "proxy" (treated as "none"); "" otherwise.
        """
        if policy == "full":
            return ""
        if not config.pydantic_ai.sandbox:
            return (
                f'The project\'s network policy is "{policy}", but pydantic_ai.sandbox is off, '
                "so the agent's commands reach the whole network."
            )
        if policy == "proxy":
            return (
                'The project\'s network policy is "proxy", and the Pydantic AI harness has no '
                "filtering proxy: the agent's commands reach nothing. To open the network for "
                "this project: `calu project network --name <project> --network full`."
            )
        return ""

    def sandbox_enabled(self, config: Config) -> bool | None:
        """Tell whether shell commands run in the bubblewrap sandbox.

        Args:
            config: Session configuration.

        Returns:
            `config.pydantic_ai.sandbox`.
        """
        return config.pydantic_ai.sandbox


PYDANTIC_AI_SETTINGS_BRIDGE = PydanticAiSettingsBridge("pydantic_ai")
"""Singleton `SettingsBridge` for calu's Pydantic AI coding harness."""
