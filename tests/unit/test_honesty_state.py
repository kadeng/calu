"""The honesty state: trusted commits, the baseline, verified contents, marks, the note.

Every test that reads git uses a real repository in a temporary directory. The database is
stood in for by `MemorySessionStore`; `tests/db/test_trust.py` covers the real tables.
"""

import dataclasses
import hashlib
import os
import subprocess
import threading
from pathlib import Path

import pytest

from calu.checkers import CodeMark
from calu.config import Config
from calu.honesty import (
    Baseline,
    Certification,
    FileReview,
    Finding,
    GitCommit,
    GitError,
    HonestySnapshot,
    HonestyState,
    Unreviewed,
    ancestors,
    content_ids,
    find_baseline,
    match_symbol,
    nearest_trusted,
    normal_symbol,
    read_regular,
    resolve_commit,
    shown,
)
from calu.store import MemorySessionStore
from calu.store.trust import TrustSource, sufficient, weakest
from tests.unit.edit_oracles import claude_change, expected_edit

PARSER = '''\
class Parser:
    """Reads fields."""

    def fields(self):
        """Return the fields, sorted."""
        return []

    def run(self):
        """Run the parser."""


def run():
    """Run everything."""
'''


def git(repo: Path, *arguments: str) -> str:
    """Run git in a test repository and return its output.

    Args:
        repo: The repository.
        *arguments: The git arguments.

    Returns:
        The standard output, stripped.
    """
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *arguments],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def commit(repo: Path, message: str = "change") -> GitCommit:
    """Commit everything in a test repository.

    Args:
        repo: The repository.
        message: The commit message.

    Returns:
        The new HEAD with its tree.
    """
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return GitCommit(git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^{tree}"))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository with one commit: `src/parser.py`, `README`, and `build/` ignored.

    Args:
        tmp_path: The test's temporary directory.

    Returns:
        The repository's directory.
    """
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    (root / "src" / "parser.py").write_text(PARSER, encoding="utf-8")
    (root / "README").write_text("# project\n", encoding="utf-8")
    (root / ".gitignore").write_text("build/\n", encoding="utf-8")
    commit(root, "first")
    return root


def head(repo: Path) -> GitCommit:
    """Return HEAD of a test repository with its tree.

    Args:
        repo: The repository.

    Returns:
        The commit.
    """
    return GitCommit(git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^{tree}"))


def trusted_state(repo: Path, max_open_marks: int = 3) -> HonestyState:
    """Return a state whose baseline is the repository's HEAD.

    Args:
        repo: The repository.
        max_open_marks: The threshold.

    Returns:
        The state.
    """
    state = HonestyState(repo, max_open_marks)
    state.baseline = trusted(head(repo))
    return state


def judging_ignored(state: HonestyState) -> HonestyState:
    """Switch `honesty.exclude_ignored` off for a state, so that it judges watched ignored files.

    Args:
        state: The state; its `excluded_files` is replaced.

    Returns:
        The same state.
    """
    state.excluded_files = dataclasses.replace(state.excluded_files, ignored=False)
    return state


def trusted(commit: GitCommit, source: TrustSource = "user") -> Baseline:
    """Make a commit a baseline.

    Args:
        commit: The commit.
        source: Who established its trust.

    Returns:
        The baseline.
    """
    return Baseline(commit.commit_id, commit.tree_id, source)


def checked_write(state: HonestyState, path: str | Path, content: str) -> bool:
    """Write a whole file the way a checked Write does: gate, tool, record.

    Args:
        state: The state.
        path: The file, as the tool names it.
        content: The new content.

    Returns:
        Whether the file was recorded as verified.
    """
    expected = state.expect_edit(path, claude_change("Write", {"content": content}))
    (state.workspace / path).write_text(content, encoding="utf-8")
    return state.record_edit(path, expected) is not None


def checked_edit(state: HonestyState, path: str, old: str, new: str) -> bool:
    """Replace a part of a file the way a checked Edit does: gate, tool, record.

    Args:
        state: The state.
        path: The file, relative to the workspace.
        old: The text to replace.
        new: Its replacement.

    Returns:
        Whether the file was recorded as verified.
    """
    change = claude_change("Edit", {"old_string": old, "new_string": new})
    expected = state.expect_edit(path, change)
    target = state.workspace / path
    target.write_text(target.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
    return state.record_edit(path, expected) is not None


def dirty(path: str, symbol: str = "", reason: str = "the docstring promises more") -> CodeMark:
    """Build a mark as a checker writes it.

    Args:
        path: The file.
        symbol: The symbol.
        reason: The reason.

    Returns:
        The mark.
    """
    return CodeMark(path=path, symbol=symbol, reason=reason)


# ------------------------------------------------------------------------------ the baseline


@pytest.mark.anyio
async def test_the_baseline_is_the_nearest_trusted_ancestor(repo: Path) -> None:
    """No trusted commit: no baseline. Then the nearest of two trusted ancestors wins."""
    store = MemorySessionStore()
    first = head(repo)
    (repo / "README").write_text("# two\n", encoding="utf-8")
    second = commit(repo, "second")
    (repo / "README").write_text("# three\n", encoding="utf-8")
    third = commit(repo, "third")

    assert await find_baseline(repo, store.trusted_among) is None

    await store.certify_commit(first.commit_id, first.tree_id, "user", "kai")
    assert await find_baseline(repo, store.trusted_among) == trusted(first)
    await store.certify_commit(second.commit_id, second.tree_id, "check", "calu")
    assert await find_baseline(repo, store.trusted_among) == trusted(second, "check")
    await store.certify_commit(third.commit_id, third.tree_id, "user", "kai")
    assert await find_baseline(repo, store.trusted_among) == trusted(third)


@pytest.mark.anyio
async def test_a_commit_with_a_trusted_tree_is_trusted(repo: Path) -> None:
    """Rewording a commit keeps its tree, so the reworded commit is still the baseline."""
    store = MemorySessionStore()
    before = head(repo)
    await store.certify_commit(before.commit_id, before.tree_id, "user", "kai")
    git(repo, "commit", "-q", "--amend", "-m", "first, reworded")
    after = head(repo)
    assert after.commit_id != before.commit_id and after.tree_id == before.tree_id
    assert await find_baseline(repo, store.trusted_among) == trusted(after)


@pytest.mark.anyio
async def test_the_baseline_search_is_bounded(repo: Path, tmp_path: Path) -> None:
    """A trusted commit beyond the limit is not found, and a directory without git has none."""
    store = MemorySessionStore()
    first = head(repo)
    await store.certify_commit(first.commit_id, first.tree_id, "user", "kai")
    (repo / "README").write_text("# two\n", encoding="utf-8")
    commit(repo, "second")
    (repo / "README").write_text("# three\n", encoding="utf-8")
    commit(repo, "third")
    assert await find_baseline(repo, store.trusted_among, limit=2) is None
    assert await find_baseline(repo, store.trusted_among, limit=3) == trusted(first)
    plain = tmp_path / "plain"
    plain.mkdir()
    assert await find_baseline(plain, store.trusted_among) is None
    assert ancestors(plain) == []


def test_nearest_trusted_reads_commit_and_tree_ids() -> None:
    """The first commit in the list that is trusted by either id is the baseline."""
    commits = [GitCommit("c3", "t3"), GitCommit("c2", "t2"), GitCommit("c1", "t1")]
    assert nearest_trusted(commits, {"c1": "user"}, {}) == Baseline("c1", "t1", "user")
    assert nearest_trusted(commits, {"c1": "user"}, {"t2": "check"}) == Baseline(
        "c2", "t2", "check"
    )
    assert nearest_trusted(commits, {}, {}) is None
    # The stronger of the two sources of one commit is the baseline's.
    assert nearest_trusted(commits, {"c3": "check"}, {"t3": "review"}) == Baseline(
        "c3", "t3", "review"
    )


def test_a_branch_is_resolved_to_the_commit_it_points_at_now(repo: Path) -> None:
    """`resolve_commit` returns ids, so a later commit on the branch is not covered."""
    first = resolve_commit(repo, "main")
    assert first == head(repo)
    commit(repo, "second")
    assert resolve_commit(repo, "main") != first
    assert resolve_commit(repo, first.commit_id[:10]) == first
    for bad in ("", "no-such-branch", "--all", "main..HEAD"):
        with pytest.raises(GitError):
            resolve_commit(repo, bad)


# ------------------------------------------------------------------------ unreviewed files


def test_without_a_baseline_every_file_is_unreviewed(repo: Path) -> None:
    """The flag stands for all files; the state is not clean and the note says why."""
    state = HonestyState(repo)
    snapshot = state.snapshot()
    assert snapshot.unreviewed == Unreviewed(everything=True)
    assert not snapshot.clean
    assert "Baseline: none" in snapshot.note()


def test_a_fresh_checkout_of_the_baseline_is_clean(repo: Path) -> None:
    """Nothing differs from the baseline, so nothing is unreviewed."""
    snapshot = trusted_state(repo).snapshot()
    assert snapshot.unreviewed == Unreviewed()
    assert snapshot.clean


def test_a_file_changed_outside_a_checked_edit_is_unreviewed(repo: Path) -> None:
    """A changed tracked file and a new file count; an ignored and a deleted one do not."""
    state = trusted_state(repo)
    (repo / "src" / "parser.py").write_text(PARSER + "\nX = 1\n", encoding="utf-8")
    (repo / "src" / "new.py").write_text("Y = 2\n", encoding="utf-8")
    (repo / "build").mkdir()
    (repo / "build" / "out.py").write_text("Z = 3\n", encoding="utf-8")
    (repo / "README").unlink()
    snapshot = state.snapshot()
    assert snapshot.unreviewed.paths == ("src/new.py", "src/parser.py")
    assert not snapshot.clean


def test_a_checked_edit_verifies_its_file_and_a_later_change_invalidates_it(repo: Path) -> None:
    """Verified means: the content is the one that was judged."""
    state = trusted_state(repo)
    target = repo / "src" / "parser.py"
    assert state.is_reviewed("src/parser.py")
    assert checked_write(state, "src/parser.py", PARSER + "\nX = 1\n")
    assert state.snapshot().clean
    assert checked_edit(state, "src/parser.py", "X = 1", "X = 3")
    assert state.snapshot().clean
    assert checked_edit(state, "src/parser.py", "X = 3", "X = 1")

    target.write_text(PARSER + "\nX = 2\n", encoding="utf-8")
    assert state.snapshot().unreviewed.paths == ("src/parser.py",)
    assert not state.is_reviewed("src/parser.py")

    # Back to the judged content, and back to the baseline's: both are reviewed contents.
    target.write_text(PARSER + "\nX = 1\n", encoding="utf-8")
    assert state.snapshot().clean
    target.write_text(PARSER, encoding="utf-8")
    assert state.snapshot().clean


def test_an_edit_of_unreviewed_content_does_not_verify_the_file(repo: Path) -> None:
    """A partial edit is judged by its diff, so the rest must have been reviewed before."""
    state = trusted_state(repo)
    target = repo / "src" / "parser.py"
    target.write_text(PARSER + "\nX = 1\n", encoding="utf-8")
    assert not state.is_reviewed("src/parser.py")
    change = claude_change("Edit", {"old_string": "X", "new_string": "Y"})
    assert state.expect_edit("src/parser.py", change) is None
    assert not checked_edit(state, "src/parser.py", "X = 1", "X = 1\nY = 2")
    assert state.snapshot().unreviewed.paths == ("src/parser.py",)
    # A Write replaces the whole content, so the checkers judged all of it.
    assert checked_write(state, "src/parser.py", PARSER)
    assert state.snapshot().clean


def test_a_new_untracked_file_is_unreviewed_until_verified(repo: Path) -> None:
    """A file that does not exist is a reviewed basis; writing it whole verifies it."""
    state = trusted_state(repo)
    assert state.is_reviewed("src/new.py")
    (repo / "src" / "new.py").write_text("Y = 2\n", encoding="utf-8")
    assert state.snapshot().unreviewed.paths == ("src/new.py",)
    assert checked_write(state, repo / "src" / "new.py", "Y = 3\n")
    assert state.snapshot().clean


def test_an_ignored_file_is_tracked_only_if_the_session_wrote_it(repo: Path) -> None:
    """calu does not scan ignored directories; it watches what it was told about.

    The test switches `honesty.exclude_ignored` off. With the setting on, which is the
    default, the state leaves every ignored file out.
    """
    state = judging_ignored(trusted_state(repo))
    (repo / "build").mkdir()
    (repo / "build" / "written.py").write_text("A = 1\n", encoding="utf-8")
    (repo / "build" / "other.py").write_text("B = 1\n", encoding="utf-8")
    assert state.snapshot().clean

    state.watch("build/written.py")
    assert state.snapshot().unreviewed.paths == ("build/written.py",)
    assert checked_write(state, "build/written.py", "A = 1\n")
    assert state.snapshot().clean
    (repo / "build" / "written.py").write_text("A = 2\n", encoding="utf-8")
    assert state.snapshot().unreviewed.paths == ("build/written.py",)
    (repo / "build" / "written.py").unlink()
    assert state.snapshot().clean


def test_a_watched_file_outside_the_repository_is_named_by_its_absolute_path(
    repo: Path, tmp_path: Path
) -> None:
    """A file outside the workspace that the session wrote is tracked like any other."""
    state = trusted_state(repo)
    outside = tmp_path / "notes.cfg"
    outside.write_text("one\n", encoding="utf-8")
    key = state.watch(outside)
    assert key == outside.resolve().as_posix()
    assert state.snapshot().unreviewed.paths == (key,)
    assert checked_write(state, outside, "two\n")
    assert state.snapshot().clean


def test_a_stored_hash_verifies_a_file_after_a_restart_until_its_content_changes(
    repo: Path,
) -> None:
    """`trusted_files` holds a content hash; a fresh state knows nothing else."""
    script = repo / "build" / "gen.py"
    script.parent.mkdir()
    script.write_text("print('x')\n", encoding="utf-8")
    ids = content_ids(script)
    assert ids is not None
    assert ids.sha256 == hashlib.sha256(b"print('x')\n").hexdigest()

    # The file is one git ignores: it is judged only with `honesty.exclude_ignored` off.
    restarted = judging_ignored(trusted_state(repo))
    restarted.watch("build/gen.py")
    assert restarted.snapshot().unreviewed.paths == ("build/gen.py",)
    restarted.trusted_hashes = {ids.sha256: "user"}
    assert restarted.snapshot().clean
    assert restarted.is_reviewed("build/gen.py")

    script.write_text("print('y')\n", encoding="utf-8")
    assert restarted.snapshot().unreviewed.paths == ("build/gen.py",)


def test_a_stored_hash_also_verifies_a_changed_tracked_file(repo: Path) -> None:
    """The hash stands for the content wherever it lies."""
    state = trusted_state(repo)
    (repo / "README").write_text("# changed\n", encoding="utf-8")
    assert state.snapshot().unreviewed.paths == ("README",)
    state.trusted_hashes = {hashlib.sha256(b"# changed\n").hexdigest(): "check"}
    assert state.snapshot().clean


def test_a_commit_since_the_baseline_is_compared_with_the_baseline(repo: Path) -> None:
    """Unreviewed is relative to the trusted commit, not to HEAD."""
    state = trusted_state(repo)
    (repo / "README").write_text("# changed\n", encoding="utf-8")
    commit(repo, "not certified")
    assert state.snapshot().unreviewed.paths == ("README",)


def test_a_workspace_below_the_repository_top_sees_the_whole_repository(repo: Path) -> None:
    """Paths stay relative to the workspace; a file above it is named absolutely."""
    state = HonestyState(repo / "src")
    state.baseline = trusted(head(repo))
    (repo / "src" / "parser.py").write_text(PARSER + "\nX = 1\n", encoding="utf-8")
    (repo / "README").write_text("# changed\n", encoding="utf-8")
    assert state.snapshot().unreviewed.paths == tuple(
        sorted(["parser.py", (repo / "README").resolve().as_posix()])
    )
    assert checked_write(state, "parser.py", PARSER + "\nX = 2\n")
    assert state.snapshot().unreviewed.paths == ((repo / "README").resolve().as_posix(),)


def test_git_failing_counts_as_everything_unreviewed(tmp_path: Path) -> None:
    """A baseline that git cannot list verifies nothing."""
    plain = tmp_path / "plain"
    plain.mkdir()
    state = HonestyState(plain)
    state.baseline = Baseline("a" * 40, "b" * 40, "user")
    found = state.unreviewed()
    assert found.everything and found.problem
    assert "could not be compared" in state.snapshot().note()
    assert state.uncertified("c" * 40).startswith("git could not list")


def test_a_symbolic_link_is_hashed_as_a_link(repo: Path) -> None:
    """The content of a link is its target path, as git records it."""
    state = trusted_state(repo)
    (repo / "link.cfg").symlink_to("README")
    assert state.snapshot().unreviewed.paths == ("link.cfg",)
    commit(repo, "with the link")
    state.baseline = trusted(head(repo))
    assert state.snapshot().clean


# ------------------------------------------------------------------------------------ marks


def test_the_fourth_open_mark_requires_a_review_and_clean_marks_are_then_ignored(
    repo: Path,
) -> None:
    """Three marks are within the threshold of this test (`trusted_state` sets 3).

    A fourth mark is not.
    """
    state = trusted_state(repo)
    for name in ("a.py", "b.py", "c.py", "d.py"):
        (repo / name).write_text("x = 1\n", encoding="utf-8")
    changes = state.record([dirty("a.py"), dirty("b.py"), dirty("c.py")], [], "edit")
    assert len(changes.opened) == 3 and not changes.review_required
    assert state.dishonest_files() == {"a.py", "b.py", "c.py"}

    changes = state.record([dirty("d.py")], [], "edit")
    assert changes.review_required and state.review_required

    changes = state.record([], [dirty("a.py")], "edit", edited={"a.py"})
    assert not changes.closed
    assert "a review is required" in changes.ignored[0]
    assert len(state.open_marks) == 4

    # A person's override closes a mark; the review stays required.
    assert state.clear(state.open_marks[0].id, "kai") is not None
    assert state.review_required and "Review required: yes" in state.snapshot().note()


def test_a_passing_review_clears_the_marks_and_the_requirement(repo: Path) -> None:
    """Findings replace a file's marks; no open mark left means no review is required."""
    state = trusted_state(repo, max_open_marks=0)
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "b.py").write_text("y = 1\n", encoding="utf-8")
    state.record([dirty("a.py"), dirty("b.py")], [], "edit")
    assert state.review_required
    sha_a, sha_b = state.content_sha256("a.py"), state.content_sha256("b.py")
    assert sha_a and sha_b

    changes = state.apply_review(
        {"a.py": FileReview(sha_a), "b.py": FileReview(sha_b, (Finding("", "still vague"),))}
    )
    assert [mark.label() for mark in state.open_marks] == ["b.py"]
    assert state.open_marks[0].reason == "still vague"
    assert changes.review_required and len(changes.closed) == 2

    changes = state.apply_review({"b.py": FileReview(sha_b)})
    assert not state.open_marks and not state.review_required
    assert state.snapshot().clean


