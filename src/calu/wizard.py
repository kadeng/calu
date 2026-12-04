"""`calu wizard`: Claude Code's own terminal UI with calu's setup skills (requirement 106).

Every command and every write waits for the person's approval, unless the person selects
"accept edits" (below).

It is not a calu session. No checker runs, and it uses neither calu's database nor its
logins. Claude Code starts as the user who runs the command, with that user's own Claude
Code login, in the current directory. It gets:

- the plugin `calu-setup` (`--plugin-dir`): the skills for calu in a container and for
  calu's configuration, which name calu freely, since no supervised agent reads them;
- no settings file of the user or of the project (`--setting-sources ""`), so that no allow
  rule there approves a step by itself. This also keeps out the project's AGENTS.md and
  CLAUDE.md and the user's CLAUDE.md. `QUIET` keeps them and auto-memory out as well, should
  a later Claude Code load them otherwise. The wizard's instructions are then the only ones;
- the permission mode `manual`, and settings (`LOCKED`) that disable auto mode and the bypass
  of permission prompts, so that neither can be switched on during the session. Shift+Tab
  can still select "accept edits", which approves file edits, never commands.

Steps that need the calu user password, a key or sudo are the person's: the skills say so.
"""

from __future__ import annotations

import json
import os
import shlex
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from calu import plugins

LOCKED = {
    "permissions": {
        "defaultMode": "default",
        "disableAutoMode": "disable",
        "disableBypassPermissionsMode": "disable",
    }
}
"""Settings given with `--settings`: they apply even with no setting sources, and keep auto
mode and the bypass of permission prompts off for the whole session (measured with Claude
Code 2.1.319: a start in "auto" or "bypassPermissions" came up in "default")."""

QUIET = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
"""Variables added to Claude Code's environment: no CLAUDE.md, AGENTS.md or auto-memory of
the user or the project, so that the wizard's own instructions are the only ones. Measured
with Claude Code 2.1.319: `--setting-sources ""` alone already kept the project's AGENTS.md
and CLAUDE.md and the user's CLAUDE.md out of the requests; these keep them out if a later
version loads them otherwise."""

OPENING = (
    "Ask me what I want to set up with calu (calu in a container, or calu's configuration), "
    "then follow the matching skill of the plugin calu-setup."
)
"""The first message when the person gives none."""


def context(honesty_skill: Path) -> str:
    """Write what the session's system prompt is told about this session.

    Args:
        honesty_skill: The directory of the code-honesty skill that calu's sessions get.

    Returns:
        The text appended to Claude Code's system prompt.
    """
    return (
        "This session was started with `calu wizard`, to set up or configure calu with the "
        "person. It is not a calu session and calu does not check its steps: the person "
        "approves every command and every write. Never ask for, read, type or store a "
        "password or a key; hand every step that needs one to the person. "
        f"The code-honesty skill that calu gives its sessions is in {honesty_skill}."
    )


def command(claude: str, request: str | None) -> list[str]:
    """Build the command line of Claude Code for `calu wizard`.

    Args:
        claude: The Claude Code executable.
        request: The first message; None for `OPENING`.

    Returns:
        The argument list, with the program first.

    Raises:
        FileNotFoundError: If calu's package lacks one of its plugins.
    """
    setup = plugins.plugin_dir(plugins.SETUP)
    honesty = plugins.plugin_dir(plugins.HONESTY) / "skills" / "honest-code"
    return [
        claude,
        "--plugin-dir",
        str(setup),
        "--setting-sources",
        "",
        "--permission-mode",
        "manual",
        "--settings",
        json.dumps(LOCKED),
        "--append-system-prompt",
        context(honesty),
        request or OPENING,
    ]


def start(
    words: Sequence[str],
    claude: str,
    environment: Mapping[str, str],
    execute: Callable[[str, list[str], Mapping[str, str]], object] = os.execve,
    say: Callable[[str], None] = print,
) -> None:
    """Replace this process with Claude Code as `calu wizard` starts it.

    Side effects: prints the command line (the appended system prompt's text shown as
    "..."), then `execute` replaces the process.

    Args:
        words: The first message as words of the command line; empty for `OPENING`.
        claude: The Claude Code executable.
        environment: The environment Claude Code gets, with `QUIET` added (the caller leaves
            out calu's keys).
        execute: Replaces the process (`os.execve`; tests pass a fake that returns).
        say: Prints a line.

    Raises:
        FileNotFoundError: If calu's package lacks one of its plugins.
        OSError: If Claude Code cannot be started.
    """
    args = command(claude, " ".join(words) or None)
    hidden = args.index("--append-system-prompt") + 1
    shown = [*args[:hidden], "...", *args[hidden + 1 :]]
    say(f"calu wizard: {shlex.join(shown)}")
    execute(claude, args, {**environment, **QUIET})
