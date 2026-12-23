"""One `codalu serve` process and the requests to it.

The worker reads one JSON-RPC 2.0 request per line from its standard input and writes one
reply per line. It answers one request at a time, so `Worker.call` blocks, and a caller
with several threads keeps them apart itself (`calu.codalu.service`).

A request ends in one of three ways:

    the reply holds a result          ->  the result is returned
    the reply holds a JSON-RPC error  ->  `CodaluRefused`; the worker goes on
    no reply                          ->  `CodaluLost`; the worker is stopped

"No reply" covers a worker that could not be started, one that ended, one that wrote
something other than the expected reply, and a request that took longer than its time.
After it every view the worker held is gone.
"""

import json
import os
import select
import signal
import subprocess
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from calu.refindex.launch import Launch

STOP_WAIT_S = 3.0
"""Seconds `Worker.close` waits for the killed process to be gone."""

READ_BYTES = 1 << 16
"""How much of a reply is read at once; the usual size of a pipe's buffer."""


def descendants(pid: int) -> list[int]:
    """List the processes a process has started, and those they have started.

    bubblewrap is such a process: it starts the program in a process namespace of its own
    and does not pass a signal on.

    Args:
        pid: The process.

    Returns:
        The process ids, each parent before its children. Empty for a process that has
        ended, and on a kernel without `/proc/<pid>/task/<tid>/children`.
    """
    found: list[int] = []
    for listed in Path(f"/proc/{pid}/task").glob("*/children"):
        with suppress(OSError):
            for child in listed.read_text("ascii").split():
                found += [int(child), *descendants(int(child))]
    return found


class CodaluError(Exception):
    """A request to codalu gave no usable answer; the caller's answer is incomplete."""


class CodaluLost(CodaluError):
    """The worker gave no reply: it did not start, it ended, or the request ran out of time.

    Every view the worker held is gone. A `calu.codalu.views.ViewLedger` that has given up
    raises it too, without asking the worker, which may still run.
    """

    stale = False
    """True when this request was never sent because the worker that held the caller's views
    had already ended: through a failure of this caller or of another one, by itself, or
    because its service was closed."""


class CodaluUnusable(CodaluLost):
    """No codalu program that calu can talk to; asking again in this process is pointless."""


class CodaluRefused(CodaluError):
    """The worker answered with a JSON-RPC error, for example for a file it does not know.

    The worker still runs and its views are intact.
    """

    def __init__(self, code: int, message: str) -> None:
        """Keep the error the worker sent.

        Args:
            code: The JSON-RPC error code, 0 if the worker sent none.
            message: The worker's message.
        """
        super().__init__(message)
        self.code = code
        self.message = message


