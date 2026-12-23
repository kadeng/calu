"""What an earlier session left open in a checkout counts in the next one (migration 0020).

A session kept its open marks and its units to judge again in memory only. A mark on a file that
did not change itself was therefore gone after a restart: the state was clean, and the next
commit was certified as trusted (stabilization run of 2026-12-23, area 4, F1).

The models are scripted. Every test writes small Python files below the test repository.
"""

from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.checkers import Decision
from calu.honesty import HonestyState
from calu.protocol.messages import ChatSendParams, TurnResult
from calu.session import Session
from calu.store import MemorySessionStore
from calu.store.open_honesty import OpenItem
from calu.testing import judging_unit_checker
from tests.unit import test_honesty_session
from tests.unit.helpers import Recorder
from tests.unit.test_honesty_session import (
    PRINTER_EXAMPLE_PATH,
    PRINTER_LIB_PATH,
    PRINTER_LIB_SAYS_SO,
    bash,
    checks,
    git,
    logs,
    session_on,
)
from tests.unit.test_unit_review_sound import (
    PRINTER,
    PRINTER_EXAMPLE_SAYS,
    changed_documentation,
    judge,
    marked,
    save,
)

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""

COMMIT = ["git", "add", "-A"]


async def session_after(
    repo: Path, earlier: MemorySessionStore | None = None, command: str = "make test"
) -> tuple[Session, Recorder, MemorySessionStore]:
    """Build a session in the checkout, with what an earlier one stored in the database.

    Args:
        repo: The test repository. HEAD is certified as the owner's.
        earlier: The store of the session before; None for the first one.
        command: The command of the session's one turn.

    Returns:
        The session with per-unit judging, its recorder and its store.
    """
    model = judging_unit_checker(judge, changed_documentation)
    action = bash(command, **({"run": COMMIT} if "commit" in command else {}))
    session, rec, store = await session_on(
        repo,
        [[action], [action]],
        models={"honesty": model, "honesty-review": model},
        judging="units",
        settle_s=0.02,
        check_human_edits=True,
        dependents=True,
        dependents_judge=False,
    )
    if earlier is not None:
        store.open_items = earlier.open_items
        store.trusted_files = earlier.trusted_files
        store.trusted_commits = earlier.trusted_commits
    return session, rec, store


async def leave_a_marked_caller(repo: Path) -> MemorySessionStore:
    """Run a session that changes a function's contract and marks its unchanged caller.

    Side effects: commits the two printer files of the owner's example, so that the caller is
    part of the trusted commit, and changes the function.

    Args:
        repo: The test repository.

    Returns:
        The store as the ended session left it.
    """
    for path, text in PRINTER.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "printer")
    session, _rec, store = await session_after(repo)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await save(session, repo, PRINTER_LIB_PATH, PRINTER_LIB_SAYS_SO)
        assert marked(session) == {"main"}, "the caller promises a greeting only"
        await session.stop()
    assert git(repo, "status", "--short").splitlines() == [f"M {PRINTER_LIB_PATH}"]
    return store


async def test_a_mark_on_an_unchanged_file_outlives_the_session(repo: Path) -> None:
    """The caller did not change, so no review would find it again. The next session has the
    mark from its start, says so, and refuses the commit instead of certifying it."""
    store = await leave_a_marked_caller(repo)
    session, rec, after = await session_after(repo, store, "git commit -m second")
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        assert marked(session) == {"main"}
        assert "1 open mark(s) and 1 unit(s) to judge again were left in" in logs(rec)
        assert not (await session.honesty_snapshot()).clean
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        assert checks(rec)[-1].decision is Decision.DENY
        await session.stop()
    assert git(repo, "log", "--format=%s", "-1") == "printer", "nothing was committed"
    assert len(after.trusted_commits) == 1, "no commit was certified"


async def test_a_settled_mark_is_gone_from_the_database(repo: Path) -> None:
    """An edit that settles the mark in the second session deletes the row. The third session
    starts with a clean state."""
    store = await leave_a_marked_caller(repo)
    assert len(store.open_items) == 2, "the mark, and the caller to judge again"
    session, _rec, store = await session_after(repo, store)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await save(session, repo, PRINTER_EXAMPLE_PATH, PRINTER_EXAMPLE_SAYS)
        assert not session.honesty.open_marks
        await session.stop()
    assert store.open_items == {}
    session, rec, _store = await session_after(repo, store)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        assert (await session.honesty_snapshot()).clean
        assert "were left in" not in logs(rec)
        await session.stop()


