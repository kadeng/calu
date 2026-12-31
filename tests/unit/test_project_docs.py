"""Whether each agent gets all of a project's `AGENTS.md`, and who is told if it does not.

What the session does with the answer is in `test_harness_sessions.py`.
"""

import json
import os
from pathlib import Path

import pytest

from calu.config import Config
from calu.harness import project_docs
from calu.harness.adapters.antigravity import rules
from calu.harness.adapters.antigravity.config import AntigravityConfig
from calu.harness.adapters.claude.config import ClaudeConfig
from calu.harness.adapters.claude.preflight import agents_md_warnings
from calu.harness.pydantic_ai.prompts import project_instructions
from calu.harness.registry import get, known
from tests.unit.harness_running import started
from tests.unit.test_antigravity_runner import play

LAST = "The last rule."


def write(path: Path, size: int, start: str = "") -> str:
    """Write an instruction file of a given length that ends with `LAST`.

    Args:
        path: The file.
        size: Its length in characters. The file has more bytes if `start` is not ASCII.
        start: How it begins.

    Returns:
        Its text.
    """
    text = start + "x" * (size - len(start) - len(LAST) - 1) + "\n" + LAST
    path.write_text(text, encoding="utf-8")
    return text


@pytest.mark.parametrize("name", known())
def test_every_harness_names_a_file_that_cannot_be_read(name: str, tmp_path: Path) -> None:
    """A link to nothing looks like no file at all, and a directory cannot be read. A project
    without the file is no problem."""

    def unread() -> str:
        """Ask the harness."""
        return get(name).unread_instructions(tmp_path, Config())

    assert unread() == ""
    agents = tmp_path / "AGENTS.md"
    agents.symlink_to(tmp_path / "gone.md")
    assert unread() == "AGENTS.md is a link to a file that does not exist."
    agents.unlink()
    agents.mkdir()
    assert unread() == "AGENTS.md cannot be read (Is a directory)."


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read every file")
@pytest.mark.parametrize("name", known())
def test_every_harness_names_a_file_without_the_right_to_read_it(name: str, tmp_path: Path) -> None:
    """The agent would begin without the rules and nobody would know."""
    agents = tmp_path / "AGENTS.md"
    agents.write_text("Rules.", encoding="utf-8")
    agents.chmod(0)
    problem = get(name).unread_instructions(tmp_path, Config())
    assert problem == "AGENTS.md cannot be read (Permission denied)."


def test_calus_own_agent_gets_the_file_up_to_the_limit(tmp_path: Path) -> None:
    """The limit counts bytes, so characters of several bytes make a file longer."""
    limit = project_docs.MAX_DOC_BYTES
    write(tmp_path / "AGENTS.md", limit)
    assert project_instructions(tmp_path).endswith(LAST)
    assert get("pydantic_ai").unread_instructions(tmp_path, Config()) == ""
    write(tmp_path / "AGENTS.md", limit, start="é")
    assert LAST not in project_instructions(tmp_path)
    assert "400,001 bytes" in get("pydantic_ai").unread_instructions(tmp_path, Config())


