"""`AntigravityHarness`: the `Harness` adapter for Google's Antigravity CLI (`agy`)."""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from calu.config import Config
from calu.harness.adapters.antigravity.acp_runner import (
    ANTIGRAVITY_CAPABILITIES,
    AntigravityRunner,
)
from calu.harness.adapters.antigravity.config import ANTIGRAVITY_SETTINGS_BRIDGE
from calu.harness.adapters.antigravity.install import (
    ANTIGRAVITY_INSTALLATION,
    agy_cli_path,
    agy_version,
    is_version_tested,
)
from calu.harness.adapters.antigravity.vocabulary import ANTIGRAVITY_VOCABULARY
from calu.harness.api.conversations import ConversationArchive
from calu.harness.api.harness import Capabilities, Installation, SessionSpec, SettingsBridge
from calu.harness.api.runner import Runner
from calu.harness.api.tools import ToolVocabulary


class AntigravityHarness:
    """`Harness` adapter for Antigravity CLI (`agy acp` + `calu-hook`)."""

    name: str = "antigravity"
    agent_name: str = "Antigravity"
    product_name: str = "Antigravity CLI"
    tools: ToolVocabulary = ANTIGRAVITY_VOCABULARY
    settings: SettingsBridge = ANTIGRAVITY_SETTINGS_BRIDGE
    conversations: ConversationArchive | None = None
    installation: Installation | None = ANTIGRAVITY_INSTALLATION
    open_question_engine: Any | None = None

    def capabilities(self, config: Config) -> Capabilities:
        """Return baseline capabilities of the Antigravity adapter under `config`.

        Args:
            config: Session configuration.

        Returns:
            `Capabilities` instance reflecting `config.antigravity.sandbox`.
        """
        return Capabilities(
            **{
                **ANTIGRAVITY_CAPABILITIES.__dict__,
                "own_sandbox": bool(config.antigravity.sandbox),
            }
        )

    def runner(self, spec: SessionSpec) -> Runner:
        """Build a fresh `AntigravityRunner` from `spec`.

        Args:
            spec: Session launch specification.

        Returns:
            Configured `AntigravityRunner`.
        """
        cfg = spec.config.antigravity
        if spec.model is not None or spec.effort is not None:
            update: dict[str, Any] = {}
            if spec.model is not None:
                update["model"] = spec.model
            if spec.effort is not None:
                update["effort"] = spec.effort
            cfg = cfg.model_copy(update=update)
        return AntigravityRunner(
            spec.workspace,
            cfg,
            system_append=spec.system_append,
            hidden_env=spec.hidden_env,
        )

    def failure_hint(self, error: str, config: Config) -> str:
        """Return user-facing guidance when an Antigravity session fails to start or crashes.

        Args:
            error: Error message raised by the runner.
            config: Active session configuration.

        Returns:
            Short hint naming `agy login` or installation checks.
        """
        _ = config
        lowered = error.lower()
        if (
            "auth" in lowered
            or "login" in lowered
            or "token" in lowered
            or "unauthenticated" in lowered
        ):
            return "Run `agy login` in a terminal to sign in to Antigravity CLI, then try again."
        return "Check that `agy` is installed and signed in (`agy --version`, `agy login`)."

    def login_hint(self, text: str, config: Config) -> str:
        """Detect an unauthenticated-CLI message in assistant or error text.

        Args:
            text: Assistant text or failed turn result text.
            config: Active session configuration.

        Returns:
            Warning text if `text` indicates missing `agy` login, else `""`.
        """
        _ = config
        lowered = text.lower()
        if "agy login" in lowered or "not logged in" in lowered or "unauthenticated" in lowered:
            return "Antigravity CLI is not signed in. Run `agy login` in a terminal and restart."
        return ""

    def start_warnings(
        self,
        config: Config,
        *,
        environ: Mapping[str, str] | None = None,
        workspace: Path | None = None,
        protection: Any = None,
    ) -> list[str]:
        """Return Antigravity-specific start-up warnings.

        Args:
            config: Session configuration.
            environ: Unused.
            workspace: Optional workspace directory.
            protection: Unused.

        Returns:
            List of human-readable warning strings.
        """
        _ = (environ, protection)
        warnings: list[str] = []
        exe = agy_cli_path(config.antigravity.cli_path)
        if not shutil.which(exe) and not Path(exe).is_file():
            warnings.append(
                f"Antigravity CLI ({exe!r}) was not found on PATH; sessions on harness "
                "'antigravity' cannot start until `agy` is installed."
            )
        else:
            ver = agy_version(exe)
            if ver and not is_version_tested(ver):
                warnings.append(
                    f"Antigravity CLI version {ver!r} has not been tested with this "
                    "version of calu."
                )
        if not ANTIGRAVITY_INSTALLATION.token_present():
            warnings.append(
                "No Antigravity CLI login token was found under ~/.gemini/antigravity-cli/. "
                "Run `agy login` before starting an Antigravity session."
            )
        if not config.antigravity.sandbox:
            warnings.append(
                "Antigravity's command sandbox is off (antigravity.sandbox false): commands run "
                "with the full rights of the OS user."
            )
        if workspace is not None and (workspace / ".agents" / "hooks.json").is_file():
            warnings.append(
                "This workspace contains .agents/hooks.json; calu protects its hook with an "
                'unpredictable name and enforces toolPermission "strict" as a second gate.'
            )
        return warnings


ANTIGRAVITY_HARNESS = AntigravityHarness()
"""Singleton `Harness` adapter for Antigravity CLI."""
