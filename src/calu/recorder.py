"""What a session writes to its store, and what happens when a write fails (`Recorder`).

`Recorder` is the component of `calu.session.Session` through which the session writes to the
`SessionStore`. The session and its other components hand it the awaitable of a store method;
it awaits the call, reports a failure to the clients and counts it:

    caller ── attempt(what, store.method(...)) ──► await the call
                                                     │ ok: the count of failures in a row = 0
                                                     │ exception ──► failed(what, exc)
                                                     ▼
                              `log` error for the clients, count + 1
                                                     │ count reaches the configured limit
                                                     ▼
                              a second `log` error, and the session is stopped (once)

`attempt_later` queues a write that nobody waits for: what the runner's events report. One task
of the run makes those writes in order, so that the clients see the events also while the
database is away and its statements wait.

Guarantees:

- `attempt`, `attempt_later`, `attempt_value`, `failed` and `add_step` never raise because the
  store failed. A step is checked also when its row could not be written. Its history is lost
  then, and it does not appear in `step_times`.
- Every failed write is reported as a `log` error and counted. Only a store call that succeeds
  resets the count: a write, or a read through `attempt_value` (agent/records/PLAN.md D59).
- The stop after too many failures is started once and in a task of its own, because the
  failed write runs inside a call that must not wait for the stop.

The recorder also builds the rows that need more than the caller's arguments: the `steps` row
of a tool call (`add_step`, which also notes when the step started, for `step_times`) and the
`checker_runs` row of one checker call (`checker_run`, `add_checker_run`).

Where the state is: the count of failures, the mark that a stop was started, the queued writes,
the step times and the row ids of single calls are fields of the session's
`calu.run_state.RunState`, which the recorder gets through a callable, because `Session.start`
replaces the object. The recorder holds no reference to the session.
"""

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import anyio

from calu import levels
from calu.checkers import Checker, CheckOutcome, Step
from calu.checkers.tools import StepTime
from calu.protocol.messages import Event, Log
from calu.run_state import RunState
from calu.store import CheckerDefinition, CheckerRun, SessionStore
from calu.store import StepRow as StoredStep

log = logging.getLogger(__name__)


