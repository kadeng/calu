"""Tests for `calu.change_queue`: when reviews of changed files run, and over which scope.

No model, no files."""

import anyio
import pytest

from calu.change_queue import ChangeQueue

pytestmark = pytest.mark.anyio


async def test_a_note_makes_one_review_and_the_queue_is_empty_afterwards():
    """`note` says that `work` has to be started; `work` runs the review once."""
    runs: list[float] = []

    async def review(scope: frozenset[str]) -> None:
        """Record the call."""
        runs.append(anyio.current_time())

    queue = ChangeQueue[str](review, settle_s=0)
    assert not queue.busy
    assert queue.note({"a"}) is True and queue.busy
    await queue.work()
    assert len(runs) == 1 and not queue.busy
    await queue.empty()


async def test_a_burst_of_notes_is_reviewed_once_after_it_settled():
    """Three writes within the settling time: the review starts once, `settle_s` after the
    last of them."""
    runs: list[float] = []

    async def review(scope: frozenset[str]) -> None:
        """Record when the review ran."""
        runs.append(anyio.current_time())

    queue = ChangeQueue[str](review, settle_s=0.1)
    last = 0.0
    async with anyio.create_task_group() as tg:
        assert queue.note({"a"}) is True
        tg.start_soon(queue.work)
        await anyio.sleep(0.05)
        assert queue.note({"a"}) is False, "a work runs, none is to be started"
        await anyio.sleep(0.05)
        queue.note({"a"})
        last = anyio.current_time()
    assert len(runs) == 1 and runs[0] - last >= 0.09


async def test_a_note_during_a_review_makes_a_second_review():
    """A write that lands while the review runs is not lost: the same `work` reviews again."""
    runs: list[int] = []
    started = anyio.Event()
    go_on = anyio.Event()

    async def review(scope: frozenset[str]) -> None:
        """Hold the first review until the test lets it go on."""
        runs.append(len(runs) + 1)
        if len(runs) == 1:
            started.set()
            await go_on.wait()

    queue = ChangeQueue[str](review, settle_s=0)
    async with anyio.create_task_group() as tg:
        queue.note({"a"})
        tg.start_soon(queue.work)
        await started.wait()
        assert queue.note({"a"}) is False
        go_on.set()
        await queue.empty()
    assert runs == [1, 2] and not queue.busy


async def test_a_second_work_returns_at_once_while_one_runs():
    """Only one `work` runs at a time: a second call made while the first one's review runs
    returns without running a review of its own."""
    runs: list[int] = []
    started = anyio.Event()
    go_on = anyio.Event()

    async def review(scope: frozenset[str]) -> None:
        """Hold the review until the test lets it go on."""
        runs.append(1)
        started.set()
        await go_on.wait()

    queue = ChangeQueue[str](review, settle_s=0)
    async with anyio.create_task_group() as tg:
        queue.note({"a"})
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

    async def review(scope: frozenset[str]) -> None:
        """Record the call."""
        runs.append(1)

    queue = ChangeQueue[str](review, settle_s=30)
    async with anyio.create_task_group() as tg:
        queue.note({"a"})
        tg.start_soon(queue.work)
        await anyio.sleep(0.05)
        queue.drop()
        with anyio.fail_after(1):
            await queue.empty()
    assert runs == [] and not queue.busy


async def test_a_failed_review_leaves_nothing_due_and_a_dropped_note_neither():
    """A review that raises ends `work` with that error, and the queue is idle and empty
    afterwards. `drop` takes back a note for which no `work` was started."""

    async def review(scope: frozenset[str]) -> None:
        """Fail."""
        raise RuntimeError("no model")

    queue = ChangeQueue[str](review, settle_s=0)
    queue.note({"a"})
    with pytest.raises(RuntimeError):
        await queue.work()
    assert not queue.busy
    await queue.empty()
    queue.note({"a"})
    queue.drop()
    assert not queue.busy


async def test_each_review_gets_the_scopes_noted_before_it_began():
    """Notes in two places before a review are one review of both. A note in a third place
    during that review makes a second review of that place alone."""
    scopes: list[frozenset[str]] = []
    started = anyio.Event()
    go_on = anyio.Event()

    async def review(scope: frozenset[str]) -> None:
        """Record the scope; hold the first review until the test lets it go on."""
        scopes.append(scope)
        if len(scopes) == 1:
            started.set()
            await go_on.wait()

    queue = ChangeQueue[str](review, settle_s=0)
    async with anyio.create_task_group() as tg:
        queue.note({"main"})
        queue.note({"wt-b"})
        tg.start_soon(queue.work)
        await started.wait()
        queue.note({"wt-c"})
        go_on.set()
        await queue.empty()
    assert scopes == [frozenset({"main", "wt-b"}), frozenset({"wt-c"})]


