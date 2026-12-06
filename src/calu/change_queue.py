"""When changed files are reviewed: some time after the last write, one review at a time.

Design: `agent/records/notes/change-review-design.md`, section 7. The queue holds no list of
files. Which files changed is computed by the review itself, from the working tree and the
verified contents the honesty state keeps, every time it runs. So nothing is lost when the
process ends: the next review finds the same files again. This module keeps three things:
whether a review is due, whether one runs, and its scope. The scope is the places that were
written to since the last review began (for calu, the roots of the checkouts).

    note(scope)  a write happened in `scope`: a review of the scopes noted so far is due
                 `settle_s` seconds from now
    work()       waits until the due time has passed, then runs the review with the scopes
                 noted before it began; runs it again if a write happened meanwhile;
                 returns when nothing is due
    drop()       nothing is due any more; a `work` that waits for the due time returns
    empty()      waits until `work` has returned

`work` is started by the caller as a background task whenever `note` says that none runs.
The module imports nothing from calu and calls no model.
"""

from collections.abc import Awaitable, Callable, Hashable, Iterable

import anyio


class ChangeQueue[S: Hashable]:
    """Schedules reviews of changed files after writes, each limited to where writes happened.

    All methods are for one event loop; none is thread-safe.
    """

    def __init__(self, review: Callable[[frozenset[S]], Awaitable[None]], settle_s: float) -> None:
        """Create a queue with nothing due.

        Args:
            review: Runs one review of everything that changed in the given scopes. Its
                exceptions end `work`.
            settle_s: How long after the last write a review starts, so that a burst of
                writes is reviewed once. 0 starts it at once.
        """
        self._review = review
        self.settle_s = settle_s
        self._due = 0.0
        self._pending = False
        self._scope: set[S] = set()
        self._working = False
        self._idle = anyio.Event()
        self._idle.set()
        self._dropped = anyio.Event()

    @property
    def busy(self) -> bool:
        """Say whether a review is due or running.

        Returns:
            True from a `note` until the `work` that serves it has returned.
        """
        return self._pending or self._working

    def note(self, scope: Iterable[S]) -> bool:
        """Record that files may have changed in some places.

        Side effects: adds `scope` to the scope of the next review, and moves the due time
        of the review to `settle_s` from now. An empty `scope` changes nothing.

        Args:
            scope: Where the writes happened.

        Returns:
            True if a review became due and no `work` is running, so the caller has to start
            one. False for an empty `scope`.
        """
        added = set(scope)
        if not added:
            return False
        self._scope |= added
        self._due = anyio.current_time() + self.settle_s
        self._pending = True
        return not self._working

    def drop(self) -> None:
        """Forget that a review is due, and its scope.

        For a caller that cannot start `work`, that has just run the review itself, or
        that stops. Side effects: a `work` that waits for the due time returns without a
        review; one whose review runs finishes it. `busy` is False once no `work` runs.
        """
        self._pending = False
        self._scope = set()
        self._dropped.set()

    async def work(self) -> None:
        """Run the reviews that are due, then return.

        Returns at once if another `work` runs. Otherwise it waits for the due time and runs
        the review with the scope noted until then. It repeats while a `note` came in the
        meantime. A later review gets only the scope noted after the earlier one began. It
        returns without a review when `drop` is called while it waits.

        Side effects: calls `review`; `empty` waiters are released when it returns.

        Raises:
            Exception: Whatever `review` raised. Nothing is due afterwards.
        """
        if self._working:
            return
        self._working = True
        self._idle = anyio.Event()
        try:
            while self._pending:
                self._dropped = anyio.Event()
                wait = self._due - anyio.current_time()
                if wait > 0:
                    # Until the due time, or until `drop`. A `note` meanwhile moves the due
                    # time, so the loop looks at it again.
                    with anyio.move_on_after(wait):
                        await self._dropped.wait()
                    continue
                self._pending = False
                scope, self._scope = frozenset(self._scope), set()
                await self._review(scope)
        finally:
            self._pending = False
            self._scope = set()
            self._working = False
            self._idle.set()

    async def empty(self) -> None:
        """Wait until no `work` runs.

        A review that is due while no `work` was started is not waited for.
        """
        await self._idle.wait()