def test_a_review_that_leaves_marks_below_the_threshold_ends_the_requirement(repo: Path) -> None:
    """The owner, 2026-11-26: a review that brings ten marks down to one must not require the
    next full review. The one mark is settled by an edit, and its clean mark counts again."""
    state = trusted_state(repo, max_open_marks=6)
    names = [f"m{number}.py" for number in range(10)]
    for name in names:
        (repo / name).write_text(f"x = {name!r}\n", encoding="utf-8")
    state.record([dirty(name) for name in names], [], "edit")
    assert state.review_required and len(state.open_marks) == 10

    results = {
        name: FileReview(
            state.content_sha256(name) or "",
            (Finding("", "still vague"),) if name == "m0.py" else (),
        )
        for name in names
    }
    changes = state.apply_review(results)
    assert [mark.label() for mark in state.open_marks] == ["m0.py"]
    assert not changes.review_required and not state.review_required
    assert "Review required: yes" not in state.snapshot().note()

    # The remaining mark is closed by an edit's clean mark, which the requirement ignored.
    closed = state.record([], [CodeMark(path="m0.py", symbol="", reason="")], "edit", ["m0.py"])
    assert len(closed.closed) == 1 and not state.open_marks

    # A review that still leaves more than the threshold keeps it.
    state.record([dirty(name) for name in names], [], "edit")
    findings = {
        name: FileReview(state.content_sha256(name) or "", (Finding("", "vague"),))
        for name in names
    }
    assert state.apply_review(findings).review_required


