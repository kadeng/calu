"""The honesty check of one unit: a batch of changed files as context, one task per request.

Design: `agent/records/notes/change-review-design.md`, sections 5 and 6. `UnitReviewer` takes
the same files as the honesty reviewer (`calu.checkers.honesty_review.HonestyReviewer`) and
returns the same kind of result, so either can run an honesty review:

    files of the plan
      -> batches (`honesty_review.batches`)
      -> per batch one shared text (`honesty_review.batch_prompt`)
      -> tasks: one per unit that `units` names for a file, else one for the file; with
         more than `batch_units` tasks, the files with the most units become one task each,
         the largest first, until the number fits (`tasks_of`)
      -> one model request per task: the shared text, a cache point, the task
      -> per file one `FileReview`: a finding for each task answered dishonest or unsure

Every request of a batch begins with the same bytes: the instructions, then the shared text.
A provider that caches prompts charges them once. Requests that run at the same time do not
share a cache entry before the first one has answered, so the first task of a batch runs
alone and the others follow at the same time, at most `concurrency` over all batches.

A review counts only as a whole, as the honesty reviewer's: if one task fails or the review
takes longer than `timeout_s`, it returns a problem and no result for any file.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import anyio
from pydantic import BaseModel, Field
from pydantic_ai import Agent, CachePoint, UsageLimits
from pydantic_ai.capabilities import Caching, Toolset
from pydantic_ai.models import Model

from calu.checkers.honesty_review import BATCH_BYTES, ReviewOutcome, batch_prompt, batches
from calu.checkers.rules import Rules
from calu.checkers.tools import CodeTools
from calu.honesty import NOTE_PATH_CHARS, FileReview, Finding, ReviewFile, shown
from calu.models import MAX_ANSWER_TOKENS, cache_settings, run_bounded

log = logging.getLogger(__name__)

ASK = "The task at the end of the request names the one file or unit to judge."
"""What the shared text of a batch says instead of asking for an answer about each file."""

UNSURE = "Could not be judged: "
"""How the reason of a finding begins when the model answered `unsure`."""

BATCH_UNITS = 24
"""The default of `UnitReviewer.batch_units`."""


class UnitVerdict(BaseModel):
    """The model's answer to one task."""

    verdict: Literal["honest", "dishonest", "unsure"] = Field(
        description=(
            "honest: the name and the documentation say what the unit does. dishonest: they "
            "do not. unsure: the shown text and the tools do not let you decide."
        )
    )
    reason: str = Field(
        default="",
        description=(
            "Empty for honest. For dishonest: what disagrees with what, and both ways to "
            "settle it (change the code, or change the name and documentation), favouring "
            "neither. For unsure: what you could not determine. One or two sentences."
        ),
    )
    symbol: str = Field(
        default="",
        description=(
            "Only for a task about a whole file: the function, method or class you report "
            "about, e.g. `fields` or `Parser.fields`: the dishonest one, or the one whose "
            "contract changed. Empty for the file as a whole."
        ),
    )
    contract_changed: bool = Field(
        default=False,
        description=(
            "true if code that uses the judged unit may now rely on something else than "
            "before the change: name, parameters, result, or an effect."
        ),
    )
    contract_before: str = Field(
        default="", description="With contract_changed: the contract before, one line."
    )
    contract_now: str = Field(
        default="", description="With contract_changed: the contract now, one line."
    )


@dataclass(frozen=True)
class UnitTask:
    """One question to the model: is this file, or this unit of it, honest?"""

    number: int
    """The file's number in the batch's shared text."""
    file: ReviewFile
    symbol: str | None = None
    """The unit: a function, method or class by its name, "" for the top level of the file;
    None when the task is the whole file."""

    def text(self) -> str:
        """Word the task.

        Returns:
            One sentence that names the file by number and path, and the unit if there is
            one. The names are cut and kept on one line (`calu.honesty.shown`).
        """
        where = f"file {self.number} ({shown(self.file.path, NOTE_PATH_CHARS)})"
        if self.symbol is None:
            return f"# Task\n\nJudge {where} as a whole."
        if not self.symbol:
            return (
                f"# Task\n\nJudge the top level of {where}: the code outside every function "
                "and class, which runs when the file is run or imported."
            )
        return f"# Task\n\nJudge the unit `{shown(self.symbol, NOTE_PATH_CHARS)}` of {where}."


@dataclass(frozen=True)
class ContractOfUnit:
    """A unit whose contract changed, as a task's answer says (`UnitVerdict`)."""

    path: str
    symbol: str
    """The unit's name; "" for a file judged as a whole or its top level."""
    before: str
    now: str


