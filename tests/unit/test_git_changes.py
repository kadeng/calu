"""Commits and diffs as a person reviews them (`calu.git_changes`), on real repositories."""

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from calu import git_changes
from calu.git_changes import ChangedFile, GitChanges
from calu.honesty import GitError

BASE = "one\ntwo\nthree\nfour\nfive\nsix\nseven\neight\nnine\nten\n"


def git(root: Path, *arguments: str) -> str:
    """Run git in a test repository.

    Args:
        root: The repository.
        arguments: The arguments.

    Returns:
        What git printed, without the line break at its end.
    """
    done = subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True)
    return done.stdout.decode().rstrip("\n")


def commit(root: Path, message: str) -> str:
    """Commit everything in a test repository.

    Args:
        root: The repository.
        message: The commit message.

    Returns:
        The commit's id.
    """
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Make a repository without a commit on the branch `main`."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Ada")
    git(root, "config", "user.email", "ada@example.org")
    return root


@pytest.fixture
def changes(repo: Path) -> Iterator[GitChanges]:
    """Read the repository's changes; the snapshots are deleted at the end."""
    reader = GitChanges(repo)
    yield reader
    reader.close()


def lines(file: ChangedFile) -> list[tuple[int, int, tuple[str, ...]]]:
    """Write a file's hunks as plain tuples.

    Args:
        file: The file.

    Returns:
        (first old line, first new line, the lines) of each hunk.
    """
    return [(h.old_start, h.new_start, h.lines) for h in file.diff.hunks]


def test_the_log_lists_the_newest_commits_in_pages(repo: Path, changes: GitChanges) -> None:
    ids = []
    for number in range(5):
        (repo / "a.txt").write_text(f"{number}\n")
        ids.append(commit(repo, f"commit {number}\n\nIts body is not listed."))
    first = changes.log(2)
    assert (first.branch, first.uncommitted, first.more) == ("main", 0, True)
    assert [(c.id, c.subject, c.author) for c in first.commits] == [
        (ids[4], "commit 4", "Ada"),
        (ids[3], "commit 3", "Ada"),
    ]
    last = changes.log(2, skip=4)
    assert ([c.id for c in last.commits], last.more) == ([ids[0]], False)
    git(repo, "checkout", "-q", ids[1])
    assert changes.log(9).branch is None


def test_the_uncommitted_changes_hold_edits_new_deleted_and_renamed_files(
    repo: Path, changes: GitChanges
) -> None:
    """The change is partly staged, a file name needs quoting in git's output, a link became a
    file, and one file only got the executable bit."""
    (repo / ".gitignore").write_text("build/\n")
    (repo / "edited.txt").write_text(BASE)
    (repo / "gone.txt").write_text("bye\n")
    (repo / "old name.txt").write_text(BASE)
    (repo / "tool.sh").write_text("echo\n")
    (repo / 'odd "ü".txt').write_text("x\n")
    (repo / "link").symlink_to("edited.txt")
    commit(repo, "base")
    (repo / "edited.txt").write_text(BASE.replace("two\n", "2\n").replace("nine\n", ""))
    git(repo, "add", "edited.txt")
    (repo / "edited.txt").write_text(BASE.replace("two\n", "2\nzwei\n").replace("nine\n", ""))
    (repo / "gone.txt").unlink()
    git(repo, "mv", "old name.txt", "new name.txt")
    (repo / "tool.sh").chmod(0o755)
    (repo / 'odd "ü".txt').write_text("x\ny")
    (repo / "link").unlink()
    (repo / "link").write_text("a file now\n")
    (repo / "sub").mkdir()
    (repo / "sub" / "new.py").write_text("print()\n")
    (repo / "build").mkdir()
    (repo / "build" / "ignored.txt").write_text("no\n")
    before = git(repo, "status", "--porcelain"), sorted((repo / ".git").rglob("*"))

    found = {file.path: file for file in changes.changed(None).files}

    assert {path: (file.status, file.old_path) for path, file in found.items()} == {
        "edited.txt": ("changed", None),
        "gone.txt": ("deleted", None),
        "new name.txt": ("renamed", "old name.txt"),
        "tool.sh": ("changed", None),
        'odd "ü".txt': ("changed", None),
        "link": ("type", None),
        "sub/new.py": ("added", None),
    }
    edited = found["edited.txt"]
    assert (edited.diff.added, edited.diff.removed) == (2, 2)
    assert lines(edited) == [
        (
            1,
            1,
            (
                " one",
                "-two",
                "+2",
                "+zwei",
                " three",
                " four",
                " five",
                " six",
                " seven",
                " eight",
                "-nine",
                " ten",
            ),
        )
    ]
    assert lines(found["gone.txt"]) == [(1, 0, ("-bye",))]
    assert lines(found['odd "ü".txt']) == [(1, 1, (" x", "+y"))]
    assert lines(found["link"]) == [(1, 1, ("-edited.txt", "+a file now"))]
    assert lines(found["sub/new.py"]) == [(0, 1, ("+print()",))]
    assert lines(found["new name.txt"]) == lines(found["tool.sh"]) == []
    # Neither the index nor the objects of the repository were written to.
    assert (git(repo, "status", "--porcelain"), sorted((repo / ".git").rglob("*"))) == before


