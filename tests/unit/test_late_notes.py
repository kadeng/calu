"""When calu's own notes start a turn: after the turn and the last background task have ended.

A note for Claude normally travels with the next checked tool call. When the turn ends first,
`calu.session.found_changes._tell_late` starts a turn for it. The turn, the narration of its
last words, the check of a changed file and the background review can end in any order. The
tests hold one of them back and expect the notes once, in one message.

The sessions use the scripted fake runner and fake models on a real temporary git repository.
"""

from pathlib import Path

import anyio
import pytest
from pydantic_ai import ModelResponse
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.protocol.messages import ChatSendParams, State, ToolResult, TurnResult, UserInput
from calu.session import Session
from calu.store import MemorySessionStore
from calu.testing import fake_narrator, fake_unit_checker, honesty_answering
from tests.unit import test_honesty_session
from tests.unit.helpers import Recorder
from tests.unit.test_honesty_scope import wait_quiet
from tests.unit.test_honesty_session import CHANGED, bash, logs, session_on
from tests.unit.test_write_attribution import (
    COMMENTED,
    DIRTY,
    LATE,
    Counting,
    started,
    subagent,
)

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: `src/parser.py`, `README`, `build/` ignored."""


@pytest.fixture(autouse=True)
def states_take_time_to_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the store take 20 ms to record a state, as a database does.

    With the in-memory store alone, a turn's end runs through before a background task that
    it started gets to run.

    Args:
        monkeypatch: Pytest's fixture; it restores the store after the test.
    """
    stored = MemorySessionStore.set_state

    async def set_state(self: MemorySessionStore, state: State) -> None:
        """Record the state after 20 ms.

        Args:
            self: The store.
            state: The state.
        """
        await anyio.sleep(0.02)
        await stored(self, state)

    monkeypatch.setattr(MemorySessionStore, "set_state", set_state)