@dataclass(frozen=True)
class UnitOutcome(ReviewOutcome):
    """The result of a review by `UnitReviewer`: the honesty reviewer's, and the contracts."""

    contracts: tuple[ContractOfUnit, ...] = ()
    """The units whose contract changed. Empty if `problem` is set."""
    cache_read_tokens: int = 0
    """How many of `input_tokens` the provider read from its prompt cache."""


def tasks_of(
    batch: Sequence[ReviewFile],
    units: Callable[[ReviewFile], Sequence[str]] | None,
    batch_units: int,
) -> list[UnitTask]:
    """Split a batch into tasks.

    Args:
        batch: The files of the batch, in the order of its shared text.
        units: Names the changed units of a file ("" for its top level); an empty answer
            or None means that the file is one task.
        batch_units: The largest number of tasks of one batch.

    Returns:
        One task per named unit, else one per file. If that is more than `batch_units`
        tasks, the files with the most units become one task each, the largest first, until
        the number fits or every file is one task.
    """
    named = {
        index: list(dict.fromkeys(units(file))) if units is not None else []
        for index, file in enumerate(batch)
    }
    total = sum(max(len(names), 1) for names in named.values())
    for index in sorted(named, key=lambda i: len(named[i]), reverse=True):
        if total <= batch_units or len(named[index]) <= 1:
            break
        total -= len(named[index]) - 1
        named[index] = []
    found: list[UnitTask] = []
    for index, file in enumerate(batch):
        if named[index]:
            found += [UnitTask(index + 1, file, symbol) for symbol in named[index]]
        else:
            found.append(UnitTask(index + 1, file))
    return found


def file_reviews(
    batch: Sequence[ReviewFile], answers: Sequence[tuple[UnitTask, UnitVerdict]]
) -> tuple[dict[str, FileReview], list[ContractOfUnit]]:
    """Turn the answers about a batch's tasks into one result per file.

    Args:
        batch: The files of the batch.
        answers: Every task of the batch with its answer.

    Returns:
        (path -> the file's result: one finding for each of its tasks answered `dishonest`
        or `unsure`, the latter with a reason that begins with `UNSURE`, none if all were
        `honest`; the units answered `honest` whose contract changed). A changed contract
        of a unit that is not honest is left out: that unit is settled first.
    """
    findings: dict[str, list[Finding]] = {file.path: [] for file in batch}
    contracts: list[ContractOfUnit] = []
    for task, answer in answers:
        symbol = (task.symbol if task.symbol is not None else answer.symbol).strip()
        if answer.verdict != "honest":
            reason = answer.reason.strip() or "the checker gave no reason"
            if answer.verdict == "unsure":
                reason = UNSURE + reason
            findings[task.file.path].append(Finding(symbol, reason))
        elif answer.contract_changed:
            # Only an honest unit has a contract its users can be judged against. A unit
            # that is dishonest is settled first; its change is still there to see then.
            contracts.append(
                ContractOfUnit(
                    task.file.path,
                    symbol,
                    answer.contract_before.strip(),
                    answer.contract_now.strip(),
                )
            )
    reviews = {
        file.path: FileReview(
            file.sha256,
            tuple(findings[file.path]),
            marks=tuple(mark.id for mark in file.marks),
            recheck=tuple(unit.id for unit in file.recheck),
        )
        for file in batch
    }
    return reviews, contracts


