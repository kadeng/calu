"""Configuration model and `SettingsBridge` for calu's Pydantic AI coding harness.

Kept free of `pydantic_ai` imports so `calu.config` can import `PydanticAiConfig` at CLI
startup without pulling in heavy dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from pydantic import Field, field_validator

from calu.configbase import (
    CALU_SECRET_ENV,
    PROVIDER_KEYS,
    ConfigModel,
    Effort,
    NetworkPolicy,
    ReportVerbosity,
)
from calu.harness.api.harness import UNSET, AgentSettings

if TYPE_CHECKING:
    from calu.config import Config

_FORBIDDEN_PASS_ENV: frozenset[str] = (
    frozenset(PROVIDER_KEYS)
    | frozenset(CALU_SECRET_ENV)
    | frozenset({"ANTHROPIC_API_KEY", "BASH_ENV"})
)
"""Environment variable names that `pydantic_ai.pass_env` may never expose to shell commands."""


class PydanticAiConfig(ConfigModel):
    """Settings for calu's own Pydantic AI coding harness (`calu.harness.pydantic_ai`)."""

    model: str = ""
    """Pydantic AI model string for the coding agent (e.g. `anthropic:claude-sonnet-4-6`,
    `openai:gpt-4.1`, `google-gla:gemini-2.5-pro`, `ollama:qwen2.5-coder:32b`). Blank uses
    calu's default model."""

    effort: Effort | None = None
    """Optional reasoning effort hint (`low`, `medium`, `high`, `max`) for providers that
    support it, or None for the model's default."""

    report_verbosity: ReportVerbosity = "default"
    """How much the coding agent writes in its updates: `default`, `brief`, or `detailed`."""

    sandbox: bool = True
    """Run `shell` commands inside a Linux bubblewrap (`bwrap`) sandbox with the workspace
    writable and calu's private directories hidden."""

    sandbox_fail_if_unavailable: bool = False
    """Refuse to run `shell` commands if `sandbox` is True and `bwrap` cannot run on this
    host (otherwise fall back to unsandboxed execution with a startup warning)."""

    sandbox_network: bool = True
    """Allow network access inside the bubblewrap sandbox; False adds `--unshare-net`."""

    max_requests_per_turn: int = Field(default=60, ge=1, le=500)
    """Maximum LLM requests (tool-call round trips) allowed in a single turn."""

    compact_after_messages: int = Field(default=80, ge=10, le=1000)
    """Compact older middle messages once in-memory history exceeds this message count."""

    pass_env: list[str] = Field(default_factory=list)
    """Extra non-secret environment variable names passed through to `shell` commands."""

    @field_validator("pass_env")
    @classmethod
    def _validate_pass_env(cls, names: list[str]) -> list[str]:
        """Reject malformed variable names and known secret/shell-injection variable names.

        Args:
            names: Configured `pass_env` entries.

        Returns:
            Validated variable names.

        Raises:
            ValueError: If any entry is not a valid env name or names a forbidden secret/hook var.
        """
        for name in names:
            if not name or "=" in name or "\0" in name or any(c.isspace() for c in name):
                raise ValueError(
                    f"pydantic_ai.pass_env holds environment variable names, and {name!r} is "
                    'not valid: a name is non-empty with no "=", whitespace, or NUL character'
                )
            if name in _FORBIDDEN_PASS_ENV:
                raise ValueError(
                    f"pydantic_ai.pass_env may not expose {name!r} to agent shell commands"
                )
        return names


class PydanticAiSettingsBridge:
    """`SettingsBridge` reading and updating `Config.pydantic_ai`."""

    def agent(self, config: Config) -> AgentSettings:
        """Read neutral agent settings from `config.pydantic_ai`.

        Args:
            config: Session configuration.

        Returns:
            `AgentSettings` populated from `config.pydantic_ai`.
        """
        cfg = config.pydantic_ai
        return AgentSettings(
            model=cfg.model or None,
            effort=cfg.effort,
            report_verbosity=cfg.report_verbosity,
            permission_mode=None,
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
        """Return a copy of `config` with the specified `config.pydantic_ai` fields updated.

        Args:
            config: Session configuration (not mutated).
            model: New model string or None (stored as `""`), or `UNSET`.
            effort: New effort or None, or `UNSET`.
            report_verbosity: New reporting verbosity, or `UNSET`.

        Returns:
            Updated `Config` copy.
        """
        update: dict[str, Any] = {}
        if model is not UNSET:
            update["model"] = "" if model is None else str(model)
        if effort is not UNSET:
            update["effort"] = effort
        if report_verbosity is not UNSET:
            update["report_verbosity"] = report_verbosity
        if not update:
            return config
        return config.model_copy(
            update={"pydantic_ai": config.pydantic_ai.model_copy(update=update)}
        )

    def with_network_policy(self, config: Config, policy: NetworkPolicy) -> Config:
        """Apply `policy` to `config.pydantic_ai` (disabling sandbox network when mode is `none`).

        Args:
            config: Session configuration (not mutated).
            policy: Project network policy.

        Returns:
            Updated `Config` copy.
        """
        if policy == "none" and config.pydantic_ai.sandbox_network:
            return config.model_copy(
                update={
                    "pydantic_ai": config.pydantic_ai.model_copy(update={"sandbox_network": False})
                }
            )
        return config

    def with_mode(self, config: Config, mode: str) -> Config:
        """Return `config` unchanged (calu's Pydantic AI harness has no separate approval modes).

        Args:
            config: Session configuration.
            mode: Unused mode name.

        Returns:
            `config` unchanged.
        """
        _ = mode
        return config

    def apply_conversation_settings(self, config: Config, own: Mapping[str, str]) -> Config:
        """Apply Pydantic AI conversation-owned keys from `own` onto `config`.

        Args:
            config: Session configuration (not mutated).
            own: Mapping of setting key to raw value string.

        Returns:
            Updated `Config` copy.
        """
        update: dict[str, Any] = {}
        if "pydantic_ai.effort" in own:
            raw = own["pydantic_ai.effort"]
            update["effort"] = None if raw == "default" else cast(Effort, raw)
        if "pydantic_ai.report_verbosity" in own:
            update["report_verbosity"] = cast(ReportVerbosity, own["pydantic_ai.report_verbosity"])
        if not update:
            return config
        return config.model_copy(
            update={"pydantic_ai": config.pydantic_ai.model_copy(update=update)}
        )

    def sandbox_enabled(self, config: Config) -> bool | None:
        """Return whether the bubblewrap command sandbox is enabled.

        Args:
            config: Session configuration.

        Returns:
            `config.pydantic_ai.sandbox`.
        """
        return config.pydantic_ai.sandbox


PYDANTIC_AI_SETTINGS_BRIDGE = PydanticAiSettingsBridge()
"""Singleton `SettingsBridge` for calu's Pydantic AI coding harness."""
