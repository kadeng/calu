"""The system prompt of calu's own coding agent."""

from __future__ import annotations

from pathlib import Path

from calu.plugins import HONESTY as HONESTY_PLUGIN
from calu.plugins import plugin_dir

MAX_PROJECT_DOC_CHARS = 24_000
"""How much of the project's `AGENTS.md` or `CLAUDE.md` goes into the prompt."""

BASE_SYSTEM_PROMPT = """
You are a software engineer working in the user's repository. You work with the tools you are
given; every path is relative to the project directory.

- Read a file before you change it. Keep a change small, and check it: run the tests.
- Ask with `ask_user` when the task can be read in more than one way and the difference matters.
- If a call is refused, do not look for a way around it.
- Report what you did and saw, briefly. Say so when something failed or was not tested.
- When the conversation has become very long, the program that runs you asks you for a record of
  it in `<compaction>` tags, also in the middle of a task. Write it at once, without a tool call.
  After that you see your record in place of the conversation, and go on where you were.
""".strip()


def project_instructions(workspace: Path) -> str:
    """Read the instructions a project has for coding agents.

    Args:
        workspace: The project directory.

    Returns:
        A section with `AGENTS.md`, or `CLAUDE.md` where there is none, cut at
        `MAX_PROJECT_DOC_CHARS`; "" if the project has neither.
    """
    for name in ("AGENTS.md", "CLAUDE.md"):
        try:
            text = (workspace / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if len(text) > MAX_PROJECT_DOC_CHARS:
            text = f"{text[:MAX_PROJECT_DOC_CHARS]}\n\n[cut here; read the rest in {name}]"
        return f"# Instructions of this project ({name})\n\n{text}"
    return ""


def build_system_prompt(workspace: Path, system_append: str = "") -> str:
    """Put the system prompt together.

    Args:
        workspace: The project directory.
        system_append: What the session adds: its briefing and the report level.

    Returns:
        The general rules, the project's instructions, the guide to honest code that calu
        ships as a skill for Claude Code, and `system_append`.
    """
    skill = plugin_dir(HONESTY_PLUGIN) / "skills" / "honest-code" / "SKILL.md"
    _, _, guide = skill.read_text(encoding="utf-8").split("---\n", 2)  # after its front matter
    parts = (
        BASE_SYSTEM_PROMPT,
        project_instructions(workspace),
        guide,
        "You do not have the reference file that this guide mentions; go by the guide alone.",
        system_append,
    )
    return "\n\n".join(part.strip() for part in parts if part.strip())
