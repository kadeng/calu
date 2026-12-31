"""Oracle copies of calu's two pre-abstraction edit-prediction functions (commit 22701d1d).

Design reference:
`45923e43:agent/records/notes/harness-abstraction-design.md`, sections 4.2 and 8 (T6).
Before the harness abstraction merged edit prediction into `FileChange.result`, two separate
functions computed the file text after an `Edit`, `Write` or `MultiEdit`:

- `calu.honesty.expected_edit` (strict; returns bytes or None)
- `calu.checkers.render._edited_contents` (lenient; returns `(before, after)` or None)

These verbatim copies stay in the test tree as oracles so tests can pin exact agreement with
`expected_edit` and pin each of the seven documented malformed-input disagreements with
`_edited_contents`.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from calu import honesty
from calu.checkers.model import Step
from calu.harness.adapters.claude.vocabulary import CLAUDE_VOCABULARY
from calu.harness.api import FileChange


def claude_change(tool_name: str, tool_input: Mapping[str, Any]) -> FileChange:
    """Decode a call of one of Claude Code's edit tools.

    Args:
        tool_name: "Write", "Edit", "MultiEdit" or "NotebookEdit".
        tool_input: Raw tool input; a missing file path is no obstacle.

    Returns:
        The change, as the session reads it from the call.
    """
    change = CLAUDE_VOCABULARY.call(tool_name, tool_input).change
    assert change is not None
    return change


def expected_edit(
    tool_name: str, tool_input: Mapping[str, Any], before: bytes | None
) -> bytes | None:
    """Ask the live `calu.honesty.expected_edit` about a call of Claude Code.

    Args:
        tool_name: The edit tool.
        tool_input: Raw tool input.
        before: File bytes before the edit, or None if the file does not exist.

    Returns:
        The predicted bytes, or None.
    """
    return honesty.expected_edit(claude_change(tool_name, tool_input), before)


def oracle_expected_edit(
    tool_name: str, tool_input: Mapping[str, Any], before: bytes | None
) -> bytes | None:
    """Verbatim copy of `calu.honesty.expected_edit` at commit 22701d1d.

    Args:
        tool_name: "Write", "Edit" or "MultiEdit".
        tool_input: Raw Claude Code tool input mapping.
        before: File bytes before the edit, or None if the file does not exist.

    Returns:
        Predicted UTF-8 bytes after the edit, or None if the edit is unsupported or invalid.
    """
    if tool_name == "Write":
        content = tool_input.get("content")
        return content.encode("utf-8", "surrogatepass") if isinstance(content, str) else None
    if tool_name == "Edit":
        edits: object = [tool_input]
    elif tool_name == "MultiEdit":
        edits = tool_input.get("edits")
    else:
        return None
    if not isinstance(edits, list) or not edits:
        return None
    try:
        text = (before or b"").decode("utf-8")
    except UnicodeDecodeError:
        return None
    for edit in edits:
        if not isinstance(edit, Mapping):
            return None
        old, new = edit.get("old_string"), edit.get("new_string")
        if not isinstance(old, str) or not isinstance(new, str):
            return None
        if not old:
            if text:
                return None
            text = new
        elif old not in text:
            return None
        else:
            text = (
                text.replace(old, new)
                if edit.get("replace_all") is True
                else text.replace(old, new, 1)
            )
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        return None


def _oracle_read_text(path: Path) -> str | None:
    """Verbatim copy of `calu.checkers.render._read_text` at commit 22701d1d.

    Args:
        path: Target file path.

    Returns:
        UTF-8 text content, or None if unreadable or invalid UTF-8.
    """
    try:
        return path.read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return None


def _oracle_apply_edit(content: str, old: str, new: str, replace_all: bool) -> str | None:
    """Verbatim copy of `calu.checkers.render._apply_edit` at commit 22701d1d.

    Args:
        content: Current file text.
        old: Substring to replace.
        new: Replacement text.
        replace_all: Replace every occurrence if True, else only the first.

    Returns:
        Updated text, or None if `old` does not appear in `content`.
    """
    if old not in content:
        return None
    return content.replace(old, new) if replace_all else content.replace(old, new, 1)


def oracle_edited_contents(step: Step, file_path: Path) -> tuple[str, str] | None:
    """Verbatim copy of `calu.checkers.render._edited_contents` at commit 22701d1d.

    Args:
        step: Tool call step.
        file_path: Resolved path of the target file.

    Returns:
        `(before, after)` text pair, or None if the edit cannot be rendered.

    Raises:
        AttributeError: If a MultiEdit `edits` entry is not a mapping.
    """
    inp = step.tool_input
    if step.tool_name == "Write" and step.prior_text is not None:
        return step.prior_text, str(inp.get("content", ""))
    current = _oracle_read_text(file_path)
    if step.tool_name == "Write":
        return current or "", str(inp.get("content", ""))
    if current is None:
        return None
    if step.tool_name == "Edit":
        edits = [inp]
    elif step.tool_name == "MultiEdit":
        edits = list(inp.get("edits", []))
    else:
        return None
    updated: str | None = current
    for e in edits:
        if updated is None:
            return None
        updated = _oracle_apply_edit(
            updated,
            str(e.get("old_string", "")),
            str(e.get("new_string", "")),
            bool(e.get("replace_all", False)),
        )
    return None if updated is None else (current, updated)
