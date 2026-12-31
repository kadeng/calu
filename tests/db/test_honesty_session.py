"""Code honesty of a session on the real database: certifying by hand and after a commit.

`tests/unit/test_honesty_session.py` runs the same flows on the in-memory store. This file
checks that the session's writes pass the database functions of migrations 0029 and 0044 with
the rights of the user login (`calu_admin`, which sessions use since D265): a person's
`/trust`, the stored verification of a checked edit, and the certification of a commit made in
a clean state.
"""

import hashlib
import json
from pathlib import Path
from typing import Literal

import anyio
import psycopg
import pytest

from calu.checkers import CodeMark, Step
from calu.config import ChangesConfig, Config, HonestyConfig
from calu.db import Db, connect
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.protocol.messages import ChatSendParams, HonestyUpdate, Log, TurnResult, UserInput
from calu.session import Session
from calu.session.review_runs import REVIEW_CERTIFIER
from calu.store import DatabaseSessionStore
from calu.testing import fake_models, marking_checker
from tests.db.test_trust import git, user_login
from tests.unit.helpers import Recorder, default_settings

pytestmark = [pytest.mark.db, pytest.mark.anyio]

COMMIT = ["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "-m", "second"]


@pytest.mark.parametrize(
    ("judging", "method", "verifier"),
    [("edits", "check", "calu session"), ("units", "review", REVIEW_CERTIFIER)],
)
async def test_a_session_certifies_by_hand_and_after_a_clean_commit(
    db_url: str, tmp_path: Path, judging: Literal["edits", "units"], method: str, verifier: str
) -> None:
    """A person's trust is recorded as "user". The session's own commit is recorded with
    what verified its file: "check" with `honesty.judging` "edits", where the honesty
    checker judges the edit before its write, and "review" with "units", where the review
    judges it before the commit."""
    repo = tmp_path / "project"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    first = git(repo, "rev-parse", "HEAD")
    turns = [
        [
            {
                "tool": "Write",
                "input": {"file_path": "app.py", "content": "x = 2\n"},
                "writes": {"app.py": "x = 2\n"},
            },
            {"tool": "Bash", "input": {"command": "git add app.py"}, "run": ["git", "add", "-A"]},
            {"tool": "Bash", "input": {"command": "git commit -m second"}, "run": COMMIT},
        ]
    ]
    user_url = await user_login(db_url)
    conn = await connect(user_url)
    owner = await connect(db_url)
    try:
        store = DatabaseSessionStore(Db(conn))
        rec = Recorder()
        session = Session(
            repo,
            # With the honesty checker, whose HONEST verifies the edited file (D224).
            default_settings(
                repo,
                Config(honesty=HonestyConfig(mode="enforce", judging=judging)),
                honesty=True,
            ),
            store,
            lambda: FakeRunner(FakeScript(turns=turns), repo),
            rec,
            checker_models={**fake_models(), "command": marking_checker(executes=())},
            snapshot_root=tmp_path / "snapshots",
        )
        async with anyio.create_task_group() as tg:
            await session.start(tg)
            assert rec.of(HonestyUpdate)[-1].baseline is None
            done = await session.trust("main", client="attach:kai")
            assert done.commit_id == first and done.recorded
            assert rec.of(HonestyUpdate)[-1].clean
            await session.send_chat(ChatSendParams(text="go"))
            await rec.wait_for(TurnResult)
            await session.stop()
        head = git(repo, "rev-parse", "HEAD")
        assert head != first
        rows = await (
            await owner.execute(
                "SELECT commit_id, method, certified_by, session_id::text, recorded_as"
                " FROM trusted_commits ORDER BY certified_at"
            )
        ).fetchall()
        assert rows == [
            (first, "user", "attach:kai", store.session_id, "calu_admin"),
            (head, method, "calu session", store.session_id, "calu_admin"),
        ]
        files = await (
            await owner.execute("SELECT path, method, certified_by FROM trusted_files")
        ).fetchall()
        assert files == [("app.py", method, verifier)]
        update = rec.of(HonestyUpdate)[-1]
        assert update.baseline == head and update.baseline_source == method and update.clean
    finally:
        await conn.close()
        await owner.close()


async def test_an_honesty_review_stores_what_it_verified_with_the_session_login(
    db_url: str, tmp_path: Path
) -> None:
    """A review of a repository without a trusted commit: the verified contents and HEAD are
    recorded with the source "review" through the database functions."""
    repo = tmp_path / "project"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    head = git(repo, "rev-parse", "HEAD")
    user_url = await user_login(db_url)
    conn = await connect(user_url)
    owner = await connect(db_url)
    try:
        store = DatabaseSessionStore(Db(conn))
        rec = Recorder()
        session = Session(
            repo,
            # The fake reviewer answers a review of whole edits (`judging` "edits").
            default_settings(repo, Config(honesty=HonestyConfig(mode="enforce", judging="edits"))),
            store,
            lambda: FakeRunner(FakeScript(turns=[[]]), repo),
            rec,
            checker_models=fake_models(),
            snapshot_root=tmp_path / "snapshots",
        )
        async with anyio.create_task_group() as tg:
            await session.start(tg)
            assert rec.of(HonestyUpdate)[-1].baseline is None
            done = await session.request_review(client="attach:kai")
            assert done.ran and not done.problem
            await session.stop()
        commits = await (
            await owner.execute(
                "SELECT commit_id, method, certified_by, session_id::text FROM trusted_commits"
            )
        ).fetchall()
        assert commits == [(head, "review", "calu honesty review", store.session_id)]
        files = await (
            await owner.execute("SELECT path, method, certified_by FROM trusted_files")
        ).fetchall()
        assert files == [("app.py", "review", "calu honesty review")]
        update = rec.of(HonestyUpdate)[-1]
        assert update.baseline == head and update.baseline_source == "review" and update.clean
    finally:
        await conn.close()
        await owner.close()


async def test_a_mark_cleared_by_hand_outlasts_the_session(db_url: str, tmp_path: Path) -> None:
    """G9: the clearing is a person's decision about that content, stored with source "user"
    through the user login; the next session does not count the file as unreviewed."""
    repo = tmp_path / "project"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    user_url = await user_login(db_url)
    owner = await connect(db_url)
    settings = default_settings(repo, Config(honesty=HonestyConfig(mode="enforce")))
    unreviewed: list[tuple[str, ...]] = []
    try:
        for run in (1, 2):
            conn = await connect(user_url)
            try:
                rec = Recorder()
                session = Session(
                    repo,
                    settings,
                    DatabaseSessionStore(Db(conn)),
                    lambda: FakeRunner(FakeScript(turns=[[]]), repo),
                    rec,
                    checker_models=fake_models(),
                    snapshot_root=tmp_path / "snapshots",
                )
                async with anyio.create_task_group() as tg:
                    await session.start(tg)
                    if run == 1:
                        await session.trust("main", client="attach:kai")
                    unreviewed.append((await session.honesty_snapshot()).unreviewed.paths)
                    if run == 1:
                        session.honesty.record(
                            [CodeMark(path="app.py", symbol="", reason="says 1")], [], "edit"
                        )
                        (open_mark,) = session.honesty.open_marks
                        await session.clear_mark(open_mark.id, client="attach:kai")
                        assert (await session.honesty_snapshot()).clean
                    await session.stop()
            finally:
                await conn.close()
        files = await (
            await owner.execute(
                "SELECT path, method, certified_by, recorded_as, note FROM trusted_files"
            )
        ).fetchall()
        assert files == [
            ("app.py", "user", "attach:kai", "calu_admin", "mark cleared by hand: app.py")
        ]
        assert unreviewed == [("app.py",), ()]
    finally:
        await owner.close()


async def test_a_mark_in_one_clone_blames_no_command_in_another(
    db_url: str, tmp_path: Path
) -> None:
    """Section 7 (a) of `45923e43:agent/records/notes/honesty-worktree-misattribution.md`. Two
    clones of one repository hold the same change of `app.py`, and a stored row verifies it. Session
    A works in one clone and session B in the other, on one database. While B's `ls` runs, A
    marks the content. That withdraws the row for everybody and announces it. B's command is
    not blamed for the file: no edit check runs, and no remark is made. B logs who withdrew
    the trust. The file is unreviewed in B until a review judges it."""
    repo_a = tmp_path / "a"
    repo_a.mkdir()
    git(repo_a, "init", "-q", "-b", "main")
    (repo_a / "app.py").write_text("x = 1\n", encoding="utf-8")
    git(repo_a, "add", "-A")
    git(repo_a, "commit", "-q", "-m", "first")
    repo_b = tmp_path / "b"
    git(tmp_path, "clone", "-q", str(repo_a), str(repo_b))
    for repo in (repo_a, repo_b):
        (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    changed = hashlib.sha256(b"x = 2\n").hexdigest()
    user_url = await user_login(db_url)
    conn_a, conn_b = await connect(user_url), await connect(user_url)
    listener = await psycopg.AsyncConnection.connect(db_url, autocommit=True)
    rec_a, rec_b = Recorder(), Recorder()
    config = Config(
        honesty=HonestyConfig(mode="track", judging="edits"),
        changes=ChangesConfig(check_command_edits=True),
    )
    try:
        store_a, store_b = DatabaseSessionStore(Db(conn_a)), DatabaseSessionStore(Db(conn_b))
        session_a = Session(
            repo_a,
            default_settings(repo_a, config, honesty=True),
            store_a,
            lambda: FakeRunner(FakeScript(turns=[[]]), repo_a),
            rec_a,
            checker_models=fake_models(),
            snapshot_root=tmp_path / "snapshots-a",
        )
        session_b = Session(
            repo_b,
            default_settings(repo_b, config, honesty=True),
            store_b,
            lambda: FakeRunner(
                FakeScript(turns=[[{"tool": "Bash", "input": {"command": "ls"}}]]), repo_b
            ),
            rec_b,
            checker_models=fake_models(),
            snapshot_root=tmp_path / "snapshots-b",
        )
        original = session_b.pre_tool_use
        withdrawn: list[str] = []

        async def during(step: Step):  # type: ignore[no-untyped-def]
            """Let A mark the shared content while B's command runs; deliver the notice."""
            result = await original(step)
            if not withdrawn:
                await session_a.mark_by_hand("app.py", "", "says 2", client="attach:kai")
                with anyio.fail_after(5):
                    async for notification in listener.notifies():
                        if json.loads(notification.payload).get("sha256") == changed:
                            withdrawn.append(notification.payload)
                            break
                session_b.trust_changed(withdrawn[0])
            return result

        session_b.pre_tool_use = during  # type: ignore[method-assign]
        async with anyio.create_task_group() as tg:
            await session_a.start(tg)
            await session_a.trust("main", client="attach:kai")
            await store_a.trust_file(changed, "app.py", "check", "calu session")
            await session_b.start(tg)
            assert (await session_b.honesty_snapshot()).clean, "B holds A's verified change"
            await listener.execute("LISTEN trust_changed")
            await session_b.send_chat(ChatSendParams(text="go"))
            await rec_b.wait_for(TurnResult)
            with anyio.fail_after(10):
                while session_b._pending:  # pyright: ignore[reportPrivateUsage]
                    await session_b._quiet.wait()  # pyright: ignore[reportPrivateUsage]
            await session_b.stop()
            await session_a.stop()
        snapshot = await session_b.honesty_snapshot()
        messages = "\n".join(event.message for event in rec_b.of(Log))
        assert "changed by a command" not in messages
        assert not [event for event in rec_b.of(UserInput) if "Review note" in event.text]
        assert (
            f"the stored trust of app.py was withdrawn (by session {store_a.session_id})"
            in messages
        )
        assert snapshot.unreviewed.paths == ("app.py",)
    finally:
        for one in (listener, conn_a, conn_b):
            await one.close()
