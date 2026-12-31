"""Where the codalu program is, and whether calu can talk to it.

calu looks in two places and nowhere else: the path the setting `honesty.codalu.binary`
names, else the program shipped inside calu's package (`SHIPPED`). It reads no environment
variable, does not search the `PATH` and does not look into the checkout. So a `codalu`
that the supervised agent built or put on the path never answers for calu.

Before the first request calu compares the program's protocol version with the one this
code was written for (`PROTOCOL_VERSION`). codalu raises that number with every change to
its requests, its replies or their meaning, and a test in `lib/codalu` ties the request
schema to it. On another version calu does not use the program at all.
"""

import subprocess
from pathlib import Path

from calu import asuser
from calu.refindex.launch import Launcher

PROTOCOL_VERSION = 5
"""The version of codalu's protocol that `calu.codalu` speaks (`codalu protocol-version`)."""

SHIPPED = Path(__file__).resolve().parent.parent / "_bin" / "codalu"
"""Where an installation of calu keeps its own codalu program."""

VERSION_TIMEOUT_S = 10.0
"""Longest the program may take to print its protocol version."""


def locate(setting: str) -> Path | None:
    """Find the codalu program for a session.

    Args:
        setting: The value of `honesty.codalu.binary`; "" for calu's own program.

    Returns:
        The path the setting names (a leading "~" expands via `calu.asuser.expanduser`),
        else `SHIPPED`; None if that is no file.
    """
    path = asuser.expanduser(setting.strip()) if setting.strip() else SHIPPED
    return path if path.is_file() else None


def unusable(binary: Path, root: Path, launcher: Launcher) -> str:
    """Say why calu cannot use a codalu program, after asking it for its protocol version.

    Side effects: runs `<binary> protocol-version` once, started as `launcher` decides, for
    at most `VERSION_TIMEOUT_S`.

    Args:
        binary: The program.
        root: The checkout the program is to read later; the launcher's project directory.
        launcher: Decides the user, the environment and the sandbox of the start.

    Returns:
        "" if the program speaks `PROTOCOL_VERSION`. Otherwise the reason: it could not be
        started, it failed, or it speaks another version.
    """
    launch = launcher((str(binary), "protocol-version"), root)
    try:
        done = subprocess.run(
            launch.command,
            capture_output=True,
            text=True,
            timeout=VERSION_TIMEOUT_S,
            check=False,
            **launch.options,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"`{binary}` could not be started ({exc})"
    said = done.stdout.strip()
    if done.returncode != 0 or not said.isdigit():
        return f"`{binary} protocol-version` failed (exit status {done.returncode})"
    if int(said) != PROTOCOL_VERSION:
        return (
            f"`{binary}` speaks protocol version {said}; this calu needs version {PROTOCOL_VERSION}"
        )
    return ""
