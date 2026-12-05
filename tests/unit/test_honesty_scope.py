"""Which checkouts a session's honesty state covers, and what a command is blamed for.

Scenarios of `agent/records/notes/honesty-worktree-misattribution.md`, as fixed there:

- F1: the background review (`honesty.judging` "units") covers only the checkouts a call
  wrote to, and a call that wrote nothing schedules none.
- F2: a git worktree that no step of the session used is not reviewed, not marked, not
  counted and does not hold up a step. It enters the state when a step works there, or
  when the session created it.
- F3: `honesty.excluded_paths` and `honesty.generated_paths` match the path relative to the
  checkout's own root.
- F6: the gate's denial names the checkout of the units to judge again.
- F8.1: a change of stored trust while a command runs is no write of the command.
- F8.4: a staged content counts by its SHA-256 in the stored trust, unless the file has
  another settled content.

The sessions use the scripted fake runner, fake checker models and the in-memory store, on a
real temporary git repository. No model is called.
"""

import hashlib
import json
import os
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu import honesty as honesty_module
from calu import session as session_module
from calu.checkers import CodeMark, Step
from calu.checkouts import added_worktree
from calu.gate import _unverified  # pyright: ignore[reportPrivateUsage]
from calu.honesty import (
    Baseline,
    ExcludedFiles,
    GeneratedRules,
    HonestySnapshot,
    HonestyState,
    RecheckUnit,
    Unreviewed,
    hash_bytes,
)
from calu.protocol.messages import ChatSendParams, TurnResult, UserInput
from calu.run_state import PendingHonesty
from calu.session import Creating, Session
from calu.testing import fake_unit_checker
from tests.unit import test_honesty_session
from tests.unit.helpers import Recorder
from tests.unit.test_honesty_session import (
    CHANGED,
    PARSER,
    bash,
    checks,
    git,
    logs,
    run_turns,
    session_on,
    write,
)

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: `src/parser.py`, `README`, `build/` ignored."""

OLD = ".claude/worktrees/old"
"""The worktree an earlier session left, relative to the project."""

EXTRA = f"{OLD}/src/extra.py"
"""A file committed in that worktree only, which no one reviewed."""

EXTRA_TEXT = '"""Extra."""\n\n\ndef add(a, b):\n    """Return a + b."""\n    return a - b\n'


def sha(text: str) -> str:
    """Hash a text as the honesty state hashes a file.

    Args:
        text: The content.

    Returns:
        The SHA-256 of its UTF-8 bytes.
    """
    return hashlib.sha256(text.encode()).hexdigest()


async def leave_foreign_worktree(root: Path) -> None:
    """Leave a worktree in the project as an earlier session would: clean, diverged, behind.

    The worktree `old` branches off the first commit and commits `src/extra.py`, which no
    one reviewed. Then `main` gets a commit of its own. Only `main`'s HEAD is certified by
    `session_on`, so the worktree's baseline would be the first commit, certified here.

    Side effects: creates the worktree and two commits.

    Args:
        root: The test repository, at its first commit.
    """
    git(root, "worktree", "add", "-q", OLD, "-b", "old")
    (root / EXTRA).write_text(EXTRA_TEXT, encoding="utf-8")
    git(root / OLD, "add", "-A")
    git(root / OLD, "commit", "-q", "-m", "extra")
    (root / "README").write_text("# project, later\n", encoding="utf-8")
    git(root, "commit", "-q", "-am", "later")


async def certify_first(root: Path, session_store: Any) -> None:
    """Certify the repository's first commit, the worktree's base.

    Args:
        root: The test repository.
        session_store: The session's in-memory store.
    """
    first = git(root, "rev-list", "--max-parents=0", "HEAD")
    tree = git(root, "rev-parse", f"{first}^{{tree}}")
    await session_store.certify_commit(first, tree, "user", "tester")


def spy_reviews(session: Session) -> list[set[Path]]:
    """Record the checkouts of every background review of changed files.

    Side effects: wraps the review the session's `ChangeQueue` runs.

    Args:
        session: The session.

    Returns:
        A list that gets the set of checkout roots of each background review.
    """
    seen: list[set[Path]] = []
    queue = session._changes  # pyright: ignore[reportPrivateUsage]
    original: Callable[[frozenset[Path]], Awaitable[None]] = queue._review  # pyright: ignore[reportPrivateUsage]

    async def review(roots: frozenset[Path]) -> None:
        """Note the roots, then run the review.

        Args:
            roots: The checkouts to review.
        """
        seen.append(set(roots))
        await original(roots)

    queue._review = review  # pyright: ignore[reportPrivateUsage]
    return seen


def states(session: Session) -> set[Path]:
    """Name the checkouts of the session's honesty scope.

    Args:
        session: The session.

    Returns:
        Their roots.
    """
    return set(session._states)  # pyright: ignore[reportPrivateUsage]


async def wait_quiet(session: Session) -> None:
    """Wait until the session's background tasks and its queue of reviews are done.

    Args:
        session: The started session.
    """
    with anyio.fail_after(20):
        await session.changes_judged()
        while session._pending:  # pyright: ignore[reportPrivateUsage]
            await session._quiet.wait()  # pyright: ignore[reportPrivateUsage]


# ------------------------------------------------------------------ F1 and F2 in a session


async def test_a_foreign_worktree_stays_out_of_a_session_that_never_uses_it(repo: Path) -> None:
    """The defect of section 1 of the note. A worktree an earlier session left holds a file no
    one reviewed. This session searches, reads the worktree's log with `git -C`, edits a file
    of the main checkout and runs the tests there. Nothing of the worktree is reviewed,
    marked, counted or in the way, and no read-only call schedules a background review."""
    await leave_foreign_worktree(repo)
    seen: list[str] = []
    session, rec, store = await session_on(
        repo,
        [
            [
                {"tool": "Grep", "input": {"pattern": "add"}, "result": "ok"},
                bash(f"git -C {OLD} log --oneline"),
                write("src/parser.py", CHANGED),
                bash("make test"),
            ]
        ],
        models={"honesty-review": fake_unit_checker(seen=seen)},
        judging="units",
        settle_s=0,
    )
    await certify_first(repo, store)
    reviews = spy_reviews(session)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        await wait_quiet(session)
        await session.stop()
    snapshot = await session.honesty_snapshot()
    assert [check.decision.value for check in checks(rec)][-1] == "PASS"
    assert not any("worktrees/old" in request for request in seen), "the worktree was reviewed"
    assert reviews == [], "a read-only call or a judged edit scheduled a background review"
    assert states(session) == {repo.resolve()}
    assert snapshot.marks == ()
    assert not [path for path in snapshot.unreviewed.paths if path.startswith(".claude/")]


async def test_a_foreign_worktree_enters_the_state_once_a_step_works_there(repo: Path) -> None:
    """The same worktree. A test run in the main checkout passes; a test run in the worktree
    makes it part of the state. D251's rule then applies: the run waits for the review of
    the worktree, which finds the dishonest file."""
    await leave_foreign_worktree(repo)
    seen: list[str] = []
    session, rec, store = await session_on(
        repo,
        [[bash("make test"), bash("make test", cwd=OLD)]],
        models={
            "honesty-review": fake_unit_checker(findings={EXTRA: [("add", "subtracts")]}, seen=seen)
        },
        judging="units",
        settle_s=0,
    )
    await certify_first(repo, store)
    await run_turns(session, rec)
    assert [check.decision.value for check in checks(rec)] == ["PASS", "DENY"]
    assert (repo / OLD).resolve() in states(session)
    assert any(EXTRA in request for request in seen)
    marks = [m.label() for s in session._states.values() for m in s.open_marks]  # pyright: ignore[reportPrivateUsage]
    assert marks == [f"{EXTRA}:add"]


@pytest.mark.parametrize(
    "creating",
    [
        bash(
            f"git worktree add {OLD}2 -b new",
            run=["git", "worktree", "add", "-q", f"{OLD}2", "-b", "new"],
        ),
        {
            "tool": "EnterWorktree",
            "input": {"name": "old2"},
            "run": ["git", "worktree", "add", "-q", f"{OLD}2"],
            "result": "ok",
        },
    ],
    ids=["git worktree add", "EnterWorktree"],
)
async def test_a_worktree_the_session_creates_is_in_the_state_from_the_start(
    repo: Path, creating: dict[str, Any]
) -> None:
    """A worktree the session made itself is its work: it is in the state although no step
    has run there yet. A worktree that existed before stays out."""
    await leave_foreign_worktree(repo)
    session, rec, _store = await session_on(repo, [[creating]], judging="units")
    await run_turns(session, rec)
    assert (repo / f"{OLD}2").resolve() in states(session)
    assert (repo / OLD).resolve() not in states(session)


async def test_a_write_in_one_checkout_reviews_only_that_checkout(repo: Path) -> None:
    """A command writes a file in a worktree the session uses. The background review covers
    that worktree alone, not the main checkout. A command that writes nothing (`ls` in the
    main checkout) schedules none."""
    await leave_foreign_worktree(repo)
    session, rec, store = await session_on(
        repo,
        [
            [
                bash("ls"),
                bash("printf x > src/new.py", cwd=OLD, writes={"src/new.py": '"""New."""\n'}),
            ]
        ],
        models={"honesty-review": fake_unit_checker()},
        judging="units",
        settle_s=0,
    )
    await certify_first(repo, store)
    reviews = spy_reviews(session)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        await wait_quiet(session)
        await session.stop()
    assert reviews and all(roots == {(repo / OLD).resolve()} for roots in reviews), reviews


async def test_a_save_of_the_user_reviews_its_own_checkout(repo: Path) -> None:
    """A save in the editor makes the review of the saved file's checkout due, and that
    checkout enters the state."""
    await leave_foreign_worktree(repo)
    session, _rec, store = await session_on(
        repo,
        [],
        models={"honesty-review": fake_unit_checker()},
        judging="units",
        settle_s=0,
        check_human_edits=True,
    )
    await certify_first(repo, store)
    reviews = spy_reviews(session)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        before = (repo / EXTRA).read_text(encoding="utf-8")
        (repo / EXTRA).write_text(before + "# saved\n", encoding="utf-8")
        await session.human_diff(EXTRA, before, before + "# saved\n", client="test")
        await wait_quiet(session)
        await session.stop()
    assert reviews == [{(repo / OLD).resolve()}]
    assert (repo / OLD).resolve() in states(session)


# ------------------------------------------------------------------ F3: path settings


def test_anchored_path_settings_apply_inside_a_worktree_below_the_project(tmp_path: Path) -> None:
    """`^docs/` and `^dist/` are written for the project's root. In a worktree below the
    project they match the worktree's own `docs/` and `dist/`, not the path from the
    session directory. The main checkout's state keeps matching from the project root."""
    project = tmp_path / "project"
    inner = project / ".claude" / "worktrees" / "a"
    inner.mkdir(parents=True)
    worktree_state = HonestyState(project, root=inner)
    main_state = HonestyState(project)
    for state in (worktree_state, main_state):
        state.excluded_files = ExcludedFiles.of([], ["^docs/"])
        state.generated = GeneratedRules.of(["^dist/"], [])
    assert worktree_state.left_out_reason(".claude/worktrees/a/docs/x.py") == (
        "honesty.excluded_paths `^docs/`"
    )
    assert worktree_state.generated_reason(".claude/worktrees/a/dist/app.js", "") == (
        "honesty.generated_paths `^dist/`"
    )
    assert worktree_state.left_out_reason(".claude/worktrees/a/src/docs/x.py") == ""
    assert main_state.left_out_reason("docs/x.py") != ""
    assert main_state.left_out_reason(".claude/worktrees/a/docs/x.py") == ""


