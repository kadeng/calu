"""Tests for `calu.change_queue`: when reviews of changed files run. No model, no files."""

import anyio
import pytest

from calu.change_queue import ChangeQueue

pytestmark = pytest.mark.anyio


async def test_a_note_makes_one_review_and_the_queue_is_empty_afterwards():
    """`note` says that `work` has to be started; `work` runs the review once."""
    runs: list[float] = []

    async def review() -> None:
        """Record the call."""
        runs.append(anyio.current_time())

    queue = ChangeQueue(review, settle_s=0)
    assert not queue.busy
    assert queue.note() is True and queue.busy
    await queue.work()
    assert len(runs) == 1 and not queue.busy
    await queue.empty()


async def test_a_burst_of_notes_is_reviewed_once_after_it_settled():
    """Three writes within the settling time: the review starts once, `settle_s` after the
    last of them."""
    runs: list[float] = []

    async def review() -> None:
        """Record when the review ran."""
        runs.append(anyio.current_time())

    queue = ChangeQueue(review, settle_s=0.1)
    last = 0.0
    async with anyio.create_task_group() as tg:
        assert queue.note() is True
        tg.start_soon(queue.work)
        await anyio.sleep(0.05)
        assert queue.note() is False, "a work runs, none is to be started"
        await anyio.sleep(0.05)
        queue.note()
        last = anyio.current_time()
    assert len(runs) == 1 and runs[0] - last >= 0.09


async def test_a_note_during_a_review_makes_a_second_review():
    """A write that lands while the review runs is not lost: the same `work` reviews again."""
    runs: list[int] = []
    started = anyio.Event()
    go_on = anyio.Event()

    async def review() -> None:
        """Hold the first review until the test lets it go on."""
        runs.append(len(runs) + 1)
        if len(runs) == 1:
            started.set()
            await go_on.wait()

    queue = ChangeQueue(review, settle_s=0)
    async with anyio.create_task_group() as tg:
        queue.note()
        tg.start_soon(queue.work)
        await started.wait()
        assert queue.note() is False
        go_on.set()
        await queue.empty()
    assert runs == [1, 2] and not queue.busy


async def test_a_second_work_returns_at_once_while_one_runs():
    """Only one `work` runs at a time: a second call made while the first one's review runs
    returns without running a review of its own."""
    runs: list[int] = []
    started = anyio.Event()
    go_on = anyio.Event()

    async def review() -> None:
        """Hold the review until the test lets it go on."""
        runs.append(1)
        started.set()
        await go_on.wait()

    queue = ChangeQueue(review, settle_s=0)
    async with anyio.create_task_group() as tg:
        queue.note()
        tg.start_soon(queue.work)
        await started.wait()
        with anyio.fail_after(1):
            await queue.work()
        assert runs == [1] and queue.busy
        go_on.set()
    assert runs == [1] and not queue.busy


async def test_a_drop_ends_a_work_that_waits_for_the_due_time_without_a_review():
    """`drop` while `work` waits out the settling time: `work` returns at once, no review
    runs, and the queue is not busy."""
    runs: list[int] = []

    async def review() -> None:
        """Record the call."""
        runs.append(1)

    queue = ChangeQueue(review, settle_s=30)
    async with anyio.create_task_group() as tg:
        queue.note()
        tg.start_soon(queue.work)
        await anyio.sleep(0.05)
        queue.drop()
        with anyio.fail_after(1):
            await queue.empty()
    assert runs == [] and not queue.busy


async def test_a_failed_review_leaves_nothing_due_and_a_dropped_note_neither():
    """A review that raises ends `work` with that error, and the queue is idle and empty
    afterwards. `drop` takes back a note for which no `work` was started."""

    async def review() -> None:
        """Fail."""
        raise RuntimeError("no model")

    queue = ChangeQueue(review, settle_s=0)
    queue.note()
    with pytest.raises(RuntimeError):
        await queue.work()
    assert not queue.busy
    await queue.empty()
    queue.note()
    queue.drop()
    assert not queue.busy
