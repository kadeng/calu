"""Whether an agent gets all of a project's standing instructions (`AGENTS.md`, `CLAUDE.md`).

The owner's most important rules are in these files. An agent that reads a part of one works
without the rest, and nothing in its answers shows it. So each harness says what its agent would
not get (`Harness.unread_instructions`), and the session asks a person before the agent begins
(`calu.session.instructions`).

    harness       reads all of a file up to      beyond that
    Claude Code   4 MiB                          nothing of the file
    Antigravity   24,000 bytes by itself;        calu passes the whole file on, up to
                                                 `MAX_DOC_BYTES`, then the beginning and a
                                                 line that says so
    calu's own    `MAX_DOC_BYTES`                the beginning, and a line that says so

Measured on 2026-12-24 with Claude Code 2.1.352 and Antigravity CLI 1.6.3.
"""

from collections.abc import Sequence
from pathlib import Path

MAX_DOC_BYTES = 400_000
"""The longest file calu puts into a system prompt itself: about 100,000 tokens."""


def unread(workspace: Path, names: Sequence[str], limit: int, beyond: str) -> str:
    """Say which instruction file of a project an agent would not get in full.

    Reads no more than the files' sizes and one byte of each.

    Args:
        workspace: The project directory.
        names: The files the agent reads, relative to the project directory.
        limit: The most bytes of one file the agent gets.
        beyond: What happens to a longer file, as the end of a sentence:
            "Claude Code leaves out a file of more than 4 MiB".

    Returns:
        One sentence per file that is too long or cannot be read, for a person; "" if the
        agent gets every file that exists.
    """
    found: list[str] = []
    for name in names:
        path = workspace / name
        try:
            size = path.stat().st_size
            with path.open("rb") as file:
                file.read(1)
        except FileNotFoundError:
            if path.is_symlink():
                found.append(f"{name} is a link to a file that does not exist.")
        except OSError as exc:
            found.append(f"{name} cannot be read ({exc.strerror or type(exc).__name__}).")
        else:
            if size > limit:
                found.append(f"{name} has {size:,} bytes, and {beyond}.")
    return " ".join(found)
