"""What an earlier session left open in a checkout counts in the next one (migration 0020).

A session kept its open marks and its units to judge again in memory only. A mark on a file that
did not change itself was therefore gone after a restart: the state was clean, and the next
commit was certified as trusted (stabilization run of 2026-12-23, area 4, F1).

The models are scripted. The tests write files, commits and worktrees only below the temporary
test repository.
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

COMMIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qam", "second"]
"""What the scripted `git commit` of `session_after` really runs if the session allows it: a
commit of every changed file, with an author of its own."""


async def session_after(
    repo: Path, earlier: MemorySessionStore | None = None, command: str = "make test"
) -> tuple[Session, Recorder, MemorySessionStore]:
    """Build a session in the checkout, with what an earlier one stored in the database.

    Args:
        repo: The test repository. HEAD is certified as the owner's.
        earlier: The store of the session before; None for the first one.
        command: The command of each of the session's two scripted turns. If it contains
            "commit", the script runs `COMMIT` in its place.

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


async def test_trust_on_clean_checkout_clears_dishonest_and_recheck_marks_and_persists(
    repo: Path,
) -> None:
    """Trusting HEAD of a clean git checkout clears open dishonest marks, 'To judge again'
    (`recheck`) marks, `review_required`, and persisted `open_honesty` rows — even when HEAD
    was already trusted by a user before — and stays clean after a restart."""
    session, rec, store = await session_after(repo)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        session.honesty._open("src/parser.py", "fields", "returns unsorted", "checker")
        session.honesty.add_recheck(
            "src/parser.py:fields", "def fields()", "def fields(strict)", [("README", "")]
        )
        session.honesty.review_required = True
        await session.announce_honesty()
        assert not (await session.honesty_snapshot()).clean
        assert len(store.open_items) == 2

        await session.trust(client="tester")
        snap = await session.honesty_snapshot()
        assert snap.clean
        assert session.honesty.open_marks == []
        assert session.honesty.recheck == []
        assert not session.honesty.review_required
        assert store.open_items == {}
        assert "cleared 1 mark(s) and 1 unit(s) to judge again" in logs(rec)
        await session.stop()

    # After a restart, nothing comes back from `open_honesty`.
    session2, rec2, _store2 = await session_after(repo, store)
    async with anyio.create_task_group() as tg:
        await session2.start(tg)
        assert (await session2.honesty_snapshot()).clean
        assert session2.honesty.open_marks == [] and session2.honesty.recheck == []
        assert "were left in" not in logs(rec2)
        await session2.stop()


async def test_trust_on_dirty_checkout_keeps_dishonest_and_recheck_marks(repo: Path) -> None:
    """Confounder: trusting HEAD while the git checkout is dirty does not clear open marks
    or 'To judge again' (`recheck`) units."""
    store = await leave_a_marked_caller(repo)
    assert len(store.open_items) == 2
    session, _rec, after = await session_after(repo, store)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        assert marked(session) == {"main"} and len(session.honesty.recheck) == 1
        await session.trust(client="tester")
        assert marked(session) == {"main"} and len(session.honesty.recheck) == 1
        assert len(after.open_items) == 2
        await session.stop()


async def test_external_trust_of_clean_checkout_clears_marks_without_wiping_manual_marks(
    repo: Path,
) -> None:
    """When an external certification (`calu honesty trust`) makes a clean checkout's HEAD
    trusted by a user, the running session clears its open marks and recheck units. Once HEAD
    is already trusted by a user, later `trust_changed` notices do not wipe a manual mark."""
    session, _rec, store = await session_on(repo, [[]], trusted=False)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        session.honesty._open("src/parser.py", "fields", "wrong", "checker")
        session.honesty.add_recheck("src/parser.py:fields", "old", "new", [("README", "")])
        await session.announce_honesty()
        assert not (await session.honesty_snapshot()).clean
        assert len(store.open_items) == 2

        head = git(repo, "rev-parse", "HEAD")
        await store.certify_commit(head, git(repo, "rev-parse", "HEAD^{tree}"), "user", "op")
        session.trust_changed()
        snap = await session.honesty_snapshot()
        assert snap.clean
        assert session.honesty.open_marks == []
        assert session.honesty.recheck == []
        assert store.open_items == {}

        # Confounder: a manual mark on an already-trusted clean checkout survives later
        # `trust_changed` notifications.
        await session.mark_by_hand("README", "", "still wrong", "tester")
        session.trust_changed()
        assert not (await session.honesty_snapshot()).clean
        assert [m.path for m in session.honesty.open_marks] == ["README"]
        await session.stop()


