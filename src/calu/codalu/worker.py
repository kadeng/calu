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
import subprocess
from contextlib import suppress
from threading import Timer
from typing import Any

from calu.refindex.launch import Launch

STOP_WAIT_S = 3.0
"""Seconds `Worker.close` waits for the process to end before it kills it, and again after."""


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
            request_timeout_s: Seconds one request may take before the process is killed.

        Raises:
            CodaluLost: The process could not be started.
        """
        self.request_timeout_s = request_timeout_s
        self._sequence = 0
        try:
            self._child = subprocess.Popen(
                launch.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
                **launch.options,
            )
        except OSError as exc:
            raise CodaluLost(f"codalu could not be started ({exc})") from exc

    @property
    def alive(self) -> bool:
        """Say whether the process still runs.

        Returns:
            True while it has not ended.
        """
        return self._child.poll() is None

    def close(self) -> None:
        """Close the pipes and end the process: terminate it, and kill it if it stays."""
        for pipe in (self._child.stdin, self._child.stdout):
            if pipe is not None:
                with suppress(OSError):
                    pipe.close()
        if self._child.poll() is not None:
            return
        with suppress(OSError):
            self._child.terminate()
        try:
            self._child.wait(timeout=STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            with suppress(OSError):
                self._child.kill()
            with suppress(OSError, subprocess.TimeoutExpired):
                self._child.wait(timeout=STOP_WAIT_S)

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request and wait for its reply; blocks for at most the request time.

        Side effects: a request that gets no reply stops the process (`close`).

        Args:
            method: The method, such as "open", "view" or "impact".
            params: Its parameters.

        Returns:
            The reply's result.

        Raises:
            CodaluRefused: The worker answered with a JSON-RPC error.
            CodaluLost: No reply came (see the module docstring).
        """
        timed_out = False

        def expire() -> None:
            """Kill the process, which ends the read that waits for its reply."""
            nonlocal timed_out
            timed_out = True
            with suppress(OSError):
                self._child.kill()

        timer = Timer(self.request_timeout_s, expire)
        timer.daemon = True
        timer.start()
        try:
            return self._exchange(method, params)
        except CodaluRefused:
            raise
        except (OSError, ValueError, CodaluLost) as exc:
            self.close()
            if timed_out:
                raise CodaluLost(
                    f"codalu did not answer '{method}' within {self.request_timeout_s:g} s"
                ) from exc
            raise CodaluLost(f"codalu gave no reply to '{method}' ({exc})") from exc
        finally:
            timer.cancel()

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
            OSError: A pipe is closed or broken.
            ValueError: The line is not JSON, or the pipe was closed meanwhile.
        """
        if self._child.stdin is None or self._child.stdout is None:
            raise CodaluLost("its pipes are closed")
        self._sequence += 1
        request = {"jsonrpc": "2.0", "id": self._sequence, "method": method, "params": params}
        self._child.stdin.write(json.dumps(request) + "\n")
        self._child.stdin.flush()
        line = self._child.stdout.readline()
        if not line:
            raise CodaluLost("the process ended")
        reply = json.loads(line)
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
