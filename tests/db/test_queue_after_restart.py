"""The chat messages the agent has not read, across two session processes on a real database.

`tests/unit/test_chat_queue.py` has the cases of the queue on the in-memory store. Here two
`Session` objects with a database connection each stand for `calu serve` before and after a
restart: they share nothing but the database.
"""

from pathlib import Path

import anyio
import psycopg
import pytest

from calu.db import Db, connect
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.protocol.messages import ChatImage, ChatQueue, ChatSendParams, EscalationRequest
from calu.session import Session
from calu.store import DatabaseSessionStore
from calu.testing import fake_models
from tests.db.test_trust import user_login
from tests.unit.helpers import Recorder, default_settings

pytestmark = [pytest.mark.db, pytest.mark.anyio]

WAITS = {"tool": "Bash", "input": {"command": "deploy # calu:escalate"}, "result": "ok"}
PIXEL = ChatImage(media_type="image/png", data="iVBORw0KGgo=")


def new_session(conn: psycopg.AsyncConnection, workspace: Path) -> tuple[Session, Recorder]:
    """Build a session whose first turn waits on an escalation.

    Args:
        conn: Its own connection of the user login.
        workspace: The project directory; the snapshots go next to it.

    Returns:
        The session and the recorder of its events.
    """
    rec = Recorder()
    session = Session(
        workspace,
        default_settings(workspace),
        DatabaseSessionStore(Db(conn)),
        lambda: FakeRunner(FakeScript(turns=[[WAITS]]), workspace),
        rec,
        checker_models=fake_models(),
        snapshot_root=workspace.parent / "snapshots",
    )
    return session, rec


@pytest.mark.parametrize("stopped", [True, False], ids=["stopped", "died"])
async def test_a_new_process_finds_the_unread_messages(
    db_url: str, tmp_path: Path, stopped: bool
) -> None:
    """The second process gets both messages, whether the first one stopped its session or never
    wrote an end, as after a crash (here it still runs when the second one reads)."""
    workspace = tmp_path / "project"
    workspace.mkdir()
    url = await user_login(db_url)
    first_conn, second_conn = await connect(url), await connect(url)
    try:
        async with anyio.create_task_group() as tg:
            before, rec = new_session(first_conn, workspace)
            await before.start(tg, session_id="conv-1")
            await before.send_chat(ChatSendParams(text="first"))
            await rec.wait_for(EscalationRequest)
            await before.send_chat(ChatSendParams(text="look", images=[PIXEL]))
            await before.send_chat(ChatSendParams(text="then this"))
            if stopped:
                await before.stop()
            else:
                await before.recorder.written()

            after, seen = new_session(second_conn, workspace)
            await after.start(tg, resume_id="conv-1")
            queue = seen.of(ChatQueue)[-1].messages
            assert [(m.text, m.held) for m in queue] == [("look", True), ("then this", True)]
            assert after._run_state.held[queue[0].id] == [PIXEL]
            await after.stop()
            await before.stop()
    finally:
        await first_conn.close()
        await second_conn.close()
