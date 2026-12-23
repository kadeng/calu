"""The snapshot repositories and the snapshot windows of `calu.write_sets.WriteSets`.

These tests call `WriteSets` directly with real git snapshots, where the order of the windows
matters. The whole path through a session is in `test_session.py` and `test_worktrees.py`.
"""

import logging
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from calu.changes import SnapshotStore
from calu.checkers import CheckDecision, Decision, Step
from calu.checkouts import Checkout
from calu.config import ChangesConfig
from calu.run_state import RunState
from calu.write_sets import WriteSets

pytestmark = pytest.mark.anyio


class Harnessed:
    """A `WriteSets` with a run of its own, whose review denies every change it sees."""

    def __init__(self, workspace: Path, root: Path, checkouts: Sequence[Checkout] = ()) -> None:
        """Build the write sets of one session.

        Args:
            workspace: The project directory.
            root: The snapshot root.
            checkouts: The checkouts every step belongs to; none for the project directory.
        """
        self.state = RunState.before_first_run()
        self.reviewed: list[str] = []
        """The tool call ids whose write set was reviewed, in order."""

        async def nothing(*_arguments: Any, **_named: Any) -> None:
            """Stand for a collaborator whose work these tests do not look at."""

        async def deny(_route: Any, step: Step, _context: Any, **_named: Any) -> Any:
            """Refuse the change and remember the step."""
            self.reviewed.append(step.tool_use_id or "")
            return CheckDecision(decision=Decision.DENY, reason="no", step_summary=""), []

        self.sets = WriteSets(
            workspace,
            None,  # type: ignore[arg-type]
            lambda: self.state,
            snapshot_root=lambda: root,
            changes=lambda: ChangesConfig(snapshot=True, review=True),
            emit=nothing,
            store_call=nothing,
            add_checker_run=nothing,
            ask=nothing,  # type: ignore[arg-type]
            run_checkers=deny,  # type: ignore[arg-type]
            check_context=lambda: None,  # type: ignore[arg-type,return-value]
            checkouts=lambda _step: checkouts,
        )

    @property
    def store(self) -> SnapshotStore:
        """The snapshot repository of the project directory, which `prepare` created."""
        assert self.state.snapshots is not None
        return self.state.snapshots


