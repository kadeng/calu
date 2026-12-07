"""The repair of turn numbers that repeat within a conversation (`calu.db.renumber`, D312).

It builds, in a database of its own on the test server, what calu wrote before the fix. That
is a conversation of three runs, each numbering its turns from 1 again, and a fork of the
whole conversation that did the same. Then it plans and applies the repair.
"""

from datetime import UTC, datetime

import anyio
import psycopg
import pytest

from calu.comments import Comment, Excerpt
from calu.context.turns import TurnRecord
from calu.db import Db, connect, renumber
from calu.setup import setup
from calu.store import DatabaseSessionStore, SessionIdentity, StepRow

pytestmark = [pytest.mark.db, pytest.mark.anyio]

IDENTITY = SessionIdentity(
    hostname="box",
    os_user="u",
    directory="/w",
    pid=4321,
    os="Linux",
    git_commit="abc123",
    model="opus",
)


async def user_db(db_url: str) -> tuple[Db, psycopg.AsyncConnection]:
    """Set up a database and connect with the user login, as `calu db renumber-turns` does.

    Args:
        db_url: The test database's address.

    Returns:
        The wrapped connection and the raw one, to close.
    """
    owner = await connect(db_url)
    try:
        _, user_url = await setup(owner, db_url, "test:model")
    finally:
        await owner.close()
    conn = await connect(user_url)
    return Db(conn), conn


async def run(
    db: Db,
    claude_id: str,
    prompts: list[str],
    *,
    resume: str | None = None,
    fork_of: str | None = None,
    fold: int | None = None,
) -> DatabaseSessionStore:
    """Record one run as the code before the fix did: its turns numbered from 1.

    Args:
        db: The connection.
        claude_id: The conversation.
        prompts: One turn per prompt; the prompt is also the turn's input and prompt uuid.
        resume: The conversation whose context the run reads first (`load_previous`, which
            adopts its chat summary), or None.
        fork_of: The conversation this run is a fork of (the whole of it), or None.
        fold: Fold the run's turns up to this number at its end, or None.

    Returns:
        The run's store; the run has ended.
    """
    store = DatabaseSessionStore(db)
    await store.start(IDENTITY)
    if resume is not None:
        await store.load_previous(resume)
    await store.set_claude_session(claude_id)
    if fork_of is not None:
        await store.set_fork_origin(fork_of, None)
    for number, prompt in enumerate(prompts, start=1):
        await anyio.sleep(0.01)
        await store.save_turn(
            TurnRecord(
                index=number,
                user_inputs=[prompt],
                prompt_uuid=prompt,
                last_entry_uuid=f"end of {prompt}",
                ended_at=datetime.now(UTC),
            )
        )
        await store.add_step(
            StepRow(seq=number, turn=number, tool_name="Bash", tool_input={"command": prompt})
        )
    if fold is not None:
        await anyio.sleep(0.01)
        await store.save_summary(f"folded up to {prompts[fold - 1]}", fold)
        await store.mark_folded(fold)
    await store.end("stopped")
    await anyio.sleep(0.01)
    return store


async def test_repeated_turn_numbers_are_renumbered_in_the_order_the_turns_ran(
    db_url: str,
) -> None:
    """The data: three runs of one conversation, each numbered from 1 because the run before
    had folded all its turns, and a fork of the whole conversation.

    - The dry run changes nothing and says what would change.
    - The repair numbers the turns 1 to 7 in the order they ran, the fork's own turns 8
      and 9. Steps and comments follow their turns.
    - The summary of the second run named its turn 2, now 5, so a resume adopts that
      summary again, the newest one.
    - The history of the fork then reads 1 to 9 in order, and a second plan finds nothing.
    """
    db, conn = await user_db(db_url)
    try:
        await run(db, "conv", ["a1", "a2", "a3"], fold=3)
        second = await run(db, "conv", ["b1", "b2"], resume="conv", fold=2)
        third = await run(db, "conv", ["c1", "c2"], resume="conv")
        await third.add_comment(
            Comment(
                kind="file",
                path="src/a.py",
                after=Excerpt(start_line=1, end_line=1, text="x"),
                text="a remark",
            ),
            turn=1,
        )
        fork = await run(db, "fork", ["f1", "f2"], resume="conv", fork_of="conv")

        found = await renumber.plan(db)
        report = found.report(applied=False)
        assert [item.claude_session_id for item in found.conversations] == ["conv", "fork"]
        assert "conversation conv: 3 run(s), 7 turn(s), 2 number(s) repeated" in report
        assert "fork of conv fork: 1 run(s), 2 turn(s)" in report
        assert "Nothing was changed" in report
        conv = found.conversations[0]
        assert sorted(conv.numbers.values()) == [4, 5, 6, 7]
        assert (conv.steps, conv.comments) == (4, 1)
        assert conv.summaries == [(second.session_id, 2, 5)]
        assert sorted(found.conversations[1].numbers.values()) == [8, 9]
        # A dry run writes nothing.
        cur = await conn.execute("SELECT count(*) FROM turns WHERE number > 3")
        assert (await cur.fetchone()) == (0,)

        await renumber.apply(db, found)

        history = await fork.load_history()
        assert [(t.index, t.user_inputs[0]) for t in history.turns] == [
            (1, "a1"),
            (2, "a2"),
            (3, "a3"),
            (4, "b1"),
            (5, "b2"),
            (6, "c1"),
            (7, "c2"),
            (8, "f1"),
            (9, "f2"),
        ]
        assert [(s.turn, s.tool_input["command"]) for s in history.steps] == [
            (1, "a1"),
            (2, "a2"),
            (3, "a3"),
            (4, "b1"),
            (5, "b2"),
            (6, "c1"),
            (7, "c2"),
            (8, "f1"),
            (9, "f2"),
        ]
        cur = await conn.execute("SELECT turn FROM comments")
        assert (await cur.fetchone()) == (6,)

        # A resume of the conversation adopts the newest summary and continues after turn 7.
        resumed = DatabaseSessionStore(db)
        await resumed.start(IDENTITY)
        turns, summary = await resumed.load_previous("conv")
        assert summary == "folded up to b2"
        assert [t.user_inputs[0] for t in turns] == ["c1", "c2"]
        assert await resumed.highest_turn("conv") == 7
        await resumed.end("stopped")

        again = await renumber.plan(db)
        assert again.conversations == []
        assert again.report(applied=False).startswith("no conversation repeats a turn number")
    finally:
        await conn.close()


async def test_the_repair_refuses_while_a_session_of_the_conversation_runs(db_url: str) -> None:
    """A running session would go on numbering by the old numbers, so `apply` refuses and
    changes nothing while one runs."""
    db, conn = await user_db(db_url)
    try:
        await run(db, "busy", ["a1"], fold=1)
        running = DatabaseSessionStore(db)
        await running.start(IDENTITY)
        await running.set_claude_session("busy")
        await running.save_turn(TurnRecord(index=1, user_inputs=["b1"], prompt_uuid="b1"))

        found = await renumber.plan(db)
        assert [item.claude_session_id for item in found.conversations] == ["busy"]
        with pytest.raises(renumber.RepairRefused, match="busy"):
            await renumber.apply(db, found)
        cur = await conn.execute("SELECT max(number) FROM turns")
        assert (await cur.fetchone()) == (1,)
    finally:
        await conn.close()