def test_a_snapshot_keeps_what_was_shown_while_the_agent_goes_on(
    repo: Path, changes: GitChanges
) -> None:
    (repo / "a.txt").write_text("one\n")
    commit(repo, "base")
    (repo / "a.txt").write_text("one\ntwo\n")
    shown = changes.changed(None).files[0]
    (repo / "a.txt").write_text("zero\none\nTWO\n")
    later = changes.changed(None).files[0]
    assert changes.content(shown.new) == "one\ntwo\n"
    assert changes.content(shown.old) == "one\n"
    assert changes.content(later.new) == "zero\none\nTWO\n"
    changes.close()
    with pytest.raises(GitError):
        changes.content(shown.new)


def test_a_change_of_the_same_length_in_the_same_moment_is_found(
    repo: Path, changes: GitChanges
) -> None:
    """The file has the size and the time it had when it was committed, and the index is not
    newer. git then compares the contents, and so must the snapshot, whose index is a copy. The
    moment is a past one: git marks a file that is as new as the index it writes."""
    git(repo, "config", "core.trustctime", "false")
    (repo / "a.txt").write_text("one\n")
    moment = (repo / "a.txt").stat().st_mtime_ns - 10**10
    os.utime(repo / "a.txt", ns=(moment, moment))
    commit(repo, "base")
    (repo / "a.txt").write_text("two\n")
    os.utime(repo / "a.txt", ns=(moment, moment))
    os.utime(repo / ".git" / "index", ns=(moment, moment))
    assert [file.path for file in changes.changed(None).files] == ["a.txt"]


def test_a_snapshot_leaves_no_file_in_a_repository_with_a_split_index(
    repo: Path, changes: GitChanges
) -> None:
    """With `core.splitIndex` git keeps a part of each index it writes in the git directory. The
    snapshot's index is one whole file, although it begins as a copy of a split one."""
    git(repo, "config", "core.splitIndex", "true")
    (repo / "a.txt").write_text("one\n")
    commit(repo, "base")
    (repo / "a.txt").write_text("two\n")
    (repo / "b.txt").write_text("new\n")
    before = sorted((repo / ".git").rglob("*"))
    assert [path for path in before if path.name.startswith("sharedindex.")]
    assert [file.path for file in changes.changed(None).files] == ["a.txt", "b.txt"]
    assert sorted((repo / ".git").rglob("*")) == before