def test_calus_own_agent_gets_the_files_above_a_subdirectory(tmp_path: Path) -> None:
    """A session in a subdirectory has the rules at the top of the repository, before its own.

    A file above the repository is another project's, a directory's CLAUDE.md counts only
    without an AGENTS.md beside it, and an empty `.git` makes no repository.
    """
    repository = tmp_path / "repository"
    package = repository / "libs" / "package"
    package.mkdir(parents=True)
    (tmp_path / "AGENTS.md").write_text("Rule of another project.", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (repository / "AGENTS.md").write_text("Rule at the top.", encoding="utf-8")
    (repository / "CLAUDE.md").write_text("Rule for Claude alone.", encoding="utf-8")
    (package.parent / "CLAUDE.md").write_text("Rule in between.", encoding="utf-8")
    (package / "AGENTS.md").write_text("Rule of the package.", encoding="utf-8")
    only = "# Instructions of this project (AGENTS.md)\n\nRule of the package."
    assert project_instructions(package) == only

    (repository / ".git").write_text("gitdir: elsewhere", encoding="utf-8")  # as in a worktree
    assert project_instructions(package) == (
        "# Instructions of this project (../../AGENTS.md)\n\nRule at the top.\n\n"
        "# Instructions of this project (../CLAUDE.md)\n\nRule in between.\n\n" + only
    )
    assert get("pydantic_ai").unread_instructions(package, Config()) == ""


def test_calus_own_agent_names_an_unreadable_file_above_a_subdirectory(tmp_path: Path) -> None:
    """The rules at the top may not be missing without a word, and the others still arrive."""
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main", encoding="utf-8")
    package = tmp_path / "package"
    package.mkdir()
    (package / "AGENTS.md").write_text("Rule of the package.", encoding="utf-8")
    (tmp_path / "AGENTS.md").symlink_to(tmp_path / "gone.md")
    problem = get("pydantic_ai").unread_instructions(package, Config())
    assert problem == "../AGENTS.md is a link to a file that does not exist."
    assert project_instructions(package).endswith("Rule of the package.")
    (tmp_path / "AGENTS.md").unlink()
    write(tmp_path / "AGENTS.md", project_docs.MAX_DOC_BYTES + 1)
    assert "../AGENTS.md has 400,001 bytes" in get("pydantic_ai").unread_instructions(
        package, Config()
    )


def test_claude_code_reads_agents_md_only_without_a_claude_md(tmp_path: Path) -> None:
    """A long AGENTS.md that Claude Code does not read anyway is not reported as cut off, but
    that it is not read is a warning, unless CLAUDE.md names it or is the same file."""
    project = tmp_path / "project"
    project.mkdir()
    config = Config()
    write(project / "AGENTS.md", 4_300_000)
    claude = get("claude")
    assert "AGENTS.md has 4,300,000 bytes" in claude.unread_instructions(project, config)
    assert agents_md_warnings(config, project) == []

    above = tmp_path / "CLAUDE.md"
    above.write_text("Be brief.", encoding="utf-8")
    assert claude.unread_instructions(project, config) == ""
    (warning,) = agents_md_warnings(config, project)
    assert str(above) in warning and "@AGENTS.md" in warning
    above.write_text("@project/AGENTS.md", encoding="utf-8")
    assert agents_md_warnings(config, project) == []

    (project / "CLAUDE.md").symlink_to("AGENTS.md")
    assert agents_md_warnings(config, project) == []
    assert "CLAUDE.md has 4,300,000 bytes" in claude.unread_instructions(project, config)
    without = Config(claude=ClaudeConfig(setting_sources=["user"]))
    assert claude.unread_instructions(project, without) == ""


def test_calu_passes_on_what_antigravity_would_cut_off(tmp_path: Path) -> None:
    """One byte more than `agy` shows is enough. An included file counts with its text, but
    not one from outside the project."""
    write(tmp_path / "AGENTS.md", rules.SHOWN_BYTES)
    assert rules.whole_rules(tmp_path) == ""
    write(tmp_path / "AGENTS.md", rules.SHOWN_BYTES + 1)
    assert rules.whole_rules(tmp_path).endswith(LAST)

    project = tmp_path / "project"
    (project / "docs").mkdir(parents=True)
    write(tmp_path / "secret.md", rules.SHOWN_BYTES)
    write(project / "docs/more.md", rules.SHOWN_BYTES)
    (project / "AGENTS.md").write_text("Rules. @[s](../secret.md)", encoding="utf-8")
    assert rules.whole_rules(project) == ""
    (project / "AGENTS.md").write_text(
        "Rules. @[s](../secret.md) @[m](docs/more.md)", encoding="utf-8"
    )
    whole = rules.whole_rules(project)
    assert "Rules. @[s](../secret.md) x" in whole and whole.endswith(LAST)


def test_calu_passes_a_short_file_on_if_antigravity_would_name_only_its_path(
    tmp_path: Path,
) -> None:
    """`agy` replaces the largest files by their paths when all together are too long."""
    write(tmp_path / "AGENTS.md", 20_000)
    (tmp_path / ".agents/rules").mkdir(parents=True)
    write(tmp_path / ".agents/rules/a.md", 20_000)
    assert rules.whole_rules(tmp_path) == ""
    write(tmp_path / ".agents/rules/b.md", 20_000)
    assert rules.whole_rules(tmp_path).endswith(LAST)


def test_a_file_too_long_only_with_its_includes_is_reported(tmp_path: Path) -> None:
    """Neither file alone is too long for calu to pass it on."""
    write(tmp_path / "more.md", 300_000)
    (tmp_path / "AGENTS.md").write_text("@[m](more.md)" * 2, encoding="utf-8")
    problem = get("antigravity").unread_instructions(tmp_path, Config())
    assert "600,000 bytes with the files it includes" in problem


def test_antigravity_is_told_that_a_file_was_cut(tmp_path: Path) -> None:
    """A file up to the limit is announced as complete. Of a longer one the agent reads that the
    end is missing, before and after the text."""
    limit = project_docs.MAX_DOC_BYTES
    write(tmp_path / "AGENTS.md", limit)
    whole = rules.whole_rules(tmp_path)
    assert "This is all of it" in whole and whole.endswith(LAST)
    write(tmp_path / "AGENTS.md", limit, start="é")
    cut = rules.whole_rules(tmp_path)
    assert "This is all of it" not in cut and "the end is missing" in cut
    assert LAST not in cut and "[cut here; read the rest in AGENTS.md" in cut.splitlines()[-1]


@pytest.mark.anyio
async def test_a_resumed_antigravity_conversation_gets_the_file_again_only_if_it_changed(
    tmp_path: Path,
) -> None:
    """`agy` keeps what an earlier start added, and adds what the next one sends."""
    project = tmp_path / "project"
    project.mkdir()
    config = AntigravityConfig(gemini_dir=str(tmp_path / "gemini"))
    log = project / "opened.jsonl"

    async def told(resume: str | None) -> str | None:
        """Start a session and return what it added to the system prompt."""
        log.unlink(missing_ok=True)
        async with started(play(project, config=config, writes_opening=True), resume_id=resume):
            pass
        meta = json.loads(log.read_text(encoding="utf-8").splitlines()[0]).get("_meta")
        return meta and meta["antigravity"]["systemPrompt"]["append"]

    first = write(project / "AGENTS.md", 30_000, start="first")
    given = await told(None)
    assert given is not None and given.endswith(first)
    (conversation,) = [path.name for path in (tmp_path / "gemini/calu-rules").iterdir()]
    assert await told(conversation) is None
    second = write(project / "AGENTS.md", 30_000, start="second")
    given = await told(conversation)
    assert given is not None and given.endswith(second)
    assert await told(conversation) is None
    write(project / "AGENTS.md", 1_000)
    assert await told(conversation) == rules.NO_LONGER
    assert await told(conversation) is None
