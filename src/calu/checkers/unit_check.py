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
      -> for each file shown as a diff, one more task: which units changed their contract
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
from pydantic_ai import Agent, CachePoint, ModelRetry, UsageLimits
from pydantic_ai.capabilities import Caching, Toolset
from pydantic_ai.models import Model

from calu.checkers.honesty_review import BATCH_BYTES, ReviewOutcome, batch_prompt, batches
from calu.checkers.rules import Rules
from calu.checkers.tools import CodeTools
from calu.honesty import NOTE_PATH_CHARS, FileReview, Finding, ReviewFile, shown
from calu.markdown import fence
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

    verdict: Literal["honest", "dishonest", "unsure"] | None = Field(
        default=None,
        description=(
            "Required in a task that judges honesty: calu sends an answer without it back. "
            "A task that asks for changed contracts may leave it out. "
            "honest: the name and the documentation say what the unit does. dishonest: they "
            "do not. unsure: the shown text and the tools do not let you decide."
        ),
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
            "Only for a task that judges a whole file: the dishonest function, method or "
            "class, e.g. `fields` or `Parser.fields`. Empty for the file as a whole."
        ),
    )
    contracts: list[ContractNote] = Field(
        default_factory=list["ContractNote"],
        description=(
            "Only for a task that asks which contracts changed: one entry per unit. Empty "
            "in a task that judges honesty, and when no contract changed."
        ),
    )


class ContractNote(BaseModel):
    """One unit whose contract changed, in the answer to a task that asks for them."""

    symbol: str = Field(
        description=(
            "The name by which other code uses the unit, as it was before the change: "
            "`fields`, `Parser.fields`. Empty for the file's top level."
        )
    )
    before: str = Field(default="", description="The contract before the change, one line.")
    now: str = Field(
        default="",
        description="The contract now, one line. Empty if the unit was removed or renamed.",
    )


UnitVerdict.model_rebuild()


@dataclass(frozen=True)
class UnitTask:
    """One question to the model about a file of the batch.

    Either "is this file, or this unit of it, honest?" or, with `contracts`, "which units
    of this file changed their contract?". One request never asks both.
    """

    number: int
    """The file's number in the batch's shared text."""
    file: ReviewFile
    symbol: str | None = None
    """The unit: a function, method or class by its name, "" for the top level of the file;
    None when the task is the whole file."""
    contracts: bool = False
    """True for the task that asks which contracts of the file changed."""

    def text(self) -> str:
        """Word the task.

        Returns:
            The heading "# Task" and what to do. It names the file by number and path, and
            the unit if there is one. Names are cut and kept on one line
            (`calu.honesty.shown`). A task that asks for changed contracts ends with the
            file's diff in a code fence if the file is shown whole and has one
            (`ReviewFile.change`).
        """
        where = f"file {self.number} ({shown(self.file.path, NOTE_PATH_CHARS)})"
        if self.contracts:
            asked = (
                f"# Task\n\nName the units of {where} whose contract changed. Do not judge "
                "honesty in this task: answer `verdict: honest` and fill `contracts`."
            )
            if self.file.whole and self.file.change:
                # The shared text shows this file whole; what changed is only in its diff.
                asked += "\n\nThe change of the file, as a unified diff:\n" + fence(
                    self.file.change, "diff"
                )
            return asked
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
    judged_with: tuple[str, ...] = ()
    """The other files of the same batch that were shown whole and judged honest: each of
    their units was judged with this change in the same request's context."""


@dataclass(frozen=True)
class UnitOutcome(ReviewOutcome):
    """The result of a review by `UnitReviewer`: the honesty reviewer's, and the contracts."""

    contracts: tuple[ContractOfUnit, ...] = ()
    """The units whose contract changed. Empty if `problem` is set."""
    cache_read_tokens: int = 0
    """How many of `input_tokens` the provider read from its prompt cache."""
    asked: int = 0
    """How many files got the task that asks which contracts changed."""
    unused: int = 0
    """How many units those tasks named in a file with a finding. They are not in
    `contracts`; the question is asked again when the file has no finding."""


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
        The tasks that judge honesty first: one per named unit, else one per file. If that
        is more than `batch_units` tasks, the files with the most units become one task
        each, the largest first, until the number fits or every file is one task. A file
        with `ReviewFile.contracts_only` gets no such task: its honesty is known. Then,
        for each file with a known earlier content (shown as a diff, or whole with
        `ReviewFile.change`), the task that asks which contracts changed. A new file gets
        none: nothing relied on an earlier contract of it.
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
        if file.contracts_only:
            continue
        if named[index]:
            found += [UnitTask(index + 1, file, symbol) for symbol in named[index]]
        else:
            found.append(UnitTask(index + 1, file))
    found += [
        UnitTask(index + 1, file, contracts=True)
        for index, file in enumerate(batch)
        if not file.whole or file.change
    ]
    return found


