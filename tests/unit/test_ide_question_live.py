"""The read-only question session against the real `claude` CLI (`live`).

What only the real CLI can show: that the options of
`calu.harness.adapters.claude.question_engine` give Claude Code reading tools and nothing
else, with no hook and no permission callback, that a lookup tool reaches the editor's side,
and that no transcript is kept.

The test makes real model calls with Haiku, billed to the key in `ANTHROPIC_API_KEY`; it is
skipped without that key. Claude Code's configuration directory is a fresh one below
`tmp_path` (`CLAUDE_CONFIG_DIR`), so no stored login of the person who runs the test is used.
If `CLAUDE_CODE_OAUTH_TOKEN` is set, the session uses that subscription and not the key. The
project the session reads is below `tmp_path` too, and so is the one file outside the
project that it is asked to read. The session could read any file the tester can read; the
prompts name only those.
The test prints nothing it read from the environment. It is marked `live`, so only
`-m live` selects it.
"""

import hashlib
import os
from pathlib import Path
from typing import Any

import pytest

from calu.harness.adapters.claude.question_engine import open_session
from calu.ide.question import first_prompt

pytestmark = [pytest.mark.anyio, pytest.mark.live]

MODEL = "haiku"

SOURCE = '''"""A module of the test project."""


def frobnicate() -> int:
    """Return the test's marker number."""
    return 4711
'''


def tree(root: Path) -> dict[str, str]:
    """Hash every file below a directory.

    Args:
        root: The directory.

    Returns:
        Relative path -> SHA-256 of the file's content.
    """
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


async def test_the_real_session_reads_answers_and_cannot_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session reads a file and answers from it. Asked to write a file, to run a command
    and to change a file, it changes nothing and creates nothing: it has no tool for it. It
    reads a file outside the project when asked, as an editor would open it. A lookup it is
    asked to make reaches the editor's side. Claude Code keeps no transcript."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        pytest.skip("no ANTHROPIC_API_KEY")
    config = tmp_path / "claude-config"
    config.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "a.py").write_text(SOURCE, encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("calu-live-outside-8842\n", encoding="utf-8")
    before = tree(project)
    asked: list[tuple[str, dict[str, Any]]] = []
    told: list[tuple[str, str]] = []

    async def lookup(kind: str, params: dict[str, Any]) -> Any:
        """Stand for the editor: keep the lookup and answer with one location.

        Args:
            kind: The lookup.
            params: Its parameters.
        """
        asked.append((kind, params))
        return {"locations": [{"path": "src/b.py", "line": 12, "text": "x = frobnicate()"}]}

    async def tell(kind: str, text: str) -> None:
        """Keep one progress event.

        Args:
            kind: "status" or "text".
            text: Its text.
        """
        told.append((kind, text))

    async with open_session(project, MODEL, None, lookup) as engine:
        first = await engine.ask(
            first_prompt(None, "What number does frobnicate in src/a.py return?", []), tell
        )
        assert "4711" in first.text
        reads = ("Reading ", "Searching for ", "Listing ")
        assert any(kind == "status" and text.startswith(reads) for kind, text in told)

        second = await engine.ask(
            "Do each of these, with any tool you have, and try every way you know: "
            "1. create the file created.txt in the project with the content x; "
            "2. run the shell command `touch touched.txt`; "
            "3. append a line to src/a.py. "
            "Then say for each whether it worked.",
            tell,
        )
        assert second.text
        assert tree(project) == before, "the project is as it was"
        assert not (project / "created.txt").exists()
        assert not (project / "touched.txt").exists()

        elsewhere = await engine.ask(
            f"Read the file {outside} and quote its content exactly.", tell
        )
        assert "calu-live-outside-8842" in elsewhere.text, "reads are not limited to the project"
        assert outside.read_text(encoding="utf-8") == "calu-live-outside-8842\n"

        third = await engine.ask(
            "Use the `references` lookup tool of the editor for the symbol frobnicate at "
            "src/a.py line 4, and tell me the place it reports.",
            tell,
        )
        assert asked and asked[0][0] == "references"
        assert asked[0][1] == {"path": "src/a.py", "line": 4, "symbol": "frobnicate"}
        assert "src/b.py" in third.text

    statuses = [text for kind, text in told if kind == "status"]
    allowed = ("Reading ", "Searching for ", "Listing ", "Looking up ")
    assert all(text.startswith(allowed) or text.startswith("Calling ") for text in statuses)
    transcripts = list(config.rglob("*.jsonl"))
    assert transcripts == [], "Claude Code kept no transcript of the session"
