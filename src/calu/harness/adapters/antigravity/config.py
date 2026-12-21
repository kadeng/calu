"""Configuration model and `SettingsBridge` for Antigravity CLI (`agy`).

Kept free of runtime/ACP imports so `calu.config` can import `AntigravityConfig` at CLI
startup without pulling in heavy dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from pydantic import Field

from calu.configbase import ConfigModel, Effort, NetworkPolicy, ReportVerbosity
from calu.harness.api.harness import UNSET, AgentSettings

if TYPE_CHECKING:
    from calu.config import Config


class AntigravityConfig(ConfigModel):
    """Settings for the Antigravity CLI (`agy`) harness."""

    model: str | None = None
    """Model ID passed to `agy acp` via `session/set_model` (e.g. `gemini-4-hydrogen-low`),
    or None to keep Antigravity CLI's own default model."""

    effort: Effort | None = None
    """Reasoning effort level for Antigravity CLI (`low`, `medium`, `high`, `max`), or None
    for the model's default."""

    report_verbosity: ReportVerbosity = "default"
    """How much Antigravity writes in its status updates: `default`, `brief`, or `detailed`."""

    cli_path: str | None = None
    """Path to the `agy` executable; None searches `PATH`."""

    sandbox: bool = False
    """Pass `--sandbox` to `agy acp` so shell commands run inside Antigravity's namespace
    sandbox. Off by default until sandbox integration is enabled."""

    gemini_dir: str | None = None
    """Override for calu's `--gemini-dir` directory; None uses calu's per-OS-user directory
    under `$XDG_STATE_HOME/calu/antigravity`."""

    pass_env: list[str] = Field(default_factory=list)
    """Extra environment variable names kept in `agy`'s environment."""


class AntigravitySettingsBridge:
    """`SettingsBridge` reading and updating `Config.antigravity`."""

    def agent(self, config: Config) -> AgentSettings:
        """Read neutral agent settings from `config.antigravity`.

        Args:
            config: Session configuration.

        Returns:
            `AgentSettings` populated from `config.antigravity`.
        """
        agy = config.antigravity
        return AgentSettings(
            model=agy.model,
            effort=agy.effort,
            report_verbosity=agy.report_verbosity,
            permission_mode="strict",
            require_auto_mode=False,
        )

    def with_agent(
        self,
        config: Config,
        *,
        model: Any = UNSET,
        effort: Any = UNSET,
        report_verbosity: Any = UNSET,
    ) -> Config:
        """Return a copy of `config` with the given `config.antigravity` fields updated.

        Args:
            config: Session configuration (not mutated).
            model: New model ID or None, or `UNSET` to keep existing.
            effort: New effort or None, or `UNSET` to keep existing.
            report_verbosity: New reporting verbosity, or `UNSET` to keep existing.

        Returns:
            Updated `Config` copy.
        """
        update: dict[str, Any] = {}
        if model is not UNSET:
            update["model"] = model
        if effort is not UNSET:
            update["effort"] = effort
        if report_verbosity is not UNSET:
            update["report_verbosity"] = report_verbosity
        if not update:
            return config
        return config.model_copy(
            update={"antigravity": config.antigravity.model_copy(update=update)}
        )

    def with_network_policy(self, config: Config, policy: NetworkPolicy) -> Config:
        """Return `config` unchanged (Antigravity does not expose per-domain proxy lists yet).

        Args:
            config: Session configuration.
            policy: Project network policy (unused).

        Returns:
            `config` unchanged.
        """
        _ = policy
        return config

    def with_mode(self, config: Config, mode: str) -> Config:
        """Return `config` unchanged (calu always enforces `"toolPermission": "strict"`).

        Args:
            config: Session configuration.
            mode: Mode name (unused).

        Returns:
            `config` unchanged.
        """
        _ = mode
        return config

    def apply_conversation_settings(self, config: Config, own: Mapping[str, str]) -> Config:
        """Apply Antigravity conversation-owned keys from `own` onto `config`.

        Args:
            config: Session configuration (not mutated).
            own: Mapping of setting key to raw value string.

        Returns:
            Updated `Config` copy.
        """
        update: dict[str, Any] = {}
        if "antigravity.effort" in own:
            raw = own["antigravity.effort"]
            update["effort"] = None if raw == "default" else cast(Effort, raw)
        if "antigravity.report_verbosity" in own:
            update["report_verbosity"] = cast(ReportVerbosity, own["antigravity.report_verbosity"])
        if not update:
            return config
        return config.model_copy(
            update={"antigravity": config.antigravity.model_copy(update=update)}
        )

    def sandbox_enabled(self, config: Config) -> bool | None:
        """Return whether Antigravity's `--sandbox` flag is enabled.

        Args:
            config: Session configuration.

        Returns:
            `config.antigravity.sandbox`.
        """
        return config.antigravity.sandbox


ANTIGRAVITY_SETTINGS_BRIDGE = AntigravitySettingsBridge()
"""Singleton `SettingsBridge` for Antigravity CLI."""