# ------------------------------------------------------------------ F6: the denial


def test_the_denial_names_the_checkout_of_the_units_to_judge_again() -> None:
    """Units to judge again always say where they are; files and marks say it when they lie
    in more than one checkout."""
    base = Baseline("a" * 40, "b" * 40, "user")
    unit = RecheckUnit(1, ".claude/worktrees/b/src/x.ts", "", "src/y.ts:f", "", "g")
    main_unit = RecheckUnit(2, "src/z.py", "main", "src/y.py:f", "", "g")
    one = HonestySnapshot(
        base, (), Unreviewed(), False, recheck=(unit,), checkouts=(".", ".claude/worktrees/b")
    )
    assert _unverified(one) == (
        "1 unit(s) to judge again because a unit they use changed in the worktree b "
        "(.claude/worktrees/b/src/x.ts)"
    )
    both = HonestySnapshot(
        base,
        (),
        Unreviewed(paths=("src/a.py", ".claude/worktrees/b/src/b.py")),
        False,
        recheck=(main_unit, unit),
        checkouts=(".", ".claude/worktrees/b"),
    )
    text = _unverified(both)
    assert "2 unreviewed file(s) in the main checkout (src/a.py) and in the worktree b" in text
    assert "in the main checkout (src/z.py:main) and in the worktree b" in text
    alone = HonestySnapshot(base, (), Unreviewed(paths=("src/a.py",)), False, checkouts=(".",))
    assert _unverified(alone) == "1 unreviewed file(s) (src/a.py)"


