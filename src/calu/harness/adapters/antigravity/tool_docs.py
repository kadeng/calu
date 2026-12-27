"""Short descriptions of Antigravity CLI (`agy`) tools for calu's checkers.

When a tool reaches a checker without a dedicated diff or command renderer, `describe(name)`
returns plain-language lines explaining what the tool does and what its parameters mean.
"""

from __future__ import annotations

TOOL_DOCS: dict[str, list[str]] = {
    "run_command": [
        "Tool description (Antigravity CLI): runs a shell command via bash.",
        "Parameters: CommandLine (command string), WaitMsBeforeAsync (ms before backgrounding), "
        "IsDaemon (long-running background process), BypassSandbox (run outside agy's sandbox).",
    ],
    "manage_task": [
        "Tool description (Antigravity CLI): inspects, feeds stdin to, or kills a background task.",
        "Parameters: Action ('list', 'status', 'send_input', 'kill'), TaskId, Input.",
    ],
    "send_command_input": [
        "Tool description (Antigravity CLI): sends stdin text to a running background command.",
        "Parameters: CommandId / TaskId, Input (text sent to the running shell).",
    ],
    "read_file": [
        "Tool description (Antigravity CLI): reads lines or media windows from a file on disk.",
        "Parameters: Path (absolute path), StartLine, EndLine (1-based inclusive).",
    ],
    "write_file": [
        "Tool description (Antigravity CLI): creates, overwrites, or appends to a file on disk.",
        "Parameters: Path, Content, Overwrite (bool), Append (bool).",
    ],
    "edit_file": [
        "Tool description (Antigravity CLI): replaces exact text in an existing file.",
        "Parameters: Path, Target/Replacement (replaces all occurrences), or Edits (list of "
        "simultaneous non-overlapping Target/Replacement pairs).",
    ],
    "grep_search": [
        "Tool description (Antigravity CLI): searches text patterns across files in a directory.",
        "Parameters: SearchPath, Query, Includes.",
    ],
    "find_by_name": [
        "Tool description (Antigravity CLI): finds files and directories matching a glob pattern.",
        "Parameters: SearchDirectory, Pattern.",
    ],
    "list_dir": [
        "Tool description (Antigravity CLI): lists entries in one directory.",
        "Parameters: DirectoryPath.",
    ],
    "ask_question": [
        "Tool description (Antigravity CLI): asks the user one or more multiple-choice questions.",
        "Parameters: questions (list of {question, options, is_multi_select}).",
    ],
    "update_steps": [
        "Tool description (Antigravity CLI): updates the user-visible checklist (no side effects).",
        "Parameters: steps (list of {title, status}).",
    ],
    "define_subagent": [
        "Tool description (Antigravity CLI): registers a new subagent type with custom tools.",
        "Parameters: Name, Description, SystemPrompt, EnableWriteTools, EnableMCPTools.",
    ],
    "invoke_subagent": [
        "Tool description (Antigravity CLI): launches a background subagent conversation.",
        "Parameters: TypeName, Role, Prompt, Model, Workspace ('inherit', 'branch', 'share').",
    ],
    "manage_subagents": [
        "Tool description (Antigravity CLI): lists or terminates direct child subagents.",
        "Parameters: Action ('list', 'kill', 'kill_all'), ConversationIds.",
    ],
    "send_message": [
        "Tool description (Antigravity CLI): sends a message to a parent, subagent, or peer.",
        "Parameters: Recipient (conversation ID), Message.",
    ],
    "schedule": [
        "Tool description (Antigravity CLI): creates a one-shot timer or recurring cron schedule.",
        "Parameters: DurationSeconds or CronExpression, Prompt, IsDaemon.",
    ],
    "search_web": [
        "Tool description (Antigravity CLI): performs a web search and returns citations.",
        "Parameters: query, domain (optional priority domain).",
    ],
    "read_url_content": [
        "Tool description (Antigravity CLI): fetches the content of a web URL.",
        "Parameters: Url.",
    ],
    "run_workflow": [
        "Tool description (Antigravity CLI): runs a Python workflow script orchestrating "
        "multiple agents and tool calls inside Antigravity.",
        "Parameters: Script or ScriptPath, Args, Cwd, Description.",
    ],
    "swarm": [
        "Tool description (Antigravity CLI): manages a swarm of agents on a shared board.",
        "Parameters: action ('add', 'status', 'models', 'model', 'kill', 'title'), name, brief.",
    ],
    "call_mcp_tool": [
        "Tool description (Antigravity CLI): invokes a tool on a configured MCP server.",
        "Parameters: ServerName, ToolName, Arguments (the tool's input).",
    ],
}


def describe(name: str) -> list[str]:
    """Return checker prompt lines describing an Antigravity CLI tool.

    Args:
        name: Tool name reported by `agy`.

    Returns:
        Lines describing the tool, or a short fallback notice for unknown/browser/MCP tools.
    """
    if name in TOOL_DOCS:
        return list(TOOL_DOCS[name])
    if name.startswith("browser_"):
        return [
            f"Tool description (Antigravity CLI): browser automation tool `{name}`.",
            "Interacts with a web browser session outside the workspace.",
        ]
    return [f"Tool description (Antigravity CLI): tool `{name}` (no built-in description)."]
