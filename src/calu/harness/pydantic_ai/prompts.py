"""The system prompt of calu's own coding agent."""

from __future__ import annotations

from pathlib import Path

from calu.harness import project_docs
from calu.plugins import HONESTY as HONESTY_PLUGIN
from calu.plugins import plugin_dir

BASE_SYSTEM_PROMPT = """
You are a software engineer working in the user's repository. You work with the tools you are
given; every path is relative to the project directory.

- Read a file before you change it. Keep a change small, and check it: run the tests.
- A directory below the project directory can have an `AGENTS.md` of its own. Read it before you
  change something there; for that directory it goes before the project's instructions.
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
        A section for each of `_instruction_files`, the most general first, each cut after
        `project_docs.MAX_DOC_BYTES`; "" if there is no such file. A file that cannot be read is
        left out. `unread_instructions` tells a person beforehand what is cut or left out.
    """
    sections: list[str] = []
    for name in _instruction_files(workspace):
        try:
            data = (workspace / name).read_bytes()
        except OSError:
            continue
        text = data[: project_docs.MAX_DOC_BYTES].decode(errors="replace")
        if len(data) > project_docs.MAX_DOC_BYTES:
            text += f"\n\n[cut here; read the rest in {name}]"
        sections.append(f"# Instructions of this project ({name})\n\n{text}")
    return "\n\n".join(sections)


def unread_instructions(workspace: Path) -> str:
    """Say what of the project's instructions `project_instructions` would not give the agent.

    Args:
        workspace: The project directory.

    Returns:
        As `project_docs.unread`.
    """
    limit = project_docs.MAX_DOC_BYTES
    beyond = f"the agent gets only the first {limit:,}"
    return project_docs.unread(workspace, _instruction_files(workspace), limit, beyond)


def _instruction_files(workspace: Path) -> list[str]:
    """Find the files the agent takes its instructions from.

    A session can start in a subdirectory of a repository, whose rules are in the file at the
    top. So the files of the directories in between count too.

    Args:
        workspace: The project directory.

    Returns:
        For each directory from the top of the git repository down to `workspace`: `AGENTS.md`,
        also one that is a broken link, or else `CLAUDE.md` if there is one. The names are
        relative to `workspace` ("../AGENTS.md"). Outside a repository only `workspace` counts.
    """
    directory = workspace.absolute()
    inside = [directory, *directory.parents]
    # As for git, a directory `.git` without a HEAD is no repository; a worktree has a file.
    marks = [path / ".git" for path in inside]
    top = next((n for n, git in enumerate(marks) if git.is_file() or (git / "HEAD").exists()), 0)
    names: list[str] = []
    for level in range(top, -1, -1):
        for name in ("AGENTS.md", "CLAUDE.md"):
            path = inside[level] / name
            if path.exists() or path.is_symlink():
                names.append("../" * level + name)
                break
    return names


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
