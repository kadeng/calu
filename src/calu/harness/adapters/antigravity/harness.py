"""`AntigravityHarness`: the `Harness` adapter for Google's Antigravity CLI (`agy`)."""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from calu import asuser
from calu.config import Config
from calu.harness.adapters.antigravity import rules
from calu.harness.adapters.antigravity.acp_runner import (
    ANTIGRAVITY_CAPABILITIES,
    AntigravityRunner,
)
from calu.harness.adapters.antigravity.config import ANTIGRAVITY_SETTINGS_BRIDGE
from calu.harness.adapters.antigravity.gemini_dir import user_login
from calu.harness.adapters.antigravity.install import (
    TESTED_VERSION_PREFIXES,
    agy_cli_path,
    agy_version,
    is_version_tested,
)
from calu.harness.adapters.antigravity.vocabulary import ANTIGRAVITY_VOCABULARY
from calu.harness.api.conversations import ConversationArchive
from calu.harness.api.harness import BriefingTerms, Capabilities, Installation, SessionSpec
from calu.harness.api.runner import Runner
from calu.harness.api.settings import SettingsBridge
from calu.harness.api.tools import ToolVocabulary
from calu.reporting import system_prompt_part


def _login_advice(config: Config) -> str:
    """Say how to sign in as the user the agent runs as.

    Args:
        config: Session configuration.

    Returns:
        One sentence with the command. With calu as root it is one that root can run for the
        user, because `agy` looks for the login in that user's home.
    """
    run_as = asuser.active()
    if run_as is None:
        return "Run `agy login` in a terminal."
    program = shlex.quote(agy_cli_path(config.antigravity.cli_path))
    return (
        f"Run `sudo -u '#{run_as.uid}' env HOME={shlex.quote(run_as.home)} {program} login` in "
        "a terminal."
    )


class AntigravityHarness:
    """`Harness` adapter for Antigravity CLI (`agy acp` with calu's hook command)."""

    name: str = "antigravity"
    agent_name: str = "Antigravity"
    product_name: str = "Antigravity CLI"
    terms: BriefingTerms = BriefingTerms(
        edit_tools="edit_file and write_file",
        refusal='as "tool call denied by pre-tool hook"',
        remarks=(
            "Notes and remarks in system messages between your steps, the settings note among\n"
            "  them"
        ),
        channel="Antigravity CLI's hooks and calu's own connection to it",
    )
    tools: ToolVocabulary = ANTIGRAVITY_VOCABULARY
    settings: SettingsBridge = ANTIGRAVITY_SETTINGS_BRIDGE
    conversations: ConversationArchive | None = None
    installation: Installation | None = None
    open_question_engine: Any | None = None

    def capabilities(self, config: Config) -> Capabilities:
        """Return baseline capabilities of the Antigravity adapter under `config`.

        Args:
            config: Session configuration.

        Returns:
            `Capabilities` instance reflecting `config.antigravity.sandbox`.
        """
        return replace(ANTIGRAVITY_CAPABILITIES, own_sandbox=config.antigravity.sandbox)

    def runner(self, spec: SessionSpec) -> Runner:
        """Build a fresh `AntigravityRunner` from `spec`.

        Args:
            spec: Session launch specification.

        Returns:
            The runner. The instruction for the report level follows calu's briefing in the
            system prompt.
        """
        cfg = spec.config.antigravity
        parts = (spec.system_append, system_prompt_part(cfg.report_verbosity))
        return AntigravityRunner(
            spec.workspace,
            cfg,
            system_append="\n\n".join(part for part in parts if part),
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
        return self.login_hint(error, config) or (
            "Check that `agy` is installed and signed in (`agy --version`, `agy login --status`)."
        )

    def login_hint(self, text: str, config: Config) -> str:
        """Detect an unauthenticated-CLI message in assistant or error text.

        Args:
            text: Assistant text or failed turn result text.
            config: Active session configuration.

        Returns:
            Warning text if `text` indicates missing `agy` login, else `""`.
        """
        lowered = text.lower()
        if any(sign in lowered for sign in ("agy login", "not logged in", "unauthenticated")):
            return f"Antigravity CLI is not signed in. {_login_advice(config)} Then restart."
        return ""

    def missing(self, config: Config, environ: Mapping[str, str] | None = None) -> list[str]:
        """Say whether `agy`, a tested version of it, or its login is missing.

        Args:
            config: Session configuration.
            environ: Unused.

        Returns:
            One sentence per missing thing.
        """
        _ = environ
        version = agy_version(agy_cli_path(config.antigravity.cli_path))
        found: list[str] = []
        if version is None:
            found.append("Antigravity CLI (`agy`) was not found, or it does not run.")
        elif not is_version_tested(version):
            tested = ", ".join(f"{prefix}x" for prefix in TESTED_VERSION_PREFIXES)
            found.append(
                f"Antigravity CLI {version} is not a version calu runs (it runs {tested})."
            )
        if user_login() is None:
            found.append(f"Antigravity CLI has no login. {_login_advice(config)}")
        return found

    def unread_instructions(self, workspace: Path, config: Config) -> str:
        """Say what of `AGENTS.md` and `GEMINI.md` the agent would not get.

        Args:
            workspace: The project directory.
            config: Unused.

        Returns:
            As `rules.unread`: calu passes on what `agy` cuts off, up to a limit of its own.
        """
        _ = config
        return rules.unread(workspace)

    def start_warnings(
        self,
        config: Config,
        *,
        environ: Mapping[str, str] | None = None,
        workspace: Path | None = None,
    ) -> list[str]:
        """Return Antigravity-specific start-up warnings.

        Args:
            config: Session configuration.
            environ: Unused.
            workspace: The project directory; its own hooks are named.

        Returns:
            What is missing, and whether the project has hooks of its own.
        """
        warnings = self.missing(config, environ)
        if workspace is not None and (workspace / ".agents" / "hooks.json").is_file():
            warnings.append(
                "This project has Antigravity hooks of its own (.agents/hooks.json). They run "
                "beside calu's, with your rights and unchecked."
            )
        return warnings


ANTIGRAVITY_HARNESS = AntigravityHarness()
"""Singleton `Harness` adapter for Antigravity CLI."""
