"""An agent's program that calu starts and speaks JSON-RPC with on its stdin and stdout.

    StdioChild ── stdin, one message per line ──► the program
               ◄── stdout, the same ──────────── (`calu.acp.peer.Peer` on both streams)
               ◄── stderr: the last lines are kept, for the error when it ends by itself

`agy acp` and the process of calu's own agent (`calu.harness.adapters.pydantic_ai.process`) are
such programs. This module knows neither.
"""

from __future__ import annotations

import logging
from collections import deque

import anyio
from anyio.abc import ByteReceiveStream, Process

from calu.acp.peer import Handler, Peer

log = logging.getLogger(__name__)

STDERR_LINES = 20
"""How many of the last lines on stderr are named when the program ends by itself."""


class LineReader:
    """Reads the lines of a byte stream that hold something."""

    def __init__(self, stream: ByteReceiveStream) -> None:
        """Create a reader over `stream`.

        Args:
            stream: A byte stream of the program.
        """
        self._stream = stream
        self._buf = bytearray()

    async def read_line(self) -> str:
        """Read the next line that is not blank.

        A blank line is skipped, because "" means the end of the stream to the callers
        (`calu.acp.peer.ReadLine`).

        Returns:
            The line without its newline; "" at the end of the stream.
        """
        while True:
            end = self._buf.find(b"\n")
            if end != -1:
                line = self._buf[:end].decode("utf-8", errors="replace").rstrip()
                del self._buf[: end + 1]
                if line:
                    return line
                continue
            try:
                self._buf.extend(await self._stream.receive(65536))
            except anyio.EndOfStream, anyio.ClosedResourceError:
                rest = self._buf.decode("utf-8", errors="replace").rstrip()
                self._buf.clear()
                return rest


class StdioChild:
    """One running program and the JSON-RPC connection to it."""

    def __init__(self, process: Process, name: str, handle: Handler) -> None:
        """Connect to a program; `serve` starts reading.

        Args:
            process: The program, started with pipes for its three streams.
            name: Its name for people, for example "Antigravity CLI".
            handle: Handles its requests and notifications.
        """
        assert process.stdin is not None and process.stdout is not None
        self._process = process
        self._name = name
        self._stdin = process.stdin
        self._said: deque[str] = deque(maxlen=STDERR_LINES)
        self._said_all = anyio.Event()
        self.peer = Peer(LineReader(process.stdout).read_line, self._write_line, handle)

    async def serve(self) -> None:
        """Read both output streams until they end; `peer.closed` is set then.

        A program that has ended cannot take the answer to its last request. That is an end like
        any other, and no error.
        """
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(self._keep_stderr)
            try:
                await self.peer.serve()
            except* anyio.BrokenResourceError, anyio.ClosedResourceError:
                self.peer.closed.set()

    async def _write_line(self, line: str) -> None:
        """Write one message to the program's stdin.

        Args:
            line: The message without its newline.
        """
        await self._stdin.send(line.encode("utf-8", errors="replace") + b"\n")

    async def _keep_stderr(self) -> None:
        """Read stderr so that its pipe never fills, and keep the last lines."""
        assert self._process.stderr is not None
        reader = LineReader(self._process.stderr)
        while line := await reader.read_line():
            self._said.append(line)
            log.debug("%s stderr: %s", self._name, line)
        self._said_all.set()

    async def ended_by_itself(self) -> RuntimeError:
        """Word the error for a program that is gone although nobody stopped it.

        Waits a second at most until its last words are read: stdout may end first.

        Returns:
            The error, with what the program last wrote to stderr.
        """
        with anyio.move_on_after(1):
            await self._said_all.wait()
        said = "\n".join(self._said)
        return RuntimeError(f"{self._name} ended by itself" + (said and f". It last said:\n{said}"))

    async def end(self) -> None:
        """Close the program's stdin, and stop it if it does not end within three seconds."""
        try:
            await self._stdin.aclose()
        except OSError:
            pass
        for stop in (self._process.terminate, self._process.kill, None):
            with anyio.move_on_after(3.0 if stop == self._process.terminate else 2.0):
                await self._process.wait()
                return
            if stop is not None:
                try:
                    stop()
                except ProcessLookupError:
                    pass
