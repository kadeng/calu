"""The directory calu gives Antigravity CLI for its settings, hooks and conversations.

`agy acp --gemini-dir DIR` reads everything from `DIR`, so calu writes nothing into the
project or into the user's own `~/.gemini`. All of a user's sessions on Antigravity share one
directory (`45923e43:agent/records/notes/harness-abstraction-design.md` §10.3 and §13 Q6):

    antigravity-cli/settings.json    "toolPermission": "strict": agy asks calu over ACP before
                                     every tool call, also when a hook failed
    antigravity-cli/<token files>    links to the user's own login
    config/hooks.json                the hook commands, under a name nobody guesses: a hook of
                                     the same name in the project's `.agents/hooks.json` would
                                     replace calu's
    config/skills/honest-code        a link to the skill calu ships
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shlex
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any

from calu import asuser
from calu.plugins import HONESTY as HONESTY_PLUGIN
from calu.plugins import plugin_dir

TOKEN_FILES = ("antigravity-oauth-token-unified", "antigravity-oauth-token")
"""The names `agy` reads its login from: the first on a normal machine, the second where it
detects a container."""

PRE_TOOL_TIMEOUT_S = 86400
"""Hook time limit for `PreToolUse` and `PostToolUse`: one day, because both may wait for a
person. `agy` goes on without an answer when it runs out."""

SHORT_TIMEOUT_S = 300
"""Hook time limit for `PreInvocation` and `Stop`, where nobody is asked."""


def default_gemini_dir() -> Path:
    """Return calu's directory for `agy` below the user's state directory.

    Returns:
        `$XDG_STATE_HOME/calu/antigravity`, by default `~/.local/state/calu/antigravity`. With
        calu as root for a user that is below `calu.asuser.state_home`.
    """
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state).expanduser() if state else Path.home() / ".local" / "state"
    return base / "calu" / "antigravity"


def user_login(home: Path | None = None) -> Path | None:
    """Find the login file that `agy login` wrote.

    Args:
        home: The user's home directory; None uses `calu.asuser.home()`.

    Returns:
        The first of `TOKEN_FILES` that exists in `~/.gemini/antigravity-cli`, or None.
    """
    directory = (home or asuser.home()) / ".gemini" / "antigravity-cli"
    return next((directory / name for name in TOKEN_FILES if (directory / name).exists()), None)


def default_hook_command() -> str:
    """Build the shell command `hooks.json` runs for every hook.

    Returns:
        The hook module, run by this process's interpreter. `-I` keeps the directory `agy`
        starts it in, and the user's Python settings, out of the module path.
    """
    return f"{shlex.quote(sys.executable)} -I -m calu.harness.adapters.antigravity.hook"


def _write_private(path: Path, text: str) -> None:
    """Write a file that only the user can read, replacing it in one step.

    Args:
        path: Target file path (its directory must exist).
        text: The content.
    """
    new = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(new, path)


def _hook_name(config_dir: Path) -> str:
    """Return the name of calu's hooks in this directory, made up at the first call.

    Side effect: keeps the name in `<config_dir>/.hook-name`.

    Args:
        config_dir: The `config` directory.

    Returns:
        `gate-` and 16 random hexadecimal digits.
    """
    marker = config_dir / ".hook-name"
    if not marker.exists():
        _write_private(marker, f"gate-{secrets.token_hex(8)}\n")
    return marker.read_text(encoding="utf-8").strip()


def _link(link: Path, target: Path) -> None:
    """Make `link` point to `target`, unless a newer file took the link's place.

    `agy` renews a login by writing a new file and renaming it. That replaces the link by a
    file, and the renewed login must not be thrown away for the older one.

    Several sessions share the directory and can start at the same moment, and a running `agy`
    reads it. So a link that is right is left alone, and another one is replaced in one step:
    nobody finds the name missing.

    Args:
        link: Where the link goes.
        target: What it points to.
    """
    if link.is_symlink():
        if link.readlink() == target:
            return
    elif link.exists() and link.stat().st_mtime > target.stat().st_mtime:
        return
    new = link.with_name(f".{link.name}.{secrets.token_hex(6)}.tmp")
    new.symlink_to(target)
    new.replace(link)


def delete_conversation(directory: Path, conversation: str) -> None:
    """Delete a closed conversation of `agy` that nobody will open again.

    `agy conversations clean` reads the user's own directory only, and `agy acp` has no request
    for it. Side effects: removes the conversation's files and folders below `directory`. The
    name stays in `agy`'s list of summaries. A file that cannot be removed is left.

    Args:
        directory: The directory `agy` runs with (`prepare_gemini_dir`).
        conversation: The conversation's id. One that is no UUID is left alone, because it
            becomes a part of a path.
    """
    try:
        name = str(uuid.UUID(conversation))
    except ValueError:
        return
    cli_dir = directory / "antigravity-cli"
    for suffix in (".db", ".db-wal", ".db-shm"):
        with contextlib.suppress(OSError):
            (cli_dir / "conversations" / f"{name}{suffix}").unlink()
    with contextlib.suppress(OSError):
        (cli_dir / "annotations" / f"{name}.pbtxt").unlink()
    shutil.rmtree(cli_dir / "brain" / name, ignore_errors=True)


def prepare_gemini_dir(
    directory: Path | None = None, *, hook_command: str | None = None, home: Path | None = None
) -> Path:
    """Create calu's directory for `agy`, or bring it up to date.

    Side effects: writes the settings and the hooks and links the login and the skill, as the
    module's docstring lists them. A missing login is no error here; `agy` then says so.

    Args:
        directory: The directory, which may start with "~"; None uses `default_gemini_dir()`.
        hook_command: Shell command of the hooks; None uses `default_hook_command()`.
        home: The user's home directory, where the login is; None uses `calu.asuser.home()`.

    Returns:
        The directory.
    """
    root = default_gemini_dir() if directory is None else asuser.expanduser(str(directory))
    cli_dir, config_dir = root / "antigravity-cli", root / "config"
    for each in (root, cli_dir, config_dir, config_dir / "skills"):
        each.mkdir(parents=True, exist_ok=True)
        each.chmod(0o700)
    _write_private(cli_dir / "settings.json", json.dumps({"toolPermission": "strict"}) + "\n")

    def hook(timeout: int) -> dict[str, Any]:
        """Describe calu's hook command.

        Args:
            timeout: Its time limit in seconds.

        Returns:
            The entry for `hooks.json`.
        """
        command = hook_command or default_hook_command()
        return {"type": "command", "command": command, "timeout": timeout}

    tool_hook = [{"matcher": "*", "hooks": [hook(PRE_TOOL_TIMEOUT_S)]}]
    hooks = {
        "PreToolUse": tool_hook,
        "PostToolUse": tool_hook,
        "PreInvocation": [hook(SHORT_TIMEOUT_S)],
        "Stop": [hook(SHORT_TIMEOUT_S)],
    }
    _write_private(
        config_dir / "hooks.json", json.dumps({_hook_name(config_dir): hooks}, indent=2) + "\n"
    )
    login = user_login(home)
    if login is not None:
        for name in TOKEN_FILES:
            _link(cli_dir / name, login)
    _link(
        config_dir / "skills" / "honest-code", plugin_dir(HONESTY_PLUGIN) / "skills" / "honest-code"
    )
    return root