async def test_manual_mark_survives_failed_read_and_head_switches(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mark set by hand on a user-trusted clean HEAD must stay open across:

    1. one failed read of the stored trust followed by a good read;
    2. checking out an untrusted parent commit and switching back to HEAD;
    3. checking out a commit certified with source 'review' and switching back to HEAD.
    """
    parent = git(repo, "rev-parse", "HEAD")
    (repo / "README").write_text("# second\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "second")
    reviewed = git(repo, "rev-parse", "HEAD")
    (repo / "README").write_text("# third\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "third")
    main_head = git(repo, "rev-parse", "HEAD")

    session, _rec, store = await session_on(repo, [[]], trusted=False)
    await store.certify_commit(
        main_head, git(repo, "rev-parse", f"{main_head}^{{tree}}"), "user", "op"
    )
    await store.certify_commit(
        reviewed, git(repo, "rev-parse", f"{reviewed}^{{tree}}"), "review", "calu review"
    )

    async with anyio.create_task_group() as tg:
        await session.start(tg)
        assert (await session.honesty_snapshot()).clean
        await session.mark_by_hand("README", "", "wrong", "tester")
        assert [m.path for m in session.honesty.open_marks] == ["README"]

        # 1. One failed read of stored trust, then a good read: mark stays.
        real_read = store.trusted_among

        async def fail_once(commits: Any, trees: Any) -> Any:
            raise ConnectionError("transient db error")

        monkeypatch.setattr(store, "trusted_among", fail_once)
        session.trust_changed()
        assert (await session.honesty_snapshot()).baseline is None
        monkeypatch.setattr(store, "trusted_among", real_read)
        snap = await session.honesty_snapshot()
        assert snap.baseline is not None and snap.baseline.commit_id == main_head
        assert [m.path for m in session.honesty.open_marks] == ["README"]

        # 2. Switch to untrusted parent and back to HEAD: mark stays.
        git(repo, "checkout", "-q", parent)
        assert (await session.honesty_snapshot()).baseline is None
        git(repo, "checkout", "-q", "main")
        snap = await session.honesty_snapshot()
        assert snap.baseline is not None and snap.baseline.commit_id == main_head
        assert [m.path for m in session.honesty.open_marks] == ["README"]

        # 3. Switch to review-trusted commit and back to HEAD: mark stays.
        git(repo, "checkout", "-q", reviewed)
        snap = await session.honesty_snapshot()
        assert snap.baseline is not None and snap.baseline.source == "review"
        git(repo, "checkout", "-q", "main")
        snap = await session.honesty_snapshot()
        assert snap.baseline is not None and snap.baseline.commit_id == main_head
        assert [m.path for m in session.honesty.open_marks] == ["README"]
        await session.stop()


async def test_trust_of_clean_worktree_outside_scope_clears_only_committed_open_items(
    repo: Path,
) -> None:
    """`/trust <worktree> HEAD` on a clean worktree outside the honesty scope deletes stored
    `open_honesty` rows for files recorded in `HEAD` without adding the worktree to the scope,
    while keeping rows for watched files not in the commit."""
    import socket

    tree = (repo / ".claude" / "worktrees" / "b").resolve()
    git(repo, "worktree", "add", "-q", str(tree), "-b", "b")
    session, _rec, store = await session_after(repo)
    checkout_key = f"{socket.gethostname()}:{tree}"
    ignored_item = OpenItem(
        "build/gen.py", "", "ignored mark", "checker", "2026-12-24T10:00:00+00:00"
    )
    await store.change_open_honesty(
        checkout_key,
        [
            OpenItem("src/parser.py", "fields", "wrong", "checker", "2026-12-24T10:00:00+00:00"),
            OpenItem("README", "", cause="src/parser.py:fields", before="old", after="new"),
            ignored_item,
        ],
        [],
    )
    assert len(await store.open_honesty(checkout_key)) == 3
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        assert tree not in session._states  # pyright: ignore[reportPrivateUsage]
        await session.trust("HEAD", client="tester", checkout="b")
        assert list((await store.open_honesty(checkout_key)).values()) == [ignored_item]
        assert tree not in session._states  # pyright: ignore[reportPrivateUsage]
        await session.stop()


def test_cli_honesty_trust_clears_only_committed_open_items_on_new_certification(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`calu honesty trust` deletes `open_honesty` rows only for files in the commit, and only
    when recording a new or upgraded `user` certification (never when already trusted)."""
    import argparse
    import socket
    from typing import cast

    from calu import cli
    from calu.credentials import CredentialStore
    from calu.store import open_honesty, trust

    checkout_key = f"{socket.gethostname()}:{repo.resolve()}"
    stored: dict[int, OpenItem] = {
        1: OpenItem("src/parser.py", "fields", "wrong", "checker", "2026-12-24T10:00:00+00:00"),
        2: OpenItem("README", "", cause="src/parser.py:fields", before="old", after="new"),
        3: OpenItem("build/gen.py", "", "ignored mark", "checker", "2026-12-24T10:00:00+00:00"),
    }
    added_next = [False]

    async def fake_certify_commit(*_args: Any, **_kwargs: Any) -> bool:
        return added_next[0]

    async def fake_load(_db: Any, checkout: str) -> dict[int, OpenItem]:
        assert checkout == checkout_key
        return dict(stored)

    async def fake_change(
        _db: Any, checkout: str, added: Any, settled: Any, *_args: Any
    ) -> list[int]:
        assert checkout == checkout_key and list(added) == []
        for row_id in settled:
            stored.pop(row_id, None)
        return []

    def fake_herd(_store: Any, work: Any) -> None:
        anyio.run(work, None)

    monkeypatch.chdir(repo)
    monkeypatch.delenv("CALU_INSIDE_SESSION", raising=False)
    monkeypatch.setattr(trust, "certify_commit", fake_certify_commit)
    monkeypatch.setattr(open_honesty, "load", fake_load)
    monkeypatch.setattr(open_honesty, "change", fake_change)
    monkeypatch.setattr(cli, "_herd_command", fake_herd)

    args = argparse.Namespace(action="trust", target="HEAD", file=None, note="", all=False)
    fake_store = cast(CredentialStore, object())

    # Already trusted by a user (`added=False`): open_honesty is untouched.
    added_next[0] = False
    cli._honesty_trust(args, fake_store)  # pyright: ignore[reportPrivateUsage]
    assert set(stored) == {1, 2, 3}

    # New/upgraded certification (`added=True`): committed rows cleared, ignored row kept.
    added_next[0] = True
    cli._honesty_trust(args, fake_store)  # pyright: ignore[reportPrivateUsage]
    assert set(stored) == {3}