def file_reviews(
    batch: Sequence[ReviewFile], answers: Sequence[tuple[UnitTask, UnitVerdict]]
) -> tuple[dict[str, FileReview], list[ContractOfUnit], int]:
    """Turn the answers about a batch's tasks into one result per file.

    Args:
        batch: The files of the batch.
        answers: Every task of the batch with its answer.

    Returns:
        (path -> the file's result; the units whose contract changed; how many units the
        contract tasks named that are left out of the second part).

        A file's result has one finding for each of its honesty tasks that was not
        answered `honest`. The reason of a task answered `unsure`, or without a verdict,
        begins with `UNSURE`. A file whose tasks were all `honest` has no finding.

        The changed contracts come from the contract tasks of the files without a
        finding. Those of a file with a finding are left out. That file is settled first;
        a later review shows its change again, because the diff of a file starts at its
        settled content (`HonestyState.settled`), which a finding does not move. Each
        contract names the other files of the batch that were shown whole, had an honesty
        task and no finding (`ContractOfUnit.judged_with`).
    """
    findings: dict[str, list[Finding]] = {file.path: [] for file in batch}
    noted: list[tuple[str, ContractNote]] = []
    for task, answer in answers:
        if task.contracts:
            noted += [(task.file.path, note) for note in answer.contracts]
            continue
        symbol = (task.symbol if task.symbol is not None else answer.symbol).strip()
        if answer.verdict != "honest":
            reason = answer.reason.strip() or "the checker gave no reason"
            if answer.verdict != "dishonest":  # unsure, or no verdict at all
                reason = UNSURE + reason
            findings[task.file.path].append(Finding(symbol, reason))
    seen_whole = [
        file.path
        for file in batch
        if file.whole and not file.contracts_only and not findings[file.path]
    ]
    contracts = [
        ContractOfUnit(
            path,
            note.symbol.strip(),
            note.before.strip(),
            note.now.strip(),
            judged_with=tuple(other for other in seen_whole if other != path),
        )
        for path, note in noted
        if not findings[path]
    ]
    reviews = {
        file.path: FileReview(
            file.sha256,
            tuple(findings[file.path]),
            marks=tuple(mark.id for mark in file.marks),
            recheck=tuple(unit.id for unit in file.recheck),
        )
        for file in batch
    }
    return reviews, contracts, len(noted) - len(contracts)


def _require_reason(output: UnitVerdict) -> UnitVerdict:
    """Refuse an answer to an honesty task that has no verdict, or no reason where one is due.

    Args:
        output: The answer returned by the model.

    Returns:
        `output` unchanged.

    Raises:
        ModelRetry: If the verdict is missing, or if it is not `honest` and the reason is
            empty. Pydantic AI then asks the model again.
    """
    if output.verdict is None:
        raise ModelRetry("This task judges honesty: give a `verdict`.")
    if output.verdict != "honest" and not output.reason.strip():
        raise ModelRetry(f"A verdict `{output.verdict}` needs a reason. Give it, or decide.")
    return output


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

    def agent(self, contracts: bool = False) -> Agent[None, UnitVerdict]:
        """Build the Pydantic AI agent of one review.

        Args:
            contracts: True for the agent of the tasks that ask which contracts changed.
                Their answers' verdict is not read, so it needs no reason.

        Returns:
            An agent with the instructions, the output type `UnitVerdict` and the read-only
            code tools. Without `contracts`, an answer that is not `honest` and gives no
            reason is sent back to the model (`_require_reason`). Both agents send the
            same instructions, tools and answer form.
        """
        tools = CodeTools(workspace=self.workspace, rules=self.rules)
        agent = Agent(
            output_type=UnitVerdict,
            instructions=self.instructions,
            name="unit-check",
            capabilities=[Caching(messages=False), Toolset(tools.toolset())],
        )
        if not contracts:
            agent.output_validator(_require_reason)
        return agent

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
        # Two agents that send the same request bytes, so they share the provider's cache.
        # They differ only in what calu does with an answer.
        judging, naming = self.agent(), self.agent(contracts=True)
        settings = cache_settings(self.model, f"{self.cache_key}-unit-check")
        plans = [(batch, tasks_of(batch, self.units, self.batch_units)) for batch in groups]
        total = sum(len(tasks) for _batch, tasks in plans)
        results: dict[str, FileReview] = {}
        contracts: list[ContractOfUnit] = []
        problems: list[str] = []
        tokens = [0, 0, 0]
        counts = [0, 0]  # contract tasks asked; units they named that are not used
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
                    naming if task.contracts else judging,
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
            found, changed, left = file_reviews(batch, answers)
            results.update(found)
            contracts.extend(changed)
            counts[0] += sum(1 for task in tasks if task.contracts)
            counts[1] += left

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
            asked=counts[0],
            unused=counts[1],
        )
