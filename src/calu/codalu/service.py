"""The codalu worker of one checkout, shared by the sessions of a process.

A session never talks to a worker process directly. It asks the `CodaluService` of the
checkout, which starts the worker on the first request, restarts it after a failure and
keeps the requests of several sessions apart.

    session A ─┐
    session B ─┼─►  CodaluService(checkout)  ──►  codalu serve   (one process,
    session C ─┘     one request at a time          confined, as the session's user)

What a caller can rely on:

- **A failure is never an answer.** A request either returns the worker's result or raises
  `CodaluLost`, `CodaluUnusable` or `CodaluRefused` (`calu.codalu.worker`).
- **Views die with their worker.** The service counts the workers it has started in
  `generation`. A caller remembers the generation its views were made in and passes it with
  every request about them. Once that worker has ended, the service raises `CodaluLost`
  with `stale` set. It sends nothing and starts nothing for such a request, since no
  worker knows those views.
- **A caller that stops waiting does not stop the worker.** The worker may serve other
  sessions. A cancelled query is finished in its thread and its reply is dropped. A request
  that makes or frees a view (`VIEW_METHODS`) is not left alone: the caller waits for it,
  so that no view stays in the worker that nobody knows of. A cancelled caller never ends
  a worker. A worker ends when a request gets no reply in the request time, when its reply
  cannot be read, and with `close`.

The worker is started through `calu.refindex.launch.confined`: as the user calu works for,
without calu's keys, inside bubblewrap where that can start.
"""

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio

from calu import debuglog
from calu.codalu import binary as binary_check
from calu.codalu.worker import CodaluLost, CodaluUnusable, Worker
from calu.refindex.launch import Launcher, confined

log = logging.getLogger(__name__)

REQUEST_TIMEOUT_S = 60.0
"""Seconds one request to a worker may take; a constant until a project needs another value."""

VIEW_METHODS = frozenset({"open", "view", "release"})
"""The requests that acquire or free a view in the worker."""


@dataclass(frozen=True)
class Reply:
    """The result of one request, with the worker that gave it."""

    result: dict[str, Any]
    """The result object of the worker's reply."""
    generation: int
    """Which worker of the service answered; a view in `result` lives in that worker."""