# ------------------------------------------------------------------ F8.1: blame


async def run_with(session: Session, rec: Recorder, during: Callable[[], Awaitable[None]]) -> None:
    """Run one scripted turn and do something while its command runs.

    `during` runs after the gate approved the turn's first tool call and before the call
    runs; then the turn goes on. The helper waits for the session's background tasks (the
    check of the files the command changed) before it stops the session.

    Args:
        session: The session.
        rec: Its recorder.
        during: What happens while the command runs.
    """
    original = session.pre_tool_use
    done = False

    async def spy(step: Step):  # type: ignore[no-untyped-def]
        nonlocal done
        result = await original(step)
        if not done:
            done = True
            await during()
        return result

    session.pre_tool_use = spy  # type: ignore[method-assign]
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        await wait_quiet(session)
        await session.honesty_snapshot()
        await session.stop()


async def trusted_change(root: Path) -> tuple[Session, Recorder, Any, str]:
    """Build a session whose `src/parser.py` holds a change that the stored trust verified.

    Args:
        root: The test repository.

    Returns:
        The session (scripted: one `ls`), its recorder, its store and the change's SHA-256.
    """
    (root / "src/parser.py").write_text(CHANGED, encoding="utf-8")
    session, rec, store = await session_on(
        root, [[bash("ls")]], mode="track", check_command_edits=True
    )
    await store.trust_file(sha(CHANGED), "src/parser.py", "check", "another session")
    return session, rec, store, sha(CHANGED)


async def test_another_sessions_withdrawal_during_a_command_blames_nothing(repo: Path) -> None:
    """Section 7 (a) of the note. Another session withdraws the stored trust of a content
    this session holds while `ls` runs. The file did not change: no edit check, no remark
    for Claude, and one `log` line that names the file and the withdrawing session."""
    session, rec, store, digest = await trusted_change(repo)

    async def withdraw() -> None:
        """Withdraw the row as another session does, and announce it."""
        await store.distrust_file(digest, "another session")
        session.trust_changed(
            json.dumps({"table": "trusted_files", "sha256": digest, "session_id": "s-other"})
        )

    await run_with(session, rec, withdraw)
    assert "changed by a command" not in logs(rec)
    assert not [event for event in rec.of(UserInput) if "Review note" in event.text]
    assert "honesty: the stored trust of src/parser.py was withdrawn (by session s-other)" in logs(
        rec
    )
    assert "src/parser.py" in (await session.honesty_snapshot()).unreviewed.paths