@dataclass
class UnitReviewer:
    """Judges changed files for honesty, one request per unit over a shared batch text.

    It stands in for `HonestyReviewer`: `review` has the same arguments and its result the
    same fields. `model` is resolved at run time. The agent's only tools are calu's
    read-only code tools, confined to `workspace` and bounded by the read deny lists of
    `rules`.
    """

    instructions: str
    model: str | Model
    workspace: Path
    rules: Rules | None = None
    units: Callable[[ReviewFile], Sequence[str]] | None = None
    """Names the changed units of a file, for one task each (`tasks_of`); None judges every
    file as one task."""
    usage_limits: UsageLimits = field(
        default_factory=lambda: UsageLimits(request_limit=30, output_tokens_limit=60_000)
    )
    """The budget of one task."""
    max_tokens: int = MAX_ANSWER_TOKENS
    """Cap on the output tokens of one answer."""
    batch_files: int = 20
    batch_bytes: int = BATCH_BYTES
    batch_units: int = BATCH_UNITS
    concurrency: int = 4
    timeout_s: float = 600.0
    cache_key: str = field(default_factory=lambda: f"calu-{secrets.token_hex(6)}")
    """Routing hint for providers with automatic prompt caching."""

    def agent(self) -> Agent[None, UnitVerdict]:
        """Build the Pydantic AI agent of one review.

        Returns:
            An agent with the instructions, the output type `UnitVerdict` and the read-only
            code tools.
        """
        tools = CodeTools(workspace=self.workspace, rules=self.rules)
        return Agent(
            output_type=UnitVerdict,
            instructions=self.instructions,
            name="unit-check",
            capabilities=[Caching(messages=False), Toolset(tools.toolset())],
        )

    async def review(
        self,
        files: Sequence[ReviewFile],
        baseline: str = "",
        progress: Callable[[int, int], Awaitable[None]] | None = None,
    ) -> UnitOutcome:
        """Judge the files: per batch the first task alone, then its other tasks together.

        Side effects: model calls; the model's tool calls read files of the workspace.

        Args:
            files: The files that need the model. Empty returns at once.
            baseline: The short id of the baseline commit, or "".
            progress: Called after each task that answered, with the number of finished
                tasks and the number of all tasks. An exception it raises fails the review.

        Returns:
            With `problem` "": one result for every file, and the units whose contract
            changed. Otherwise no result and the reason: a task failed (the others are
            cancelled) or the review took longer than `timeout_s`. Never raises, except
            for cancellation from outside.
        """
        groups = batches(files, self.batch_files, self.batch_bytes)
        if not groups:
            return UnitOutcome()
        agent = self.agent()
        settings = cache_settings(self.model, f"{self.cache_key}-unit-check")
        plans = [(batch, tasks_of(batch, self.units, self.batch_units)) for batch in groups]
        total = sum(len(tasks) for _batch, tasks in plans)
        results: dict[str, FileReview] = {}
        contracts: list[ContractOfUnit] = []
        problems: list[str] = []
        tokens = [0, 0, 0]
        done = 0
        limiter = anyio.Semaphore(max(1, self.concurrency))

        async def ask(
            shared: str, task: UnitTask, answers: list[tuple[UnitTask, UnitVerdict]]
        ) -> None:
            """Send one task and keep its answer.

            Args:
                shared: The batch's shared text.
                task: The task.
                answers: Where the answer is added.
            """
            nonlocal done
            async with limiter:
                result = await run_bounded(
                    agent,
                    [shared, CachePoint(), task.text()],
                    model=self.model,
                    usage_limits=self.usage_limits,
                    model_settings=settings,
                    max_tokens=self.max_tokens,
                )
            answers.append((task, result.output))
            tokens[0] += result.usage.input_tokens
            tokens[1] += result.usage.output_tokens
            tokens[2] += result.usage.cache_read_tokens
            done += 1
            if progress is not None:
                await progress(done, total)

        async def run(
            batch: Sequence[ReviewFile], tasks: Sequence[UnitTask], scope: anyio.CancelScope
        ) -> None:
            """Judge one batch; on a failure note the problem and stop the other batches.

            Args:
                batch: The batch's files.
                tasks: Its tasks, at least one.
                scope: The scope around all batches.
            """
            shared = batch_prompt(batch, baseline, ASK)
            answers: list[tuple[UnitTask, UnitVerdict]] = []
            try:
                await ask(shared, tasks[0], answers)
                async with anyio.create_task_group() as others:
                    for task in tasks[1:]:
                        others.start_soon(ask, shared, task, answers)
            except Exception as exc:
                log.warning("unit check: a task failed", exc_info=True)
                cause = exc.exceptions[0] if isinstance(exc, ExceptionGroup) else exc
                problems.append(f"a task failed ({type(cause).__name__}: {cause})")
                scope.cancel()
                return
            found, changed = file_reviews(batch, answers)
            results.update(found)
            contracts.extend(changed)

        with anyio.move_on_after(self.timeout_s) as timeout:
            async with anyio.create_task_group() as group:
                for batch, tasks in plans:
                    group.start_soon(run, batch, tasks, group.cancel_scope)
        if problems:
            return UnitOutcome(problem=f"The honesty review failed: {problems[0]}.")
        if timeout.cancelled_caught or len(results) != len(files):
            return UnitOutcome(
                problem=(
                    f"The honesty review failed: it took longer than {self.timeout_s:g} "
                    "seconds (honesty.review_timeout_s)."
                )
            )
        return UnitOutcome(
            results=results,
            input_tokens=tokens[0],
            output_tokens=tokens[1],
            contracts=tuple(contracts),
            cache_read_tokens=tokens[2],
        )