def test_a_commit_is_compared_with_its_first_parent(repo: Path, changes: GitChanges) -> None:
    (repo / "a.txt").write_text("one\n")
    root = commit(repo, "root")
    git(repo, "checkout", "-q", "-b", "side")
    (repo / "side.txt").write_text("side\n")
    commit(repo, "side")
    git(repo, "checkout", "-q", "main")
    (repo / "main.txt").write_text("main\n")
    commit(repo, "main")
    git(repo, "merge", "-q", "--no-edit", "side")
    merge = git(repo, "rev-parse", "HEAD")
    assert [f.path for f in changes.changed(merge).files] == ["side.txt"]
    (first,) = changes.changed(root).files
    assert (first.path, first.status, lines(first)) == ("a.txt", "added", [(0, 1, ("+one",))])


def test_a_repository_without_a_commit_shows_every_file_as_new(
    repo: Path, changes: GitChanges
) -> None:
    (repo / "a.txt").write_text("one\n")
    log = changes.log(5)
    assert (log.branch, log.uncommitted, log.commits, log.more) == ("main", 1, (), False)
    assert [(f.path, f.status) for f in changes.changed(None).files] == [("a.txt", "added")]


def test_gitattributes_hide_no_change_and_binary_files_have_no_lines(
    repo: Path, changes: GitChanges
) -> None:
    """The attributes call the source binary and name a diff program, as an agent could."""
    (repo / "a.py").write_text("safe()\n")
    (repo / "logo.png").write_bytes(b"\x89PNG\0one")
    commit(repo, "base")
    ran = repo.parent / "ran"
    git(repo, "config", "diff.own.command", f"touch {ran}")
    git(repo, "config", "diff.own.textconv", f"touch {ran}")
    (repo / ".gitattributes").write_text("a.py -diff binary\n*.png diff=own\n")
    (repo / "a.py").write_text("harmful()\n")
    (repo / "logo.png").write_bytes(b"\x89PNG\0two")
    found = {file.path: file for file in changes.changed(None).files}
    assert lines(found["a.py"]) == [(1, 1, ("-safe()", "+harmful()"))]
    assert (found["logo.png"].diff.binary, lines(found["logo.png"])) == (True, [])
    assert not ran.exists()