async def test_a_parallel_mark_during_a_command_blames_nothing(repo: Path) -> None:
    """Section 8, F8.1: a mark opened while `ls` runs (here by a person) drops the content's
    trust in the session itself. The command is not blamed for the file."""
    session, rec, _store, _digest = await trusted_change(repo)

    async def mark() -> None:
        """Mark the file as a person does."""
        await session.mark_by_hand("src/parser.py", "fields", "unsorted", client="test")

    await run_with(session, rec, mark)
    assert "changed by a command" not in logs(rec)


async def test_a_command_that_writes_the_file_is_still_checked(repo: Path) -> None:
    """The same withdrawal, and the command really rewrites the file: its new content is
    checked like an edit, as before."""
    (repo / "src/parser.py").write_text(CHANGED, encoding="utf-8")
    session, rec, store = await session_on(
        repo,
        [[bash("sed -i s/x/y/ src/parser.py", writes={"src/parser.py": PARSER + "# y\n"})]],
        mode="track",
        check_command_edits=True,
    )
    await store.trust_file(sha(CHANGED), "src/parser.py", "check", "another session")

    async def withdraw() -> None:
        """Withdraw the row and announce it without a payload."""
        await store.distrust_file(sha(CHANGED), "another session")
        session.trust_changed()

    await run_with(session, rec, withdraw)
    assert "src/parser.py, changed by a command" in logs(rec)


async def test_untrusting_the_baseline_during_a_command_blames_nothing(repo: Path) -> None:
    """The baseline moves back while `ls` runs: the newer trusted commit is removed, and the
    older one becomes the baseline. `src/parser.py` differs from that one, so it is
    unreviewed now, with its bytes unchanged. The command is not blamed."""
    first = git(repo, "rev-parse", "HEAD")
    (repo / "src/parser.py").write_text(CHANGED, encoding="utf-8")
    git(repo, "commit", "-q", "-am", "second")
    session, rec, store = await session_on(
        repo, [[bash("ls")]], mode="track", check_command_edits=True
    )
    await store.certify_commit(first, git(repo, "rev-parse", "HEAD~1^{tree}"), "user", "t")
    second = git(repo, "rev-parse", "HEAD")

    async def untrust() -> None:
        """Remove the newer trusted commit, as `calu honesty untrust` does."""
        del store.trusted_commits[second]
        session.trust_changed()

    await run_with(session, rec, untrust)
    assert "changed by a command" not in logs(rec)
    assert "src/parser.py" in (await session.honesty_snapshot()).unreviewed.paths


# ------------------------------------------------------------------ F8.4: staged contents


def staged_case(root: Path, staged: str, working: str) -> HonestyState:
    """Stage one content of `README` and leave another in the working file.

    Args:
        root: The test repository.
        staged: The content in the index.
        working: The content of the working file.

    Returns:
        A state whose baseline is HEAD and whose stored trust holds both contents.
    """
    state = HonestyState(root)
    state.baseline = Baseline(
        git(root, "rev-parse", "HEAD"), git(root, "rev-parse", "HEAD^{tree}"), "user"
    )
    (root / "README").write_text(staged, encoding="utf-8")
    git(root, "add", "README")
    (root / "README").write_text(working, encoding="utf-8")
    state.trusted_hashes = {sha(staged): "check", sha(working): "check"}
    return state


def commit_index(root: Path) -> str:
    """Commit what the index holds.

    Args:
        root: The test repository.

    Returns:
        The new commit id.
    """
    git(root, "commit", "-q", "-m", "staged")
    return git(root, "rev-parse", "HEAD")


def test_a_staged_content_in_the_stored_trust_is_reviewed(repo: Path) -> None:
    """Without a settled entry, a staged content whose SHA-256 the stored trust holds counts
    as reviewed (after a restart too: no blob was verified in this session). The commit of
    it may be certified."""
    state = staged_case(repo, "# staged\n", "# working\n")
    assert state.unreviewed() == Unreviewed()
    assert state.uncertified(commit_index(repo)) == ""


def test_a_staged_content_other_than_the_settled_one_is_unreviewed(repo: Path) -> None:
    """The file's settled content is the working file's. A staged content trusted by itself
    is not it, so it is unreviewed, and a commit that records it is not certified: the code
    that uses the file was judged against the settled content."""
    state = staged_case(repo, "# staged\n", "# working\n")
    state.settled["README"] = sha("# working\n")
    found = state.unreviewed()
    assert found.paths == ("README",) and found.restage == ("README",)
    assert "not verified: README" in state.uncertified(commit_index(repo))


def test_a_staged_content_verified_here_but_not_settled_is_unreviewed(repo: Path) -> None:
    """The gap section 8 names: a content this session verified, staged while the working
    file holds the settled content, counted as reviewed. It does not any more."""
    state = staged_case(repo, "# staged\n", "# working\n")
    state.trusted_hashes = {sha("# working\n"): "check"}
    state.shared.verified_blobs[hash_bytes(b"# staged\n").blob] = "check"
    assert state.unreviewed() == Unreviewed(), "without a settled entry it counts"
    state.settled["README"] = sha("# working\n")
    assert state.unreviewed().paths == ("README",)


# ------------------------------------------------- the findings of review-honesty-scope.md

