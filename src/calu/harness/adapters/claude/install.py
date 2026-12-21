"""Claude Code installation helpers: executable lookup, user home, and config env.

Importing this module never imports `claude_agent_sdk`; `claude_path` locates the bundled
binary via `importlib.util.find_spec` only.
"""

import importlib.util
import shutil
from pathlib import Path
from typing import Any

from calu.launch import LaunchError


def claude_path(configured: str | None) -> str:
    """Return the Claude Code executable calu starts.

    Args:
        configured: `CALU_CLAUDE_PATH` of this machine (`calu.config.claude_cli_path`), or
            None.

    Returns:
        `configured` if set; else the executable bundled with the Agent SDK; else the `claude`
        found on `PATH`.

    Raises:
        LaunchError: If none of the three exists.
    """
    if configured:
        return configured
    # Only located, not imported: importing the SDK takes several hundred milliseconds, and
    # `calu doctor`, `calu ide` and the launcher only need to know where its files are.
    spec = importlib.util.find_spec("claude_agent_sdk")
    if spec is not None and spec.origin:
        bundled = Path(spec.origin).parent / "_bundled" / "claude"
        if bundled.is_file():
            return str(bundled)
    found = shutil.which("claude")
    if found is None:
        raise LaunchError(
            "no Claude Code executable was found (set CALU_CLAUDE_PATH in calu's env file)"
        )
    return found


class ClaudeInstallation:
    """`Installation` adapter for Claude Code."""

    def executable(self, configured: str | None = None) -> str:
        """Locate the Claude Code binary without importing `claude_agent_sdk`.

        Args:
            configured: Optional explicit path override (`CALU_CLAUDE_PATH`).

        Returns:
            Path to the `claude` binary.

        Raises:
            LaunchError: If no executable is found.
        """
        return claude_path(configured)

    def user_home(self, state_root: Path, uid: int) -> Path:
        """Return the home directory calu allocates for a bare numeric `uid`.

        Args:
            state_root: Root of calu's state directory (e.g. `/var/lib/calu`).
            uid: Numeric POSIX user id.

        Returns:
            `<state_root>/claude/<uid>`.
        """
        return state_root / "claude" / str(uid)

    def config_env(self, home: Path) -> dict[str, str]:
        """Return environment variables pointing Claude Code at `home`.

        Args:
            home: Target user's home directory.

        Returns:
            `{"CLAUDE_CONFIG_DIR": "<home>/.claude"}`.
        """
        return {"CLAUDE_CONFIG_DIR": str(home / ".claude")}

    def permission_mode_line(
        self, config: Any, home: Path | None = None, workspace: Path | None = None
    ) -> tuple[bool, str]:
        """Describe the expected Claude Code permission mode for `calu doctor`.

        Args:
            config: Session configuration.
            home: Optional user home directory.
            workspace: Optional workspace directory.

        Returns:
            `(is_auto, description_line)`.
        """
        from calu.harness.adapters.claude import preflight as claude_preflight

        return claude_preflight.permission_mode_line(config, home, workspace)

    def expected_permission_mode(
        self, config: Any, home: Path | None = None, workspace: Path | None = None
    ) -> tuple[str, str]:
        """Return the expected Claude Code permission mode and its source phrase.

        Args:
            config: Session configuration.
            home: Optional user home directory.
            workspace: Optional workspace directory.

        Returns:
            `(mode, source_phrase)`.
        """
        from calu.harness.adapters.claude import preflight as claude_preflight

        return claude_preflight.expected_permission_mode(config, home, workspace)

    def settings_sandbox_findings(
        self, config: Any, home: Path | None = None, workspace: Path | None = None
    ) -> list[tuple[str, list[str]]]:
        """List Claude Code settings-file sandbox entries beyond calu's configuration.

        Args:
            config: Session configuration.
            home: Optional user home directory.
            workspace: Optional workspace directory.

        Returns:
            `(label, entries)` pairs.
        """
        from calu.harness.adapters.claude import preflight as claude_preflight

        return claude_preflight.settings_file_sandbox_findings(config, home, workspace)
