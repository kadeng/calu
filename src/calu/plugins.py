"""The Claude Code plugins calu carries in its package (requirement 106).

The package has two plugins. Each is a directory below `calu/defaults/plugins/` that Claude
Code loads with `--plugin-dir` (the Agent SDK's `plugins` option):

    code-honesty   the skill for writing honest code; every calu session gets it. Its files
                   name neither calu nor its cover name, because a supervised agent reads them
    calu-setup     the skills for setting up calu (containers, configuration); only
                   `calu wizard` loads it. That Claude Code session is not supervised by
                   calu, and the person approves every command and every write

Imports nothing from calu, so that the session runner and the command line can use it.
"""

from __future__ import annotations

from pathlib import Path

HONESTY = "code-honesty"
"""The plugin every calu session gets."""

SETUP = "calu-setup"
"""The plugin of `calu wizard`."""

ROOT = Path(__file__).resolve().parent / "defaults" / "plugins"
"""Where the plugins' directories are in the installed package."""


def plugin_dir(name: str) -> Path:
    """Return the directory of one of calu's plugins.

    Args:
        name: `HONESTY` or `SETUP`.

    Returns:
        The plugin's directory, which holds `.claude-plugin/plugin.json`.

    Raises:
        FileNotFoundError: If calu's package has no such plugin.
    """
    path = ROOT / name
    if not (path / ".claude-plugin" / "plugin.json").is_file():
        raise FileNotFoundError(f"calu's package has no plugin {name!r} in {ROOT}")
    return path