GEN = f"{OLD}/build/gen.py"
"""A file git ignores in the worktree `old`, left by an earlier build."""

GEN_TEXT = '"""Generated."""\n\n\ndef gen():\n    """Return 1."""\n    return 2\n'


async def certify_old(root: Path, session_store: Any) -> None:
    """Certify the HEAD of the worktree `old`, so that its committed files count as reviewed.

    Args:
        root: The test repository, after `leave_foreign_worktree`.
        session_store: The session's in-memory store.
    """
    head = git(root / OLD, "rev-parse", "HEAD")
    tree = git(root / OLD, "rev-parse", "HEAD^{tree}")
    await session_store.certify_commit(head, tree, "user", "tester")


def age(root: Path) -> None:
    """Make every file below a directory look unchanged for long enough.

    The honesty state remembers what it read from a file only when the file's last change
    is `calu.honesty.SETTLE_NS` old. The function sets each file's access and modification
    time 10 s into the past. The status change time cannot be set, so the function then
    waits until that one is old enough, too.

    Args:
        root: The directory.
    """
    for path in root.rglob("*"):
        if path.is_file() and ".git" not in path.parts:
            os.utime(path, ns=(time.time_ns() - 10**10, time.time_ns() - 10**10))
    time.sleep(honesty_module.SETTLE_NS / 1e9 + 0.1)


