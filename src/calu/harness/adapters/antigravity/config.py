"""Settings of Antigravity CLI (`agy`) and the core's bridge to them.

Kept free of runtime/ACP imports so `calu.config` can import `AntigravityConfig` at CLI
startup without pulling in heavy dependencies.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from calu.configbase import AgentConfig, Effort, NetworkPolicy, ReportVerbosity
from calu.harness.api.settings import SettingsBridge

if TYPE_CHECKING:
    from calu.config import Config


class AntigravityConfig(AgentConfig):
    """Settings for the Antigravity CLI (`agy`) harness."""

    model: str | None = None
    """Model ID as `agy models` lists it (e.g. `gemini-4-hydrogen-low`), or None to keep
    Antigravity CLI's own default model."""

    effort: Effort | None = None
    """Thinking level (`low`, `medium`, `high`, `xhigh`, `max`), set after the model. None
    keeps the level the model id names. A level the model does not offer is reported as a
    warning, and the session runs with the model's own."""

    report_verbosity: ReportVerbosity = "default"
    """How much the agent reports while it works: `default`, `technical`, or `detailed`."""

    cli_path: str | None = None
    """Path to the `agy` executable; None searches `PATH`, then `~/.local/bin`, where its installer
    puts it. `~` is the home of the user the agent runs as."""

    sandbox: bool = False
    """Pass `--sandbox` to `agy acp`, so that its shell commands run in Antigravity's own
    sandbox. Off by default: calu has not been tested with it."""

    gemini_dir: str | None = None
    """Directory calu gives `agy` for its settings, hooks and conversations; None uses
    `$XDG_STATE_HOME/calu/antigravity`. calu overwrites the settings and hooks files in it, so
    never name your own `~/.gemini` here."""


class AntigravitySettingsBridge(SettingsBridge):
    """The `antigravity` section, with its sandbox and no way to limit the network."""

    def network_gap(self, config: Config, policy: NetworkPolicy) -> str:
        """Say that the project's network policy is not carried out.

        Args:
            config: Session configuration.
            policy: The project's network policy.

        Returns:
            A warning for every policy but "full".
        """
        if policy == "full":
            return ""
        return (
            f'The project\'s network policy is "{policy}", and calu cannot carry it out on '
            "Antigravity CLI: the agent's commands reach the whole network. Only the checkers "
            "and your rules stand in between."
        )

    def sandbox_enabled(self, config: Config) -> bool | None:
        """Tell whether `agy` is started with `--sandbox`.

        Args:
            config: Session configuration.

        Returns:
            `config.antigravity.sandbox`.
        """
        return config.antigravity.sandbox


ANTIGRAVITY_SETTINGS_BRIDGE = AntigravitySettingsBridge("antigravity")
"""Singleton `SettingsBridge` for Antigravity CLI."""
