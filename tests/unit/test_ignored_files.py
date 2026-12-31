"""The files a shell command names that git ignores, and the paths it writes
(`calu.ignored_files`).

The tests write files in their temporary directory only; most of them build a git
repository there (`git init`). Nothing is printed."""

import subprocess
from pathlib import Path

import pytest

from calu.checkers.rules import Rules
from calu.ignored_files import ignored_named, is_ignored, written_paths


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


def test_is_ignored_tells_an_ignored_file_from_a_listed_one_and_from_no_repository(
    tmp_path: Path,
) -> None:
    """`is_ignored` is true for a file git ignores, false for a file git lists, and false
    where git cannot be asked."""
    root = project(tmp_path)
    assert is_ignored(root / "build" / "tool.py") is True
    assert is_ignored(root / "src" / "tool.py") is False
    assert is_ignored(tmp_path / "elsewhere.py") is False


def test_a_file_outside_every_repository_gives_nothing(tmp_path: Path) -> None:
    """Where git cannot be asked, nothing is named and nothing is raised."""
    (tmp_path / "tool.py").write_text("print(1)\n", encoding="utf-8")
    rules = Rules.from_texts(tmp_path, {})
    assert ignored_named("python tool.py", tmp_path, rules, [tmp_path]) == []


@pytest.mark.parametrize(
    "command",
    [
        "sed -i s/1/2/ build/tool.py",
        "echo x >> build/tool.py",
        "echo x | tee build/tool.py",
        "cp src/tool.py build/tool.py",
    ],
)
def test_written_paths_names_the_file_a_command_writes(tmp_path: Path, command: str) -> None:
    """`sed -i`, an appending redirect, `tee` and the target of `cp` write `build/tool.py`."""
    root = project(tmp_path)
    assert root / "build" / "tool.py" in written_paths(command, root)


@pytest.mark.parametrize(
    "command",
    [
        "grep -n reveal build/tool.py | head -60",
        "sed -n 1,5p build/tool.py",
        "cat build/tool.py",
        "head build/tool.py",
        "wc -l build/tool.py",
        "stat build/tool.py",
        "python build/tool.py",
    ],
)
def test_written_paths_leaves_out_a_file_a_command_reads_or_runs(
    tmp_path: Path, command: str
) -> None:
    """A command that reads the file or runs it does not write it, for the parser.

    The check is that the file is not among the written paths, not that the set is empty:
    the parser counts an attached option value as written too (`head -60` gives the path
    `0`), which names no file of the command."""
    root = project(tmp_path)
    assert root / "build" / "tool.py" not in written_paths(command, root)


def test_written_paths_finds_the_file_through_cd(tmp_path: Path) -> None:
    """`cd build && sed -i ... tool.py` writes `build/tool.py`, as the parser follows the
    `cd`."""
    root = project(tmp_path)
    assert root / "build" / "tool.py" in written_paths("cd build && sed -i s/1/2/ tool.py", root)


def test_known_limit_a_source_of_cp_counts_as_written(tmp_path: Path) -> None:
    """A known limit (case note
    45923e43:agent/records/notes/cases/honesty-mark-on-read-ignored-file.md, review by the lead):
    the shell parser counts every path argument of `cp` as written, the source too. So
    `cp build/tool.py /tmp/` names `build/tool.py` as written although it only reads it.
    A fix belongs in the parser; this test changes when the parser tells sources apart."""
    root = project(tmp_path)
    assert root / "build" / "tool.py" in written_paths(f"cp build/tool.py {tmp_path}/", root)
