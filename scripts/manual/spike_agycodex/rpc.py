"""A line-delimited JSON-RPC peer over a child process's stdio, for protocol probes.

Used by the probes of `codex app-server` and `agy acp`. Every line in either direction, and
every line of the child's stderr, is written to a log file with a time and a direction, so a
probe's transcript can be read later. Each run starts the file anew.
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

Handler = Callable[[str, Any], Awaitable[Any]]


class Peer:
    """One child process spoken to with JSON-RPC 2.0, one JSON document per line."""

    def __init__(self, log_path: str, on_request: Handler, on_notification: Handler) -> None:
        """Open the log file and remember who answers the child's requests.

        Args:
            log_path: File that gets one line per message in either direction ("->" to the
                child, "<-" from it) and per line of the child's stderr ("!!"). An existing
                file is emptied.
            on_request: Called with (method, params) for a request of the child; its return
                value is sent as the result.
            on_notification: Called with (method, params) for a notification of the child.
        """
        self.log = open(log_path, "w")
        self.on_request = on_request
        self.on_notification = on_notification
        self.pending: dict[int, asyncio.Future[Any]] = {}
        self.next_id = 1
        self.tasks: set[asyncio.Task[Any]] = set()
        self.proc: asyncio.subprocess.Process | None = None
        self.t0 = time.monotonic()

    def _keep(self, work: Any) -> None:
        """Run `work` as a task and hold it until it ends, so that it is not collected early."""
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _log(self, direction: str, line: str) -> None:
        """Write a line to the log file with the seconds since the peer was created."""
        self.log.write(f"{time.monotonic() - self.t0:8.3f} {direction} {line}\n")
        self.log.flush()

    async def start(
        self, *argv: str, cwd: str | None = None, env: dict[str, str] | None = None
    ) -> None:
        """Start the child and begin reading its lines.

        Args:
            argv: The program and its arguments.
            cwd: Its working directory; None for this process's.
            env: Its environment; None for this process's.
        """
        self.proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=env,
            limit=64 * 1024 * 1024,
        )
        self._reader = asyncio.create_task(self._read())
        self._errors = asyncio.create_task(self._read_stderr())

    async def _read_stderr(self) -> None:
        """Log each line of the child's stderr with the mark "!!" until the stream ends."""
        assert self.proc and self.proc.stderr
        async for raw in self.proc.stderr:
            self._log("!!", raw.decode(errors="replace").rstrip())

    async def _read(self) -> None:
        """Log and dispatch each line of the child's output until the stream ends.

        A request or a notification of the child is handled in a task of its own, so handlers
        can overlap. An answer completes the pending request with its id: with the result, or
        with a RuntimeError that has the error as JSON. A line that is not JSON is only logged.
        When the output ends, the requests pending at that moment fail with a RuntimeError.
        """
        assert self.proc and self.proc.stdout
        async for raw in self.proc.stdout:
            line = raw.decode(errors="replace").rstrip()
            if not line:
                continue
            self._log("<-", line)
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "method" in msg and "id" in msg:
                self._keep(self._answer(msg))
            elif "method" in msg:
                self._keep(self.on_notification(msg["method"], msg.get("params")))
            elif "id" in msg and msg["id"] in self.pending:
                future = self.pending.pop(msg["id"])
                if future.done():  # `request` gave up waiting; this answer came too late
                    continue
                if "error" in msg:
                    future.set_exception(RuntimeError(json.dumps(msg["error"])))
                else:
                    future.set_result(msg.get("result"))
        for future in self.pending.values():
            if not future.done():
                future.set_exception(RuntimeError("the child closed its output"))

    async def _answer(self, msg: dict[str, Any]) -> None:
        """Answer a request of the child with what `on_request` returns.

        An exception of the handler becomes a JSON-RPC error with code -32000 and its text.

        Args:
            msg: The child's request.
        """
        try:
            result = await self.on_request(msg["method"], msg.get("params"))
            await self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        except Exception as error:
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "error": {"code": -32000, "message": str(error)},
                }
            )

    async def _send(self, msg: dict[str, Any]) -> None:
        """Log a message and write it as one line to the child's input.

        Args:
            msg: The JSON-RPC message.

        Raises:
            ConnectionError: If the child has closed its input or ended.
        """
        assert self.proc and self.proc.stdin
        line = json.dumps(msg)
        self._log("->", line)
        self.proc.stdin.write(line.encode() + b"\n")
        await self.proc.stdin.drain()

    async def request(self, method: str, params: Any = None, within: float = 120) -> Any:
        """Send a request and wait for its result.

        Args:
            method: The method name.
            params: Its parameters; None sends none.
            within: Seconds to wait for the answer.

        Returns:
            The `result` member of the answer.

        Raises:
            RuntimeError: If the child answered with an error, or closed its output while the
                request was pending.
            TimeoutError: If no answer came in time, also when the child had closed its output
                before the request.
            ConnectionError: If the child has closed its input or ended.
        """
        request_id = self.next_id
        self.next_id += 1
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            msg["params"] = params
        await self._send(msg)
        return await asyncio.wait_for(future, within)

    async def notify(self, method: str, params: Any = None) -> None:
        """Send a notification.

        Args:
            method: The method name.
            params: Its parameters; None sends none.
        """
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        await self._send(msg)

    async def close(self) -> None:
        """End the child: close its input, then terminate it if it stays."""
        if not self.proc:
            return
        if self.proc.stdin:
            self.proc.stdin.close()
        try:
            await asyncio.wait_for(self.proc.wait(), 5)
        except TimeoutError:
            self.proc.terminate()
            await self.proc.wait()