class Worker:
    """A running `codalu serve` process."""

    def __init__(self, launch: Launch, request_timeout_s: float) -> None:
        """Start the process with pipes of its own; what it writes to stderr is dropped.

        Args:
            launch: The command line and the options for the start, as a launcher of
                `calu.refindex.launch` gives them for `(binary, "serve")`.
            request_timeout_s: Seconds one request may take before the worker is stopped.

        Raises:
            CodaluLost: The process could not be started.
        """
        self.request_timeout_s = request_timeout_s
        self._sequence = 0
        self._received = b""
        try:
            self._child = subprocess.Popen(
                launch.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
                **launch.options,
            )
        except OSError as exc:
            raise CodaluLost(f"codalu could not be started ({exc})") from exc
        if self._child.stdin is not None:
            # A worker that does not read must not block the writer (`_transfer`).
            os.set_blocking(self._child.stdin.fileno(), False)

    @property
    def alive(self) -> bool:
        """Say whether the process still runs.

        Returns:
            True while it has not ended.
        """
        return self._child.poll() is None

    def close(self) -> None:
        """Close the pipes and kill the process with everything it started.

        codalu only reads files, so it has nothing to finish. Inside bubblewrap the program
        is a descendant of the process calu started, and killing that one alone would leave
        a program that hangs running. Waits up to `STOP_WAIT_S` for the process to be gone.
        """
        for pipe in (self._child.stdin, self._child.stdout):
            if pipe is not None:
                with suppress(OSError):
                    pipe.close()
        if self._child.poll() is not None:
            return
        for pid in descendants(self._child.pid):
            with suppress(OSError):
                os.kill(pid, signal.SIGKILL)
        with suppress(OSError):
            self._child.kill()
        with suppress(OSError, subprocess.TimeoutExpired):
            self._child.wait(timeout=STOP_WAIT_S)

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request and wait for its reply; blocks for at most the request time.

        Side effects: a request that gets no reply stops the process (`close`, which may
        take up to `STOP_WAIT_S` more).

        Args:
            method: The method, such as "open", "view" or "impact".
            params: Its parameters.

        Returns:
            The reply's result.

        Raises:
            CodaluRefused: The worker answered with a JSON-RPC error.
            CodaluLost: No reply came (see the module docstring).
        """
        try:
            return self._exchange(method, params)
        except CodaluRefused:
            raise
        except TimeoutError as exc:
            self.close()
            raise CodaluLost(
                f"codalu did not answer '{method}' within {self.request_timeout_s:g} s"
            ) from exc
        except (OSError, ValueError, CodaluLost) as exc:
            self.close()
            raise CodaluLost(f"codalu gave no reply to '{method}' ({exc})") from exc

    def _exchange(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Write one request line and read the reply line that belongs to it.

        Args:
            method: The method.
            params: Its parameters.

        Returns:
            The reply's result.

        Raises:
            CodaluRefused: The reply holds an error.
            CodaluLost: The process ended, or the line is not the reply to this request.
            TimeoutError: The request time is over.
            OSError: A pipe is broken.
            ValueError: The line is not JSON, or the pipes are closed.
        """
        self._sequence += 1
        request = {"jsonrpc": "2.0", "id": self._sequence, "method": method, "params": params}
        reply = json.loads(self._transfer(json.dumps(request).encode() + b"\n"))
        if not isinstance(reply, dict) or reply.get("id") != self._sequence:
            raise CodaluLost("the reply does not belong to the request")
        error = reply.get("error")
        if error is not None:
            if isinstance(error, dict):
                code = error.get("code")
                raise CodaluRefused(
                    code if isinstance(code, int) else 0, str(error.get("message", ""))
                )
            raise CodaluRefused(0, str(error))
        result = reply.get("result")
        if not isinstance(result, dict):
            raise CodaluLost("the reply has no result")
        return result

    def _transfer(self, request: bytes) -> bytes:
        """Write a request and read one line, both within the request time.

        The time limit is kept here and not by killing the process: a process that the
        killed one had started can keep the pipe open, and a read would wait for it.

        Args:
            request: The request's bytes.

        Returns:
            The first line the worker wrote that was not returned before. What came after
            it is kept for the next call.

        Raises:
            CodaluLost: The process closed its output before the end of a line.
            TimeoutError: The request time is over.
            OSError: A pipe is broken.
            ValueError: The pipes are closed.
        """
        if self._child.stdin is None or self._child.stdout is None:
            raise ValueError("the worker has no pipes")
        to_worker, from_worker = self._child.stdin.fileno(), self._child.stdout.fileno()
        deadline = time.monotonic() + self.request_timeout_s
        poller = select.poll()
        poller.register(to_worker, select.POLLOUT)
        poller.register(from_worker, select.POLLIN)
        unsent = memoryview(request)
        received = [self._received]
        while unsent or b"\n" not in received[-1]:
            left = deadline - time.monotonic()
            ready = [fd for fd, _ in poller.poll(left * 1000)] if left > 0 else []
            if not ready:
                raise TimeoutError
            if to_worker in ready:
                unsent = unsent[os.write(to_worker, unsent) :]
                if not unsent:
                    poller.unregister(to_worker)
            if from_worker in ready:
                data = os.read(from_worker, READ_BYTES)
                if not data:
                    raise CodaluLost("the process ended")
                received.append(data)
        line, _, self._received = b"".join(received).partition(b"\n")
        return line