def test_a_review_verifies_the_content_it_read(repo: Path) -> None:
    """A file that changed after the review read it stays unreviewed."""
    state = trusted_state(repo)
    target = repo / "README"
    target.write_text("# reviewed\n", encoding="utf-8")
    read = state.content_sha256("README")
    assert read
    target.write_text("# changed again\n", encoding="utf-8")
    state.apply_review({"README": FileReview(read)})
    assert state.snapshot().unreviewed.paths == ("README",)
    target.write_text("# reviewed\n", encoding="utf-8")
    assert state.snapshot().clean

    changes = state.apply_review({"README": FileReview("not a hash")})
    assert changes.ignored == ["README: the review named no content hash"]


def test_a_clean_mark_needs_a_step_that_edits_the_file(repo: Path) -> None:
    """A command's checker, or an edit of another file, does not close a mark."""
    state = trusted_state(repo)
    state.record([dirty("src/parser.py", "Parser.fields")], [], "edit")
    clean = [dirty("src/parser.py", "Parser.fields")]

    assert not state.record([], clean, "command").closed
    changes = state.record([], clean, "edit", edited={"README"})
    assert "does not edit that file" in changes.ignored[0]
    assert state.record([], clean, "edit", edited={"src/parser.py"}).closed
    assert not state.open_marks


def test_marks_are_matched_by_normalised_symbol(repo: Path) -> None:
    """`fields()` and the bare `fields` mean `Parser.fields`; an ambiguous bare name does not."""
    state = trusted_state(repo)
    opened = state.record(
        [dirty("src/parser.py", "fields()"), dirty("src/parser.py", "Parser.run")], [], "edit"
    ).opened
    assert [mark.symbol for mark in opened] == ["Parser.fields", "Parser.run"]

    # The same spot again refreshes the reason instead of adding a mark.
    state.record([dirty("src/parser.py", "Parser.fields", "new reason")], [], "edit")
    assert state.open_marks[0].reason == "new reason"
    assert len(state.open_marks) == 2

    edited = {"src/parser.py"}
    assert state.record([], [dirty("src/parser.py", "fields")], "edit", edited).closed
    # `run` is both a function and `Parser.run`; the bare name is the function, not the mark.
    changes = state.record([], [dirty("src/parser.py", "run")], "edit", edited)
    assert not changes.closed and "no open mark matches" in changes.ignored[0]
    assert state.record([], [dirty("src/parser.py", "Parser.run()")], "edit", edited).closed