def command(name: str) -> Step:
    """Build a shell step.

    Args:
        name: Its tool call id.
    """
    return Step(tool_name="Bash", tool_input={"command": name}, tool_use_id=name, cwd=".")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Return a project directory with one file."""
    directory = tmp_path / "project"
    directory.mkdir()
    (directory / "a.txt").write_text("one\n")
    return directory


async def test_a_command_does_not_overlap_with_one_that_was_dropped_before_it_ran(
    project: Path, tmp_path: Path
):
    run = Harnessed(project, tmp_path / "snapshots")
    await run.sets.prepare()
    await run.sets.snapshot_before(command("a"), None, "")
    await run.sets.snapshot_before(command("b"), None, "")
    # A person is asked about b, which has not run, and a goes on alone.
    assert run.sets.drop_before("b") == (None, "")
    (project / "a.txt").write_text("by a\n")
    assert "undone" in await run.sets.review(command("a"))
    assert run.reviewed == ["a"]
    assert (project / "a.txt").read_text() == "one\n"


async def test_a_drop_keeps_the_overlap_with_a_command_that_ran(project: Path, tmp_path: Path):
    run = Harnessed(project, tmp_path / "snapshots")
    await run.sets.prepare()
    for name in ("a", "b", "c"):
        await run.sets.snapshot_before(command(name), None, "")
    (project / "a.txt").write_text("by a or c\n")
    assert await run.sets.review(command("c")) == ""
    run.sets.drop_before("b")
    assert await run.sets.review(command("a")) == "", "c ran beside a and has ended"
    assert run.reviewed == []
    assert (project / "a.txt").read_text() == "by a or c\n"


async def test_a_retaken_snapshot_overlaps_only_with_the_commands_open_then(
    project: Path, tmp_path: Path
):
    run = Harnessed(project, tmp_path / "snapshots")
    await run.sets.prepare()
    await run.sets.snapshot_before(command("a"), None, "")
    await run.sets.snapshot_before(command("b"), None, "")
    # a ends while b's window is open, and then a person is asked about b.
    (project / "a.txt").write_text("by a\n")
    assert await run.sets.review(command("a")) == "", "b's window was open when a ended"
    run.sets.drop_before("b")
    await run.sets.snapshot_before(command("b"), None, "")
    (project / "a.txt").write_text("by b\n")
    assert "undone" in await run.sets.review(command("b"))
    assert run.reviewed == ["b"]
    assert (project / "a.txt").read_text() == "by a\n"


async def test_a_retaken_snapshot_overlaps_with_a_command_that_still_runs(
    project: Path, tmp_path: Path
):
    run = Harnessed(project, tmp_path / "snapshots")
    await run.sets.prepare()
    await run.sets.snapshot_before(command("a"), None, "")
    await run.sets.snapshot_before(command("b"), None, "")
    run.sets.drop_before("b")
    await run.sets.snapshot_before(command("b"), None, "")
    (project / "a.txt").write_text("by a or b\n")
    assert await run.sets.review(command("b")) == ""
    assert await run.sets.review(command("a")) == ""
    assert run.reviewed == []
    assert (project / "a.txt").read_text() == "by a or b\n"


async def test_two_sessions_of_one_process_have_repositories_of_their_own(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("calu.write_sets.time.time", lambda: 1000.0)  # the same second
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    checkouts = [
        Checkout(root=project, label=".", main=True),
        Checkout(root=worktree, label=str(worktree), main=False),
    ]
    root = tmp_path / "snapshots"
    first = Harnessed(project, root, checkouts)
    second = Harnessed(project, root, checkouts)
    for run in (first, second):
        await run.sets.prepare()
        await run.sets.snapshot_before(command("x"), None, "")
    assert first.store.root != second.store.root
    assert len(list(root.iterdir())) == 4, "one per session and checkout"
    await first.sets.discard()
    assert sorted(root.iterdir()) == sorted(
        [second.store.root, second.state.worktree_snapshots[worktree].root]
    )
    (project / "a.txt").write_text("two\n")
    (worktree / "b.txt").write_text("new\n")
    measured = await second.sets.measure("x")
    assert measured is not None and measured.error == ""
    assert measured.change.paths == ("a.txt", f"{worktree}/b.txt")


@pytest.mark.skipif(os.geteuid() == 0, reason="root removes a file from a read-only directory")
async def test_a_repository_that_cannot_be_removed_is_logged_and_the_next_one_removed(
    project: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    checkouts = [
        Checkout(root=project, label=".", main=True),
        Checkout(root=worktree, label=str(worktree), main=False),
    ]
    run = Harnessed(project, tmp_path / "snapshots", checkouts)
    await run.sets.prepare()
    await run.sets.snapshot_before(command("x"), None, "")
    stuck, other = run.store.root, run.state.worktree_snapshots[worktree].root
    (stuck / "info").chmod(0o500)
    try:
        with caplog.at_level(logging.WARNING, "calu.write_sets"):
            await run.sets.discard()
    finally:
        (stuck / "info").chmod(0o700)
    assert [record.getMessage() for record in caplog.records] == [
        f"could not remove the snapshots in {stuck}: "
        f"{stuck}/info/exclude: [Errno 13] Permission denied: 'exclude'"
    ]
    assert not other.exists()
    # What can be removed is removed, so little of the project's content stays.
    assert [path.name for path in stuck.iterdir()] == ["info"]


async def test_a_repository_that_is_gone_already_is_no_failure(
    project: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    run = Harnessed(project, tmp_path / "snapshots")
    await run.sets.prepare()
    run.store.root.rename(tmp_path / "elsewhere")
    with caplog.at_level(logging.WARNING, "calu.write_sets"):
        await run.sets.discard()
    assert caplog.records == []