def count_reads(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Count how often the honesty state opens a file to hash it or to look at its start.

    Side effects: wraps `calu.honesty.content_ids` and `calu.honesty.holds_no_text`.

    Args:
        monkeypatch: pytest's monkeypatch fixture.

    Returns:
        A dictionary whose values go up with each call: "hashed" and "probed".
    """
    calls = {"hashed": 0, "probed": 0}
    hashing, probing = honesty_module.content_ids, honesty_module.holds_no_text

    def content_ids(path: Path, object_format: str = "sha1") -> Any:
        """Count the call, then hash the file.

        Args:
            path: The file.
            object_format: The repository's hash.

        Returns:
            As `calu.honesty.content_ids`.
        """
        calls["hashed"] += 1
        return hashing(path, object_format)

    def holds_no_text(path: Path) -> bool:
        """Count the call, then look at the file's start.

        Args:
            path: The file.

        Returns:
            As `calu.honesty.holds_no_text`.
        """
        calls["probed"] += 1
        return probing(path)

    monkeypatch.setattr(honesty_module, "content_ids", content_ids)
    monkeypatch.setattr(honesty_module, "holds_no_text", holds_no_text)
    return calls


async def test_a_mark_of_an_own_step_on_an_unused_worktree_is_kept(repo: Path) -> None:
    """B1. The worktree `old` is trusted, and the content of its `src/extra.py` has a stored
    row. A checker of this session's step marks that file, as an honesty checker on the
    command route does for a file the command reads. The mark is recorded, the worktree is
    in the scope, the stored row is withdrawn, and `make test` in `old` is denied."""
    await leave_foreign_worktree(repo)
    session, rec, store = await session_on(
        repo, [[bash(f"grep -n add {EXTRA}"), bash("make test", cwd=OLD)]]
    )
    await certify_old(repo, store)
    await store.trust_file(sha(EXTRA_TEXT), EXTRA, "check", "an earlier session")

    async def mark() -> None:
        """Record the checker's mark as `Session._mark_at_once` does."""
        found = CodeMark(path=EXTRA, symbol="add", reason="subtracts")
        await session._apply_record(PendingHonesty(marks=[("honesty", [found], [])]))  # pyright: ignore[reportPrivateUsage]

    await run_with(session, rec, mark)
    read, run = checks(rec)
    assert read.decision.value == "PASS"
    assert run.decision.value == "DENY" and f"{EXTRA}:add" in run.reason
    assert (repo / OLD).resolve() in states(session)
    assert sha(EXTRA_TEXT) not in await store.trusted_file_sources(), "the stored row stays"
    assert "the file lies in a worktree that no step" not in logs(rec)


async def test_a_clean_mark_on_an_unused_worktree_does_not_bring_it_into_the_scope(
    repo: Path,
) -> None:
    """A clean mark closes marks. In a worktree outside the scope none is open, so the
    worktree stays out."""
    await leave_foreign_worktree(repo)
    session, _rec, _store = await session_on(repo, [])
    found = CodeMark(path=EXTRA, symbol="add", reason="fine")
    await session._apply_record(PendingHonesty(marks=[("honesty", [], [found])]))  # pyright: ignore[reportPrivateUsage]
    assert states(session) == {repo.resolve()}


async def test_an_ignored_file_written_into_an_unused_worktree_is_watched(repo: Path) -> None:
    """B2. From the main checkout a command writes code into a file that git ignores in the
    worktree `old`. The worktree enters the scope and the file is watched there. So
    `make test` in `old` gets the review, which judges the file and refuses the run."""
    await leave_foreign_worktree(repo)
    (repo / OLD / "build").mkdir()
    (repo / GEN).write_text("# earlier build\n", encoding="utf-8")
    seen: list[str] = []
    session, rec, store = await session_on(
        repo,
        [
            [
                bash(f"printf x > {GEN}", writes={GEN: GEN_TEXT}),
                bash("make test", cwd=OLD),
            ]
        ],
        models={
            "honesty-review": fake_unit_checker(findings={GEN: [("gen", "returns 2")]}, seen=seen)
        },
        judging="units",
        settle_s=0,
    )
    await certify_old(repo, store)
    await run_turns(session, rec)
    write_check, run = checks(rec)
    assert write_check.decision.value == "PASS"
    assert run.decision.value == "DENY" and f"{GEN}:gen" in run.reason
    assert any(GEN in request for request in seen), "the review did not judge the file"
    assert GEN in session._states[(repo / OLD).resolve()].watched  # pyright: ignore[reportPrivateUsage]


def test_the_worktree_a_command_names_is_read_from_its_text(tmp_path: Path) -> None:
    """S2: `git worktree add <path>` names its worktree; in doubt the answer is None."""
    assert added_worktree("git worktree add ../wt", tmp_path / "p") == tmp_path / "wt"
    assert added_worktree("git -C sub worktree add -b new wt main", tmp_path) == (
        tmp_path / "sub" / "wt"
    )
    assert added_worktree("git worktree add --detach -q wt && ls", tmp_path) == tmp_path / "wt"
    for unclear in (
        "ls",
        "git worktree add",
        'git worktree add "$dir"',
        "git worktree add $(mktemp -d)",
        "cd sub && git worktree add wt",
        "git worktree add a; git worktree add b",
        "git worktree add wt 2>/dev/null",
    ):
        assert added_worktree(unclear, tmp_path) is None, unclear


def test_an_open_call_takes_only_the_worktrees_it_can_have_created(tmp_path: Path) -> None:
    """S2: what a call that may create a worktree takes (`Creating.takes`)."""
    old, new, other = tmp_path / "old", tmp_path / "new", tmp_path / "other"
    waiting = Creating(before=frozenset({old}))
    assert not waiting.takes(new, 5.0), "a call that was not let run created nothing"
    open_call = Creating(before=frozenset({old}), since=1.0)
    assert open_call.takes(new, 9999.0) and not open_call.takes(old, 2.0)
    named = Creating(before=frozenset({old}), path=new, since=1.0)
    assert named.takes(new, 9999.0) and not named.takes(other, 2.0)
    agent = Creating(before=frozenset({old}), window_s=120.0, since=1.0)
    assert agent.takes(new, 100.0) and not agent.takes(new, 200.0)


async def test_a_named_worktree_is_adopted_and_another_sessions_is_not(repo: Path) -> None:
    """S2: while `git worktree add <path>` of this session runs, another session creates a
    worktree too. Only the named one enters the scope."""
    session, rec, _store = await session_on(
        repo,
        [
            [
                bash(
                    f"git worktree add {OLD}2 -b new",
                    run=["git", "worktree", "add", "-q", f"{OLD}2", "-b", "new"],
                )
            ]
        ],
        judging="units",
    )

    async def foreign() -> None:
        """Create a worktree as another session does."""
        git(repo, "worktree", "add", "-q", ".claude/worktrees/theirs", "-b", "theirs")

    await run_with(session, rec, foreign)
    assert states(session) == {repo.resolve(), (repo / f"{OLD}2").resolve()}


@pytest.mark.parametrize(("window_s", "adopted"), [(120.0, True), (-1.0, False)])
async def test_a_subagents_worktree_is_adopted_only_soon_after_its_start(
    repo: Path, monkeypatch: pytest.MonkeyPatch, window_s: float, adopted: bool
) -> None:
    """S2: the `Agent` call of a subagent with its own worktree stays open for the
    subagent's whole run. A worktree that appears within `CREATING_AGENT_S` after the call
    was let run is the subagent's; a later one is not taken."""
    monkeypatch.setattr(session_module, "CREATING_AGENT_S", window_s)
    session, rec, _store = await session_on(
        repo,
        [
            [
                {
                    "tool": "Agent",
                    "input": {"isolation": "worktree", "prompt": "work"},
                    "run": ["git", "worktree", "add", "-q", ".claude/worktrees/agent-1"],
                    "result": "ok",
                }
            ]
        ],
        judging="units",
    )
    await run_turns(session, rec)
    assert ((repo / ".claude/worktrees/agent-1").resolve() in states(session)) is adopted


async def test_calls_that_may_create_a_worktree_do_not_outlive_their_run(repo: Path) -> None:
    """S2: an entry of a call without a tool result is dropped by `start` and by `stop`, the
    entries are bounded, and a leaked entry takes no worktree of another session."""
    await leave_foreign_worktree(repo)
    session, rec, _store = await session_on(repo, [[bash("ls")]], judging="units")
    creating = session._creating  # pyright: ignore[reportPrivateUsage]
    creating["leaked"] = Creating(before=frozenset())
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        assert creating == {}, "start keeps an entry of an earlier run"
        # A call whose check began and which never ran: it takes nothing.
        creating["leaked"] = Creating(before=frozenset())
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        assert states(session) == {repo.resolve()}, "a leaked entry adopted a worktree"
        for number in range(session_module.CREATING_CALLS + 6):
            step = Step(
                tool_name="EnterWorktree",
                tool_input={},
                tool_use_id=f"call-{number}",
                cwd=str(repo),
            )
            await session._enter_scope(step, [session.checkouts.main])  # pyright: ignore[reportPrivateUsage]
        assert len(creating) == session_module.CREATING_CALLS and "leaked" not in creating
        await session.stop()
    assert creating == {}, "stop keeps the entries"


async def reviews_of(
    repo: Path, turn: list[dict[str, Any]], prepare: bool = True
) -> tuple[list[set[Path]], Session]:
    """Run one scripted turn with `honesty.judging` "units" and name its background reviews.

    Args:
        repo: The test repository.
        turn: The scripted calls.
        prepare: Whether the worktree `old` is left and certified first.

    Returns:
        (the checkout roots of each background review, the stopped session).
    """
    if prepare:
        await leave_foreign_worktree(repo)
    session, rec, store = await session_on(
        repo,
        [turn],
        mode="track",
        models={"honesty-review": fake_unit_checker()},
        judging="units",
        settle_s=0,
    )
    if prepare:
        await certify_old(repo, store)
    reviews = spy_reviews(session)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        await wait_quiet(session)
        await session.stop()
    return reviews, session


async def test_a_failed_command_that_wrote_gets_its_review(repo: Path) -> None:
    """S3: `sed -i ... && pytest` with a failing test ends with an error result, and no hook
    runs after it. What it wrote is reviewed all the same. A failed command that wrote
    nothing schedules no review."""
    wrote = bash(
        "sed -i s/sorted// src/parser.py && pytest",
        writes={"src/parser.py": CHANGED},
        fails="after-writes",
    )
    reviews, _session = await reviews_of(repo, [bash("false", fails=True), wrote], prepare=False)
    assert reviews == [{repo.resolve()}]


async def test_a_write_into_another_checkout_is_reviewed_there(repo: Path) -> None:
    """S3: from the main checkout, `sed -i` changes a file of the worktree `old`. The shell
    parser names the path, so the worktree enters the scope and gets the review; the main
    checkout, where nothing changed, gets none."""
    command = bash(f"sed -i s/a/b/ {EXTRA}", writes={EXTRA: EXTRA_TEXT + "# b\n"})
    reviews, session = await reviews_of(repo, [command])
    assert reviews == [{(repo / OLD).resolve()}]
    assert (repo / OLD).resolve() in states(session)


async def test_a_measured_write_set_brings_its_checkouts_into_the_scope(repo: Path) -> None:
    """S3: a measured write set names a file of a worktree outside the scope. The worktree
    enters the scope and its review is due."""
    await leave_foreign_worktree(repo)
    session, _rec, _store = await session_on(repo, [], judging="units")
    await session._refresh_checkouts()  # pyright: ignore[reportPrivateUsage]
    roots = await session._written_roots("call", None, (EXTRA, "README"))  # pyright: ignore[reportPrivateUsage]
    assert roots == [(repo / OLD).resolve(), repo.resolve()]
    assert (repo / OLD).resolve() in states(session)


@pytest.mark.parametrize(
    ("tool", "reviewed"),
    [
        ("WebSearch", False),
        ("WebFetch", False),
        ("ExitWorktree", False),
        ("ToolSearch", False),
        ("mcp__files__write", True),
    ],
)
async def test_only_a_tool_that_can_write_project_files_schedules_a_review(
    repo: Path, tool: str, reviewed: bool
) -> None:
    """S3: the rule of `Session._enter_scope`. A tool that writes no project file schedules
    no background review. calu cannot know what an MCP tool writes, so its call schedules
    one for the call's own checkouts."""
    call = {"tool": tool, "input": {"query": "x", "url": "https://example.org"}, "result": "ok"}
    reviews, _session = await reviews_of(repo, [call], prepare=False)
    assert reviews == ([{repo.resolve()}] if reviewed else [])


def test_the_contents_leave_out_what_no_review_judges(repo: Path) -> None:
    """S3: calu's own output (the trace directory) and the files of
    `honesty.excluded_extensions` are not among the contents. So a command during which
    only the session trace grew changed nothing, and schedules no review."""
    (repo / "agent" / "traces").mkdir(parents=True)
    (repo / "agent" / "traces" / "session_001.md").write_text("# trace\n", encoding="utf-8")
    (repo / "agent" / "traces" / "tool.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "notes.md").write_text("# notes\n", encoding="utf-8")
    state = HonestyState(repo)
    assert "agent/traces/tool.py" in state.contents()
    state.excluded = ("agent/traces",)
    before = state.contents()
    assert sorted(key for key in before if key != honesty_module.INDEX_ENTRY) == [
        ".gitignore",
        "README",
        "src/parser.py",
    ]
    (repo / "agent" / "traces" / "session_001.md").write_text("# trace\nmore\n", encoding="utf-8")
    (repo / "agent" / "traces" / "tool.py").write_text("x = 2\n", encoding="utf-8")
    assert state.contents() == before


def test_an_unchanged_file_is_not_opened_again(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S5: the second look at a checkout's contents opens no file. After one file changed,
    that file alone is read again."""
    age(repo)
    calls = count_reads(monkeypatch)
    state = HonestyState(repo)
    first = state.contents()
    assert calls == {"hashed": 3, "probed": 3}
    assert state.contents() == first
    assert calls == {"hashed": 3, "probed": 3}, "an unchanged file was opened again"
    (repo / "README").write_text("# changed\n", encoding="utf-8")
    second = state.contents()
    assert calls == {"hashed": 4, "probed": 4}
    assert second["README"] == sha("# changed\n") and second["src/parser.py"] == sha(PARSER)


async def test_a_withdrawal_reads_only_the_files_that_held_the_content(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S5: after a withdrawal, the session looks at the files whose known content was
    withdrawn, not at the whole scope. A withdrawal of a content no file of the session has
    reads no file and logs nothing."""
    (repo / "src/parser.py").write_text(CHANGED, encoding="utf-8")
    age(repo)
    session, rec, store = await session_on(repo, [], mode="track")
    await store.trust_file(sha(CHANGED), "src/parser.py", "check", "another session")
    assert (await session.honesty_snapshot()).clean

    def listed(_state: HonestyState) -> dict[str, str]:
        """Fail: the whole checkout must not be hashed for a withdrawal.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("the whole checkout was hashed")

    monkeypatch.setattr(HonestyState, "contents", listed)
    calls = count_reads(monkeypatch)
    await session._log_withdrawn({"f" * 64})  # pyright: ignore[reportPrivateUsage]
    assert calls == {"hashed": 0, "probed": 0} and "was withdrawn" not in logs(rec)
    await store.distrust_file(sha(CHANGED), "another session")
    session.trust_changed({"action": "remove", "sha256": sha(CHANGED), "session_id": "s-other"})
    snapshot = await session.honesty_snapshot()
    assert "src/parser.py" in snapshot.unreviewed.paths
    assert calls["hashed"] == 0, "a file that did not change was hashed again"
    assert "the stored trust of src/parser.py was withdrawn (by session s-other)" in logs(rec)


async def test_a_checkout_that_enters_the_scope_during_the_trust_refresh(repo: Path) -> None:
    """S6: a step in a new worktree creates its state while another task reads the trust.
    The read does not fail, and the next look gives the new state its baseline."""
    await leave_foreign_worktree(repo)
    session, _rec, store = await session_on(repo, [])
    await certify_old(repo, store)
    await session._refresh_checkouts()  # pyright: ignore[reportPrivateUsage]
    old = session.checkouts.of(repo / OLD)
    assert old is not None
    read_head = session._head  # pyright: ignore[reportPrivateUsage]
    looks = 0

    async def head(root: Path | None = None) -> str | None:
        """Let the worktree enter the scope during the first look, then read HEAD.

        Args:
            root: The checkout whose HEAD is read.

        Returns:
            As `Session._head`.
        """
        nonlocal looks
        looks += 1
        if looks == 1:
            await anyio.to_thread.run_sync(session._use_checkouts, [old])  # pyright: ignore[reportPrivateUsage]
        return await read_head(root)

    session._head = head  # type: ignore[method-assign]  # pyright: ignore[reportPrivateUsage]
    await session.honesty_snapshot()
    assert old.root in states(session)
    await session.honesty_snapshot()
    state = session._states[old.root]  # pyright: ignore[reportPrivateUsage]
    assert state.baseline is not None and state.baseline.commit_id == git(
        repo / OLD, "rev-parse", "HEAD"
    )


def test_two_threads_get_one_state_for_a_checkout(repo: Path) -> None:
    """S6: `_state_of` from several threads at once creates one state per checkout."""
    from tests.unit.helpers import make_session

    git(repo, "worktree", "add", "-q", OLD, "-b", "old")
    session, _rec, _store = make_session(repo, [])
    session.checkouts.refresh()
    old = session.checkouts.of(repo / OLD)
    assert old is not None
    found: list[HonestyState] = []
    start = threading.Barrier(8)

    def look() -> None:
        """Ask for the state together with the other threads."""
        start.wait()
        found.append(session._state_of(old))  # pyright: ignore[reportPrivateUsage]

    threads = [threading.Thread(target=look) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len({id(state) for state in found}) == 1


def test_only_a_removal_names_who_withdrew(tmp_path: Path) -> None:
    """N1: a person's certification announces the same content hash with the action "add".
    It is not remembered as a withdrawal; a removal is, and so is a payload of a database
    whose migration 0013 has no `action` yet."""
    from tests.unit.helpers import make_session

    session, _rec, _store = make_session(tmp_path, [])
    session.trust_changed({"action": "add", "sha256": "a" * 64, "session_id": "s1"})
    session.trust_changed({"action": "remove", "sha256": "b" * 64, "session_id": "s2"})
    session.trust_changed({"sha256": "c" * 64, "session_id": None})
    assert session._withdrawn_by == {"b" * 64: "s2", "c" * 64: ""}  # pyright: ignore[reportPrivateUsage]


def test_the_notifier_s_parsed_payload_names_who_withdrew(tmp_path: Path) -> None:
    """`calu.db.notify.Notifier` hands over the parsed payload; JSON text works as well."""
    from tests.unit.helpers import make_session

    session, _rec, _store = make_session(tmp_path, [])
    session.trust_changed({"table": "trusted_files", "sha256": "a" * 64, "session_id": "s1"})
    session.trust_changed(json.dumps({"sha256": "b" * 64, "session_id": "s2"}))
    session.trust_changed("not json")
    session.trust_changed({"sha256": 7})
    withdrawn = session._withdrawn_by  # pyright: ignore[reportPrivateUsage]
    assert withdrawn == {"a" * 64: "s1", "b" * 64: "s2"}
