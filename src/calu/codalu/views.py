"""The views of one checkout that one session holds in codalu.

A view is codalu's immutable picture of a checkout: its files with their contents, and the
scope they were read with. codalu compares two views, so a session needs two:

    present view   the checkout as it is on disk now
    judged view    the checkout with every file at the content it was judged at last

`ViewLedger` keeps the present view and makes every other view from it:

    present()            ──►  the disk now. Refreshed if the scope is the same, opened
                              anew if a file was added or removed.
    derived(base, files) ──►  `base` with some files replaced or removed, for as long as
                              the caller's `async with` block runs.

The judged view is a derived one: the present view with the judged text of each file that
differs from it. calu's honesty state knows those texts, so the ledger keeps none, and a
view lost with its worker is made again from the same inputs.

Two rules keep a session from waiting on a worker that does not work:

- A request of this session that got no reply counts as a failure, except a `release`,
  whose failure is ignored. After `FAILURES_ALLOWED` of them the ledger gives up for the
  rest of the session: every further request raises `CodaluLost` at once. A worker that
  another session lost does not count.
- A view that is gone with its worker is not used again. The next `present()` opens the
  checkout anew, whoever lost the worker.
"""

import re
import time
from collections.abc import AsyncGenerator, Callable, Collection, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio

from calu import debuglog
from calu.codalu.scope import Scope
from calu.codalu.service import CodaluService
from calu.codalu.worker import CodaluError, CodaluLost, CodaluRefused

FAILURES_ALLOWED = 2
"""How many requests of one session may go without a reply before its ledger gives up."""


VIEW_ID_CHARS = 12
"""How much of a view's id a line of the debug log shows. The id is a SHA-256 in hex."""

NAMES_SHOWN = 3
"""Up to how many strings of a list parameter a line of the debug log writes out."""

_VIEW_ID = re.compile(r"[0-9a-f]{64}")


def _short(value: str) -> str:
    """Shorten one value for a line of the debug log.

    Args:
        value: The value as text.

    Returns:
        The first `VIEW_ID_CHARS` characters of a view's id; any other value as
        `calu.debuglog.cut` leaves it.
    """
    return value[:VIEW_ID_CHARS] if _VIEW_ID.fullmatch(value) else debuglog.cut(value)


def asked(method: str, params: Mapping[str, Any]) -> str:
    """Name a request to codalu for a line of the debug log.

    Args:
        method: The method.
        params: Its parameters.

    Returns:
        The method and each parameter as "name=value". A view's id is cut to its first
        `VIEW_ID_CHARS` characters, and any other long value as `calu.debuglog.cut` does.
        A list of up to `NAMES_SHOWN` strings, such as the targets of an `impact`, is
        written out. A longer list and a mapping, such as the files of an `open` or the
        texts of a `view`, are given by their length alone. So no file's text gets into
        the log.
    """
    parts = [method]
    for name, value in params.items():
        if isinstance(value, list) and len(value) <= NAMES_SHOWN:  # pyright: ignore[reportUnknownArgumentType]
            names = ",".join(_short(str(item)) for item in value)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
            parts.append(f"{name}={names}")
        elif isinstance(value, (list, tuple, dict, set, frozenset)):
            parts.append(f"{name}={len(value)}")  # pyright: ignore[reportUnknownArgumentType]
        else:
            parts.append(f"{name}={_short(str(value))}")
    return " ".join(parts)


def answered(result: Mapping[str, Any]) -> str:
    """Say what a reply of codalu holds, for a line of the debug log.

    Args:
        result: The result of the reply.

    Returns:
        The view the reply names, if it names one, and the length of each list in it, such
        as "7 sites, 0 coverage_gaps"; "answered" for a reply with neither.
    """
    parts = [f"view {_short(str(result['view']))}"] if "view" in result else []
    parts += [
        f"{len(value)} {name}"  # pyright: ignore[reportUnknownArgumentType]
        for name, value in result.items()
        if isinstance(value, list)
    ]
    return ", ".join(parts) or "answered"