def held_back(model: Model, until: anyio.Event) -> Model:
    """Build a model that answers as another one does, but not before an event.

    Args:
        model: The model to ask, a `FunctionModel` with a plain function.
        until: The event; every request waits for it.

    Returns:
        The model.
    """
    assert isinstance(model, FunctionModel) and model.function is not None
    decide = model.function

    async def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Wait for the event, then answer.

        Args:
            messages: The message history.
            info: Agent information.

        Returns:
            The answer of the model behind it.
        """
        await until.wait()
        result = decide(messages, info)
        assert isinstance(result, ModelResponse)
        return result

    return FunctionModel(answer, model_name="held-back")


def calus_messages(rec: Recorder) -> list[str]:
    """Return the messages calu sent of its own.

    Args:
        rec: The event recorder.

    Returns:
        The texts of the user inputs that are not the user's, in order.
    """
    return [event.text for event in rec.of(UserInput) if event.source != "user"]


async def settle(session: Session) -> None:
    """Wait until the session is idle with no background task, also after a turn of calu's own.

    Args:
        session: The running session.
    """
    quiet = 0
    with anyio.fail_after(20):
        while quiet < 3:
            await wait_quiet(session)
            await anyio.sleep(0.05)
            idle = session.state == "idle" and not session._pending  # pyright: ignore[reportPrivateUsage]
            quiet = quiet + 1 if idle else 0


@pytest.mark.parametrize("way", ["off", "edits"])
async def test_a_note_that_waits_at_the_turns_end_goes_out_after_the_narration(
    repo: Path, way: str
):
    """The check of a command's change ends during the turn, and no further tool call carries
    its remark. The narration of the turn's last words is still running when the turn ends.
    The remark goes out once when it is done."""
    narrated = anyio.Event()
    session, rec = await started(
        repo,
        [
            [bash("make x", writes={"x.py": COMMENTED}), {"sleep": 0.6}, {"text": "Done."}],
            [{"text": "Noted."}],
        ],
        way,
        Counting(),
        models={"narrator": held_back(fake_narrator(), narrated)},
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        await anyio.sleep(0.2)
        assert LATE in logs(rec) or "was checked like an edit" in logs(rec), "the check ended"
        assert calus_messages(rec) == [], "the narration is still running"
        narrated.set()
        await settle(session)
        await session.stop()
    (note,) = calus_messages(rec)
    assert LATE in note and "x.py" in note


async def test_after_an_interrupt_a_note_waits_for_the_user(repo: Path) -> None:
    """The user stops the agent while an honesty review still runs. The mark it finds must not
    set the agent to work again (seen with all three harnesses, 2026-12-24). The note arrives
    once the user has written, and it is not lost."""
    reviewed = anyio.Event()
    reviewer = fake_unit_checker(findings={"src/parser.py": [("fields", "unsorted")]})
    session, rec = await started(
        repo,
        [
            [bash("make parser", writes={"src/parser.py": CHANGED}), {"sleep": 20}],
            [{"text": "Yes."}],
            [{"text": "Noted."}],
        ],
        "units",
        Counting(),
        models={"honesty-review": held_back(reviewer, reviewed)},
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(ToolResult)
        await anyio.sleep(0.3)  # the review has begun
        await session.interrupt()
        await rec.wait_for(TurnResult, 1)
        reviewed.set()
        await settle(session)
        assert session.honesty.open_marks, "the review found the mark"
        assert calus_messages(rec) == [], "calu started the agent the user had stopped"
        await session.send_chat(ChatSendParams(text="are you there?"))
        await rec.wait_for(TurnResult, 2)
        await settle(session)
        assert len(calus_messages(rec)) == 1
        await session.stop()


async def test_two_notes_go_out_together_after_the_last_of_them_is_ready(repo: Path):
    """The edit checker's remark is ready when the turn ends, and the background review of the
    same change still runs. The remark waits for it, so that Claude gets one message with the
    remark and the mark, and not a turn for each."""
    reviewed = anyio.Event()
    reviewer = fake_unit_checker(findings={"src/parser.py": [("fields", "unsorted")]})
    session, rec = await started(
        repo,
        [
            [
                bash("make parser", writes={"src/parser.py": CHANGED + COMMENTED}),
                {"sleep": 0.6},
                {"text": "Done."},
            ],
            [{"text": "Noted."}],
        ],
        "units",
        Counting(),
        models={"honesty-review": held_back(reviewer, reviewed)},
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        await anyio.sleep(0.3)
        assert "was checked like an edit" in logs(rec), "the edit checker has answered"
        assert calus_messages(rec) == [], "the review is still running"
        reviewed.set()
        await settle(session)
        await session.stop()
    (note,) = calus_messages(rec)
    assert LATE in note and "Recorded as dishonest: src/parser.py:fields" in note


async def test_the_remark_a_subagent_did_not_get_reaches_the_main_agent(repo: Path):
    """A subagent changes a file with its only command and ends. Its remark comes too late for
    a tool call of its own, and the main agent makes none either. The main agent gets it
    after the turn, and it says whose command it was."""
    narrated = anyio.Event()
    session, rec = await started(
        repo,
        [
            [
                subagent([bash("make x", writes={"x.py": COMMENTED})], "make x"),
                {"sleep": 0.6},
                {"text": "The subagent is done."},
            ],
            [{"text": "Noted."}],
        ],
        "off",
        Counting(),
        models={"narrator": held_back(fake_narrator(), narrated)},
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        await anyio.sleep(0.2)
        narrated.set()
        await settle(session)
        await session.stop()
    (note,) = calus_messages(rec)
    assert LATE in note and "make x" in note


async def test_a_message_the_user_queued_goes_before_a_waiting_note(repo: Path):
    """The user sends a message while the turn runs, and a remark waits when the turn ends.
    The user's message starts the next turn, also when the last background task ends before
    calu has written that message to Claude. Here that task stores the turn, which has no
    last words to narrate. The remark follows."""
    session, rec = await started(
        repo,
        [
            [bash("make x", writes={"x.py": COMMENTED}), {"sleep": 0.6}],
            [{"text": "Second."}],
            [{"text": "Noted."}],
        ],
        "off",
        Counting(),
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await anyio.sleep(0.2)
        await session.send_chat(ChatSendParams(text="next"))
        await rec.wait_for(TurnResult, 3)
        await settle(session)
        await session.stop()
    assert [event.source for event in rec.of(UserInput)] == ["user", "user", "system"]


async def test_a_dishonest_save_of_the_user_starts_no_turn(repo: Path):
    """The user saves dishonest code in an editor while the session is idle, and the notice
    about open marks is due after one dishonest step. The save is the user's work, so calu
    logs the finding and does not ask Claude to change it."""
    (repo / "src/parser.py").write_text(DIRTY, encoding="utf-8")
    session, rec, _store = await session_on(
        repo,
        [[{"text": "Hello."}], [{"text": "Noted."}]],
        mode="track",
        models={"honesty": honesty_answering(dishonest=[("src/parser.py", "fields", "unsorted")])},
        check_human_edits=True,
        notify_after_dishonest_edits=1,
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        await settle(session)
        (repo / "src/parser.py").write_text(CHANGED, encoding="utf-8")
        await session.human_diff("src/parser.py", DIRTY, CHANGED, client="test")
        await settle(session)
        assert [mark.label() for mark in session.honesty.open_marks] == ["src/parser.py:fields"]
        await session.stop()
    assert calus_messages(rec) == []


async def test_a_repeated_review_tag_starts_no_turn(repo: Path) -> None:
    """The agent named the tag in a sentence. The answer "nothing changed since the last one"
    started a turn in which it explained itself with the tag, up to three times in a row
    (2026-12-27)."""
    session, rec = await started(
        repo,
        [
            [
                {"text": "#do-honesty-review"},
                {"sleep": 0.5},
                {"text": "I sent #do-honesty-review."},
            ],
            [{"text": "I did not send `#do-honesty-review`."}],
        ],
        "units",
        Counting(),
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        await settle(session)
        assert calus_messages(rec) == []
        await session.stop()