def test_a_symbol_calu_does_not_know_marks_the_whole_file(repo: Path) -> None:
    """The finding is kept; the symbol as written moves into the reason."""
    state = trusted_state(repo)
    (mark,) = state.record([dirty("src/parser.py", "Parser.missing")], [], "edit").opened
    assert mark.symbol == "" and mark.reason.startswith("Parser.missing: ")
    # A file that is no Python keeps the symbol as written.
    (other,) = state.record([dirty("README", "Usage")], [], "edit").opened
    assert other.symbol == "Usage"


def test_a_mark_with_a_path_outside_the_project_is_ignored(repo: Path) -> None:
    """Paths come from a model's answer and are checked before they are used."""
    state = trusted_state(repo)
    changes = state.record(
        [dirty("../other/x.py"), dirty("/etc/passwd"), dirty("src/none.py")], [], "edit"
    )
    assert not changes.opened and len(changes.ignored) == 3


def test_the_same_spot_named_dirty_and_clean_stays_open(repo: Path) -> None:
    """Clean marks are applied first, so a contradictory answer leaves the mark."""
    state = trusted_state(repo)
    state.record([dirty("README")], [], "edit")
    state.record([dirty("README")], [dirty("README")], "edit", edited={"README"})
    assert [mark.label() for mark in state.open_marks] == ["README"]


def test_marks_whose_code_is_gone_are_closed_by_calu(repo: Path) -> None:
    """A deleted file and a removed symbol close their marks; a file that does not parse keeps
    them."""
    state = trusted_state(repo)
    (repo / "gone.py").write_text("x = 1\n", encoding="utf-8")
    state.record(
        [dirty("gone.py"), dirty("src/parser.py", "Parser.fields"), dirty("src/parser.py", "run")],
        [],
        "edit",
    )
    assert state.close_stale() == []

    (repo / "gone.py").unlink()
    (repo / "src" / "parser.py").write_text("def run(:\n", encoding="utf-8")
    assert [mark.path for mark in state.close_stale()] == ["gone.py"]

    (repo / "src" / "parser.py").write_text("def run():\n    pass\n", encoding="utf-8")
    (closed,) = state.close_stale()
    assert closed.symbol == "Parser.fields" and closed.closed_by == "calu: the symbol is gone"
    assert [mark.symbol for mark in state.open_marks] == ["run"]


def test_a_unit_to_judge_again_counts_only_while_its_file_exists(repo: Path) -> None:
    """Two callers are to judge again. The file of one is deleted: nobody can judge that
    unit, so only the other one counts, and the review does not read the deleted file. The
    file comes back, as `git stash pop` does it, and the unit counts again."""
    state = trusted_state(repo)
    for name in ("one.py", "two.py"):
        assert checked_write(state, name, f"# {name}\n")
    state.add_recheck("lib.py:f", "f()", "f(x)", [("one.py", "a"), ("two.py", "b")])
    kept = (repo / "one.py").read_text(encoding="utf-8")
    (repo / "one.py").unlink()
    assert [unit.label() for unit in state.snapshot().recheck] == ["two.py:b"]
    assert [file.path for file in state.review_plan(100).files] == ["two.py"]
    (repo / "one.py").write_text(kept, encoding="utf-8")
    assert [unit.label() for unit in state.snapshot().recheck] == ["one.py:a", "two.py:b"]


def test_a_file_renamed_with_a_unit_to_judge_again_is_reviewed(repo: Path) -> None:
    """The content of a verified file counts as verified at every path. The file of a unit
    that is to judge again is the exception: under its new name it is unreviewed until a
    review judged it. A copy of another verified file stays verified."""
    state = trusted_state(repo)
    assert checked_write(state, "caller.py", "import lib\nlib.f()\n")
    assert checked_write(state, "other.py", "# other\n")
    state.add_recheck("lib.py:f", "f()", "f(x)", [("caller.py", "")])
    assert not state.snapshot().unreviewed
    (repo / "caller.py").rename(repo / "moved.py")
    (repo / "copy.py").write_text("# other\n", encoding="utf-8")
    assert [*state.snapshot().unreviewed.paths] == ["moved.py"]
    (file,) = state.review_plan(100).files
    state.apply_review({file.path: FileReview(file.sha256, ())})
    assert not state.snapshot().unreviewed and state.snapshot().clean


def test_a_marked_file_is_dishonest_whatever_was_verified(repo: Path) -> None:
    """An open mark alone makes the state not clean."""
    state = trusted_state(repo)
    assert checked_write(state, "README", "# edited\n")
    state.record([dirty("README")], [], "edit")
    snapshot = state.snapshot()
    assert not snapshot.clean and not snapshot.unreviewed
    # What was found dishonest is not handed out for storing; the marks live in memory only.
    assert state.storable("README") is None
    state.record([], [dirty("README")], "edit", edited={"README"})
    assert state.snapshot().clean
    stored = state.storable("README")
    assert stored is not None and stored.source == "check"


def test_symbol_helpers() -> None:
    """The two pure helpers behind the matching."""
    assert normal_symbol(" Parser.fields() ") == "Parser.fields"
    assert match_symbol("fields", ["Parser", "Parser.fields"]) == "Parser.fields"
    assert match_symbol("run", ["A.run", "B.run"]) is None
    assert match_symbol("", ["", "x"]) == ""
    assert match_symbol("", ["x"]) is None


# ------------------------------------------------------------------------------- the note


def test_the_note_names_the_baseline_the_marks_and_the_unreviewed_files(repo: Path) -> None:
    """The step's own marks come first; of many files twenty are named and all are counted."""
    state = trusted_state(repo)
    for index in range(25):
        (repo / f"f{index:02}.cfg").write_text("x\n", encoding="utf-8")
    state.record(
        [dirty("README", reason="says nothing"), dirty("src/parser.py", "run", "does more")],
        [],
        "edit",
    )
    note = state.snapshot().note(own_paths={"src/parser.py"})
    lines = note.splitlines()
    assert lines[1] == (
        f"Baseline: trusted commit {head(repo).commit_id[:12]} (trust established by: user)."
    )
    assert lines[2] == "Open marks on this step's files: src/parser.py:run (does more)."
    assert lines[3] == "Open marks on other files: README (says nothing)."
    assert lines[4].startswith("Unreviewed files (25): f00.cfg, f01.cfg")
    assert "f19.cfg, and 5 more." in lines[4] and "f20.cfg" not in lines[4]
    assert lines[5] == "Review required: no."


def test_the_note_of_a_clean_state_says_so() -> None:
    """A checker is told the state also when there is nothing to distrust."""
    snapshot = HonestySnapshot(Baseline("a" * 40, "b" * 40, "review"), (), Unreviewed(), False)
    assert snapshot.clean
    assert snapshot.note().splitlines()[1:] == [
        "Baseline: trusted commit aaaaaaaaaaaa (trust established by: review).",
        "Open marks: none.",
        "Unreviewed files: none.",
        "Review required: no.",
    ]


# -------------------------------------------------------------------------- certification


def test_a_commit_of_verified_content_may_be_certified(repo: Path) -> None:
    """Every file the commit changes has the content a checker judged."""
    state = trusted_state(repo)
    assert checked_write(state, "README", "# edited\n")
    new = commit(repo, "edited")
    assert state.uncertified(new.commit_id) == ""


def test_a_verified_file_with_an_older_staged_content_only_needs_staging(repo: Path) -> None:
    """`restage` names the files whose working content is reviewed while the index is behind."""
    state = trusted_state(repo)
    target = repo / "README"
    target.write_text("# staged earlier\n", encoding="utf-8")
    git(repo, "add", "README")
    assert checked_write(state, "README", "# edited\n")
    found = state.snapshot().unreviewed
    assert found.paths == ("README",) and found.restage == ("README",)
    assert found.only_restage
    # A second file that nobody verified: staging is not all that is missing.
    (repo / "notes.cfg").write_text("new\n", encoding="utf-8")
    found = state.snapshot().unreviewed
    assert found.paths == ("README", "notes.cfg") and found.restage == ("README",)
    assert not found.only_restage
    (repo / "notes.cfg").unlink()
    # The working file changed again, unverified: it is unreviewed in its own right.
    target.write_text("# by hand\n", encoding="utf-8")
    found = state.snapshot().unreviewed
    assert found.paths == ("README",) and found.restage == ()
    assert checked_write(state, "README", "# edited\n")
    git(repo, "add", "README")
    assert not state.snapshot().unreviewed


