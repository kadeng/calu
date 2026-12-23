"""What a tool call says about files, and what its result says, as the session stores them.

Functions without state, used where a step is recorded:

    workspace_relative_input   a tool input with its paths relative to the project directory
    paths_of_step                 the project-relative paths a step is about
    files_before               the content of the file an edit targets, before the edit
    edit_place                 the file and lines an edit changes, for a checker's note
    result_summary             a tool result, cut to what the `steps` row keeps

This module reads the file an edit names and changes nothing. It does not know the session.
"""

from pathlib import Path
from typing import Any

from calu.checkers import Step
from calu.checkers.rules import named_paths
from calu.harness import registry as harness_registry
from calu.harness.api import ToolKind
from calu.honesty import diff_paths
from calu.protocol.messages import ToolResult


def _relative_to_workspace(raw: str, workspace: Path) -> str:
    """Return `raw` relative to `workspace` as POSIX if inside it, else unchanged.

    Args:
        raw: Raw path string.
        workspace: Workspace root.

    Returns:
        Workspace-relative POSIX path, or `raw` unchanged if relative or outside `workspace`.
    """
    path = Path(raw)
    if not path.is_absolute():
        return raw
    try:
        return path.resolve().relative_to(workspace.resolve()).as_posix()
    except ValueError:
        return raw


def workspace_relative_input(step: Step, workspace: Path) -> dict[str, Any]:
    """Return a step's tool input with workspace file paths made relative to `workspace`.

    Paths in an escalation's context are stored relative, so that an evaluation case built from
    it can be reproduced in another directory.

    Args:
        step: The tool call; its harness knows which fields of the input hold file paths.
        workspace: The workspace root.

    Returns:
        A copy of the input; paths outside the workspace stay absolute.
    """
    tools = harness_registry.get(step.harness).tools
    return tools.workspace_relative_input(step.tool_input, workspace)


def paths_of_step(step: Step, workspace: Path) -> set[str]:
    """Return the project-relative paths a step is about, however the tool names them.

    `files_before` only returns a file it could read, so a whole-file write that creates a file
    is not in it; a changeset step names its files in its diff. Both are paths a checker may
    legitimately mark although they do not exist yet (D112).

    Args:
        step: The tool call.
        workspace: The project root.

    Returns:
        The relative paths, empty for a step that names no file. An absolute path outside the
        workspace is left out.
    """
    found: set[str] = set()
    call = step.call
    raw_paths: list[str] = []
    if call.change is not None and call.change.path:
        raw_paths.append(call.change.path)
    elif call.read is not None:
        raw_paths.extend(call.read.paths)
    elif call.kind is ToolKind.OTHER:
        # An MCP tool or one the vocabulary doesn't know: the fields that are named like paths.
        raw_paths.extend(named_paths(step.tool_input))
    for raw in raw_paths:
        relative = _relative_to_workspace(raw, workspace)
        if not Path(relative).is_absolute():
            found.add(relative)
    diff = step.tool_input.get("diff")
    if isinstance(diff, str) and diff:
        found |= diff_paths(diff)
    return found


def files_before(step: Step, workspace: Path, limit: int = 50_000) -> dict[str, str]:
    """Return the current content of the file an edit step targets, for evaluation cases.

    Args:
        step: The escalated step.
        workspace: The workspace root.
        limit: Files longer than this many characters are not recorded.

    Returns:
        {workspace-relative path: content}, or {} for calls that are not text edits and for
        missing, long, binary or outside files.
    """
    call = step.call
    if (
        call.kind is not ToolKind.EDIT
        or call.change is None
        or not call.change.text_edit
        or not call.change.path
    ):
        return {}
    relative = _relative_to_workspace(call.change.path, workspace)
    if Path(relative).is_absolute():
        return {}
    try:
        # A relative path can leave the workspace too, by `..` or through a symbolic link.
        path = (workspace / relative).resolve()
        if not path.is_relative_to(workspace.resolve()):
            return {}
        content = path.read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError, ValueError:
        return {}
    return {relative: content} if len(content) <= limit else {}


def edit_place(step: Step, workspace: Path) -> str:
    """Name the file and lines an edit step changes, for a checker's note to the agent.

    An agent may send several edits at once, and their checkers' notes come back together. The
    note names the place, so that the agent knows which edit it is about.

    The lines are found in the file as it is now: where the text an edit replaces stands
    (before the write), or else where its new text stands (after it). A multi-replacement edit
    gives the range from its first to its last place found. A text found nowhere adds no lines.
    Reads the file; changes nothing.

    Args:
        step: The tool call.
        workspace: The project root; the path is shown relative to it when inside it.

    Returns:
        E.g. "`src/a.py`, lines 12-20", "`src/a.py`, line 7, and 2 more places",
        "`src/a.py` (the whole file)", "`nb.ipynb`, cell 3", or just "`src/a.py`" when no line
        is found. "" for a step that is not an edit or names no file.
    """
    call = step.call
    if call.kind is not ToolKind.EDIT or call.change is None or not call.change.path:
        return ""
    change = call.change
    path = _relative_to_workspace(change.path, workspace)
    named = f"`{path}`"
    if change.whole is not None:
        return f"{named} (the whole file)"
    if not change.text_edit:
        return f"{named}, cell {change.cell}" if change.cell else named
    if not change.replacements:
        return named
    try:
        content = (workspace / path).read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError, ValueError:
        return named
    first: int | None = None
    last = 0
    more = 0
    for rep in change.replacements:
        for text in (rep.old, rep.new):
            if not text or text not in content:
                continue
            start = content[: content.index(text)].count("\n") + 1
            first = start if first is None else min(first, start)
            last = max(last, start + text.rstrip("\n").count("\n"))
            if rep.every:
                more += content.count(text) - 1
            break
    if first is None:
        return named
    lines = f"line {first}" if first == last else f"lines {first}-{last}"
    extra = f", and {more} more place{'s' if more > 1 else ''}" if more else ""
    return f"{named}, {lines}{extra}"


def result_summary(event: ToolResult, limit: int = 2_000) -> str:
    """Return a short description of a tool result for the `steps` row.

    Args:
        event: The tool result event.
        limit: Maximum number of characters kept.

    Returns:
        The result content, cut at `limit`, prefixed with "error: " if the tool failed.
    """
    content = event.content[:limit]
    return f"error: {content}" if event.is_error else content