class CodaluService:
    """The worker of one checkout (see the module docstring)."""

    def __init__(
        self,
        root: Path,
        binary: Path,
        launcher: Launcher = confined,
        request_timeout_s: float = REQUEST_TIMEOUT_S,
    ) -> None:
        """Remember how to start the worker; nothing is started yet.

        Args:
            root: The checkout's root directory.
            binary: The codalu program (`calu.codalu.binary.locate`).
            launcher: Decides the user, the environment and the sandbox of each start.
            request_timeout_s: Seconds one request may take.
        """
        self.root = root
        self.binary = binary
        self.generation = 0
        """How many workers were started so far; the running one has this number."""
        self.unusable = ""
        """Why the program cannot be used at all; "" while that is not known."""
        self._launcher = launcher
        self._request_timeout_s = request_timeout_s
        self._worker: Worker | None = None
        self._checked = False
        self._lock = threading.Lock()

    async def call(self, method: str, params: dict[str, Any], generation: int = 0) -> Reply:
        """Send one request to the worker, starting it first if none runs.

        Side effects: may start the worker, which the first time also runs the program once
        for its protocol version. A request without a reply stops the worker; the next
        request that names no view starts another one. If the caller is cancelled while a
        query runs, the query is finished in its thread and its reply dropped.

        Args:
            method: The method, such as "open", "view" or "impact".
            params: Its parameters.
            generation: The generation of the views `params` names; 0 if it names none.

        Returns:
            The result and the generation of the worker that gave it.

        Raises:
            CodaluRefused: The worker answered with a JSON-RPC error.
            CodaluLost: No reply came; or, with `stale` set, the worker of `generation` has
                ended, and nothing was sent or started.
            CodaluUnusable: There is no program calu can talk to.
        """
        return await anyio.to_thread.run_sync(
            self._call, method, params, generation, abandon_on_cancel=method not in VIEW_METHODS
        )

    def _call(self, method: str, params: dict[str, Any], generation: int) -> Reply:
        """Do what `call` describes, in the calling thread; blocks while another request runs.

        Args:
            method: The method.
            params: Its parameters.
            generation: The generation of the views `params` names; 0 if it names none.

        Returns:
            The result and the generation of the worker that gave it.

        Raises:
            CodaluRefused: As `call`.
            CodaluLost: As `call`.
            CodaluUnusable: As `call`.
        """
        with self._lock:
            running = self._worker is not None and self._worker.alive
            if generation and (generation != self.generation or not running):
                # Checked before a start: a request about views that are gone must not
                # start a worker, least of all on a service that was closed.
                lost = CodaluLost("the worker that held these views has ended")
                lost.stale = True
                raise lost
            worker = self._running()
            try:
                return Reply(worker.call(method, params), self.generation)
            except CodaluLost:
                self._worker = None
                raise

    def _running(self) -> Worker:
        """Return the running worker; start one if none runs. The caller holds the lock.

        Side effects: before the first start, asks the program for its protocol version
        (`calu.codalu.binary.unusable`) and sets `unusable` if it cannot be used. A start
        raises `generation`. The first start writes one info line into calu's log if the
        worker runs outside bubblewrap, with the reason (`Launch.note`). The debug log of
        the session whose request this is gets a line at level INFO for each start, with
        its number, the time and the note about the sandbox; a line that a worker ended
        before; and a WARNING when the program turns out to be unusable.

        Returns:
            The worker.

        Raises:
            CodaluUnusable: The program cannot be used.
            CodaluLost: The worker could not be started.
        """
        if self._worker is not None and self._worker.alive:
            return self._worker
        dlog = debuglog.current()
        started = time.monotonic()
        if self._worker is not None:
            dlog.info(f"codalu: the worker for {self.root} has ended by itself")
            self._worker.close()
            self._worker = None
        if not self._checked:
            self.unusable = binary_check.unusable(self.binary, self.root, self._launcher)
            self._checked = True
            if self.unusable:
                dlog.warning(
                    f"codalu: {self.binary} cannot be used: {self.unusable}",
                    time.monotonic() - started,
                )
        if self.unusable:
            raise CodaluUnusable(self.unusable)
        launch = self._launcher((str(self.binary), "serve"), self.root)
        self._worker = Worker(launch, self._request_timeout_s)
        if launch.note and self.generation == 0:
            log.info("codalu reads %s without a sandbox: %s", self.root, launch.note)
        self.generation += 1
        dlog.info(
            f"codalu: worker {self.generation} started for {self.root} ({self.binary})"
            + (f", without a sandbox: {launch.note}" if launch.note else ""),
            time.monotonic() - started,
        )
        return self._worker

    async def close(self) -> None:
        """Stop the worker, after the request that runs; a later request starts a new one."""

        def stop() -> None:
            """Stop the worker in this thread, once no request runs.

            Side effects: a worker that is stopped gets a line in the current debug log
            at level INFO.
            """
            with self._lock:
                if self._worker is not None:
                    self._worker.close()
                    self._worker = None
                    debuglog.current().info(f"codalu: worker stopped for {self.root}")

        await anyio.to_thread.run_sync(stop)


class Services:
    """The services of a process, one per checkout and program, counted by their users."""

    def __init__(self) -> None:
        """Start with no service."""
        self._held: dict[tuple[Path, Path], tuple[CodaluService, int]] = {}

    def acquire(self, root: Path, binary: Path, launcher: Launcher = confined) -> CodaluService:
        """Return the service of a checkout, a new one if no session uses one yet.

        Args:
            root: The checkout's root directory.
            binary: The codalu program.
            launcher: For a new service: how its worker is started.

        Returns:
            The service; give it back with `release`.
        """
        service, users = self._held.get((root, binary)) or (
            CodaluService(root, binary, launcher),
            0,
        )
        self._held[root, binary] = (service, users + 1)
        return service

    async def release(self, service: CodaluService) -> None:
        """Give a service back; its worker is stopped when no session uses it any more.

        Args:
            service: A service that `acquire` returned.
        """
        key = (service.root, service.binary)
        held = self._held.get(key)
        if held is None or held[0] is not service:
            return
        if held[1] > 1:
            self._held[key] = (service, held[1] - 1)
            return
        del self._held[key]
        await service.close()


SHARED = Services()
"""The services of this process, for all its sessions."""