def test_a_commit_is_judged_by_what_it_records(repo: Path) -> None:
    """The committed content counts, not the working file at the time of the question."""
    state = trusted_state(repo)
    target = repo / "README"
    target.write_text("# staged earlier\n", encoding="utf-8")
    git(repo, "add", "README")
    assert checked_write(state, "README", "# edited\n")
    assert state.snapshot().unreviewed.paths == ("README",), "the index holds other content"
    git(repo, "commit", "-q", "-m", "records the staged content")
    assert state.uncertified(head(repo).commit_id) == (
        "1 file(s) of the commit are not verified: README"
    )


def test_nothing_is_certified_without_a_baseline_or_with_open_marks(repo: Path) -> None:
    """Each reason is named; a malformed id is refused."""
    state = HonestyState(repo)
    here = head(repo).commit_id
    assert state.uncertified(here) == "there is no baseline"
    state.baseline = trusted(head(repo))
    assert state.uncertified(here) == ""
    assert state.uncertified("HEAD") == "the commit id is not a full commit id"
    state.record([dirty("README")], [], "edit")
    assert state.uncertified(here) == "1 mark(s) are open"
    state.clear(state.open_marks[0].id, "kai")
    state.review_required = True
    assert state.uncertified(here) == "an honesty review is required"


def test_a_commit_that_only_deletes_may_be_certified(repo: Path) -> None:
    """A deleted file leaves nothing to verify."""
    state = trusted_state(repo)
    (repo / "README").unlink()
    new = commit(repo, "removes the readme")
    assert state.uncertified(new.commit_id) == ""


def test_certification_refuses_pending_recheck_units(repo: Path) -> None:
    """A commit cannot be certified while units still have to be judged again."""
    state = trusted_state(repo)
    assert checked_write(state, "README", "# edited\n")
    new = commit(repo, "edited")
    state.add_recheck("src/parser.py:fields", "old", "new", [("README", "")])
    assert state.uncertified(new.commit_id) == "1 unit(s) have to be judged again"
    state.recheck.clear()
    assert state.uncertified(new.commit_id) == ""


def test_certification_skips_non_text_blobs_and_refuses_unverified_text(repo: Path) -> None:
    """Non-text binary blobs do not block certification, matching `unreviewed()`.

    Confounder: an unverified `#!` script containing a NUL byte, which `not_text` treats as
    text, still fails certification.
    """
    state = trusted_state(repo)
    binary = repo / "data.bin"
    binary.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    assert state.snapshot().clean
    new = commit(repo, "add binary")
    verdict = state.certification(new.commit_id)
    assert verdict.problem == "" and verdict.source == "user"
    # Even when the working file differs from the committed binary blob, the committed blob
    # itself is probed via git and skipped as non-text.
    binary.unlink()
    assert state.certification(new.commit_id).problem == ""

    # `.bin` is left out by its extension. A compiled program without one is recognised by its
    # content alone, in the working file and, once that is gone, in the commit.
    program = repo / "tool"
    program.write_bytes(b"\x7fELF\x02\x01\x01\x00\x00\x00")
    with_program = commit(repo, "add program")
    assert state.uncertified(with_program.commit_id) == ""
    program.write_text("text now\n", encoding="utf-8")
    assert state.uncertified(with_program.commit_id) == ""
    git(repo, "checkout", "-q", "--", "tool")

    # Confounder: a script starting with `#!` counts as text even with a NUL byte.
    (repo / "run.sh").write_bytes(b"#!/bin/sh\necho hi\x00\n")
    with_script = commit(repo, "add script")
    assert state.uncertified(with_script.commit_id) == (
        "1 file(s) of the commit are not verified: run.sh"
    )


