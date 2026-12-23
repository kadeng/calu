"""Finding the Antigravity CLI program (`agy`) and judging its version."""

from __future__ import annotations

import shutil
import subprocess

from calu import asuser

TESTED_VERSION_PREFIXES: tuple[str, ...] = ("1.6.",)
"""`agy --version` prefixes tested with this adapter."""


def agy_cli_path(configured: str | None = None) -> str:
    """Locate the `agy` executable on this machine.

    Args:
        configured: Optional explicit path from `antigravity.cli_path`; `~` is the home of the
            user the agent runs as.

    Returns:
        The configured path; else the `agy` on `PATH`; else `~/.local/bin/agy`, where its
        installer puts it and where sudo's `PATH` does not look; `"agy"` if there is none.
    """
    if configured:
        return str(asuser.expanduser(configured))
    installed = asuser.home() / ".local" / "bin" / "agy"
    return shutil.which("agy") or (str(installed) if installed.is_file() else "agy")


def agy_version(executable: str) -> str | None:
    """Ask `agy --version`, for at most ten seconds, as the user the agent runs as.

    Args:
        executable: Path to `agy` (`agy_cli_path`).

    Returns:
        Version string (e.g. `"1.6.1"`), or None if `agy` could not be run.
    """
    try:
        done = subprocess.run(
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
            **asuser.child(),
        )
    except OSError, subprocess.SubprocessError:
        return None
    return done.stdout.strip() or None


def is_version_tested(version: str) -> bool:
    """Return True if `version` starts with one of `TESTED_VERSION_PREFIXES`.

    Args:
        version: Version string reported by `agy --version` or ACP `agentInfo.version`.

    Returns:
        True when the version matches a tested release series.
    """
    return version.startswith(TESTED_VERSION_PREFIXES)
