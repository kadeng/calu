"""Finding the Antigravity CLI program (`agy`) and judging its version."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from typing import Any

from calu import asuser
from calu.paths import INSIDE_SESSION_ENV

AGY_KEEP = ("AGY_*", "ANTIGRAVITY_*", "CALU_AGY_HOOK_*", INSIDE_SESSION_ENV)
"""The variables `agy` keeps as another user, besides `calu.launch.BASE_KEEP`: its own
settings, and what calu sets for it and its hook command."""

TESTED_VERSION_PREFIXES: tuple[str, ...] = ("1.6.",)
"""`agy --version` prefixes tested with this adapter."""


def agy_cli_path(configured: str | None = None) -> str:
    """Locate the `agy` executable on this machine.

    Side effect, without a configured path: that of `calu.asuser.login_path`, which with calu as
    root for a user starts the user's login shell and can block for `calu.asuser.LOGIN_SHELL_S`.

    Args:
        configured: Optional explicit path from `antigravity.cli_path`; `~` is the home of the
            user the agent runs as.

    Returns:
        The configured path; else the `agy` on the agent's `PATH` (`calu.asuser.login_path`);
        else `~/.local/bin/agy`, where its installer puts it; `"agy"` if there is none.
    """
    if configured:
        return str(asuser.expanduser(configured))
    installed = asuser.home() / ".local" / "bin" / "agy"
    found = shutil.which("agy", path=asuser.login_path())
    return found or (str(installed) if installed.is_file() else "agy")


def agy_start(environ: Mapping[str, str], pass_env: Sequence[str] = ()) -> dict[str, Any]:
    """Return the keyword arguments that start `agy` as the user the agent runs as.

    Side effect: that of `calu.asuser.agent`, which can start the user's login shell.

    Args:
        environ: The environment it is to have.
        pass_env: Names of further variables it keeps as another user.

    Returns:
        As `calu.asuser.agent`.
    """
    return asuser.agent(environ, (*AGY_KEEP, *pass_env))


def agy_version(executable: str) -> str | None:
    """Ask `agy --version`, for at most ten seconds, as the user the agent runs as.

    With calu as root for a user, `agy_start` first asks the user's login shell for its `PATH`,
    which can take `calu.asuser.LOGIN_SHELL_S` more.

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
            **agy_start(os.environ),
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