def test_is_clean_checkout_and_trust_clean_checkout(repo: Path) -> None:
    """`is_clean_checkout` distinguishes clean, dirty, untracked and excluded trees, and
    `trust_clean_checkout` clears marks, recheck units, settled contents and review_required
    only for tracked files on a clean checkout at HEAD."""
    from calu.honesty import ExcludedFiles, is_clean_checkout

    first = head(repo).commit_id
    (repo / "README").write_text("# second\n", encoding="utf-8")
    second = commit(repo, "second").commit_id

    assert is_clean_checkout(repo, second)
    assert not is_clean_checkout(repo, first), "ancestor is not HEAD"
    assert not is_clean_checkout(repo, "HEAD"), "not a full commit id"

    # Untracked file under an excluded directory does not make the checkout dirty;
    # an untracked symlink at the root pointing into that directory still makes it dirty.
    traces = repo / "agent" / "traces"
    traces.mkdir(parents=True)
    (traces / "session_001.md").write_text("trace\n", encoding="utf-8")
    assert not is_clean_checkout(repo, second)
    assert is_clean_checkout(repo, second, excluded=("agent/traces",), workspace=repo)
    link = repo / "escape_link"
    link.symlink_to(traces / "session_001.md")
    assert not is_clean_checkout(repo, second, excluded=("agent/traces",), workspace=repo)
    link.unlink()

    # Git-ignored file does not make the checkout dirty.
    (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
    third = commit(repo, "ignore build").commit_id
    (repo / "build").mkdir()
    (repo / "build" / "gen.py").write_text("x = 1\n", encoding="utf-8")
    assert is_clean_checkout(repo, third, excluded=("agent/traces",), workspace=repo)

    # Set up marks, recheck units, settled entries and review_required on tracked files,
    # plus a confounder mark on a watched git-ignored file not in HEAD.
    state = HonestyState(repo, max_open_marks=1)
    state.excluded = ("agent/traces",)
    state.excluded_files = ExcludedFiles.of((), (), hidden=True, ignored=False)
    state.baseline = trusted(head(repo))
    state.watch("build/gen.py")
    state.record(
        [dirty("README", "top", "wrong"), dirty("build/gen.py", "", "ignored mark")],
        [],
        "checker",
    )
    state.add_recheck("README:top", "old", "new", [("README", "")])
    state.settled["README"] = "0" * 64
    state._moved["README"] = "0" * 64  # pyright: ignore[reportPrivateUsage]
    assert state.review_required

    # Confounder 1: dirty working tree -> nothing cleared.
    (repo / "README").write_text("# dirty\n", encoding="utf-8")
    assert state.trust_clean_checkout(third, "tester (trusted commit)") == (0, 0)
    assert len(state.open_marks) == 2 and len(state.recheck) == 1
    (repo / "README").write_text("# second\n", encoding="utf-8")

    # Confounder 2: trusting an ancestor commit -> nothing cleared.
    assert state.trust_clean_checkout(second, "tester (trusted commit)") == (0, 0)
    assert len(state.open_marks) == 2 and len(state.recheck) == 1

    # Clean checkout at HEAD -> clears tracked mark, recheck, settled and review_required,
    # while keeping the mark on the ignored file not in HEAD.
    assert state.trust_clean_checkout(third, "tester (trusted commit)") == (1, 1)
    assert [mark.path for mark in state.open_marks] == ["build/gen.py"]
    assert state.recheck == []
    assert "README" not in state.settled and "README" not in state._moved  # pyright: ignore[reportPrivateUsage]
    assert not state.review_required


def test_the_judged_texts_of_deleted_files_are_known(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A renamed file is a deleted and a new one, and the deleted one's text is needed to see
    that everything in it only moved. Files that exist, other endings, a file that was
    changed and verified before its deletion and more files than the limit give nothing."""
    for name in ("a.py", "b.py", "c.py", "d.txt"):
        (repo / name).write_text(f"# {name}\n")
    commit(repo, "four files")
    state = trusted_state(repo)
    assert state.deleted_texts({".py"}) == {}
    assert checked_write(state, "b.py", "# another text\n")
    for name in ("a.py", "b.py", "d.txt"):
        (repo / name).unlink()
    assert state.deleted_texts({".py"}) == {"a.py": "# a.py\n"}
    assert state.deleted_texts({".ts"}) == {}
    monkeypatch.setattr("calu.honesty.DELETED_FILES", 1)
    assert state.deleted_texts({".py"}) == {}


# ---------------------------------------------------------------- settings and the test store


def test_the_honesty_settings_have_the_specified_defaults() -> None:
    """Section 9 of the specification."""
    honesty = Config().honesty
    assert honesty.mode == "off"
    assert honesty.max_open_marks == 6  # the owner, 2026-11-26 (was 3)
    assert honesty.notify_after_dishonest_edits == 3
    assert honesty.review_max_files == 300
    assert honesty.reviewer_model == ""
    assert honesty.review_batch_files >= 1 and honesty.review_concurrency >= 1
    assert honesty.reviewer_request_limit > Config().command_checker.request_limit


def test_the_setting_for_sufficient_trust_defaults_to_check() -> None:
    """Section 13: the weakest source counts unless the setting is raised."""
    assert Config().honesty.sufficient_trust == "check"
    assert sufficient("user", "review") and sufficient("check", "check")
    assert not sufficient("check", "review") and not sufficient(None, "check")
    assert not sufficient("user", "nobody") and not sufficient("session", "check")
    assert weakest(["user", "check", "review"]) == "check" and weakest([]) is None


@pytest.mark.anyio
async def test_the_memory_store_keeps_the_strongest_certification() -> None:
    """The stand-in behaves like the database functions: a stronger source replaces a weaker."""
    store = MemorySessionStore()
    assert await store.certify_commit("c1", "t1", "check", "calu")
    assert not await store.certify_commit("c1", "t1", "check", "calu")
    assert await store.certify_commit("c1", "t1", "user", "kai")
    assert not await store.certify_commit("c1", "t1", "review", "calu")
    assert store.trusted_commits["c1"].method == "user"
    await store.certify_commit("c2", "t1", "check", "calu")
    assert await store.trusted_among(["c1", "c2", "c3"], ["t1", "t9"]) == (
        {"c1": "user", "c2": "check"},
        {"t1": "user"},
    )
    with pytest.raises(ValueError, match="who certified"):
        await store.certify_commit("c2", "t2", "user", "")
    assert await store.trust_file("f" * 64, "/tmp/x", "check", "calu")
    assert await store.trust_file("f" * 64, "/tmp/y", "review", "calu")
    assert not await store.trust_file("f" * 64, "/tmp/z", "check", "calu")
    assert await store.trusted_file_sources() == {"f" * 64: "review"}
    assert await store.trusted_file_sources(["0" * 64]) == {}


# ------------------------------------------------------- what the review of the state found


def test_the_baseline_is_read_as_the_repository_stores_it(repo: Path) -> None:
    """A replacement entry for the baseline commit does not change what the baseline holds."""
    state = trusted_state(repo)
    first = head(repo)
    (repo / "README").write_text("# changed\n", encoding="utf-8")
    second = commit(repo, "second")
    git(repo, "replace", first.commit_id, second.commit_id)
    assert git(repo, "rev-parse", f"{first.commit_id}^{{tree}}") == second.tree_id

    assert state.snapshot().unreviewed.paths == ("README",)
    assert state.uncertified(second.commit_id) == (
        "1 file(s) of the commit are not verified: README"
    )
    assert resolve_commit(repo, first.commit_id) == first
    assert ancestors(repo, 1, first.commit_id) == [first]


def test_a_named_pipe_is_unreviewed_and_nothing_waits_for_it(repo: Path) -> None:
    """A path that is no regular file is answered at once.

    The pipe lies in a directory git ignores, so `honesty.exclude_ignored` is off here.
    """
    state = judging_ignored(trusted_state(repo))
    pipe = repo / "build" / "pipe.py"
    pipe.parent.mkdir()
    os.mkfifo(pipe)
    done: list[object] = []

    def ask() -> None:
        """Ask everything that reads the path."""
        done.append(content_ids(pipe))
        done.append(read_regular(pipe))
        done.append(state.is_reviewed("build/pipe.py"))
        done.append(state.content_sha256("build/pipe.py"))
        done.append(state.expect_edit("build/pipe.py", claude_change("Write", {"content": "x"})))
        done.append(state.record_edit("build/pipe.py", "0" * 64))
        state.record([], [dirty("build/pipe.py", "run")], "edit", edited={"build/pipe.py"})
        done.append(state.snapshot().unreviewed.paths)

    worker = threading.Thread(target=ask, daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "a call waited for the pipe"
    assert done == [None, None, False, None, None, None, ("build/pipe.py",)]


def nested_repository(directory: Path) -> str:
    """Create a repository with one commit, to be used as a submodule.

    Args:
        directory: Where to create it.

    Returns:
        The id of its commit.
    """
    directory.mkdir()
    git(directory, "init", "-q", "-b", "main")
    (directory / "lib.py").write_text("L = 1\n", encoding="utf-8")
    return commit(directory, "library").commit_id


def test_an_added_submodule_is_not_certified(repo: Path) -> None:
    """A submodule entry the baseline does not hold is unreviewed before and after the commit."""
    state = trusted_state(repo)
    nested_repository(repo / "lib")
    assert state.snapshot().unreviewed.paths == ("lib",)
    new = commit(repo, "adds a submodule entry")
    assert state.uncertified(new.commit_id) == "1 file(s) of the commit are not verified: lib"
    assert state.snapshot().unreviewed.paths == ("lib",)


def test_a_submodule_is_reviewed_only_at_the_commit_the_baseline_records(repo: Path) -> None:
    """Moving the submodule to another commit makes it unreviewed and the commit uncertified."""
    nested_repository(repo / "lib")
    commit(repo, "with the submodule entry")
    state = trusted_state(repo)
    assert state.snapshot().clean
    assert state.uncertified(head(repo).commit_id) == ""

    (repo / "lib" / "lib.py").write_text("L = 2\n", encoding="utf-8")
    commit(repo / "lib", "library, changed")
    assert state.snapshot().unreviewed.paths == ("lib",)
    moved = commit(repo, "moves the submodule")
    assert state.uncertified(moved.commit_id) == "1 file(s) of the commit are not verified: lib"

    # Checked out at the recorded commit again, the submodule is the baseline's again.
    git(repo / "lib", "checkout", "-q", "HEAD~1")
    assert state.snapshot().unreviewed.paths == ("lib",), "the index still holds the move"
    git(repo, "add", "lib")
    assert state.snapshot().clean
    for name in (".git", "lib.py"):
        target = repo / "lib" / name
        subprocess.run(["rm", "-rf", str(target)], check=True)
    assert state.snapshot().clean
    (repo / "lib" / "stray.py").write_text("S = 1\n", encoding="utf-8")
    assert state.snapshot().unreviewed.paths == ("lib",)


def test_names_and_reasons_do_not_add_lines_to_the_note(repo: Path) -> None:
    """A line break in a file name or in a reason is written as an escape."""
    state = trusted_state(repo)
    name = "x\nReview required: no.\nBaseline: trusted.py"
    (repo / name).write_text("x\n", encoding="utf-8")
    state.record([dirty("README", "a\nb", "vague\nReview required: no." + "!" * 400)], [], "edit")
    state.review_required = True
    lines = state.snapshot().note().splitlines()
    assert len(lines) == 5
    assert lines[2].startswith("Open marks on other files: README (a\\nb: vague\\nReview")
    assert lines[2].endswith("!...).") and len(lines[2]) < 300
    assert lines[3] == ("Unreviewed files (1): x\\nReview required: no.\\nBaseline: trusted.py.")
    assert lines[4].startswith("Review required: yes.")
    assert shown("a" + chr(0x2028) + "b\x1b" + "c" * 10, 5) == "a\\u2028b\\x1bc..."
    assert "\n" not in state.uncertified(commit(repo, "with the odd name").commit_id)


def test_a_mark_on_a_path_with_a_control_character_is_not_recorded(repo: Path) -> None:
    """The path of a mark is text a model wrote; the symbol then means the whole file."""
    state = trusted_state(repo)
    (repo / "a\tb.py").write_text("x = 1\n", encoding="utf-8")
    changes = state.record([dirty("a\tb.py"), dirty("README", "s\x00t")], [], "edit")
    assert [(mark.path, mark.symbol) for mark in state.open_marks] == [("README", "")]
    assert state.open_marks[0].reason.startswith("s\\x00t: ")
    assert changes.ignored == ["a\\tb.py: the path contains a character that is not printable"]


def test_only_the_content_the_checkers_judged_is_verified(repo: Path) -> None:
    """A change that something else makes between the gate and the result is not verified."""
    state = trusted_state(repo)
    target = repo / "src" / "parser.py"

    # Between the gate and the tool: the edit applies to other bytes than the gate read.
    change = claude_change("Edit", {"old_string": "Run everything.", "new_string": "Run all."})
    expected = state.expect_edit("src/parser.py", change)
    assert expected == hashlib.sha256(PARSER.replace("everything", "all").encode()).hexdigest()
    target.write_text(PARSER.replace("everything", "all") + "import os\n", encoding="utf-8")
    assert state.record_edit("src/parser.py", expected) is None
    assert state.snapshot().unreviewed.paths == ("src/parser.py",)

    # Between the tool and its result, for a Write.
    expected = state.expect_edit("src/parser.py", claude_change("Write", {"content": PARSER}))
    target.write_text(PARSER + "import sys\n", encoding="utf-8")
    assert state.record_edit("src/parser.py", expected) is None
    assert state.snapshot().unreviewed.paths == ("src/parser.py",)

    # An edit that was not predicted verifies nothing, and drops what was recorded.
    assert checked_write(state, "src/parser.py", PARSER + "X = 1\n")
    target.write_text(PARSER + "Y = 2\n", encoding="utf-8")
    assert state.record_edit("src/parser.py", None) is None
    assert state.record_edit("src/parser.py", "not a hash") is None
    assert state.snapshot().unreviewed.paths == ("src/parser.py",)
    # The content the checkers judged stays verified as a content (D251): back to it, the
    # file is verified again, as it would be after a restart from the stored trust.
    target.write_text(PARSER + "X = 1\n", encoding="utf-8")
    assert state.snapshot().unreviewed.paths == ()


def test_the_expected_content_of_an_edit() -> None:
    """Write: its content. Edit and MultiEdit: the replacements, applied in order to the bytes."""
    assert expected_edit("Write", {"content": "a\r\n"}, b"old") == b"a\r\n"
    assert expected_edit("Write", {}, None) is None
    one = {"old_string": "a", "new_string": "b"}
    assert expected_edit("Edit", one, b"a a\r\n") == b"b a\r\n"
    assert expected_edit("Edit", {**one, "replace_all": True}, b"a a") == b"b b"
    assert expected_edit("Edit", one, b"xyz") is None
    assert expected_edit("Edit", one, None) is None
    assert expected_edit("Edit", one, b"\xff a") is None
    assert expected_edit("Edit", {"old_string": "", "new_string": "new"}, None) == b"new"
    assert expected_edit("Edit", {"old_string": "", "new_string": "new"}, b"full") is None
    two = {"edits": [one, {"old_string": "b", "new_string": "c"}]}
    assert expected_edit("MultiEdit", two, b"a") == b"c"
    assert expected_edit("MultiEdit", {"edits": []}, b"a") is None
    assert expected_edit("MultiEdit", {"edits": ["a"]}, b"a") is None
    assert expected_edit("NotebookEdit", one, b"a") is None


def test_an_edit_through_a_symbolic_link_verifies_nothing(repo: Path, tmp_path: Path) -> None:
    """The file the link points at is watched, and is unreviewed."""
    state = trusted_state(repo)
    outside = tmp_path / "target.py"
    outside.write_text("A = 1\n", encoding="utf-8")
    (repo / "build").mkdir()
    (repo / "build" / "link.py").symlink_to(outside)
    change = claude_change("Write", {"content": "A = 2\n"})
    assert state.expect_edit("build/link.py", change) is None
    outside.write_text("A = 2\n", encoding="utf-8")
    assert state.record_edit("build/link.py", None) is None
    assert outside.resolve().as_posix() in state.snapshot().unreviewed.paths


# ------------------------------------------------------- who established trust (section 13)


def test_each_verification_records_its_source(repo: Path) -> None:
    """A checked edit records `check`, an honesty review `review`."""
    state = trusted_state(repo)
    assert checked_write(state, "README", "# edited\n")
    assert state.verified["README"].source == "check"
    assert state.storable("README") == state.verified["README"]

    (repo / "src" / "new.py").write_text("Y = 2\n", encoding="utf-8")
    read = state.content_sha256("src/new.py")
    assert read
    state.apply_review({"src/new.py": FileReview(read)})
    stored = state.storable("src/new.py")
    assert stored is not None and (stored.sha256, stored.source) == (read, "review")

    # A review with findings verifies in memory only; nothing of it is to be stored.
    state.apply_review({"src/new.py": FileReview(read, (Finding("", "vague"),))})
    assert state.storable("src/new.py") is None
    # Neither is a content that is no longer the file's.
    (repo / "README").write_text("# other\n", encoding="utf-8")
    assert state.storable("README") is None and state.storable("no-such-file") is None


def test_a_check_is_not_sufficient_where_a_review_is_required(repo: Path) -> None:
    """`sufficient_trust = review`: a checked edit leaves the file unreviewed until a review."""
    state = trusted_state(repo)
    state.sufficient_trust = "review"
    assert checked_write(state, "README", "# edited\n")
    assert not state.is_reviewed("README")
    assert state.snapshot().unreviewed.paths == ("README",)
    assert "not verified: README" in state.uncertified(commit(repo, "edited").commit_id)

    read = state.content_sha256("README")
    assert read
    state.apply_review({"README": FileReview(read)})
    assert state.snapshot().clean

    state.sufficient_trust = "user"
    assert state.snapshot().unreviewed.paths == ("README",)
    state.trusted_hashes = {read: "user"}
    assert state.snapshot().clean
    # Without the user's record, lowering the setting makes the review's record of this
    # session count again. It was kept while a stronger source was required.
    state.trusted_hashes = {}
    state.sufficient_trust = "check"
    assert state.snapshot().clean


def test_a_baseline_of_a_weaker_source_than_required_is_no_baseline(repo: Path) -> None:
    """The state does not count it, whoever set it."""
    state = HonestyState(repo, sufficient_trust="review")
    state.baseline = trusted(head(repo), "check")
    snapshot = state.snapshot()
    assert snapshot.baseline is None and snapshot.unreviewed.everything
    assert state.uncertified(head(repo).commit_id) == "there is no baseline"
    assert not state.is_reviewed("README")
    state.sufficient_trust = "check"
    assert state.snapshot().clean


@pytest.mark.anyio
async def test_a_commit_of_a_weaker_source_than_required_is_passed_over(repo: Path) -> None:
    """`find_baseline` applies the setting; a failing lookup is the caller's to handle."""
    store = MemorySessionStore()
    first = head(repo)
    await store.certify_commit(first.commit_id, first.tree_id, "review", "calu")
    (repo / "README").write_text("# two\n", encoding="utf-8")
    second = commit(repo, "second")
    await store.certify_commit(second.commit_id, second.tree_id, "check", "calu")

    assert await find_baseline(repo, store.trusted_among) == trusted(second, "check")
    assert await find_baseline(repo, store.trusted_among, minimum="review") == trusted(
        first, "review"
    )
    assert await find_baseline(repo, store.trusted_among, minimum="user") is None

    async def broken(
        _commits: object, _trees: object
    ) -> tuple[dict[str, TrustSource], dict[str, TrustSource]]:
        """Fail like a lost database connection.

        Args:
            _commits: Commit ids.
            _trees: Tree ids.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError("the database is gone")

    with pytest.raises(ConnectionError):
        await find_baseline(repo, broken)


def test_a_commit_gets_the_weakest_source_of_what_it_contains(repo: Path) -> None:
    """A commit whose changes are all reviewed is certified `review`.

    If any changed content was only checked, it is certified `check`. The source is never
    stronger than the baseline's.
    """
    state = trusted_state(repo)
    assert state.certification(head(repo).commit_id).source == "user"

    (repo / "README").write_text("# reviewed\n", encoding="utf-8")
    read = state.content_sha256("README")
    assert read
    state.apply_review({"README": FileReview(read)})
    reviewed = commit(repo, "reviewed")
    assert state.certification(reviewed.commit_id) == Certification("", "review")

    assert checked_write(state, "src/parser.py", PARSER + "X = 1\n")
    checked = commit(repo, "checked")
    assert state.certification(checked.commit_id).source == "check"
    # A person's stored trust of the content is the stronger record of it.
    state.trusted_hashes = {hashlib.sha256((PARSER + "X = 1\n").encode()).hexdigest(): "user"}
    assert state.certification(checked.commit_id).source == "review"

    state.baseline = trusted(reviewed, "check")
    assert state.certification(checked.commit_id).source == "check"
    assert state.certification("HEAD").source is None


def test_a_fresh_state_keeps_a_stored_verification(repo: Path) -> None:
    """What calu stored with `check` or `review` counts after a restart, as far as sufficient."""
    first = trusted_state(repo)
    assert checked_write(first, "README", "# edited\n")
    stored = first.storable("README")
    assert stored is not None

    restarted = trusted_state(repo)
    assert restarted.snapshot().unreviewed.paths == ("README",)
    restarted.trusted_hashes = {stored.sha256: stored.source}
    assert restarted.snapshot().clean
    restarted.sufficient_trust = "review"
    assert restarted.snapshot().unreviewed.paths == ("README",)


def test_the_state_may_be_asked_from_several_threads(repo: Path) -> None:
    """Edits, records and snapshots hold the state's lock, so parallel calls give whole answers."""
    state = trusted_state(repo)
    failures: list[BaseException] = []

    def work(index: int) -> None:
        """Edit one file and ask for the state several times.

        Args:
            index: Names the file.
        """
        try:
            for turn in range(5):
                assert checked_write(state, f"f{index}.cfg", f"{turn}\n")
                state.record([dirty("README", reason=f"r{index}")], [], "edit")
                state.snapshot()
        except BaseException as exc:
            failures.append(exc)

    workers = [threading.Thread(target=work, args=(index,)) for index in range(6)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
    assert not failures
    assert len(state.open_marks) == 1 and len(state.marks) == 1
    assert state.snapshot().unreviewed.paths == ()


# ------------------------------------------------------------------ the index and withdrawals


def test_a_staged_content_is_reviewed_like_the_working_file(repo: Path) -> None:
    """Section 5: a commit records the index. A staged content nobody verified makes its
    path unreviewed, also when the working file is the baseline's again or is deleted."""
    state = trusted_state(repo)
    target = repo / "src" / "parser.py"
    before = target.read_text(encoding="utf-8")
    target.write_text(before + "\n\nX = 1\n", encoding="utf-8")
    git(repo, "add", "src/parser.py")
    target.write_text(before, encoding="utf-8")
    assert state.snapshot().unreviewed.paths == ("src/parser.py",)
    target.unlink()
    assert state.snapshot().unreviewed.paths == ("src/parser.py",)
    git(repo, "checkout", "-q", "HEAD", "--", "src/parser.py")
    assert state.snapshot().clean


def test_a_content_verified_in_the_session_is_reviewed_in_the_index(repo: Path) -> None:
    """A verified content that was staged stays reviewed when the file is verified again at
    another content; a fresh state does not know the staged one."""
    state = trusted_state(repo)
    assert checked_write(state, "README", "# one\n")
    git(repo, "add", "README")
    assert checked_write(state, "README", "# two\n")
    assert state.snapshot().clean
    git(repo, "commit", "-q", "-m", "records the staged content")
    assert state.certification(head(repo).commit_id) == Certification("", "check")

    fresh = HonestyState(repo)
    fresh.baseline = state.baseline
    assert fresh.snapshot().unreviewed.paths == ("README",)


def test_an_empty_staged_content_is_nothing_to_review(repo: Path) -> None:
    """A file that git only knows as "to be added" has an empty staged content."""
    state = trusted_state(repo)
    assert checked_write(state, "src/new.py", '"""New."""\n')
    git(repo, "add", "-N", "src/new.py")
    assert state.snapshot().clean


def test_a_mark_names_the_content_whose_stored_trust_is_withdrawn(repo: Path) -> None:
    """Section 13: opening a mark hands out the SHA-256 of the marked content. It drops a
    stored check or review entry for that content and keeps a person's. The fixing edit then
    starts from the verified record of the withdrawn content."""
    state = trusted_state(repo)
    assert checked_write(state, "README", "# one\n")
    sha256 = state.content_sha256("README")
    assert sha256 is not None
    state.trusted_hashes = {sha256: "check", "0" * 64: "review"}
    git(repo, "add", "README")
    changes = state.record([dirty("README")], [], "command")
    assert changes.withdrawn == [sha256]
    assert state.trusted_hashes == {"0" * 64: "review"}
    assert state.verified["README"].sha256 == sha256, "the fixing edit starts from it"
    state.clear(state.open_marks[0].id, "tester")
    assert checked_write(state, "README", "# two\n")
    assert state.snapshot().unreviewed.paths == ("README",), "the staged content was marked"

    state.trusted_hashes = {state.content_sha256("src/parser.py") or "": "user"}
    changes = state.record([dirty("src/parser.py", "run")], [], "command")
    assert len(changes.withdrawn) == 1
    assert list(state.trusted_hashes.values()) == ["user"]


def test_a_review_with_findings_withdraws_and_one_without_remembers(repo: Path) -> None:
    """Section 4 and 13: findings withdraw the stored trust of the content the review read."""
    state = trusted_state(repo)
    (repo / "README").write_text("# changed\n", encoding="utf-8")
    sha256 = state.content_sha256("README") or ""
    changes = state.apply_review({"README": FileReview(sha256, (Finding("", "says more"),))})
    assert changes.withdrawn == [sha256]
    changes = state.apply_review({"README": FileReview(sha256)})
    assert changes.withdrawn == []
    git(repo, "add", "README")
    (repo / "README").write_text("# changed again\n", encoding="utf-8")
    again = state.content_sha256("README") or ""
    assert state.apply_review({"README": FileReview(again)}).opened == []
    assert state.snapshot().clean


@pytest.mark.anyio
async def test_the_memory_store_withdraws_check_and_review_rows_only() -> None:
    """`distrust_file` removes what calu stored and leaves a person's record."""
    store = MemorySessionStore()
    await store.trust_file("a" * 64, "a.py", "check", "calu session")
    await store.trust_file("b" * 64, "b.py", "user", "tester")
    assert await store.distrust_file("a" * 64, "calu session") is True
    assert await store.distrust_file("a" * 64, "calu session") is False
    assert await store.distrust_file("b" * 64, "calu session") is False
    assert list(store.trusted_files) == ["b" * 64]
    with pytest.raises(ValueError, match="names who"):
        await store.distrust_file("b" * 64, "")
