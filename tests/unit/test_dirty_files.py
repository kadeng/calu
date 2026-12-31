"""Which files a shell command changed, from git's status (`calu.dirty_files`).

Each test builds a small git repository in the test's temporary directory and looks at it
before and after a change. Nothing outside that directory is read or written.
"""

import subprocess
from pathlib import Path

import pytest

from calu import dirty_files
from calu.dirty_files import Texts, committed_text, look, written_between
from calu.honesty import GitError

FILE_BYTES = 10_000
"""The size limit the tests pass for one file."""


def git(root: Path, *arguments: str) -> str:
    """Run git in a test repository.

    Args:
        root: The repository.
        arguments: The git arguments.

    Returns:
        git's standard output, stripped.
    """
    done = subprocess.run(
        ["git", "-c", "user.email=a@b", "-c", "user.name=a", *arguments],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository with one commit: `src/a.py`, `src/b.py`, and `build/` ignored.

    Args:
        tmp_path: pytest's temporary directory.

    Returns:
        The repository's top directory.
    """
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    (root / "src" / "a.py").write_text("a = 1\n", encoding="utf-8")
    (root / "src" / "b.py").write_text("b = 1\n", encoding="utf-8")
    (root / ".gitignore").write_text("build/\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "first")
    return root


def seen(root: Path, texts: Texts) -> dirty_files.Look:
    """Look at one repository and expect an answer.

    Args:
        root: The repository, which is also the session directory.
        texts: The store for the texts.

    Returns:
        The look.
    """
    found = look(root, [root], texts, FILE_BYTES)
    assert found is not None
    return found


def test_a_look_lists_changed_and_new_text_files_only(repo: Path):
    """A look lists a changed tracked file and a new untracked one. It leaves out an
    unchanged file, a deleted one, one that `.gitignore` excludes, one with a NUL byte, one
    over the size limit, and a directory."""
    (repo / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
    (repo / "src" / "new.py").write_text("n = 1\n", encoding="utf-8")
    (repo / "src" / "b.py").unlink()
    (repo / "build").mkdir()
    (repo / "build" / "out.py").write_text("ignored\n", encoding="utf-8")
    (repo / "blob.bin").write_bytes(b"\x00\x01compiled")
    (repo / "big.txt").write_text("x" * (FILE_BYTES + 1), encoding="utf-8")
    (repo / "empty-dir").mkdir()
    texts = Texts()
    found = seen(repo, texts)
    assert sorted(found.digests) == ["src/a.py", "src/new.py"]
    assert texts.get(found.digests["src/a.py"]) == "a = 2\n"
    assert found.places["src/new.py"] == (repo, "src/new.py")


def test_only_what_changed_between_two_looks_counts_with_the_text_before_the_change(repo: Path):
    """Before the command, `a.py` is already changed and `b.py` is as committed. The
    command changes `a.py` again, changes `b.py`, writes `new.py` and leaves `old.py` alone.

    - `a.py`: the text before is what the earlier look saw, not the committed text.
    - `b.py`: the text before is the committed text.
    - `new.py`: the text before is empty.
    - `old.py`, changed before the command and not by it, does not count.
    """
    (repo / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
    (repo / "src" / "old.py").write_text("o = 1\n", encoding="utf-8")
    texts = Texts()
    before = seen(repo, texts)
    (repo / "src" / "a.py").write_text("a = 3\n", encoding="utf-8")
    (repo / "src" / "b.py").write_text("b = 2\n", encoding="utf-8")
    (repo / "src" / "new.py").write_text("n = 1\n", encoding="utf-8")
    after = seen(repo, texts)
    files, left = written_between(before, after, texts, 8, FILE_BYTES)
    assert sorted(files) == [
        ("src/a.py", "a = 2\n", "a = 3\n"),
        ("src/b.py", "b = 1\n", "b = 2\n"),
        ("src/new.py", "", "n = 1\n"),
    ]
    assert left == []


def test_a_file_that_equals_the_last_commit_again_does_not_count(repo: Path):
    """A command that puts a changed file back to its committed content, or deletes a new
    file, leaves nothing to check."""
    (repo / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
    (repo / "src" / "new.py").write_text("n = 1\n", encoding="utf-8")
    texts = Texts()
    before = seen(repo, texts)
    (repo / "src" / "a.py").write_text("a = 1\n", encoding="utf-8")
    (repo / "src" / "new.py").unlink()
    after = seen(repo, texts)
    assert written_between(before, after, texts, 8, FILE_BYTES) == ([], [])


def test_files_beyond_the_limit_are_named_and_not_returned(repo: Path):
    """With a limit of one file, the second changed file is in the list of the rest. A look at
    the second file alone returns it: the first does not count towards the limit then."""
    texts = Texts()
    before = seen(repo, texts)
    (repo / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
    (repo / "src" / "b.py").write_text("b = 2\n", encoding="utf-8")
    after = seen(repo, texts)
    files, left = written_between(before, after, texts, 1, FILE_BYTES)
    assert [path for path, _before, _now in files] == ["src/a.py"]
    assert left == ["src/b.py"]
    files, left = written_between(before, after, texts, 1, FILE_BYTES, ["src/b.py"])
    assert [path for path, _before, _now in files] == ["src/b.py"]
    assert left == []


def test_a_file_of_a_worktree_inside_the_project_gets_its_own_committed_text(repo: Path):
    """A worktree below the session directory has its own branch. A file changed there is
    named relative to the session directory, and its text before is read from the
    worktree's last commit, by the file's path inside the worktree."""
    nested = repo / ".claude" / "worktrees" / "wta"
    git(repo, "worktree", "add", "-q", "-b", "side", str(nested))
    (nested / "src" / "a.py").write_text("a = 10\n", encoding="utf-8")
    git(nested, "commit", "-q", "-am", "on the side branch")
    texts = Texts()
    before = look(repo, [nested], texts, FILE_BYTES)
    assert before is not None and before.digests == {}
    (nested / "src" / "a.py").write_text("a = 11\n", encoding="utf-8")
    after = look(repo, [nested], texts, FILE_BYTES)
    assert after is not None
    files, _left = written_between(before, after, texts, 8, FILE_BYTES)
    assert files == [(".claude/worktrees/wta/src/a.py", "a = 10\n", "a = 11\n")]


def test_a_look_gives_up_when_too_many_files_differ(repo: Path, monkeypatch: pytest.MonkeyPatch):
    """With more changed files than `MOST_FILES`, `look` answers None."""
    monkeypatch.setattr(dirty_files, "MOST_FILES", 1)
    (repo / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
    (repo / "src" / "b.py").write_text("b = 2\n", encoding="utf-8")
    assert look(repo, [repo], Texts(), FILE_BYTES) is None


def test_a_directory_that_is_no_repository_raises(tmp_path: Path):
    """Outside a git repository git cannot be asked, and `look` says so."""
    with pytest.raises(GitError):
        look(tmp_path, [tmp_path], Texts(), FILE_BYTES)


def test_the_committed_text_of_a_file_the_commit_lacks_is_none(repo: Path):
    """`committed_text` returns the committed text, and None for a file the last commit
    does not hold or whose content is over the limit."""
    assert committed_text(repo, "src/a.py", FILE_BYTES) == "a = 1\n"
    assert committed_text(repo, "src/missing.py", FILE_BYTES) is None
    assert committed_text(repo, "src/a.py", 3) is None


def test_the_text_store_drops_its_oldest_entry_beyond_its_size():
    """A store of ten bytes keeps the two newest five-byte texts. A text that was put
    again counts as new, and a text larger than the whole store is not kept."""
    texts = Texts(limit=10)
    texts.put("one", "11111")
    texts.put("two", "22222")
    texts.put("one", "11111")
    texts.put("three", "33333")
    assert (texts.get("one"), texts.get("two"), texts.get("three")) == ("11111", None, "33333")
    texts.put("huge", "x" * 11)
    assert texts.get("huge") is None and texts.get("one") == "11111"
