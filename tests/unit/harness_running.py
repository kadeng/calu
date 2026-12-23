"""A gate and a started runner, for the tests of the harness adapters."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import anyio

from calu.checkers.model import Step, SubagentResult
from calu.harness.api import Fork, GateResult, HumanAnswer, Runner, Verdict
from calu.protocol.messages import Event, TurnResult


@dataclass
class Gate:
    """A `ToolGate` that records its calls and answers as told; it lets every call pass."""

    seen: list[str] = field(default_factory=list)
    """`<method>:<tool>` for every call, in order."""
    steps: list[Step] = field(default_factory=list)
    """The steps `pre_tool_use` was asked about."""
    results: list[SubagentResult] = field(default_factory=list)
    """The subagents' results it was asked about; the answer is `review`."""
    review: GateResult = field(default_factory=lambda: GateResult(Verdict.PASS))
    context: str = ""
    main_note: str = ""
    denied: set[str] = field(default_factory=set)
    """Tools that are refused with the reason "not this one"."""
    asked: set[str] = field(default_factory=set)
    """Tools that a person decides about, with `answer`."""
    answer: HumanAnswer = field(default_factory=lambda: HumanAnswer(allow=True))
    write_set_note: str = ""
    during: Callable[[Step], Awaitable[None]] | None = None
    """Runs inside `pre_tool_use`, while the turn waits."""

    async def pre_tool_use(self, step: Step) -> GateResult:
        """Record the call and decide it."""
        self.seen.append(f"pre:{step.tool_name}")
        self.steps.append(step)
        if self.during is not None:
            await self.during(step)
        if step.tool_name in self.denied:
            return GateResult(Verdict.DENY, reason="not this one", main_note=self.main_note)
        if step.tool_name in self.asked:
            return GateResult(Verdict.ASK)
        return GateResult(Verdict.PASS, context=self.context, main_note=self.main_note)

    async def ask(self, step: Step) -> HumanAnswer:
        """Record the question and return `answer`."""
        self.seen.append(f"ask:{step.tool_name}")
        return self.answer

    async def review_write_set(self, step: Step) -> str:
        """Record the review and return `write_set_note`."""
        self.seen.append(f"review:{step.tool_name}")
        return self.write_set_note

    async def tool_succeeded(self, step: Step) -> None:
        """Record the success."""
        self.seen.append(f"succeeded:{step.tool_name}")

    async def review_subagent_result(self, result: SubagentResult) -> GateResult:
        """Record the result and return `review`."""
        self.results.append(result)
        return self.review


@dataclass
class Running[R: Runner]:
    """A started runner and what it reported."""

    runner: R
    events: list[Event] = field(default_factory=list)

    async def turns(self, count: int) -> None:
        """Wait until so many turns have ended, for at most ten seconds.

        Args:
            count: How many, since the start.
        """
        with anyio.fail_after(10):
            while len(self.of(TurnResult)) < count:
                await anyio.sleep(0.005)

    def of[T: Event](self, kind: type[T]) -> list[T]:
        """Return the events of one kind.

        Args:
            kind: The class.

        Returns:
            Them, in order.
        """
        return [event for event in self.events if isinstance(event, kind)]


@asynccontextmanager
async def started[R: Runner](
    runner: R,
    gate: Gate | None = None,
    *,
    resume_id: str | None = None,
    fork: Fork | None = None,
    on_event: Callable[[Event, R], Awaitable[None]] | None = None,
) -> AsyncGenerator[Running[R]]:
    """Run a session, and stop it at the end.

    Args:
        runner: The runner, not started yet.
        gate: The gate; by default one that lets everything pass.
        resume_id: As for `Runner.run`.
        fork: As for `Runner.run`.
        on_event: Called with each event after it was recorded.

    Yields:
        The running session.
    """
    session = Running(runner)

    async def sink(event: Event) -> None:
        """Record an event."""
        session.events.append(event)
        if on_event is not None:
            await on_event(event, runner)

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(runner.run, gate or Gate(), sink, resume_id, fork)
        await runner.wait_ready()
        try:
            yield session
        finally:
            await runner.stop()
