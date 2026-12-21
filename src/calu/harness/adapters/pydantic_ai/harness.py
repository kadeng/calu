"""`PydanticAiHarness`: the `Harness` adapter for calu's own Pydantic AI coding harness."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from calu.config import Config, default_model
from calu.configbase import KEYLESS_PREFIXES, PROVIDER_KEYS_BY_PREFIX
from calu.harness.adapters.pydantic_ai.archive import PydanticAiArchive
from calu.harness.adapters.pydantic_ai.config import PYDANTIC_AI_SETTINGS_BRIDGE
from calu.harness.adapters.pydantic_ai.runner import PYDANTIC_AI_CAPABILITIES
from calu.harness.adapters.pydantic_ai.vocabulary import PYDANTIC_AI_VOCABULARY
from calu.harness.api.conversations import ConversationArchive
from calu.harness.api.harness import Capabilities, Installation, SessionSpec, SettingsBridge
from calu.harness.api.runner import Runner
from calu.harness.api.tools import ToolVocabulary
from calu.harness.pydantic_ai.sandbox import probe_sandbox


class PydanticAiHarness:
    """`Harness` adapter for calu's own Pydantic AI coding harness."""

    name: str = "pydantic_ai"
    agent_name: str = "Pydantic AI"
    product_name: str = "Pydantic AI"
    tools: ToolVocabulary = PYDANTIC_AI_VOCABULARY
    settings: SettingsBridge = PYDANTIC_AI_SETTINGS_BRIDGE
    conversations: ConversationArchive | None = PydanticAiArchive()
    installation: Installation | None = None
    open_question_engine: Any | None = None

    def capabilities(self, config: Config) -> Capabilities:
        """Return baseline capabilities of calu's Pydantic AI harness under `config`.

        Args:
            config: Session configuration.

        Returns:
            `Capabilities` instance reflecting `config.pydantic_ai.sandbox`.
        """
        return Capabilities(
            **{
                **PYDANTIC_AI_CAPABILITIES.__dict__,
                "own_sandbox": bool(config.pydantic_ai.sandbox),
            }
        )

    def runner(self, spec: SessionSpec) -> Runner:
        """Build a fresh `PydanticAiRunner` from `spec`.

        Args:
            spec: Session launch specification.

        Returns:
            Configured `PydanticAiRunner`.
        """
        from calu.harness.adapters.pydantic_ai.runner import PydanticAiRunner

        cfg = spec.config.pydantic_ai
        update: dict[str, Any] = {}
        if spec.model is not None:
            update["model"] = spec.model
        if spec.effort is not None:
            update["effort"] = spec.effort
        if update:
            cfg = cfg.model_copy(update=update)
        effective_model = cfg.model.strip() or default_model(spec.config.claude.use_bedrock)
        return PydanticAiRunner(
            spec.workspace,
            cfg,
            effective_model=effective_model,
            system_append=spec.system_append,
            hidden_env=spec.hidden_env,
        )

    def failure_hint(self, error: str, config: Config) -> str:
        """Return user-facing guidance when a Pydantic AI session fails.

        Args:
            error: Error text raised by the runner.
            config: Active session configuration.

        Returns:
            Guidance message naming model string / provider API key or sandbox settings.
        """
        lowered = error.lower()
        if "bwrap" in lowered or "sandbox" in lowered:
            return (
                "Install `bubblewrap` (`bwrap`) or set `pydantic_ai.sandbox_fail_if_unavailable` "
                "to false if unprivileged user namespaces are unavailable on this host."
            )
        model = config.pydantic_ai.model.strip() or default_model(config.claude.use_bedrock)
        return (
            f"Check `pydantic_ai.model` ({model!r}) and ensure the provider's API key is set "
            "in calu's environment or `~/.config/calu/.env`."
        )

    def login_hint(self, text: str, config: Config) -> str:
        """Detect an authentication error in assistant or failure text.

        Args:
            text: Assistant text or failed turn result text.
            config: Active session configuration.

        Returns:
            Warning text when `text` looks like a missing/invalid provider key, else `""`.
        """
        _ = config
        lowered = text.lower()
        if "api_key" in lowered or "authentication" in lowered or "unauthorized" in lowered:
            return (
                "The model provider rejected authentication. Check the provider API key for "
                "`pydantic_ai.model` in your environment or `~/.config/calu/.env`."
            )
        return ""

    def start_warnings(
        self,
        config: Config,
        *,
        environ: Mapping[str, str] | None = None,
        workspace: Path | None = None,
        protection: Any = None,
    ) -> list[str]:
        """Return start-up warnings for a Pydantic AI session.

        Checks the configured provider's API key (using `PROVIDER_KEYS_BY_PREFIX` without
        importing `pydantic_ai`) and bubblewrap sandbox availability.

        Args:
            config: Session configuration.
            environ: Optional environment mapping; None uses `os.environ`.
            workspace: Unused workspace path.
            protection: Unused login protection metadata.

        Returns:
            List of human-readable warning strings.
        """
        _ = (workspace, protection)
        env = os.environ if environ is None else environ
        warnings: list[str] = []

        model = config.pydantic_ai.model.strip() or default_model(config.claude.use_bedrock)
        prefix = model.partition(":")[0]
        if prefix == "openai-chatgpt":
            warnings.append(
                "Model prefix 'openai-chatgpt' requires an OAuth credential store that is not "
                "yet wired into calu (PLAN.md Q37); use an API-key provider model string instead."
            )
        elif prefix and prefix not in KEYLESS_PREFIXES and prefix in PROVIDER_KEYS_BY_PREFIX:
            keys = PROVIDER_KEYS_BY_PREFIX[prefix]
            if not any(env.get(k) for k in keys):
                warnings.append(
                    f"{' or '.join(keys)} is not set, but pydantic_ai.model uses provider "
                    f"{prefix!r} ({model!r}). Set the key in your environment or "
                    "`~/.config/calu/.env`."
                )

        if not config.pydantic_ai.sandbox:
            warnings.append(
                "Pydantic AI's command sandbox is off (pydantic_ai.sandbox false): `shell` "
                "commands run with the full rights of the OS user."
            )
        else:
            probe_ws = workspace if workspace is not None else Path.cwd()
            ok, reason = probe_sandbox(probe_ws, network=config.pydantic_ai.sandbox_network)
            if not ok:
                warnings.append(
                    f"Pydantic AI's bubblewrap sandbox is unavailable ({reason}); "
                    + (
                        "shell commands will be refused (sandbox_fail_if_unavailable is true)."
                        if config.pydantic_ai.sandbox_fail_if_unavailable
                        else "shell commands will fall back to running unsandboxed."
                    )
                )
        return warnings


PYDANTIC_AI_HARNESS = PydanticAiHarness()
"""Singleton `Harness` adapter for calu's Pydantic AI coding harness."""
