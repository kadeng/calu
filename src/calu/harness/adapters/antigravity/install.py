"""Host installation details for Antigravity CLI (`agy`)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from calu.harness.adapters.antigravity import gemini_dir

if TYPE_CHECKING:
    from calu.config import Config

TESTED_VERSION_PREFIXES: tuple[str, ...] = ("1.6.",)
"""`agy --version` prefixes tested with this adapter."""


def agy_cli_path(configured: str | None = None) -> str:
    """Locate the `agy` executable on this machine.

    Args:
        configured: Optional explicit path from `antigravity.cli_path`.

    Returns:
        Resolved path to `agy`, or `"agy"` if not found on `PATH`.
    """
    if configured:
        return str(Path(configured).expanduser())
    return shutil.which("agy") or "agy"


def agy_version(executable: str | None = None) -> str | None:
    """Query `agy --version` and return the stripped version string, or None on error.

    Args:
        executable: Path to `agy`; defaults to `agy_cli_path()`.

    Returns:
        Version string (e.g. `"1.6.1"`), or None if `agy` could not be executed.
    """
    exe = agy_cli_path(executable)
    try:
        proc = subprocess.run(
            [exe, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return None
    if proc.returncode != 0:
        return None
    line = (proc.stdout or proc.stderr).strip().splitlines()
    return line[0].strip() if line else None


def is_version_tested(version: str) -> bool:
    """Return True if `version` starts with one of `TESTED_VERSION_PREFIXES`.

    Args:
        version: Version string reported by `agy --version` or ACP `agentInfo.version`.

    Returns:
        True when the version matches a tested release series.
    """
    return any(version.startswith(prefix) for prefix in TESTED_VERSION_PREFIXES)


class AntigravityInstallation:
    """`Installation` implementation for Antigravity CLI (`agy`)."""

    def executable(self, configured: str | None = None) -> str:
        """Locate the `agy` executable without importing heavy packages.

        Args:
            configured: Optional explicit path override.

        Returns:
            Path to `agy`.
        """
        return agy_cli_path(configured)

    def user_home(self, state_root: Path, uid: int) -> Path:
        """Return the calu-managed `--gemini-dir` allocated for a bare numeric `uid`.

        Args:
            state_root: Root of calu's state directory.
            uid: Numeric POSIX user id.

        Returns:
            `<state_root>/antigravity/<uid>`.
        """
        return state_root / "antigravity" / str(uid)

    def config_env(self, home: Path) -> dict[str, str]:
        """Return environment variables pointing Antigravity at `home`.

        Args:
            home: Target user's home directory.

        Returns:
            Empty mapping (`agy acp` receives `--gemini-dir` on the command line instead).
        """
        _ = home
        return {}

    def permission_mode_line(
        self, config: Config, home: Path | None = None, workspace: Path | None = None
    ) -> tuple[bool, str]:
        """Describe Antigravity's enforced approval mode for `calu doctor`.

        Args:
            config: Session configuration.
            home: Unused.
            workspace: Unused.

        Returns:
            `(True, description)` indicating strict ACP + hook gating.
        """
        _ = (config, home, workspace)
        return (
            True,
            'toolPermission "strict" (enforced in calu\'s --gemini-dir): every tool call goes '
            "through calu-hook and fails closed via ACP session/request_permission.",
        )

    def expected_permission_mode(
        self, config: Config, home: Path | None = None, workspace: Path | None = None
    ) -> tuple[str, str]:
        """Return the expected mode name and source for Antigravity sessions.

        Args:
            config: Session configuration.
            home: Unused.
            workspace: Unused.

        Returns:
            `("strict", "calu's --gemini-dir")`.
        """
        _ = (config, home, workspace)
        return ("strict", "calu's --gemini-dir")

    def settings_sandbox_findings(
        self, config: Config, home: Path | None = None, workspace: Path | None = None
    ) -> list[tuple[str, list[str]]]:
        """Return Antigravity workspace settings findings (e.g. `.agents/hooks.json`).

        Args:
            config: Session configuration.
            home: Unused.
            workspace: Optional workspace directory to inspect.

        Returns:
            List of `(label, notes)` pairs; empty when no conflicting file exists.
        """
        _ = (config, home)
        if workspace is None:
            return []
        hooks_file = workspace / ".agents" / "hooks.json"
        if hooks_file.is_file():
            return [
                (
                    ".agents/hooks.json",
                    [
                        "workspace defines Antigravity hooks; calu uses a random hook name and "
                        'enforces toolPermission "strict" as a fail-closed second gate'
                    ],
                )
            ]
        return []

    def token_present(self, home: Path | None = None) -> bool:
        """Return True if the user's `agy` OAuth token file exists.

        Args:
            home: Optional home directory override.

        Returns:
            True if `<home>/.gemini/antigravity-cli/antigravity-oauth-token-unified` exists.
        """
        return gemini_dir.user_token_path(home).exists()


ANTIGRAVITY_INSTALLATION = AntigravityInstallation()
"""Singleton `Installation` instance for Antigravity CLI."""
