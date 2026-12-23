"""What calu's own coding agent takes over from a Claude Code that is set up on this machine.

Only with `pydantic_ai.use_claude_settings`, and read once, when a session starts:

    /etc/claude-code/managed-settings.json   ┐
    <project>/.claude/settings.local.json    │ permissions.deny, permissions.ask  ──► ClaudeRules
    <project>/.claude/settings.json          │ autoCompactEnabled, autoCompactWindow,
    ~/.claude/settings.json                  ┘ env (the compaction variables)     ──► the limit
    ~/.claude.json, <project>/.mcp.json        mcpServers                          ──► servers

An MCP server is a program that runs with the user's rights, outside the sandbox of the agent's
commands. So a server of the project's `.mcp.json`, a file that a repository can bring along,
is taken only if the user approved it in Claude Code. The approvals are `enabledMcpjsonServers`
and `enableAllProjectMcpServers` in `~/.claude.json` and in the settings files, except the
project's `.claude/settings.json`, which a repository can bring along too. A refusal
(`disabledMcpjsonServers`) counts from every one of these files, and `disabledMcpServers` in
`~/.claude.json` switches any server off for the project.

Nothing else of the files has an effect: not the `allow` rules
(`calu.harness.pydantic_ai.claude_rules`), the permission mode, the sandbox or the hooks.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from calu.harness.pydantic_ai.claude_rules import ClaudeRule, ClaudeRules, rules_of

MANAGED = Path("/etc/claude-code/managed-settings.json")
"""The settings an administrator wrote for every user of a Linux machine."""

_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
"""`${NAME}` or `${NAME:-default}` in the configuration of a server."""


@dataclass(frozen=True)
class ClaudeSettings:
    """What was found."""

    rules: ClaudeRules
    servers: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    """The MCP servers by name, as `mcpServers` has them, with the variables filled in."""
    compacts: bool = True
    """False if the user switched the automatic compaction off."""
    window: int | None = None
    """The number of tokens the user wants the context window to count as."""
    share: float | None = None
    """The share of that window at which the user wants a compaction."""
    notes: Sequence[str] = ()
    """What was not taken over, and why; one sentence each. Servers that are disabled in Claude
    Code are not named."""


@dataclass(frozen=True)
class _File:
    """One settings file."""

    label: str
    content: Mapping[str, Any]
    base: Path
    """What a leading `/` of a path in its rules stands for."""
    trusted: bool = True
    """Whether the user wrote it, and not a repository."""


def read_claude_settings(
    workspace: Path, environ: Mapping[str, str], home: Path | None = None
) -> ClaudeSettings:
    """Read Claude Code's settings files and MCP servers for a project.

    Args:
        workspace: The project directory.
        environ: The environment of the agent's commands. The variables in a server's
            configuration come from it, so none of calu's own keys can get there.
        home: The user's home directory; None for the one of this process.

    Returns:
        What applies to the agent. A file that is missing counts as empty; one that cannot be
        read is named in `notes`.
    """
    home = home or Path.home()
    moved = environ.get("CLAUDE_CONFIG_DIR")
    claude = Path(moved) if moved else home / ".claude"
    notes: list[str] = []

    def load(path: Path) -> Mapping[str, Any]:
        """Read a JSON object.

        Args:
            path: The file.

        Returns:
            The object; {} if there is none, with a note if the file is broken.
        """
        try:
            content = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError, NotADirectoryError:
            return {}
        except (OSError, ValueError) as exc:
            notes.append(f"{path} could not be read: {exc}")
            return {}
        return content if isinstance(content, dict) else {}

    project = workspace / ".claude"
    files = [
        _File(str(MANAGED), load(MANAGED), workspace),
        _File(".claude/settings.local.json", load(project / "settings.local.json"), workspace),
        _File(".claude/settings.json", load(project / "settings.json"), workspace, trusted=False),
        _File("your settings.json", load(claude / "settings.json"), claude),
    ]
    own = load(claude / ".claude.json" if moved else home / ".claude.json")
    shared = load(workspace / ".mcp.json")

    rules = ClaudeRules(workspace, home, deny=_rules(files, "deny"), ask=_rules(files, "ask"))
    servers = _servers(files, own, shared, workspace, environ, notes)
    return ClaudeSettings(rules, servers, **_compaction(files, environ, notes), notes=tuple(notes))


def _rules(files: Sequence[_File], kind: str) -> list[ClaudeRule]:
    """Collect the rules of one kind from all files.

    Args:
        files: The settings files.
        kind: "deny" or "ask".

    Returns:
        The rules, those of the first file first.
    """
    found: list[ClaudeRule] = []
    for file in files:
        permissions = file.content.get("permissions")
        entries = permissions.get(kind) if isinstance(permissions, dict) else None
        if isinstance(entries, list):
            found += rules_of(entries, file.label, file.base)
    return found


def _names(content: Mapping[str, Any], key: str) -> set[str]:
    """Read a list of server names.

    Args:
        content: A settings file, or a project's part of `~/.claude.json`.
        key: The name of the list.

    Returns:
        The names; empty if there is no such list.
    """
    value = content.get(key)
    return {name for name in value if isinstance(name, str)} if isinstance(value, list) else set()


def _objects(content: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """Read the `mcpServers` of a file.

    Args:
        content: The file, or a project's part of it.

    Returns:
        The servers by name.
    """
    servers = content.get("mcpServers")
    if not isinstance(servers, dict):
        return {}
    return {name: spec for name, spec in servers.items() if isinstance(spec, dict)}


def _servers(
    files: Sequence[_File],
    own: Mapping[str, Any],
    shared: Mapping[str, Any],
    workspace: Path,
    environ: Mapping[str, str],
    notes: list[str],
) -> dict[str, Mapping[str, Any]]:
    """Choose the MCP servers that Claude Code would use in a project.

    Of servers with the same name, the user's own for this project count before those of
    `.mcp.json`, and these before the user's own for every project.

    Args:
        files: The settings files, which say what the user approved.
        own: `~/.claude.json`.
        shared: The project's `.mcp.json`.
        workspace: The project directory.
        environ: Where variables come from.
        notes: Gets a sentence for every server that is left out, except those that are disabled
            in Claude Code.

    Returns:
        The servers by name.
    """
    projects = own.get("projects")
    here = projects.get(str(workspace)) if isinstance(projects, dict) else None
    here = here if isinstance(here, dict) else {}
    trusted = [here, *(file.content for file in files if file.trusted)]
    everything = any(content.get("enableAllProjectMcpServers") is True for content in trusted)
    approved = set().union(*(_names(content, "enabledMcpjsonServers") for content in trusted))
    refused = set().union(
        *(
            _names(content, "disabledMcpjsonServers")
            for content in (here, *(f.content for f in files))
        )
    )
    offered: dict[str, Mapping[str, Any]] = {}
    for name, spec in _objects(shared).items():
        if name in refused:
            continue
        if everything or name in approved:
            offered[name] = spec
        else:
            notes.append(
                f"The MCP server {name} of the project's .mcp.json was not loaded, because you "
                "have not approved it: run `claude` in this project and approve it there."
            )
    found = {**_objects(own), **offered, **_objects(here)}
    chosen: dict[str, Mapping[str, Any]] = {}
    for name, spec in found.items():
        if name in _names(here, "disabledMcpServers"):
            continue
        missing: set[str] = set()
        filled = _fill_in(spec, environ, missing)
        problem = f"{', '.join(sorted(missing))} is not set" if missing else _problem(filled)
        if problem:
            notes.append(f"The MCP server {name} was not loaded: {problem}.")
        else:
            chosen[name] = filled
    return chosen


def _problem(spec: Mapping[str, Any]) -> str:
    """Say why a server cannot be used here.

    Args:
        spec: Its configuration.

    Returns:
        The reason; "" if there is none.
    """
    if spec.get("headersHelper") or spec.get("oauth"):
        return "its login (`headersHelper`, `oauth`) works in Claude Code only"
    if spec.get("type", "stdio") == "stdio" and isinstance(spec.get("command"), str):
        return ""
    if spec.get("type") in ("http", "streamable-http", "sse") and isinstance(spec.get("url"), str):
        return ""
    return f"calu does not know servers of the type {spec.get('type') or 'without a type'}"


def _fill_in(value: Any, environ: Mapping[str, str], missing: set[str]) -> Any:
    """Replace the variables in a server's configuration.

    Args:
        value: The configuration, or a part of it.
        environ: The variables.
        missing: Gets the name of every variable that is not set and has no default.

    Returns:
        A copy with every `${NAME}` and `${NAME:-default}` replaced.
    """
    if isinstance(value, dict):
        return {key: _fill_in(item, environ, missing) for key, item in value.items()}
    if isinstance(value, list):
        return [_fill_in(item, environ, missing) for item in value]
    if not isinstance(value, str):
        return value

    def replace(found: re.Match[str]) -> str:
        """Return the value of one variable.

        Args:
            found: The place where it is named.

        Returns:
            Its value, its default, or "" if it has neither.
        """
        name, default = found.groups()
        if name not in environ and default is None:
            missing.add(name)
        return environ.get(name, default or "")

    return _VARIABLE.sub(replace, value)


def _compaction(
    files: Sequence[_File], environ: Mapping[str, str], notes: list[str]
) -> dict[str, Any]:
    """Read when the user wants a conversation to be compacted.

    Args:
        files: The settings files, the one that counts most first.
        environ: The environment, whose variables count before the files.
        notes: Gets a sentence for a value that is no number.

    Returns:
        The fields `compacts`, `window` and `share` of `ClaudeSettings`.
    """

    def setting(key: str) -> Any:
        """Return a value of the settings files.

        Args:
            key: The setting.

        Returns:
            The first file's that has it; None if no file does.
        """
        return next((f.content[key] for f in files if key in f.content), None)

    def variable(name: str) -> str:
        """Return an environment variable, also one that a settings file sets.

        Args:
            name: The variable.

        Returns:
            Its value; "" if it is not set.
        """
        blocks = [f.content["env"] for f in files if isinstance(f.content.get("env"), dict)]
        return next((str(block[name]) for block in (environ, *blocks) if name in block), "")

    def number(name: str, value: Any) -> int | None:
        """Read a number of tokens or percent, such as 400000, "400k" or "60".

        Args:
            name: What it is called, for the note.
            value: The value; None, "" and "auto" mean that nothing was set.

        Returns:
            The number, or None.
        """
        if value in (None, "", "auto"):
            return None
        found = re.fullmatch(r"(\d+)([km]?)", str(value).strip().lower())
        if found is None or int(found[1]) == 0:
            notes.append(f"{name} of Claude Code's settings was passed over: {value!r}")
            return None
        return int(found[1]) * {"": 1, "k": 1_000, "m": 1_000_000}[found[2]]

    window_name, share_name = "CLAUDE_CODE_AUTO_COMPACT_WINDOW", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"
    window = number(window_name, variable(window_name)) or number(
        "autoCompactWindow", setting("autoCompactWindow")
    )
    percent = number(share_name, variable(share_name))
    off = variable("DISABLE_AUTO_COMPACT").lower() in ("1", "true", "yes", "on")
    return {
        "compacts": not off and setting("autoCompactEnabled") is not False,
        "window": window,
        "share": min(percent, 100) / 100 if percent else None,
    }
