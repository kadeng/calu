"""The escalations of a session (`calu.escalations`), with the desk alone and a store in memory."""

from collections.abc import Awaitable
from pathlib import Path
from typing import Any

import anyio
import anyio.lowlevel
import pytest

from calu.checkers import Step
from calu.escalations import Asked, EscalationDesk
from calu.protocol.messages import EscalationResolved, Event
from calu.store import MemorySessionStore

pytestmark = pytest.mark.anyio


def desk_with_events(store: MemorySessionStore, workspace: Path) -> tuple[EscalationDesk, list]:
    """Build a desk without a session.

    Args:
        store: Where the escalations are stored.
        workspace: The project directory.

    Returns:
        The desk, and the list its events are appended to.
    """
    events: list[Event] = []

    async def emit(event: Event) -> None:
        events.append(event)

    async def nothing(*_args: object) -> None:
        pass

    async def store_call(_what: str, call: Awaitable[Any]) -> None:
        await call

    desk = EscalationDesk(
        store,
        workspace,
        emit=emit,
        refresh_state=nothing,
        store_call=store_call,
        store_failed=nothing,
        store_succeeded=lambda: None,
        timeout_s=lambda: 0.0,
        claude_session_id=lambda: None,
        row_context=lambda _step, _rendered: {},
        step_row=lambda _step: None,
        stop_session=lambda: None,
    )
    return desk, events


@pytest.mark.parametrize(
    ("decided", "outcome", "event", "row"),
    [
        ("deny", "denied", "deny", "denied"),
        ("allow", "allowed", "allow", "allowed"),
        (None, "interrupted", "cancelled", "cancelled"),
    ],
)
async def test_an_interrupt_keeps_a_decision_that_was_just_made(
    tmp_path: Path, decided: str | None, outcome: str, event: str, row: str
) -> None:
    """An interrupt right after a person decided about a subagent's result, before the waiting
    call went on, leaves the decision as it is: the caller, the event and the row agree. A
    result nobody decided ends as interrupted."""
    store = MemorySessionStore()
    desk, events = desk_with_events(store, tmp_path)
    step = Step(tool_name="SubagentResult", tool_input={}, cwd=str(tmp_path))
    asked: list[Asked] = []
    escalation_id = ""

    async def ask() -> None:
        asked.append(await desk.ask(step, "look at it", "subagent_result"))

    async with anyio.create_task_group() as group:
        group.start_soon(ask)
        with anyio.fail_after(5):
            while not desk.requests():
                await anyio.lowlevel.checkpoint()
        (escalation_id,) = desk.escalations
        if decided is not None:
            await desk.decide(escalation_id, decided, "my note")
            assert not asked, "the waiting call has not gone on yet"
        await desk.cancel_interrupted(desk.turn_interrupted())
    assert asked[0].outcome == outcome
    assert [e.decision for e in events if isinstance(e, EscalationResolved)] == [event]
    assert (await store.escalation(int(escalation_id))).state == row
    assert desk.escalations == {} and desk.holding() == ""


@pytest.mark.parametrize("by_client", [True, False], ids=["client", "database"])
@pytest.mark.parametrize(
    ("tool_name", "decision", "answer", "event", "answered"),
    [
        ("AskUserQuestion", "deny", "Postgres", "deny", True),
        ("AskUserQuestion", "deny", None, "deny", False),
        ("AskUserQuestion", "allow", None, "allow", False),
        ("Bash", "deny", "use y", "deny", False),
    ],
)
async def test_the_event_says_whether_a_question_was_answered(
    tmp_path: Path,
    by_client: bool,
    tool_name: str,
    decision: str,
    answer: str | None,
    event: str,
    answered: bool,
) -> None:
    """An answered question and a denied one both end as "deny"; `answered` tells them apart,
    whether a client decided or an operator in the database. An answer to a step that is no
    question denies the step and does not count as an answered question."""
    store = MemorySessionStore()
    desk, events = desk_with_events(store, tmp_path)
    step = Step(tool_name=tool_name, tool_input={}, cwd=str(tmp_path))
    source = "question" if tool_name == "AskUserQuestion" else "checker"
    async with anyio.create_task_group() as group:
        group.start_soon(desk.ask, step, "a person decides", source)
        with anyio.fail_after(5):
            while not desk.requests():
                await anyio.lowlevel.checkpoint()
        (escalation_id,) = desk.escalations
        if by_client:
            await desk.decide(escalation_id, decision, "my note", answer=answer)
        else:
            assert await store.decide_escalation(
                int(escalation_id),
                decision == "allow",
                answer or "my note",
                "operator",
                answered=answer is not None,
            )
            desk.note_resolution(int(escalation_id))
    (resolved,) = [e for e in events if isinstance(e, EscalationResolved)]
    assert (resolved.decision, resolved.answered) == (event, answered)
