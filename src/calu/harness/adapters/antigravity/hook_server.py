"""Async Unix-socket server that the hook command of one Antigravity session calls.

The command is `calu.harness.adapters.antigravity.hook`. This server binds a private mode-0600
Unix stream socket inside a mode-0700 directory: a new one in the system's temporary directory
(`TMPDIR`, by default `/tmp`), or one the caller chose. Linux limits the socket's path to 108
bytes, so binding fails below a very long `TMPDIR`. The server authenticates every
connection with a per-session random bearer token, dispatches each parsed hook payload to an
async handler, and cancels an in-flight handler immediately if `agy` kills the command (closing
the socket before the answer is written).
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
from anyio import BrokenResourceError, ClosedResourceError, EndOfStream
from anyio.abc import ByteStream

from calu.harness.adapters.antigravity.hook import SOCKET_ENV, TOKEN_ENV

log = logging.getLogger(__name__)

HookHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
"""Async handler taking one parsed `agy` hook payload and returning the JSON answer object."""

MAX_REQUEST_BYTES = 16 * 1024 * 1024
"""Size limit of one hook request line (16 MiB), checked between chunks (`_read_json_line`)."""


async def _read_json_line(stream: ByteStream) -> tuple[bytes | None, bytes]:
    """Read one newline-terminated line from `stream`, in chunks of up to 64 KiB.

    Bytes after the newline in the same chunk are taken off the stream too, and returned.

    Args:
        stream: Connected Unix stream.

    Returns:
        `(line_without_newline, trailing_bytes)` or `(None, b"")` if the connection ends or
        breaks before a newline, or if the line exceeds `MAX_REQUEST_BYTES`. The limit is
        checked before each chunk, so a line that exceeds it by less than one chunk may still
        be returned.
    """
    buf = bytearray()
    while len(buf) <= MAX_REQUEST_BYTES:
        try:
            chunk = await stream.receive(65536)
        except EndOfStream, BrokenResourceError, ClosedResourceError, OSError:
            return None, b""
        if not chunk:
            return None, b""
        nl = chunk.find(b"\n")
        if nl != -1:
            buf.extend(chunk[:nl])
            return bytes(buf), chunk[nl + 1 :]
        buf.extend(chunk)
    return None, b""


class HookServer:
    """Unix-socket server for the hook commands of one session."""

    def __init__(
        self,
        handler: HookHandler,
        *,
        socket_dir: Path | None = None,
        token: str | None = None,
    ) -> None:
        """Create a hook server (call `serve()` to bind and listen).

        Args:
            handler: Async callable invoked with each authenticated hook payload.
            socket_dir: Optional directory for the socket file. When None, a temporary
                mode-0700 directory is created and removed when `serve()` exits.
            token: Optional bearer token; a 32-byte random hex token is generated when None.
        """
        self._handler = handler
        self._custom_dir = socket_dir
        self._owned_dir: Path | None = None
        self.token: str = token if token is not None else secrets.token_hex(32)
        self.socket_path: Path | None = None
        self._ready = anyio.Event()
        self._scope: anyio.CancelScope | None = None

    def env(self) -> dict[str, str]:
        """Return the environment variables `agy acp` needs to reach this server.

        Returns:
            Mapping with `CALU_AGY_HOOK_SOCKET` and `CALU_AGY_HOOK_TOKEN`.

        Raises:
            RuntimeError: If called before `serve()` has bound the socket.
        """
        if self.socket_path is None:
            raise RuntimeError("HookServer is not listening yet")
        return {SOCKET_ENV: str(self.socket_path), TOKEN_ENV: self.token}

    async def wait_ready(self) -> Path:
        """Wait until the Unix socket is bound and listening.

        Returns:
            Path to the bound Unix socket.
        """
        await self._ready.wait()
        assert self.socket_path is not None
        return self.socket_path

    async def close(self) -> None:
        """Stop accepting connections and cancel any in-flight hook handlers."""
        if self._scope is not None:
            self._scope.cancel()

    async def serve(self) -> None:
        """Bind the socket, accept connections until cancelled or closed, and clean up.

        Side effects: creates and binds a mode-0600 Unix socket file, and removes the socket
        (and any temporary directory this instance created) on exit.
        """
        if self._custom_dir is not None:
            directory = self._custom_dir
            directory.mkdir(parents=True, exist_ok=True)
            os.chmod(directory, 0o700)
        else:
            directory = Path(tempfile.mkdtemp(prefix="calu-agy-"))
            os.chmod(directory, 0o700)
            self._owned_dir = directory

        path = directory / "hook.sock"
        if path.exists():
            path.unlink()
        self.socket_path = path

        try:
            listener = await anyio.create_unix_listener(path)
            os.chmod(path, 0o600)
            self._scope = anyio.CancelScope()
            self._ready.set()
            with self._scope:
                try:
                    async with listener:
                        await listener.serve(self._handle_connection)
                except* ClosedResourceError:
                    pass
        finally:
            self._scope = None
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass
            if self._owned_dir is not None:
                shutil.rmtree(self._owned_dir, ignore_errors=True)
                self._owned_dir = None

    async def _handle_connection(self, stream: ByteStream) -> None:
        """Read one hook request, run the handler (cancelling on EOF), and write the answer.

        A malformed request or a wrong token closes the connection without an answer. A handler
        that raises is logged and answered with `force_ask` for `PreToolUse`, so that `agy` asks
        calu over ACP, and with `{}` for every other event. A client that is gone, at whatever
        point, ends only its own connection.

        Args:
            stream: Accepted client stream of a hook command.
        """
        async with stream:
            raw_line, _trailing = await _read_json_line(stream)
            if raw_line is None:
                return
            try:
                envelope = json.loads(raw_line.decode("utf-8"))
            except ValueError:
                log.warning("a hook command sent malformed JSON")
                return
            if not isinstance(envelope, dict):
                return
            token = envelope.get("token")
            if not isinstance(token, str) or not hmac.compare_digest(token, self.token):
                log.warning("a connection to the hook socket was rejected: invalid token")
                return
            payload = envelope.get("payload")
            if not isinstance(payload, dict):
                return

            answer_box: list[dict[str, Any]] = []

            async with anyio.create_task_group() as tg:

                async def watch_eof() -> None:
                    """Cancel the handler if `agy` kills the command before the answer is sent."""
                    try:
                        while True:
                            chunk = await stream.receive(1)
                            if not chunk:
                                break
                    except EndOfStream, BrokenResourceError, ClosedResourceError, OSError:
                        pass
                    tg.cancel_scope.cancel()

                async def run_handler() -> None:
                    """Store the handler's answer, or the one for a failure; stop the watcher."""
                    try:
                        result = await self._handler(payload)
                        answer_box.append(result if isinstance(result, dict) else {})
                    except Exception:
                        log.exception("Antigravity hook handler failed")
                        if payload.get("hookEventName") == "PreToolUse":
                            answer_box.append(
                                {"decision": "force_ask", "reason": "calu hook handler failed"}
                            )
                        else:
                            answer_box.append({})
                    finally:
                        tg.cancel_scope.cancel()

                tg.start_soon(watch_eof)
                tg.start_soon(run_handler)

            if not answer_box:
                return
            reply = (json.dumps(answer_box[0], ensure_ascii=False) + "\n").encode("utf-8")
            try:
                await stream.send(reply)
            except BrokenResourceError, ClosedResourceError, OSError:
                pass
