"""The files a shell command names that git ignores (`calu.ignored_files`)."""

import subprocess
from pathlib import Path

from calu.checkers.rules import Rules
from calu.ignored_files import ignored_named


def project(tmp_path: Path) -> Path:
    """Build a git repository that ignores `build/`, with a file in it and one outside it.

    Args:
        tmp_path: The test's temporary directory.

    Returns:
        The repository's directory: `src/tool.py` (listed), `build/tool.py` (ignored).
    """
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "build").mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    (root / ".gitignore").write_text("build/\n", encoding="utf-8")
    (root / "src" / "tool.py").write_text("print(1)\n", encoding="utf-8")
    (root / "build" / "tool.py").write_text("print(2)\n", encoding="utf-8")
    (tmp_path / "elsewhere.py").write_text("print(3)\n", encoding="utf-8")
    return root


def test_only_an_ignored_file_inside_the_roots_is_named(tmp_path: Path) -> None:
    """Of three files a command names, only the one git ignores inside the project is
    returned: a listed file and a file outside the roots are not."""
    root = project(tmp_path)
    rules = Rules.from_texts(root, {})
    command = f"python build/tool.py && python src/tool.py && python {tmp_path}/elsewhere.py"
    assert ignored_named(command, root, rules, [root]) == [root / "build" / "tool.py"]


def test_a_command_after_cd_names_the_ignored_file_from_there(tmp_path: Path) -> None:
    """The file is found through a `cd` into the ignored directory, as the shell parser
    follows it."""
    root = project(tmp_path)
    rules = Rules.from_texts(root, {})
    assert ignored_named("cd build && python tool.py", root, rules, [root]) == [
        root / "build" / "tool.py"
    ]


def test_a_file_outside_every_repository_gives_nothing(tmp_path: Path) -> None:
    """Where git cannot be asked, nothing is named and nothing is raised."""
    (tmp_path / "tool.py").write_text("print(1)\n", encoding="utf-8")
    rules = Rules.from_texts(tmp_path, {})
    assert ignored_named("python tool.py", tmp_path, rules, [tmp_path]) == []