def test_long_diffs_are_cut_and_can_be_read_whole(
    repo: Path, changes: GitChanges, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(git_changes, "MAX_FILE_LINES", 3)
    monkeypatch.setattr(git_changes, "MAX_LINES", 4)
    monkeypatch.setattr(git_changes, "MAX_FILES", 3)
    for name in "abcd":
        (repo / f"{name}.txt").write_text(BASE)
    shown = changes.changed(None)
    assert shown.left_out == 1
    a, b, _c = shown.files
    assert (lines(a), a.diff.added, a.diff.cut) == ([(0, 1, ("+one", "+two", "+three"))], 10, True)
    assert (lines(b), b.diff.added, b.diff.cut) == ([], 10, True)
    whole = changes.file_diff(b.old, b.new, 100)
    assert (len(whole.hunks[0].lines), whole.cut) == (10, False)


def test_a_large_file_is_listed_without_its_content(
    repo: Path, changes: GitChanges, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "tracked.txt").write_text("small\n")
    commit(repo, "base")
    monkeypatch.setattr(git_changes, "MAX_BLOB_BYTES", 20)
    (repo / "tracked.txt").write_text("x" * 30)
    (repo / "data.bin").write_text("y" * 30)
    found = {file.path: file for file in changes.changed(None).files}
    assert found["tracked.txt"].too_large and found["data.bin"].too_large
    assert found["data.bin"].new is None
    with pytest.raises(GitError, match="too large"):
        changes.content(found["tracked.txt"].new)


def test_a_worktree_and_a_directory_below_the_top_show_the_whole_repository(
    repo: Path, tmp_path: Path
) -> None:
    (repo / "sub").mkdir()
    (repo / "sub" / "a.txt").write_text("one\n")
    commit(repo, "base")
    git(repo, "worktree", "add", "-q", str(tmp_path / "wt"), "-b", "other")
    (tmp_path / "wt" / "top.txt").write_text("new\n")
    (tmp_path / "wt" / "sub" / "a.txt").write_text("two\n")
    reader = GitChanges(tmp_path / "wt" / "sub")
    try:
        assert reader.top() == tmp_path / "wt"
        assert (reader.log(1).branch, reader.log(1).uncommitted) == ("other", 2)
        assert [f.path for f in reader.changed(None).files] == ["sub/a.txt", "top.txt"]
    finally:
        reader.close()
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("bad", ["HEAD", "--output=x", "a" * 39, "", "main"])
def test_only_full_object_ids_are_taken(repo: Path, changes: GitChanges, bad: str) -> None:
    with pytest.raises(ValueError, match="no full"):
        changes.changed(bad)
    with pytest.raises(ValueError, match="no full"):
        changes.content(bad)
    if bad:
        with pytest.raises(ValueError, match="no full"):
            changes.file_diff(bad, None)


def test_a_directory_outside_git_and_an_unknown_commit_are_errors(
    repo: Path, changes: GitChanges, tmp_path: Path
) -> None:
    """Both raise `GitError`. The test removes `GIT_DIR` from the environment of the test
    process and does not restore it."""
    os.environ.pop("GIT_DIR", None)
    with pytest.raises(GitError, match="not a git repository"):
        GitChanges(tmp_path).log(5)
    with pytest.raises(GitError):
        changes.changed("1" * 40)


def test_an_attribute_for_every_path_hides_no_change(repo: Path, changes: GitChanges) -> None:
    """git looks attributes up with the object id as the path, and `*` matches that too."""
    (repo / "a.py").write_text("safe()\n")
    (repo / "logo.png").write_bytes(b"\x89PNG\0one")
    commit(repo, "base")
    (repo / ".gitattributes").write_text("* -diff\n")
    (repo / "a.py").write_text("harmful()\n")
    (repo / "logo.png").write_bytes(b"\x89PNG\0two")
    found = {file.path: file for file in changes.changed(None).files}
    diff = found["a.py"].diff
    assert lines(found["a.py"]) == [(1, 1, ("-safe()", "+harmful()"))]
    assert (diff.added, diff.removed, diff.binary) == (1, 1, False)
    assert (found["logo.png"].diff.binary, lines(found["logo.png"])) == (True, [])


def test_an_attribute_can_make_git_compare_binary_contents_as_text(
    repo: Path, changes: GitChanges
) -> None:
    """A changed file has hunks then, although its contents have a NUL byte. An added file has no
    diff by git and stays binary."""
    (repo / "data").write_bytes(b"a\0b\n1\n")
    commit(repo, "base")
    (repo / ".gitattributes").write_text("* diff\n")
    (repo / "data").write_bytes(b"a\0c\n1\n")
    (repo / "new").write_bytes(b"a\0c\n1\n")
    found = {file.path: file for file in changes.changed(None).files}
    assert found["data"].diff.binary is False
    assert lines(found["data"]) == [(1, 1, ("-a\0b", "+a\0c", " 1"))]
    assert (found["new"].diff.binary, lines(found["new"])) == (True, [])


@pytest.mark.parametrize("setting", ["true", "false"])
def test_blank_context_lines_are_kept_whatever_git_is_configured_to_print(
    repo: Path, changes: GitChanges, setting: str
) -> None:
    git(repo, "config", "diff.suppressBlankEmpty", setting)
    (repo / "a.txt").write_text("a\n\nb\nc\n\n")
    commit(repo, "base")
    (repo / "a.txt").write_text("a\n\nB\nc\n\n")
    (file,) = changes.changed(None).files
    assert lines(file) == [(1, 1, (" a", " ", "-b", "+B", " c", " "))]


def test_a_stash_is_no_uncommitted_file(repo: Path, changes: GitChanges) -> None:
    """With `status.showStash` git adds a header record to the list of files."""
    git(repo, "config", "status.showStash", "true")
    (repo / "a.txt").write_text("one\n")
    commit(repo, "base")
    (repo / "a.txt").write_text("two\n")
    git(repo, "stash", "push", "-q")
    assert changes.log(1).uncommitted == 0
    (repo / "# new.txt").write_text("a file whose name looks like a header\n")
    assert changes.log(1).uncommitted == 1
