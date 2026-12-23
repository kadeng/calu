"""A session whose database is away: what the clients see, and what an interrupt does.

`calu.db.Db` lets a statement wait, without a limit, until a lost connection is back. A tool call
has to wait then, because nothing may run unrecorded. The clients' view and an interrupt must
not: a turn that has ended, or that a person ends, is shown as ended.
"""

import inspect
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.config import Config
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.protocol.messages import (
    AgentsUpdate,
    AssistantText,
    ChatSendParams,
    EscalationRequest,
    SessionState,
    ToolResult,
    TurnResult,
)
from calu.session import Session
from calu.store import MemorySessionStore
from calu.testing import fake_models
from tests.unit.helpers import Recorder, default_settings
from tests.unit.test_result_checker import agent_turn

pytestmark = pytest.mark.anyio


class AwayStore(MemorySessionStore):
    """A store whose calls wait while the database is away, as the statements of `Db` do."""

    def __init__(self) -> None:
        """Start with a database that answers."""
        super().__init__()
        self.answers = anyio.Event()
        self.answers.set()

    def go_away(self) -> None:
        """Let every call from now on wait until `come_back`."""
        self.answers = anyio.Event()

    def come_back(self) -> None:
        """Let the waiting calls run, in the order they were made."""
        self.answers.set()

    def __getattribute__(self, name: str) -> Any:
        """Return an attribute; an async method first waits for the database.

        Args:
            name: The attribute.

        Returns:
            The attribute, or the wrapped method.
        """
        found = super().__getattribute__(name)
        if not inspect.iscoroutinefunction(found):
            return found

        async def waits(*args: Any, **kwargs: Any) -> Any:
            """Wait for the database, then run the call.

            Args:
                *args: The call's arguments.
                **kwargs: The call's keyword arguments.

            Returns:
                What the call returns.
            """
            await self.answers.wait()
            return await found(*args, **kwargs)

        return waits


@asynccontextmanager
async def running(
    workspace: Path, turns: list[list[dict[str, Any]]], config: Config | None = None
) -> AsyncGenerator[tuple[Session, Recorder, AwayStore]]:
    """Run a session on an `AwayStore` and send it "go"; stop it at the end.

    Args:
        workspace: The workspace root.
        turns: The fake runner's script.
        config: The configuration; None uses the defaults.

    Yields:
        The session, the event recorder and the store. The database comes back at the end in
        any case, because the end of a session waits for it.
    """
    rec, store = Recorder(), AwayStore()
    session = Session(
        workspace,
        default_settings(workspace, config),
        store,
        lambda: FakeRunner(FakeScript(turns=turns), workspace),
        rec,
        checker_models=fake_models(),
        snapshot_root=workspace.parent / f"{workspace.name}-snapshots",
    )
    async with anyio.create_task_group() as tg:
        try:
            await session.start(tg)
            await session.send_chat(ChatSendParams(text="go"))
            yield session, rec, store
        finally:
            store.come_back()
            with anyio.CancelScope(shield=True), anyio.move_on_after(10):
                await session.stop()


async def shown(rec: Recorder, state: str) -> None:
    """Wait until the last state the clients were told is `state`.

    Args:
        rec: The events of the clients.
        state: The awaited state.
    """
    with anyio.fail_after(5):
        while [e.state for e in rec.of(SessionState)][-1:] != [state]:
            await anyio.sleep(0.01)


async def test_an_interrupt_ends_a_running_command_while_the_database_is_away(tmp_path: Path):
    """Stabilization run, R7: Stop during a command showed nothing until the database was back."""
    call = {"tool": "Bash", "input": {"command": "sleep 60"}, "duration": 60}
    async with running(tmp_path, [[call, {"text": "never"}]]) as (session, rec, store):
        await shown(rec, "tool_call")
        await session.recorder.written()
        store.go_away()
        await session.interrupt()
        await rec.wait_for(TurnResult)
        assert rec.of(TurnResult)[0].subtype == "interrupted"
        assert [r.is_error for r in rec.of(ToolResult)] == [True]
        await shown(rec, "idle")
        assert store.states[-1] == "tool_call"  # nothing of this is recorded yet
    # What waited was written, in the order it happened.
    assert store.states[-2:] == ["idle", "stopped"]
    (step,) = store.steps.values()
    assert step.result_summary
    assert 1 in store.turns


