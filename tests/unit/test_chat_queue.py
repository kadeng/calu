"""Chat messages that Claude has not taken in yet (`chat.queue`)."""

from pathlib import Path
from typing import Literal

import anyio
import pytest

from calu.protocol.messages import (
    ChatQueue,
    ChatSendParams,
    EscalationRequest,
    Log,
    SessionState,
    TurnResult,
)
from calu.session import SessionError, events, requests
from tests.unit.helpers import make_session

pytestmark = pytest.mark.anyio

APPROVAL_STEP = {"tool": "Bash", "input": {"command": "deploy # calu:escalate"}, "result": "ok"}


def queue_texts(event: ChatQueue) -> list[str]:
    """Return the texts of the queued messages of a `chat.queue` event."""
    return [m.text for m in event.messages]


async def test_a_queued_message_waits_until_claude_takes_it_in(tmp_path: Path):
    session, rec, _ = make_session(tmp_path, [[APPROVAL_STEP], [{"text": "Second answer."}]])
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="first"))
        esc = (await rec.wait_for(EscalationRequest))[0]
        await session.send_chat(ChatSendParams(text="second", delivery="queued"))
        queues = rec.of(ChatQueue)
        assert queue_texts(queues[-1]) == ["second"]  # "first" was taken in already
        assert queues[-1].messages[0].delivery == "queued"
        await session.decide_escalation(esc.escalation_id, "allow", None)
        await rec.wait_for(TurnResult, 2)
        assert queue_texts(rec.of(ChatQueue)[-1]) == []
        await session.stop()


async def test_messages_left_in_the_queue_are_dropped_when_the_session_ends(tmp_path: Path):
    session, rec, _ = make_session(tmp_path, [[APPROVAL_STEP]])
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="first"))
        await rec.wait_for(EscalationRequest)
        await session.send_chat(ChatSendParams(text="never read"))
        assert queue_texts(rec.of(ChatQueue)[-1]) == ["never read"]
        await session.stop()
    assert queue_texts(rec.of(ChatQueue)[-1]) == []


async def test_a_failed_write_of_the_chosen_message_releases_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The message the user chose with "send now" cannot be written. It is dropped, and the
    oldest other held message is written in its place; the rest stay held. When no message can
    be written, the session does not count as busy: no turn will start."""
    session, _rec, _ = make_session(tmp_path, [])
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        runner = session.runner
        assert runner is not None
        sent: list[str] = []
        broken = {"third"}

        async def send(text: str, priority: str, images: object = ()) -> None:
            """Record the text, or fail for a text in `broken`."""
            if text in broken:
                raise ConnectionError("gone")
            sent.append(text)

        monkeypatch.setattr(runner, "send", send)
        session._run_state.busy = True  # as during a turn: the messages are held
        for text in ("first", "second", "third"):
            await session.send_chat(ChatSendParams(text=text))
        third = session._run_state.queue[2][0]
        session._run_state.busy = False
        await session.send_queued_now(third.id)
        assert sent == ["first"]
        assert [(q.text, q.held) for q, _ in session._run_state.queue] == [
            ("first", False),
            ("second", True),
        ]
        assert session._run_state.busy

        broken.add("second")
        session._run_state.busy = False
        await requests._release_held(session)
        assert sent == ["first"] and not session._run_state.held
        assert not session._run_state.busy
        await session.stop()


@pytest.mark.parametrize("fails", [False, True])
async def test_the_session_says_how_many_queued_messages_were_lost(tmp_path: Path, fails: bool):
    """A client cannot tell it from the events: the queue is emptied before the state says that
    the session ended. The warning comes before both, also when the run fails."""
    session, rec, _ = make_session(tmp_path, [[APPROVAL_STEP]])
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="first"))
        await rec.wait_for(EscalationRequest)
        for text in ("second", "third"):
            await session.send_chat(ChatSendParams(text=text))
        if fails:
            session._run_state.run_error = "ConnectionError: gone"
        await session.stop()
    told = [
        event
        for event in rec.events
        if (isinstance(event, Log) and "not delivered" in event.message)
        or (isinstance(event, ChatQueue) and not event.messages)
        or (isinstance(event, SessionState) and event.state in ("stopped", "failed"))
    ]
    warning, _emptied, ended = told[-3:]
    assert isinstance(warning, Log) and warning.level == "warning"
    assert warning.message.startswith("2 queued message(s) were not delivered")
    assert isinstance(ended, SessionState) and ended.state == ("failed" if fails else "stopped")


@pytest.mark.parametrize("delivery", ["queued", "inject"])
async def test_a_message_sent_while_the_session_finishes_is_refused(
    tmp_path: Path, delivery: Literal["queued", "inject"]
):
    """The runner has ended, but the state is still "running" while a background task works.
    The queue was counted already, so a message accepted now would be lost without a word."""
    session, rec, _ = make_session(tmp_path, [[APPROVAL_STEP]])
    release = anyio.Event()
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="first"))
        await rec.wait_for(EscalationRequest)
        await session.send_chat(ChatSendParams(text="second"))
        events._spawn(session, release.wait)
        tg.start_soon(session.stop)
        while not [event for event in rec.of(Log) if "not delivered" in event.message]:
            await anyio.sleep(0.01)
        assert session.state not in ("stopped", "failed")
        with pytest.raises(SessionError, match="has ended"):
            await session.send_chat(ChatSendParams(text="late", delivery=delivery))
        release.set()
    assert session.state == "stopped"
    assert not session._run_state.queue and not session._run_state.held
    assert not [e for e in rec.of(ChatQueue) if "late" in queue_texts(e)]


async def test_a_session_that_ends_with_an_empty_queue_reports_no_loss(tmp_path: Path):
    session, rec, _ = make_session(tmp_path, [[{"text": "one"}], [{"text": "two"}]])
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        for number, text in enumerate(("first", "second"), 1):
            await session.send_chat(ChatSendParams(text=text))
            await rec.wait_for(TurnResult, number)
        await session.stop()
    assert not [event for event in rec.of(Log) if "not delivered" in event.message]