class ViewLedger:
    """The views one session holds of one checkout (see the module docstring)."""

    def __init__(
        self,
        service: CodaluService,
        scope: Callable[[frozenset[str]], Scope],
        type_checkers: Callable[[Scope], Mapping[str, Any] | None] | None = None,
    ) -> None:
        """Start without a view; the first `present` opens the checkout.

        Args:
            service: The checkout's worker.
            scope: Builds the checkout's scope as it is now. It gets the files that must be
                in it besides the ones on disk (see `present`). It may block, so it runs in
                a worker thread, and it may raise `CodaluError` when the files cannot be
                listed.
            type_checkers: Names the type checkers for a scope (`calu.codalu.oracle.oracles`).
                They go with the opening, so that codalu starts one that needs long to read
                a project. It runs in a worker thread too. None to announce none.
        """
        self.failures = 0
        """How many requests of this ledger got no reply, a `release` not counted."""
        self.lock = anyio.Lock()
        """Held by a caller from its `present` call until it has used the views for the
        last time. `present` frees the view it replaces, so a second task that refreshed
        meanwhile would take the first one's views away."""
        self.service = service
        """The checkout's worker, which other sessions may share."""
        self._scope = scope
        self._type_checkers = type_checkers
        self._present: str | None = None
        self._opened: Scope | None = None
        self._files: frozenset[str] = frozenset()
        self._generation = 0

    @property
    def root(self) -> Path:
        """Name the checkout this ledger is for.

        Returns:
            The checkout's root directory.
        """
        return self.service.root

    def reads(self, path: str) -> bool:
        """Say whether a file is in the scope the present view was opened with.

        codalu refuses a derived view that replaces a file outside that scope, so a caller
        asks before it puts a file into one. codalu also refuses a file of a language it
        does not read, which this does not tell: the scope lists such files too.

        Args:
            path: The file, relative to the checkout's root.

        Returns:
            True if the last `present` listed the file; False before the first `present`.
        """
        return self._opened is not None and path in self._files

    @property
    def source_roots(self) -> tuple[str, ...]:
        """Name the import roots the present view was opened with.

        Returns:
            As `Scope.source_roots`; () before the first `present`.
        """
        return self._opened.source_roots if self._opened is not None else ()

    @property
    def given_up(self) -> bool:
        """Say whether this ledger has stopped asking codalu.

        Returns:
            True once `FAILURES_ALLOWED` of its requests got no reply.
        """
        return self.failures >= FAILURES_ALLOWED

    async def present(self, also: Collection[str] = (), full_hash: bool = False) -> str:
        """Bring the present view up to date with the disk.

        Side effects: lists the checkout's files (`scope`). Opens the checkout in the
        worker if the ledger holds no view, the view's worker has ended, or the scope
        changed since the view was opened; otherwise asks the worker to read the changed
        files again. Frees the view it replaces. An opening is written to the current
        debug log at level INFO, with the reason, the number of files and the time.

        Args:
            also: Files, relative to the checkout's root, that the scope has to hold though
                they are not on disk: a file that was deleted since it was judged, or one
                that is about to be written. codalu refuses a view that replaces a file
                outside its scope.
            full_hash: True makes the worker read every file again. Without it the worker
                reads a file only if its size, times or inode changed. For the moment
                before a commit is certified.

        Returns:
            The id of the view.

        Raises:
            CodaluLost: No reply came, or this ledger has given up.
            CodaluRefused: The worker refused the request.
            CodaluError: The files could not be listed.
        """
        scope = await anyio.to_thread.run_sync(self._scope, frozenset(also))
        if self._present is not None and scope == self._opened:
            try:
                return await self._refresh(self._present, full_hash)
            except CodaluLost as exc:
                if not exc.stale:
                    raise
        if self._opened is None:
            why = "the session holds no view of it"
        elif scope != self._opened:
            why = "a file was added or removed, or an import root changed"
        else:
            why = "the view was lost with its worker"
        started = time.monotonic()
        await self._free(self._present)
        self._present = None
        params: dict[str, Any] = dict(scope.open_params(self.root))
        if self._type_checkers is not None:
            announced = await anyio.to_thread.run_sync(self._type_checkers, scope)
            if announced:
                params["type_oracles"] = announced
        reply = await self._call("open", params, fresh=True)
        self._opened = scope
        self._files = frozenset(scope.analysis)
        self._present = str(reply["view"])
        debuglog.current().info(
            f"codalu: opened {self.root} ({why}): {len(scope.analysis)} file(s) read, "
            f"users reported in {len(scope.judgement)}",
            time.monotonic() - started,
        )
        return self._present

    async def _refresh(self, earlier: str, full_hash: bool) -> str:
        """Make the worker read the changed files again, and free the view this replaces.

        Side effects: replaces the present view. The earlier one is freed also if the
        caller is cancelled meanwhile, because nobody knows its id afterwards.

        Args:
            earlier: The present view.
            full_hash: As `present`.

        Returns:
            The id of the new present view.

        Raises:
            CodaluLost: No reply came, or, with `stale` set, the view's worker has ended.
            CodaluRefused: The worker refused the request.
        """
        refresh: dict[str, Any] = {"base": earlier}
        if full_hash:
            refresh["full_hash"] = True
        reply = await self._call("view", refresh)
        self._present = view = str(reply["view"])
        # The refresh acquired the new view, also when it is the same one.
        with anyio.CancelScope(shield=True):
            await self._free(earlier)
        return view

    @asynccontextmanager
    async def derived(self, base: str, files: Mapping[str, str | None]) -> AsyncGenerator[str]:
        """Make a view that differs from another one in some files, for one `async with`.

        Nothing is written to disk. The view is freed when the block ends.

        Args:
            base: A view of this ledger: the present one or another derived one.
            files: Path relative to the checkout's root -> the file's whole text in the new
                view, or None for a file the new view does not have. Every path has to be
                in the scope the present view was opened with (`present`, `also`).

        Yields:
            The id of the view.

        Raises:
            CodaluLost: No reply came, the worker that held `base` has ended, or this
                ledger has given up.
            CodaluRefused: The worker refused the request, for example for a path outside
                the scope.
        """
        reply = await self._call("view", {"base": base, "files": dict(files)})
        view = str(reply["view"])
        try:
            yield view
        finally:
            with anyio.CancelScope(shield=True):
                await self._free(view)

    async def ask(self, method: str, **params: Any) -> dict[str, Any]:
        """Ask the worker a question about views of this ledger.

        Args:
            method: A method that makes and frees no view, such as "changes", "impact",
                "outline", "unit" or "callees".
            **params: Its parameters; the views they name are views of this ledger.

        Returns:
            The result of the worker's reply.

        Raises:
            CodaluLost: No reply came, the worker was started again since the views were
                made, or this ledger has given up.
            CodaluRefused: The worker refused the request.
        """
        return await self._call(method, params)

    async def parse(self, path: str, text: str) -> dict[str, Any]:
        """Ask the worker for the units of a text. This names no view and needs no lock.

        Args:
            path: The file the text is for; its name selects the language.
            text: The text.

        Returns:
            The result of the worker's reply.

        Raises:
            CodaluLost: No reply came, or this ledger has given up. A missing reply counts
                as a failure of this ledger, and its views are gone with the worker.
            CodaluRefused: The file is in no language codalu reads.
        """
        if self.given_up:
            raise CodaluLost("codalu is not asked again in this session")
        try:
            return (await self.service.call("parse", {"path": path, "text": text})).result
        except CodaluLost as exc:
            if not exc.stale:
                self.failures += 1
            raise

    async def close(self) -> None:
        """Free the present view. The ledger can be used again afterwards."""
        with anyio.CancelScope(shield=True):
            await self._free(self._present)
        self._present = None
        self._opened = None

    async def _call(
        self, method: str, params: dict[str, Any], fresh: bool = False
    ) -> dict[str, Any]:
        """Send one request and keep the ledger's failure count and generation.

        Side effects: a request that ends in `CodaluLost` drops the present view. It also
        raises `failures`, unless the worker of the views had ended before the request
        could be sent (`CodaluLost.stale`). A ledger that has given up changes nothing.
        Writes one line per request to the current debug log (`asked`, `answered`): a
        reply and a refusal at level DEBUG with the time, a request without a reply at
        WARNING, and one about views of a worker that has ended at INFO.

        Args:
            method: The method.
            params: Its parameters.
            fresh: True for a request that names no earlier view (`open`); the ledger then
                takes the generation of the worker that answers.

        Returns:
            The result of the worker's reply.

        Raises:
            CodaluLost: No reply came, the worker that held the views has ended, or this
                ledger has given up.
            CodaluRefused: The worker refused the request.
        """
        if self.given_up:
            raise CodaluLost(
                f"codalu gave no reply to {FAILURES_ALLOWED} requests of this session; "
                "it is not asked again"
            )
        dlog = debuglog.current()
        started = time.monotonic()
        try:
            reply = await self.service.call(method, params, 0 if fresh else self._generation)
        except CodaluLost as exc:
            self._present = None
            took = time.monotonic() - started
            if exc.stale:
                dlog.info(f"codalu: {asked(method, params)}: not sent: {exc}", took)
            else:
                self.failures += 1
                dlog.warning(
                    f"codalu: {asked(method, params)}: no reply: {exc} (failure "
                    f"{self.failures} of {FAILURES_ALLOWED} of this session)",
                    took,
                )
            raise
        except CodaluRefused as exc:
            dlog.debug(
                f"codalu: {asked(method, params)}: refused: {exc}", time.monotonic() - started
            )
            raise
        if dlog.debug_on:
            dlog.debug(
                f"codalu: {asked(method, params)}: {answered(reply.result)}",
                time.monotonic() - started,
            )
        if fresh:
            self._generation = reply.generation
        return reply.result

    async def _free(self, view: str | None) -> None:
        """Free one view in the worker; a failure is ignored, the worker frees it at its end.

        Args:
            view: The view's id; None does nothing.
        """
        if view is None or self._generation != self.service.generation or self.given_up:
            return
        try:
            await self.service.call("release", {"view": view}, self._generation)
        except CodaluError:
            return
