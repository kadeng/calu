"""The MCP tools of Antigravity CLI: their names in calu, and what they say about themselves.

    `agy` calls                                              calu sees
    call_mcp_tool {"ServerName": "notes",                    mcp__notes__add {"text": "x"}
                   "ToolName": "add",
                   "Arguments": {"text": "x"}}
    mcp_notes_add {"text": "x"}                              mcp__notes__add {"text": "x"}
      (a tool that is always loaded)

The names are those of Claude Code and of calu's own agent, so that an entry of `tool_routes`
means the same tool with every agent.

`agy` writes the definition of every tool to a file when it has connected to the tool's server,
and replaces a server's files at the next start. Its model reads them before a call:

    <gemini directory>/antigravity-cli/mcp/<server>/<tool>.json
        {"name": ..., "description": ..., "parameters": <JSON schema>}

Known limit: all projects of a user share the directory. While two of them run servers of the
same name with different tools, the files are those of the server that started last.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from calu.harness.adapters.antigravity.vocabulary import CALL_MCP_TOOL
from calu.harness.api.tools import ToolDefinition
from calu.honesty import read_regular

MAX_FILE_BYTES = 4 * 1024 * 1024
"""The largest file with a definition that calu reads."""

_WRAPPER = ("ServerName", "ToolName", "Arguments")
_OTHER_CHARS = re.compile(r"[^A-Za-z0-9_-]")


def is_mcp(name: str) -> bool:
    """Say whether a call may be one of an MCP tool, so that `decode` is worth calling.

    Args:
        name: The tool, as `agy` names it.

    Returns:
        True for `call_mcp_tool` and for `mcp_...`.
    """
    return name == CALL_MCP_TOOL or name.startswith("mcp_")


def decode(
    name: str, given: dict[str, Any], directory: Path | None
) -> tuple[str, dict[str, Any], ToolDefinition | None]:
    """Give a call of an MCP tool the tool's own name and input, and find its definition.

    Reads files below `directory`.

    Args:
        name: The tool, as `agy` names it.
        given: The input of the call.
        directory: What `agy` got as `--gemini-dir`; None if calu did not choose it.

    Returns:
        `mcp__<server>__<tool>`, the tool's input, and its definition or None. Fields that `agy`
        adds beside `Arguments` stay in the input. `name` and `given` themselves if the call
        names no server and tool, or if `mcp_...` fits the files of no tool or of several.
    """
    folder = None if directory is None else directory / "antigravity-cli" / "mcp"
    if name == CALL_MCP_TOOL:
        server, tool = given.get("ServerName"), given.get("ToolName")
        if not (isinstance(server, str) and server and isinstance(tool, str) and tool):
            return name, given, None
        arguments = given.get("Arguments")
        if arguments is None:
            arguments = {}
        if isinstance(arguments, dict):
            given = {k: v for k, v in given.items() if k not in _WRAPPER} | arguments
        one_part = "/" not in server + tool and server not in (".", "..")
        file = folder / server / f"{tool}.json" if folder and one_part else None
    else:
        fits = [
            file
            for file in (folder.glob("*/*.json") if folder else ())
            if _clean(f"mcp_{file.parent.name}_{file.stem}") == name
        ]
        if len(fits) != 1:
            return name, given, None
        file = fits[0]
        server, tool = file.parent.name, file.stem
    return f"mcp__{_clean(server)}__{_clean(tool)}", given, _definition(file)


def _clean(name: str) -> str:
    """Replace what a tool's name cannot contain, as Claude Code does.

    Args:
        name: The name of a server or a tool.

    Returns:
        The name with `_` for every character but ASCII letters, digits, `_` and `-`.
    """
    return _OTHER_CHARS.sub("_", name)


def _definition(file: Path | None) -> ToolDefinition | None:
    """Read the definition of a tool.

    Args:
        file: The file `agy` wrote; None if there can be none.

    Returns:
        The definition; None if there is no such file or it holds no JSON object.
    """
    content = None if file is None else read_regular(file, MAX_FILE_BYTES)
    try:
        said = json.loads(content or b"")
    except ValueError, RecursionError:
        return None
    if not isinstance(said, Mapping):
        return None
    schema = said.get("parameters")
    return ToolDefinition(
        description=str(said.get("description") or ""),
        input_schema=schema if isinstance(schema, dict) else {},
    )