async def test_a_unit_to_judge_again_outlives_the_session(repo: Path) -> None:
    """The session ends before the review of the callers began. The next one judges them before
    it runs the code."""
    cause = "src/parser.py:parse"
    session, _rec, store = await session_after(repo)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        session.honesty.add_recheck(
            cause, "def parse(text)", "def parse(text, strict)", [("README", "")]
        )
        await session.announce_honesty()
        await session.stop()
    session, rec, store = await session_after(repo, store)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        (unit,) = session.honesty.recheck
        assert (unit.path, unit.cause, unit.after) == ("README", cause, "def parse(text, strict)")
        assert not (await session.honesty_snapshot()).clean
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        assert checks(rec)[-1].decision is Decision.PASS
        assert session.honesty.recheck == [], "the review before the command judged it"
        await session.stop()
    assert store.open_items == {}


async def test_the_state_is_not_clean_while_the_stored_items_are_unknown(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database that does not answer must not look like a checkout without open marks."""
    store = await leave_a_marked_caller(repo)
    session, rec, after = await session_after(repo, store)
    read = after.open_honesty

    async def fails(checkout: str) -> dict[int, OpenItem]:
        """Play a lost connection."""
        raise ConnectionError(f"no answer for {checkout}")

    monkeypatch.setattr(after, "open_honesty", fails)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        snapshot = await session.honesty_snapshot()
        assert snapshot.baseline is None and not snapshot.clean
        assert "the trusted commits could not be read" in logs(rec)
        monkeypatch.setattr(after, "open_honesty", read)
        await session.honesty_snapshot()
        assert marked(session) == {"main"}
        await session.stop()


def _state(repo: Path, **more: Any) -> HonestyState:
    """Build the honesty state of a session directory."""
    return HonestyState(repo, **more)


def test_a_worktrees_items_are_found_from_the_main_checkout_and_from_inside(repo: Path) -> None:
    """A session in the main checkout names a file of a worktree by its path below the project,
    a session in the worktree by its path below the worktree. Both mean one file."""
    tree = repo / ".claude" / "worktrees" / "b"
    git(repo, "worktree", "add", "-q", str(tree), "-b", "b")
    outside = _state(repo, root=tree)
    path = ".claude/worktrees/b/src/parser.py"
    outside._open(path, "", "says too little", "a checker")
    outside.add_recheck(f"{path}:parse", "old", "new", [(".claude/worktrees/b/README", "")])
    items = outside.open_items()
    assert [(item.path, item.cause) for item in items.values()] == [
        ("src/parser.py", ""),
        ("README", "src/parser.py:parse"),
    ]
    inside = _state(tree)
    inside.take_over(dict(enumerate(items.values())))
    assert [(mark.path, mark.reason) for mark in inside.open_marks] == [
        ("src/parser.py", "says too little")
    ]
    assert [(unit.path, unit.cause) for unit in inside.recheck] == [
        ("README", "src/parser.py:parse")
    ]
    again = _state(repo, root=tree)
    again.take_over(dict(enumerate(items.values())))
    assert [mark.path for mark in again.open_marks] == [path]
    assert again.open_items() == {
        own: item for own, item in zip(again.open_items(), items.values(), strict=True)
    }


def test_an_item_the_state_has_already_is_not_doubled(repo: Path) -> None:
    """The items can arrive late, after a failed first read, when the session has found the
    same spot itself. The row then belongs to the session's own mark."""
    state = _state(repo)
    own = state._open("src/parser.py", "", "found again", "a checker")
    state.take_over(
        {7: OpenItem("src/parser.py", "", "found before", "x", "2026-12-24T10:00:00+00:00")}
    )
    assert [mark.reason for mark in state.open_marks] == ["found again"]
    assert state.stored_open is not None and state.stored_open[own.id][0] == 7


async def test_two_sessions_in_one_checkout_keep_each_others_items() -> None:
    """Each session adds and removes its own rows, so none replaces the other's list."""
    store = MemorySessionStore()
    first, second = OpenItem("a.py", reason="a"), OpenItem("b.py", reason="b")
    (row,) = await store.change_open_honesty("host:/p", [first], [])
    await store.change_open_honesty("host:/p", [second], [])
    await store.change_open_honesty("other:/p", [first], [])
    await store.change_open_honesty("host:/p", [], [row])
    assert list((await store.open_honesty("host:/p")).values()) == [second]