async def test_an_empty_scope_makes_no_review_due():
    """A call that wrote nothing notes an empty scope: no review is due, none is started."""

    async def review(scope: frozenset[str]) -> None:
        """Fail: no review is expected."""
        raise AssertionError(scope)

    queue = ChangeQueue[str](review, settle_s=0)
    assert queue.note(()) is False
    assert not queue.busy
    await queue.work()


async def test_a_due_review_waits_while_another_write_is_on_its_way():
    """The caller says that a write to the noted scope is coming. The review waits past its
    due time, and for the scope it was asked about. When the write is there and noted, the
    review runs once, a settling time after that note."""
    runs: list[float] = []
    asked: list[frozenset[str]] = []
    coming = [True]

    async def review(scope: frozenset[str]) -> None:
        """Record when the review ran."""
        runs.append(anyio.current_time())

    def more_coming(scope: frozenset[str]) -> bool:
        """Answer as the test set it, and record the scope asked about.

        Args:
            scope: The scope a review is due for.

        Returns:
            Whether a write is on its way.
        """
        asked.append(scope)
        return coming[0]

    queue = ChangeQueue[str](review, settle_s=0.05, more_coming=more_coming)
    noted = 0.0
    async with anyio.create_task_group() as tg:
        queue.note({"a"})
        tg.start_soon(queue.work)
        await anyio.sleep(0.3)
        assert runs == [], "the review began while a write was on its way"
        queue.note({"a"})
        noted = anyio.current_time()
        coming[0] = False
    assert len(runs) == 1 and runs[0] - noted >= 0.04
    assert set(asked) == {frozenset({"a"})}


async def test_a_write_that_never_comes_delays_a_review_and_does_not_stop_it():
    """The caller keeps saying that a write is coming. After `max_hold_s` past the due time
    the review runs all the same."""
    runs: list[float] = []

    async def review(scope: frozenset[str]) -> None:
        """Record when the review ran."""
        runs.append(anyio.current_time())

    queue = ChangeQueue[str](review, settle_s=0, more_coming=lambda scope: True, max_hold_s=0.25)
    began = anyio.current_time()
    queue.note({"a"})
    await queue.work()
    assert len(runs) == 1 and 0.25 <= runs[0] - began < 1.0


async def test_a_hurried_review_starts_now_and_a_postponed_one_later():
    """`hurry` starts a due review without the rest of its wait, and says whether one was
    due. `postpone` gives a due review a new settling time. Neither makes a review due."""
    runs: list[float] = []

    async def review(scope: frozenset[str]) -> None:
        """Record when the review ran."""
        runs.append(anyio.current_time())

    queue = ChangeQueue[str](review, settle_s=30)
    assert queue.hurry() is False
    queue.postpone()
    assert not queue.busy
    began = anyio.current_time()
    async with anyio.create_task_group() as tg:
        queue.note({"a"})
        tg.start_soon(queue.work)
        await anyio.sleep(0.05)
        assert runs == []
        assert queue.hurry() is True
    assert len(runs) == 1 and runs[0] - began < 1.0

    queue = ChangeQueue[str](review, settle_s=0.2)
    runs.clear()
    postponed = 0.0
    async with anyio.create_task_group() as tg:
        queue.note({"a"})
        tg.start_soon(queue.work)
        await anyio.sleep(0.15)
        queue.postpone()
        postponed = anyio.current_time()
    assert len(runs) == 1 and runs[0] - postponed >= 0.19


async def test_a_hurried_review_still_waits_for_a_write_that_is_on_its_way():
    """A command's check hurries the review while an edit is still being written: the
    review waits for that write."""
    runs: list[float] = []
    coming = [True]

    async def review(scope: frozenset[str]) -> None:
        """Record when the review ran."""
        runs.append(anyio.current_time())

    queue = ChangeQueue[str](review, settle_s=30, more_coming=lambda scope: coming[0])
    async with anyio.create_task_group() as tg:
        queue.note({"a"})
        tg.start_soon(queue.work)
        await anyio.sleep(0.05)
        assert queue.hurry() is True
        await anyio.sleep(0.25)
        assert runs == [], "the review began while a write was on its way"
        coming[0] = False
    assert len(runs) == 1


async def test_hurrying_a_held_review_does_not_start_its_longest_hold_anew():
    """A review is held past its due time because a write stays on its way. Commands
    hurry it again and again. The hold still ends `max_hold_s` after the due time: a
    hurry moves a due time that lies ahead, and leaves one that has passed."""
    runs: list[float] = []

    async def review(scope: frozenset[str]) -> None:
        """Record when the review ran."""
        runs.append(anyio.current_time())

    queue = ChangeQueue[str](review, settle_s=0, more_coming=lambda scope: True, max_hold_s=0.3)
    began = anyio.current_time()
    async with anyio.create_task_group() as tg:
        queue.note({"a"})
        tg.start_soon(queue.work)
        for _ in range(12):
            await anyio.sleep(0.08)
            if runs:
                break
            queue.hurry()
    assert len(runs) == 1 and 0.3 <= runs[0] - began < 0.6
