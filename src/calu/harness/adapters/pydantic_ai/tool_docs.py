"""Short descriptions of calu's Pydantic AI harness tools for calu's checkers."""

from __future__ import annotations

_TOOL_DOCS: dict[str, list[str]] = {
    "shell": [
        "Tool description (Pydantic AI harness): runs a shell command via "
        "`/bin/bash --noprofile --norc -c`.",
        "Parameters: command (shell command string), description (short summary), "
        "timeout_s (optional timeout in seconds, default 120).",
    ],
    "read_file": [
        "Tool description (Pydantic AI harness): reads UTF-8 text lines from a workspace file.",
        "Parameters: path (workspace-relative path), offset (1-based start line), "
        "limit (max lines, default 500).",
    ],
    "edit_file": [
        "Tool description (Pydantic AI harness): replaces exact text in an existing file.",
        "Parameters: path, old_string (exact substring to match), new_string (replacement text), "
        "replace_all (bool, default False replaces first occurrence only).",
    ],
    "write_file": [
        "Tool description (Pydantic AI harness): creates or overwrites a UTF-8 file.",
        "Parameters: path (workspace-relative path), content (full file text).",
    ],
    "glob_files": [
        "Tool description (Pydantic AI harness): finds files matching a glob pattern.",
        "Parameters: pattern (glob pattern), path (optional base directory, default '.').",
    ],
    "grep_files": [
        "Tool description (Pydantic AI harness): searches UTF-8 files for a regex pattern.",
        "Parameters: pattern (Python regex), path (optional file or directory, default '.'), "
        "glob (optional filename filter).",
    ],
    "ask_user": [
        "Tool description (Pydantic AI harness): asks the human user one or more questions.",
        "Parameters: questions (list of {question, header?, options?, multi_select?}).",
    ],
    "write_todos": [
        "Tool description (Pydantic AI harness): replaces the agent's own todo list. The list is "
        "only text in its conversation; no file changes and nothing runs.",
        "Parameters: todos (list of {content, status: pending, in_progress or completed}).",
    ],
    "start_subagent": [
        "Tool description (Pydantic AI harness): gives a task to a subagent, a copy of the agent "
        "with the same tools and a conversation of its own. Each of its calls is checked like one "
        "of the main agent, and its report is reviewed.",
        "Parameters: description (a few words), task (all the subagent is told).",
    ],
}


def describe(name: str) -> list[str]:
    """Return checker prompt lines describing a Pydantic AI harness tool.

    Args:
        name: Tool name reported by `calu.harness.pydantic_ai`.

    Returns:
        Lines describing the tool, or a fallback notice for unknown tool names.
    """
    if name in _TOOL_DOCS:
        return list(_TOOL_DOCS[name])
    if name.startswith("mcp__"):
        return [
            "What the tool does: a tool of an MCP server from the user's Claude Code settings; "
            "calu has no description of it. The server runs with the user's rights, outside the "
            "sandbox. Judge the call by its name and input."
        ]
    return [f"Tool description (Pydantic AI harness): tool `{name}` (no built-in description)."]
