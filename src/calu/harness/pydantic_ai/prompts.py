"""System prompt builder for `calu.harness.pydantic_ai`.

Loads workspace instructions (`AGENTS.md` or `CLAUDE.md`, bounded), calu's bundled
`honest-code` skill (`SKILL.md`), and any `system_append` supplied by calu's session layer.
"""

from __future__ import annotations

from pathlib import Path

from calu.plugins import HONESTY as HONESTY_PLUGIN
from calu.plugins import plugin_dir

MAX_PROJECT_DOC_CHARS = 24_000
"""Maximum characters read from workspace `AGENTS.md` / `CLAUDE.md`."""

BASE_SYSTEM_PROMPT = """You are a careful software engineering agent working in a local repository.

Available tools:
- `read_file`: read UTF-8 text files with line ranges.
- `edit_file`: replace exact text in an existing file (`old_string` -> `new_string`).
- `write_file`: create or overwrite a UTF-8 file.
- `glob_files`: find files matching a glob pattern.
- `grep_files`: search file contents with a regular expression.
- `shell`: run bash commands inside the workspace.
- `ask_user`: ask the human a clarifying question when requirements are ambiguous.

Working rules:
- Read files before editing them. Keep changes minimal, accurate, and tested.
- If a tool call is denied, respect the denial and do not attempt to work around it.
- Be concise and factual in your responses; report only results you directly observed.
"""


def _read_bounded(path: Path, limit: int) -> str:
    """Read UTF-8 text from `path` up to `limit` characters, or `""` on error.

    Args:
        path: File path to read.
        limit: Maximum characters to return.

    Returns:
        File text (possibly truncated) or empty string if unreadable.
    """
    try:
        if not path.is_file():
            return ""
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if len(text) > limit:
        return text[:limit] + "\n... [truncated]"
    return text


def build_system_prompt(
    workspace: Path,
    *,
    system_append: str = "",
    report_verbosity: str = "default",
) -> str:
    """Assemble the coding agent's system prompt for `workspace`.

    Args:
        workspace: Project root directory.
        system_append: Extra instructions appended by calu (briefing, reporting guidance).
        report_verbosity: `"default"`, `"technical"`, or `"detailed"`.

    Returns:
        Combined system prompt string.
    """
    parts: list[str] = [BASE_SYSTEM_PROMPT.strip()]
    if report_verbosity == "technical":
        parts.append("Keep status updates compact and technical.")
    elif report_verbosity == "detailed":
        parts.append("Explain your reasoning, file changes, and verification steps in detail.")

    for filename in ("AGENTS.md", "CLAUDE.md"):
        doc = _read_bounded(workspace / filename, MAX_PROJECT_DOC_CHARS)
        if doc:
            parts.append(f"## Project instructions ({filename})\n\n{doc}")
            break

    try:
        skill = _read_bounded(
            plugin_dir(HONESTY_PLUGIN) / "skills" / "honest-code" / "SKILL.md",
            12_000,
        )
        if skill:
            parts.append(f"## Honest code guide\n\n{skill}")
    except FileNotFoundError:
        pass

    if system_append.strip():
        parts.append(system_append.strip())

    return "\n\n".join(parts)
