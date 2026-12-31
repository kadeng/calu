"""Chat messages that Claude has not taken in yet (`chat.queue`)."""

from pathlib import Path
from typing import Literal

import anyio
import pytest

from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.harness.api import Fork, Runner
from calu.protocol.messages import (
    ChatImage,
    ChatQueue,
    ChatSendParams,
    EscalationRequest,
    Log,
    QueuedMessage,
    SessionState,
    TurnResult,
    UserInput,
)
from calu.session import SessionError, events, requests
from calu.store import WaitingMessage
from tests.unit.helpers import make_session

pytestmark = pytest.mark.anyio

PIXEL = ChatImage(media_type="image/png", data="iVBORw0KGgo=")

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


async def test_unread_messages_leave_the_queue_at_the_end_and_come_back_with_a_resume(
    tmp_path: Path,
):
    """They come back held, in their order and with their images, and start no turn. Each can
    be withdrawn or sent at once; one the user leaves alone goes to the agent after the next
    turn. Then nothing is stored any more."""
    session, rec, store = make_session(tmp_path, [[APPROVAL_STEP]])
    resumed = FakeScript(turns=[[{"text": "one"}], [{"text": "two"}]])
    async with anyio.create_task_group() as tg:
        await session.start(tg, session_id="conv-1")
        await session.send_chat(ChatSendParams(text="first"))
        await rec.wait_for(EscalationRequest)
        await session.send_chat(ChatSendParams(text="look", images=[PIXEL]))
        await session.send_chat(ChatSendParams(text="then this"))
        await session.send_chat(ChatSendParams(text="urgent"))
        await session.stop()
        assert queue_texts(rec.of(ChatQueue)[-1]) == []
        assert not session._run_state.queue and not session._run_state.images

        ended = len(rec.of(TurnResult))
        session.runner_factory = lambda: FakeRunner(resumed, tmp_path)
        await session.start(tg, resume_id="conv-1")
        again = rec.of(ChatQueue)[-1].messages
        assert [(m.text, m.held) for m in again] == [
            ("look", True),
            ("then this", True),
            ("urgent", True),
        ]
        assert session._run_state.held[again[0].id] == [PIXEL]
        assert [m.text for m in session.snapshot().queue] == ["look", "then this", "urgent"]
        assert session.state == "idle" and len(rec.of(TurnResult)) == ended

        assert await session.retract_queued(again[1].id) == "then this"
        await session.recorder.written()
        assert [(m.text, m.images) for m in await store.queued_messages("conv-1")] == [
            ("look", [PIXEL]),
            ("urgent", []),
        ]
        await session.send_queued_now(again[2].id)
        await rec.wait_for(TurnResult, ended + 2)
        assert [e.text for e in rec.of(UserInput)][-2:] == ["urgent", "look"]
        await session.recorder.written()
        assert await store.queued_messages("conv-1") == []
        await session.stop()


async def test_the_stored_queue_is_complete_while_the_session_still_runs(tmp_path: Path):
    """The process can die without an end of the session, so the copy may not wait for one. It
    holds a message that was written into the running turn and is not read yet, and leaves out
    one for a subagent."""
    session, rec, store = make_session(tmp_path, [[APPROVAL_STEP]])
    async with anyio.create_task_group() as tg:
        await session.start(tg, session_id="conv-1")
        await session.send_chat(ChatSendParams(text="first"))
        await rec.wait_for(EscalationRequest)
        await session.send_chat(ChatSendParams(text="held"))
        await session.send_chat(ChatSendParams(text="injected", delivery="inject"))
        relayed = QueuedMessage(id="q99", text="for the helper", delivery="inject", to="agent-1")
        session._run_state.queue.append((relayed, "relay: for the helper"))
        await requests._emit_queue(session)
        await session.recorder.written()
        assert [m.text for m in await store.queued_messages("conv-1")] == ["held", "injected"]
        await session.stop()
    (kept, lost) = [e.message for e in rec.of(Log) if "not delivered" in e.message]
    assert kept.startswith("2 queued message(s)") and "is resumed" in kept
    assert lost.startswith("1 queued message(s)") and "for the helper" in lost


async def test_a_fork_and_a_new_conversation_do_not_get_the_unread_messages(tmp_path: Path):
    session, rec, store = make_session(tmp_path, [])
    store.stored_queues["old"] = [WaitingMessage(text="waits")]
    async with anyio.create_task_group() as tg:
        await session.start(tg, resume_id="old", fork=Fork(), session_id="new-fork")
        assert not session._run_state.queue
        await session.stop()
        await session.start(tg, session_id="fresh")
        assert not session._run_state.queue
        await session.stop()
        assert not rec.of(ChatQueue)
        await session.start(tg, resume_id="old")
        assert [q.text for q, _ in session._run_state.queue] == ["waits"]
        await session.stop()


async def test_a_resume_that_fails_leaves_the_unread_messages_for_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    session, _rec, store = make_session(tmp_path, [])
    store.stored_queues["old"] = [WaitingMessage(text="waits")]
    works = session.runner_factory

    def broken() -> Runner:
        """Return a runner that ends before it is ready."""
        runner = works()

        async def run(*_args: object) -> None:
            """Fail at once."""
            raise RuntimeError("no claude")

        monkeypatch.setattr(runner, "run", run)
        return runner

    async with anyio.create_task_group() as tg:
        session.runner_factory = broken
        with pytest.raises(SessionError, match="no claude"):
            await session.start(tg, resume_id="old")
        while session.state != "failed":
            await anyio.sleep(0.01)
        session.runner_factory = works
        await session.start(tg, resume_id="old")
        assert [q.text for q, _ in session._run_state.queue] == ["waits"]
        await session.stop()


async def test_a_turn_that_ends_during_the_stop_hands_no_message_to_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The stop denies the open question, which ends the turn while the runner still runs. The
    held message stays unread and comes back; the agent that ends must not take it."""
    session, rec, store = make_session(tmp_path, [[APPROVAL_STEP]])
    async with anyio.create_task_group() as tg:
        await session.start(tg, session_id="conv-1")
        await session.send_chat(ChatSendParams(text="first"))
        await rec.wait_for(EscalationRequest)
        await session.send_chat(ChatSendParams(text="second"))
        runner = session.runner
        assert runner is not None
        end = runner.stop

        async def stop_after_the_turn() -> None:
            """End the runner only once the denied turn has ended."""
            await rec.wait_for(TurnResult)
            await anyio.sleep(0.05)
            await end()

        monkeypatch.setattr(runner, "stop", stop_after_the_turn)
        await session.stop()
    assert [e.text for e in rec.of(UserInput)] == ["first"]
    assert [m.text for m in await store.queued_messages("conv-1")] == ["second"]


async def test_a_store_without_a_place_for_the_queue_is_no_failure_but_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """As on a database without migration 0024: the session goes on, and the warning at the end
    names the messages, because they do not come back."""
    session, rec, store = make_session(tmp_path, [[APPROVAL_STEP]])

    async def nowhere(messages: object) -> bool:
        """Take nothing."""
        return False

    monkeypatch.setattr(store, "set_queued_messages", nowhere)
    async with anyio.create_task_group() as tg:
        await session.start(tg, session_id="conv-1")
        await session.send_chat(ChatSendParams(text="first"))
        await rec.wait_for(EscalationRequest)
        await session.send_chat(ChatSendParams(text="second"))
        await session.recorder.written()
        assert session._run_state.store_failures == 0
        await session.stop()
    (warning,) = [e.message for e in rec.of(Log) if "not delivered" in e.message]
    assert "may be lost" in warning and warning.endswith("second")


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
