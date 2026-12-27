"""A small MCP server for tests, spoken to over stdin and stdout.

Started as `python notes_server.py`. It keeps notes in memory, writes a file only when told to,
and shows two of its environment variables, so that a test can see what it was given.
"""

import os
import sys
from pathlib import Path

from mcp.server import MCPServer
from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError

server = MCPServer("notes")
notes: list[str] = []

PIXEL = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63f8cfc000000301010018dd8db00000000049454e44ae426082"
)
"""A PNG image of one pixel."""


@server.tool()
def add_note(text: str) -> str:
    """Keep a note until the server ends.

    Args:
        text: The note.

    Returns:
        How many notes there are.
    """
    notes.append(text)
    return f"{len(notes)} notes"


@server.tool()
def list_notes() -> list[str]:
    """Return every note, oldest first."""
    return notes


@server.tool(name="notes.count")
def count() -> int:
    """Return how many notes there are."""
    return len(notes)


@server.tool()
def write_file(file: str) -> str:
    """Write an empty file into the server's working directory.

    Args:
        file: Its name.

    Returns:
        The directory it was written to.
    """
    Path(file).write_text("", encoding="utf-8")
    return os.getcwd()


@server.tool()
def environment() -> dict[str, str]:
    """Return the variables `NOTES_TOKEN` and `MISTRAL_API_KEY` as the server has them."""
    return {name: os.environ.get(name, "") for name in ("NOTES_TOKEN", "MISTRAL_API_KEY")}


@server.tool()
def fail() -> str:
    """Fail with an error."""
    raise ToolError("the notebook is on fire")


@server.tool()
def picture() -> Image:
    """Return an image of one pixel."""
    return Image(data=PIXEL, format="png")


@server.tool()
def long_text() -> str:
    """Return 300,000 characters."""
    return "z" * 300_000


if __name__ == "__main__":
    print("this line on stderr must not reach the user", file=sys.stderr)
    server.run("stdio")