async def test_a_turn_that_ends_while_the_database_is_away_is_shown_as_ended(tmp_path: Path):
    """R7, the case of the report: the command and the answer after it were finished, and the
    chat kept saying "working", so Stop had nothing left to stop."""
    call = {"tool": "Bash", "input": {"command": "sleep 1"}, "duration": 0.3, "result": "ok"}
    turns = [[call, {"text": "fifty words"}], [call]]
    async with running(tmp_path, turns) as (session, rec, store):
        await shown(rec, "tool_call")
        store.go_away()
        await rec.wait_for(TurnResult)
        assert [t.text for t in rec.of(AssistantText)] == ["fifty words"]
        await shown(rec, "idle")

        # A tool call still waits: no step runs unrecorded.
        await session.send_chat(ChatSendParams(text="again"))
        await anyio.sleep(0.6)
        assert len(rec.of(ToolResult)) == 1 and len(store.steps) == 1
        store.come_back()
        await rec.wait_for(TurnResult, 2)
        assert len(rec.of(ToolResult)) == 2 and len(store.steps) == 2


async def test_the_end_of_a_session_is_shown_while_the_database_is_away(tmp_path: Path):
    """`/stop` in the middle of a turn: the clients do not wait for the writes that wait."""
    call = {"tool": "Bash", "input": {"command": "sleep 1"}, "duration": 0.3, "result": "ok"}
    async with running(tmp_path, [[call, {"sleep": 60}]]) as (session, rec, store):
        await shown(rec, "tool_call")
        store.go_away()
        await rec.wait_for(ToolResult)  # its row and the new state wait for the database now
        assert session._run_state.later
        async with anyio.create_task_group() as stopping:
            stopping.start_soon(session.stop)
            await shown(rec, "stopped")
            assert store.ended is None
            store.come_back()
    assert store.ended == "stopped"


async def test_a_whole_turn_during_an_outage_is_stored_as_it_ended(tmp_path: Path):
    """The start and the end of a turn write the same row. Both wait here, and the row of the
    start must not replace the finished one."""
    async with running(tmp_path, [[{"text": "one"}], [{"text": "two"}]]) as (session, rec, store):
        await rec.wait_for(TurnResult)
        await shown(rec, "idle")
        store.go_away()
        await session.send_chat(ChatSendParams(text="again"))
        await rec.wait_for(TurnResult, 2)
        await shown(rec, "idle")
        assert 2 not in store.turns
        store.come_back()
        with anyio.fail_after(5):
            await session.recorder.written()
        assert store.turns[2].answer == "two"


async def test_a_subagents_end_is_shown_while_the_database_is_away(tmp_path: Path):
    """The subagent records wait for the database; the clients' list of subagents does not."""
    agent = {"description": "look", "actions": [{"sleep": 0.3}], "result": "done"}
    config = Config(check_subagent_results=False)
    async with running(tmp_path, [[{"agent": agent}, {"text": "fine"}]], config) as run:
        _, rec, store = run
        await rec.wait_for(AgentsUpdate)
        store.go_away()
        await rec.wait_for(TurnResult)
        assert rec.of(AgentsUpdate)[-1].agents[0].status == "completed"
    assert [a.status for a in store.agents.values()] == ["completed"]


async def test_an_interrupt_reaches_the_agent_before_the_database_is_asked(tmp_path: Path):
    """An interrupt cancels the row of a waiting subagent review. That write must not hold the
    interrupt back."""
    turns = agent_turn("Rewrite everything calu:escalate-result")
    async with running(tmp_path, turns) as (session, rec, store):
        await rec.wait_for(EscalationRequest)
        store.go_away()
        with anyio.fail_after(5):
            await session.interrupt()
        await rec.wait_for(TurnResult)
        assert session.snapshot().escalations == []
        await shown(rec, "idle")
    assert [e.state for e in store.escalations.values()] == ["cancelled"]