class Recorder:
    """The store writes of one session, with their failure handling. See the module docstring.

    A `Recorder` lives as long as its `Session` object. It keeps no state of its own: what it
    counts and remembers is in the `RunState` that `run` returns.
    """

    def __init__(
        self,
        store: SessionStore,
        run: Callable[[], RunState],
        *,
        emit: Callable[[Event], Awaitable[None]],
        failure_limit: Callable[[], int],
        checker_types: Callable[[], Mapping[str, CheckerDefinition]],
        turn_number: Callable[[], int],
        git_head: Callable[[], Awaitable[str | None]],
        stop_session: Callable[[], None],
    ) -> None:
        """Remember the store and the providers; nothing is written yet.

        Args:
            store: Where the session records what it does.
            run: Returns the state of the current run at the moment of the call (the session
                replaces the object at every start).
            emit: Sends an event to the clients and never raises.
            failure_limit: Returns `config.store_failures_before_stop` at the moment of the
                call: the number of failed writes in a row that stops the session; 0 or less
                never stops it.
            checker_types: Returns the checker definitions from the database by type name, for
                the version in a `checker_runs` row.
            turn_number: Returns the number of the current turn, for a `steps` row.
            git_head: Returns the commit the project directory is at, or None if unknown.
            stop_session: Starts stopping the session in a task of its own and returns at once;
                does nothing if no run has a task group.
        """
        self._store = store
        self._run = run
        self._emit = emit
        self._failure_limit = failure_limit
        self._checker_types = checker_types
        self._turn_number = turn_number
        self._git_head = git_head
        self._stop_session = stop_session

    # ------------------------------------------------------------------ writes and failures

    async def attempt(self, what: str, call: Any) -> None:
        """Await a store call and report its failure as a `log` error; never raises.

        Args:
            what: What was attempted, for the message (e.g. "storing a turn").
            call: The awaitable returned by the store method.

        Side effects:
            Counts the failure (`failed`), which stops the session once writes have
            failed `config.store_failures_before_stop` times in a row (agent/records/PLAN.md D59).
        """
        try:
            await call
        except Exception as exc:
            await self.failed(what, exc)
        else:
            self._run().store_failures = 0

    async def attempt_later(self, what: str, write: Callable[[], Awaitable[None]]) -> None:
        """Queue a store write that the caller must not wait for; never raises.

        A statement waits without a limit while the database is away (`calu.db.Db`). The
        runner's events must not wait with it: a turn that has ended, or that a person
        interrupted, would stay "running" for the clients until the database is back. The
        writes about such events are queued here. One task of the run makes them one after
        another, in the order of the calls. Without a run's task group the write is awaited.

        A write that has to come before something else happens, such as the row of a step that
        is about to be checked, does not belong here.

        Side effects: starts the task if the queue was empty. Each write has the side effects
        of `attempt`.

        Args:
            what: What is attempted, for the message of a failure.
            write: Makes the store call. It is called when its turn has come, so its arguments
                must not change until then.
        """
        run = self._run()
        if run.tg is None:
            await self.attempt(what, write())
            return
        run.later.append((what, write))
        if len(run.later) == 1:
            run.later_done = anyio.Event()
            run.tg.start_soon(self._write_later, run, run.later_done)

    async def _write_later(self, run: RunState, done: anyio.Event) -> None:
        """Make the queued writes of a run until none is left (the task of `attempt_later`).

        If the task is cancelled (the end of the process), the writes that are left are dropped.

        Args:
            run: The run whose writes these are.
            done: Set at the end, whatever ends the task.
        """
        try:
            while run.later:
                what, write = run.later[0]
                await self.attempt(what, write())
                run.later.popleft()
        finally:
            run.later.clear()
            done.set()

    async def written(self) -> None:
        """Wait until every write queued by `attempt_later` in the current run was attempted."""
        run = self._run()
        if run.later and run.later_done is not None:
            await run.later_done.wait()

    async def attempt_value[T](self, what: str, call: Awaitable[T]) -> T | None:
        """Await a store call that has a result, and report its failure; never raises.

        Like `attempt`, but for a read or a write whose return value the caller needs.

        Args:
            what: What was attempted, for the message.
            call: The awaitable returned by the store method.

        Returns:
            What the call returned, or None if it failed.

        Side effects:
            Counts the failure (`failed`) exactly as `attempt` does, so a store that
            keeps failing stops the session (D59).
        """
        try:
            value = await call
        except Exception as exc:
            await self.failed(what, exc)
            return None
        self._run().store_failures = 0
        return value

    async def failed(self, what: str, exc: BaseException) -> None:
        """Report a failed database write and stop the session if they keep failing.

        A session that cannot write is one nobody can watch or unblock: its steps and its
        escalations do not reach the database, and the fleet shows it as gone (D56). A single
        failure is tolerated, because a network hiccup must not end an overnight run. The
        `config.store_failures_before_stop`-th failure in a row stops the session. That gives
        the machine back and leaves the conversation resumable.

        Args:
            what: What was attempted, for the message.
            exc: Why it failed.

        Side effects:
            Emits a `log` error; past the limit, emits another and starts the stop in its own
            task (this runs inside whatever call failed, so it must not wait for the stop).
        """
        log.exception("%s failed", what, exc_info=exc)
        self._run().store_failures += 1
        await self._emit(Log(level="error", message=f"{what} failed: {exc}"))
        limit = self._failure_limit()
        if limit <= 0 or self._run().store_failures < limit or self._run().stopping:
            return
        self._run().stopping = True
        resume = (
            f"calu run --resume {self._run().session_id}"
            if self._run().session_id
            else "calu sessions"
        )
        await self._emit(
            Log(
                level="error",
                message=(
                    f"{self._run().store_failures} database writes failed in a row, so "
                    f"nobody can watch or unblock this session: it stops. Take it up again with "
                    f"`{resume}` once the database answers."
                ),
            )
        )
        self._stop_session()

    def succeeded(self) -> None:
        """Note that a database write succeeded: the count of failures in a row starts again."""
        self._run().store_failures = 0

    # ------------------------------------------------------------------ steps

    async def add_step(self, step: Step) -> int | None:
        """Record a tool call in the database before it is checked.

        The row holds the project's HEAD commit, which `git_head` reads. When the row is stored,
        the step's start time is added to `step_times`, and, if the step has a `tool_use_id`,
        the call's `PerCall` gets the row id and the step's sequence number. When the row cannot be
        stored, the failure is reported and counted (`failed`), and none of this happens: the
        step is still checked, but it has no history and does not appear in `step_times`.

        Args:
            step: The tool call.

        Returns:
            The id of the `steps` row, or None if it could not be stored.
        """
        row = StoredStep(
            seq=next(self._run().step_seq),
            tool_name=step.tool_name,
            tool_input=step.tool_input,
            turn=self._turn_number(),
            agent_id=step.agent_id,
            tool_use_id=step.tool_use_id,
            git_commit=await self._git_head(),
        )
        try:
            step_id = await self._store.add_step(row)
        except Exception as exc:
            await self.failed("recording a step in the database", exc)
            return None
        self._run().store_failures = 0
        self._run().times.append(
            StepTime(
                seq=row.seq,
                tool_name=step.tool_name,
                started_at=datetime.now(UTC),
                agent_id=step.agent_id,
            )
        )
        if step.tool_use_id:
            call = self._run().call(step.tool_use_id)
            call.time_seq = row.seq
            call.step_id = step_id
        return step_id

    def step_row(self, step: Step) -> int | None:
        """Return the id of the `steps` row of a tool call.

        Args:
            step: The tool call.

        Returns:
            The id, or None if the row could not be stored, the call has ended, or the step
            has no `tool_use_id`.
        """
        return self._run().peek(step.tool_use_id or "").step_id

    # ------------------------------------------------------------------ checker runs

    def version(self, checker: str) -> int:
        """Return the stored version of a checker definition.

        Args:
            checker: Checker type name.

        Returns:
            The version from the database, or 0 if the database has no definition under that
            name.
        """
        definition = self._checker_types().get(checker)
        return definition.version if definition else 0

    def checker_run(self, checker: Checker, route: str, outcome: CheckOutcome) -> CheckerRun:
        """Build the `checker_runs` row of one step check.

        The row is keyed by the **checker's own name**, not by its route. A route may carry
        several checkers (agent/records/PLAN.md D81). Rows keyed by the route would merge them,
        and `calu checker stats` and `calu checker misses` could not tell them apart.

        Args:
            checker: The checker that ran; its name goes into the row, and its version too. The
                version is 0 when the database has no definition under that name, so the row
                then does not say which definition ran.
            route: Its route value. It is not used and does not go into the row.
            outcome: What the call returned and cost.

        Returns:
            The row. It holds the checker's own decision, also where the settings `levels`
            changed it, and its levels at the end of the reason (`calu.levels.line`).
        """
        return CheckerRun(
            checker_name=checker.name,
            checker_version=self.version(checker.name),
            model=model_name(checker.model),
            decision=outcome.decision.decision.value.lower(),
            reason=f"{outcome.decision.reason} {levels.line(outcome.decision)}".strip(),
            input_tokens=outcome.input_tokens,
            output_tokens=outcome.output_tokens,
            cache_read_tokens=outcome.cache_read_tokens,
            duration_ms=outcome.duration_ms,
        )

    async def add_checker_run(
        self, what: str, step_id: int, checker: Checker, route: str, outcome: CheckOutcome
    ) -> None:
        """Record one checker call of a step in `checker_runs`; never raises.

        Side effects: one store write through `attempt`, so a failure is reported and counted.

        Args:
            what: What is attempted, for the message of a failure (e.g. "recording a checker
                run").
            step_id: The `steps` row the run belongs to.
            checker: The checker that ran.
            route: Its route value. It is not used (see `checker_run`).
            outcome: What the call returned and cost.
        """
        await self.attempt(
            what, self._store.add_checker_run(step_id, self.checker_run(checker, route, outcome))
        )

    # ------------------------------------------------------------------ step times

    def step_times(self) -> Sequence[StepTime]:
        """Return when the recent steps of this session ran, oldest first.

        See agent/records/PLAN.md D32.

        The checkers get this as a tool (`calu.checkers.tools.step_times`) and use it to
        attribute a file's change time to a step. Only the last `STEP_TIMES_KEPT` steps are
        kept, because the list exists for attributing recent changes, not as a history: the
        database holds the history.

        Returns:
            The steps, oldest first; empty before the first tool call.
        """
        return tuple(self._run().times)

    def finish_time(self, tool_use_id: str) -> None:
        """Note that a tool call ended, so its time window is closed.

        Side effects: closes the step's window in `step_times` and drops the call's record once
        nothing is left in it.

        Args:
            tool_use_id: Claude's id of the call; an unknown id is ignored (its step may have
                fallen out of the kept window).
        """
        call = self._run().peek(tool_use_id)
        seq, call.time_seq = call.time_seq, None
        self._run().release(tool_use_id)
        if seq is None:
            return
        for index, step in enumerate(self._run().times):
            if step.seq == seq:
                self._run().times[index] = replace(step, finished_at=datetime.now(UTC))
                return

    def summarize_time(self, seq: int, summary: str) -> None:
        """Attach the checker's summary to a recorded step time, for `step_times`.

        Args:
            seq: Sequence number of the step.
            summary: What the checker said the step does.
        """
        if not summary:
            return
        for index, step in enumerate(self._run().times):
            if step.seq == seq:
                self._run().times[index] = replace(step, summary=summary)
                return


def model_name(model: object) -> str:
    """Return a printable name of a checker model.

    Args:
        model: A Pydantic AI model string or `Model` instance.

    Returns:
        The string itself, or the instance's `model_name` if it has one, else its text form.
    """
    return model if isinstance(model, str) else str(getattr(model, "model_name", model))
