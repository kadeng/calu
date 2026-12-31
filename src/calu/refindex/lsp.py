"""A client for a language server: start, readiness, and where a name is defined.

A language server is the program an editor uses for "go to definition". It understands one
language well, including the types of variables. The default here is basedpyright, for
Python.

No session starts a language server at present. Until 2026-12-18 a session asked one for
the references of a changed unit and for the outline of a file; codalu answers both now
(`calu.session.codalu_link`). This module was kept as the transport of the type lookups of
`lib/codalu/CALU_INTEGRATION_DESIGN.md`, section 7. Since 2026-12-25 codalu makes those itself,
so nothing uses this module any more.

`LspNavigator` starts the server as a child process and talks to it in the Language Server
Protocol over its standard input and output:

| Question | Request of the protocol |
|---|---|
| `definitions` | `textDocument/definition` |
| `changed` | `workspace/didChangeWatchedFiles` |

Before each question about a file the server gets the file's present text
(`textDocument/didOpen`, and `didClose` after the answer), so the answer is about the file as
it is on disk now, also when it changed since the server read it.

Two things were measured with basedpyright 1.40.2 on calu's own code and shaped this module
(`45923e43:agent/records/notes/spike-results.md`, "The reference index"):

- A server that has not finished reading the project answers with an empty list and no
  error. So the navigator is only `ready` after the server showed that it has read the
  project. basedpyright shows it with a log message (`ready_log`). Other servers show it by
  the rule `calu.refindex.servers` names for them (`ready_rule`). The client keeps what the rules
  read: log messages, work-done progress (`$/progress`) and status notifications.
- For about two seconds after it was told about a new file, the server still answers without
  it. So after `changed` the next `start` waits until `SETTLE_S` has passed.

Safety: the server reads files that the supervised coding agent writes. This module runs the
command it is given and nothing more. Whoever creates the navigator decides which user and
which sandbox the server runs in.
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote, urlparse

from calu import debuglog
from calu.refindex.launch import Launch, Launcher, plain
from calu.refindex.servers import ServerKind

BASEDPYRIGHT = ("basedpyright-langserver", "--stdio")
"""The command of the Python language server the index was measured with."""

BASEDPYRIGHT_READY = r"Found \d+ source files?"
"""The log message with which basedpyright and pyright say that they have read the project."""

START_TIMEOUT_S = 60.0
"""Longest wait for the server's answer to `initialize` and for its ready message."""

FIRST_PROGRESS_S = 10.0
"""Rule "progress": how long a started server may take to report its first work. A server
that reports none in that time is not waited for any longer; it stays not ready until it
reports work that ends."""

QUIET_S = 3.0
"""Rule "progress": how long after the end of its last reported work a server must report no
new work before it counts as ready. Servers report their work in stages (load, then index),
with a moment between them in which no progress is open."""

POLL_S = 0.2
"""How often a wait for the server's readiness looks at the clock."""

REQUEST_TIMEOUT_S = 30.0
"""Longest wait for the answer to one request."""

REAP_WAIT_S = 5.0
"""How long the reader thread waits for the server process to end after its output ended."""

SETTLE_S = 2.0
"""How long the server is left alone after files were announced as changed: it rebuilds its
file list in the background and reports no end of that (measured: a new file was seen 2 s
after the notification, not at once)."""

LANGUAGE_IDS: Mapping[str, str] = {
    ".tsx": "typescriptreact",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascriptreact",
    ".c": "c",
}
"""The protocol's language id of the file endings whose id is not their server's main one
(`ServerKind.language`)."""


@dataclass(frozen=True)
class Position:
    """A position in a file: where a name begins."""

    path: str
    """The file, relative to the project directory. For a position outside the project (a
    library, the standard library) the absolute path, and `outside` is True."""
    line: int
    """The line (1-based)."""
    column: int
    """The column of the name's first character (0-based)."""
    outside: bool = False
    """True for a position that is not in the project directory."""


class LspError(Exception):
    """The language server cannot be started, did not answer, or answered with an error."""


@dataclass
class LspClient:
    """One language server process and the JSON-RPC conversation with it.

    A thread reads the server's messages. Requests of the server to the client are answered
    with empty results (`workspace/configuration`: one null per item), so that the server
    does not wait for an editor.
    """

    command: tuple[str, ...]
    root: Path
    launch: Launch | None = None
    """How the process is started (`calu.refindex.launch`); None starts `command` as it is,
    with calu's environment."""
    _process: subprocess.Popen[bytes] | None = field(default=None, init=False, repr=False)
    _next_id: int = field(default=0, init=False, repr=False)
    _answers: dict[int, dict[str, Any]] = field(default_factory=dict, init=False, repr=False)
    _changed: threading.Condition = field(default_factory=threading.Condition, init=False)
    _logs: list[str] = field(default_factory=list, init=False, repr=False)
    _ended: bool = field(default=False, init=False, repr=False)
    _open: set[str] = field(default_factory=set, init=False, repr=False)
    """The tokens of the work-done progresses that began and did not end."""
    _progress_ended: int = field(default=0, init=False, repr=False)
    _progress_at: float = field(default=0.0, init=False, repr=False)
    """When a progress was last created, begun or ended (`time.monotonic`)."""
    _progress_seen: bool = field(default=False, init=False, repr=False)
    _last: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    """Per notification method other than logs and progress: the parameters of the last one."""
    _seen: set[str] = field(default_factory=set, init=False, repr=False)
    """Every such notification that came, as its method and, if its parameters have a
    `type`, also as "<method>:<type>"."""

    def start(self) -> None:
        """Start the server process and the thread that reads its messages.

        Side effects: starts `command` in `root` with its error output discarded, or the
        command line and options of `launch` if one is given.

        Raises:
            LspError: If the command cannot be started.
        """
        launch = self.launch or Launch(self.command)
        try:
            # The options never switch the pipes to text mode; the cast says so.
            self._process = cast(
                "subprocess.Popen[bytes]",
                subprocess.Popen(
                    launch.command,
                    cwd=self.root,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    **launch.options,
                ),
            )
        except OSError as exc:
            raise LspError(f"{self.command[0]} could not be started ({exc}).") from exc
        threading.Thread(target=self._read, daemon=True).start()

    @property
    def ended(self) -> bool:
        """Say whether the server can no longer answer.

        Returns:
            True if the server's output ended or could not be read, or its process has
            exited. False before `start` and after `close`, when there is no process.
        """
        process = self._process
        if process is None:
            return False
        with self._changed:
            return self._ended or process.poll() is not None

    def close(self) -> None:
        """End the server process: `shutdown`, `exit`, then kill it if it is still there.

        Side effects: ends the child process and closes the pipe to it. Never raises.
        """
        process = self._process
        if process is None:
            return
        self._process = None
        try:
            self.request("shutdown", None, timeout=3.0, process=process)
            self._send({"jsonrpc": "2.0", "method": "exit"}, process)
            process.wait(timeout=3.0)
        except LspError, OSError, subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        try:
            # Closing the pipe here avoids a broken-pipe warning when the object is freed.
            if process.stdin is not None:
                process.stdin.close()
        except OSError:
            pass

    def request(
        self,
        method: str,
        params: Any,
        timeout: float = REQUEST_TIMEOUT_S,
        process: subprocess.Popen[bytes] | None = None,
    ) -> Any:
        """Send one request and wait for its answer.

        At level DEBUG the current debug log names the method and how long the answer took,
        or that it failed (`calu.debuglog`).

        Args:
            method: The protocol method.
            params: Its parameters.
            timeout: Longest wait in seconds.
            process: The process to write to; None for the running one.

        Returns:
            The `result` of the answer.

        Raises:
            LspError: If the server is not running, ends, answers with an error or does not
                answer in time.
        """
        process = process or self._process
        if process is None:
            raise LspError("The language server is not running.")
        with self._changed:
            self._next_id += 1
            number = self._next_id
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": number, "method": method}
        if params is not None:
            # A request without parameters has no `params` member: TypeScript 7's server
            # refuses `shutdown` with `"params": null` (measured 2026-12-05).
            message["params"] = params
        self._send(message, process)
        dlog = debuglog.current()
        started = time.monotonic()
        end = started + timeout
        with self._changed:
            while number not in self._answers:
                left = end - time.monotonic()
                if self._ended or left <= 0:
                    why = "ended" if self._ended else "did not answer in time"
                    dlog.debug(f"language server: {method}: {why}", time.monotonic() - started)
                    raise LspError(f"The language server {why} ({method}).")
                self._changed.wait(left)
            answer = self._answers.pop(number)
        failed = " failed" if "error" in answer else ""
        dlog.debug(f"language server: {method}{failed}", time.monotonic() - started)
        if "error" in answer:
            raise LspError(f"{method}: {json.dumps(answer['error'])[:300]}")
        return answer.get("result")

    def notify(self, method: str, params: Any) -> None:
        """Send one notification.

        Args:
            method: The protocol method.
            params: Its parameters.

        Raises:
            LspError: If the server is not running or cannot be written to.
        """
        if self._process is None:
            raise LspError("The language server is not running.")
        self._send({"jsonrpc": "2.0", "method": method, "params": params}, self._process)

    def wait_for_log(self, pattern: str, timeout: float) -> bool:
        """Wait until the server has logged a message that matches `pattern`.

        Args:
            pattern: A regular expression, searched in each `window/logMessage`.
            timeout: Longest wait in seconds.

        Returns:
            True if such a message came, also before the call; False if the time ran out or
            the server ended.
        """
        wanted = re.compile(pattern)
        end = time.monotonic() + timeout
        with self._changed:
            while not any(wanted.search(text) for text in self._logs):
                left = end - time.monotonic()
                if self._ended or left <= 0:
                    return False
                self._changed.wait(left)
        return True

    def logged(self, pattern: str) -> bool:
        """Say whether the server has logged a message that matches `pattern`.

        Args:
            pattern: A regular expression, searched in each `window/logMessage`.

        Returns:
            True if such a message came.
        """
        wanted = re.compile(pattern)
        with self._changed:
            return any(wanted.search(text) for text in self._logs)

    def wait_until(self, holds: Callable[[], bool], timeout: float) -> bool:
        """Wait until a condition about the server's messages holds.

        The condition is asked again after every message of the server, and at least every
        `POLL_S`, so it may depend on the time.

        Args:
            holds: The condition; it may call the client's own methods.
            timeout: Longest wait in seconds.

        Returns:
            True as soon as the condition holds; False if the time ran out or the server
            ended first.
        """
        end = time.monotonic() + timeout
        with self._changed:
            while not holds():
                left = end - time.monotonic()
                if self._ended or left <= 0:
                    return False
                self._changed.wait(min(left, POLL_S))
        return True

    def progress_open(self) -> int:
        """Count the work-done progresses the server began and did not end.

        Returns:
            Their number.
        """
        with self._changed:
            return len(self._open)

    def progress_seen(self) -> bool:
        """Say whether the server ever created or began a work-done progress.

        Returns:
            True if it did.
        """
        with self._changed:
            return self._progress_seen

    def progress_done(self, quiet: float) -> bool:
        """Say whether the server's reported work is over.

        Args:
            quiet: How long ago the last progress must have been created, begun or ended,
                in seconds.

        Returns:
            True if at least one work-done progress ended, none is open, and the last
            progress message is at least `quiet` old.
        """
        with self._changed:
            return (
                self._progress_ended > 0
                and not self._open
                and time.monotonic() - self._progress_at >= quiet
            )

    def last(self, method: str) -> Any:
        """Return the parameters of the last notification of one method.

        Args:
            method: The notification's method; not a log message and not a progress.

        Returns:
            Its parameters; None if none came.
        """
        with self._changed:
            return self._last.get(method)

    def seen(self, what: str) -> bool:
        """Say whether a notification came.

        Args:
            what: A method, or "<method>:<type>" for a notification whose parameters have
                that `type`.

        Returns:
            True if one came.
        """
        with self._changed:
            return what in self._seen

    def _note(self, method: str, params: Any) -> None:
        """Keep what a notification or a request of the server says about its state.

        Args:
            method: The message's method.
            params: Its parameters.
        """
        values: dict[str, Any] = params if isinstance(params, dict) else {}
        with self._changed:
            if method == "window/logMessage":
                self._logs.append(str(values.get("message", "")))
            elif method == "window/workDoneProgress/create":
                self._progress_seen = True
                self._progress_at = time.monotonic()
            elif method == "$/progress":
                value = values.get("value")
                kind = value.get("kind") if isinstance(value, dict) else None
                token = json.dumps(values.get("token"))
                if kind == "begin":
                    self._open.add(token)
                    self._progress_seen = True
                    self._progress_at = time.monotonic()
                elif kind == "end":
                    # Only a progress that began counts as ended work; other `$/progress`
                    # messages are partial results of requests.
                    if token in self._open:
                        self._open.discard(token)
                        self._progress_ended += 1
                    self._progress_at = time.monotonic()
            else:
                self._last[method] = params
                self._seen.add(method)
                kind = values.get("type")
                if isinstance(kind, str):
                    self._seen.add(f"{method}:{kind}")
            self._changed.notify_all()

    def _send(self, message: dict[str, Any], process: subprocess.Popen[bytes]) -> None:
        """Write one framed message to the server.

        Args:
            message: The JSON-RPC message.
            process: The server process.

        Raises:
            LspError: If the server's input is closed.
        """
        body = json.dumps(message).encode()
        try:
            assert process.stdin is not None
            process.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
            process.stdin.flush()
        except (OSError, ValueError) as exc:
            raise LspError(f"The language server cannot be written to ({exc}).") from exc

    def _read(self) -> None:
        """Read the server's messages until its output ends (the reader thread).

        Side effects: stores answers and log messages. Stores what the other notifications
        say about the server's state (`_note`). Answers the server's own requests. Sets
        `_ended` at the end of the output or at a message that cannot be read. At
        the end of the output it also waits up to `REAP_WAIT_S` for the process to end, so
        that a server that ended by itself does not stay a zombie until `close`.
        """
        process = self._process
        assert process is not None and process.stdout is not None
        try:
            while True:
                length = 0
                while line := process.stdout.readline().strip():
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":", 1)[1])
                if not length:
                    break
                message = json.loads(process.stdout.read(length))
                if "method" in message and "id" in message:
                    self._note(str(message["method"]), message.get("params"))
                    items = (message.get("params") or {}).get("items") or []
                    result = [None] * len(items) if items else None
                    self._send({"jsonrpc": "2.0", "id": message["id"], "result": result}, process)
                elif "method" in message:
                    self._note(str(message["method"]), message.get("params"))
                elif "id" in message:
                    with self._changed:
                        self._answers[message["id"]] = message
                        self._changed.notify_all()
        except OSError, ValueError, LspError:
            pass
        with self._changed:
            self._ended = True
            self._changed.notify_all()
        try:
            process.wait(timeout=REAP_WAIT_S)
        except subprocess.TimeoutExpired:
            pass  # still running with its output closed; `close` kills it


@dataclass
class LspNavigator:
    """One language server of one project directory (see the module docstring).

    The server is started by `start` and kept until `close`. The methods block; they must not
    be called from two threads at once.
    """

    root: Path
    """The project directory."""
    command: tuple[str, ...] = BASEDPYRIGHT
    """The server's command line; it must speak the protocol on stdin and stdout."""
    ready_log: str = BASEDPYRIGHT_READY
    """A regular expression for the log message with which the server says that it has read
    the project, for the rule "log"; "" for a server without such a message."""
    language: str = "python"
    """The protocol's language id of the files the server reads."""
    suffixes: tuple[str, ...] = (".py", ".pyi")
    """The endings of the file names the server understands."""
    launcher: Launcher = plain
    """Decides how the server process is started (`calu.refindex.launch`): `plain` as calu's
    own process would start it, `confined` as the session's user and in a sandbox where that
    is possible."""
    ready_rule: str = ""
    """How the server shows that it has read the project: one of
    `calu.refindex.servers.READY_RULES`, which explains each. "" means "log" if `ready_log`
    is set, else that the server is never `ready`."""
    init_options: Mapping[str, Any] = field(default_factory=dict[str, Any])
    """The `initializationOptions` of the `initialize` request; none are sent if empty."""
    launched: Launch | None = field(default=None, init=False)
    """How the server was started at the last `start`; None before the first."""
    _client: LspClient | None = field(default=None, init=False, repr=False)
    _gave_up: bool = field(default=False, init=False, repr=False)
    """True after a wait for readiness ran out: `start` does not wait again until the server
    was seen ready."""
    _retired: bool = field(default=False, init=False, repr=False)
    _quiet_until: float = field(default=0.0, init=False, repr=False)

    @property
    def ready(self) -> bool:
        """Say whether the server was started and shows, by its rule, that it has read the project.

        The answer is about now. A server that was ready is not ready while it reports new
        work (the rules that look at progress or at a status). So a caller that dismisses a
        place on an answer asks this before the question and after the answer. A server that
        ended by itself is not noticed here: its earlier messages count until the next `start`.

        Returns:
            True when both hold (`calu.refindex.servers`, the table of the rules).
        """
        client = self._client
        if client is None:
            return False
        rule = self.ready_rule or ("log" if self.ready_log else "")
        if rule == "log":
            return bool(self.ready_log) and client.logged(self.ready_log)
        if rule == "tsserver":
            return client.seen("$/typescriptVersion") and client.progress_open() == 0
        if rule == "tsgo":
            return client.progress_open() == 0
        if rule == "rust-analyzer":
            status = client.last("experimental/serverStatus")
            return (
                isinstance(status, dict)
                and status.get("quiescent") is True
                and status.get("health") == "ok"
            )
        if rule == "jdtls":
            return client.seen("language/status:ServiceReady") and client.progress_open() == 0
        if rule == "progress":
            return client.progress_done(QUIET_S)
        return False

    def covers(self, path: str) -> bool:
        """Say whether the server understands a file, by the ending of its name.

        Args:
            path: The file, relative to the project directory.

        Returns:
            True if the name ends with one of `suffixes`.
        """
        return path.endswith(self.suffixes)

    def start(self) -> None:
        """Start and initialize the server if it does not run, then wait for it to be ready.

        Side effects: starts the process, sends `initialize` and `initialized`, and waits up
        to `START_TIMEOUT_S` for the answer to `initialize`. Then it waits for the server to
        be `ready`. With the rule "progress" it first waits up to `FIRST_PROGRESS_S` for the
        server to report work, and gives up if none came; once work was reported, it waits
        up to `START_TIMEOUT_S` more. With any other rule it waits up to `START_TIMEOUT_S`.
        A server that is not ready then keeps running. Later calls do not wait for it again.
        Once it was seen ready, a call waits again while the server reports new work. A
        server without a rule is not waited for. Also waits until `SETTLE_S` after the last
        `changed`. A server that ended by itself since the last call (`LspClient.ended`) is
        closed and started again. Inside a sandbox, and when the server runs as another user
        than calu's process, the `initialize` request names no process (`_watched_pid`), so
        the server does not end when calu's process ends. The current debug log
        (`calu.debuglog`) gets the start of the process at level INFO, and a warning when
        the server had ended. At level DEBUG it gets the wait for the server's readiness
        with its duration, and the settling time.

        Raises:
            LspError: If the server is not installed, cannot be started, does not answer
                `initialize`, or was retired (`retire`).
        """
        if self._retired:
            raise LspError(f"The language server {self.command[0]} was stopped for good.")
        dlog = debuglog.current()
        name = f"language server {self.command[0]} in {self.root}"
        if self._client is not None and self._client.ended:
            dlog.warning(f"{name}: it ended by itself and is started again")
            self.close()
        if self._client is None:
            if shutil.which(self.command[0]) is None:
                raise LspError(f"The language server {self.command[0]} is not installed.")
            dlog.info(f"{name}: starts")
            self.launched = self.launcher(self.command, self.root)
            client = LspClient(self.command, self.root, self.launched)
            client.start()
            try:
                client.request("initialize", self._initialize(), timeout=START_TIMEOUT_S)
                client.notify("initialized", {})
            except LspError:
                client.close()
                raise
            self._client = client
            self._gave_up = False
        with dlog.timed(f"{name}: waiting until it is ready"):
            self._await_ready(self._client)
        wait = self._quiet_until - time.monotonic()
        if wait > 0:
            dlog.debug(f"{name}: waiting {wait:.3f} s after the last change")
            time.sleep(wait)

    def _await_ready(self, client: LspClient) -> None:
        """Wait for the server to be ready, as `start` says.

        Side effects: blocks up to `START_TIMEOUT_S`, and with the rule "progress" up to
        `FIRST_PROGRESS_S` before that; sets `_gave_up` when a wait ran out and clears it
        when the server is ready.

        Args:
            client: The running server.
        """
        rule = self.ready_rule or ("log" if self.ready_log else "")
        if not rule:
            return
        if self.ready:
            self._gave_up = False
            return
        if self._gave_up:
            return
        if rule == "progress" and not client.wait_until(client.progress_seen, FIRST_PROGRESS_S):
            self._gave_up = True
            return
        self._gave_up = not client.wait_until(lambda: self.ready, START_TIMEOUT_S)

    def definitions(self, at: Position) -> list[Position]:
        """List where the name at `at` is defined.

        Args:
            at: The position of a name.

        Returns:
            The definitions, inside or outside the project.

        Raises:
            LspError: If the server is not running (`start` starts it), the file cannot be
                read or the server fails.
        """
        return self._positions(self._ask("textDocument/definition", at))

    def changed(self, paths: list[str]) -> None:
        """Tell the server that files were written, created or deleted.

        Side effects: sends `workspace/didChangeWatchedFiles` if the server runs; the next
        `start` waits until `SETTLE_S` after now. A server that cannot be told is stopped,
        and the next `start` starts it again. `definitions` neither waits nor starts the
        server, so call `start` before the next question. Never raises.

        Args:
            paths: The files, relative to the project directory.
        """
        client = self._client
        if client is None or not paths:
            return
        changes = [
            {"uri": (self.root / name).as_uri(), "type": 2 if (self.root / name).exists() else 3}
            for name in paths
        ]
        try:
            client.notify("workspace/didChangeWatchedFiles", {"changes": changes})
        except LspError:
            self.close()
        self._quiet_until = time.monotonic() + SETTLE_S

    def close(self) -> None:
        """Stop the server, if it runs. Never raises."""
        if self._client is not None:
            self._client.close()
        self._client = None

    def retire(self) -> None:
        """Stop the server for good: a later `start` fails instead of starting it again.

        For an owner that stops the server of a checkout it no longer works in. A task may
        still hold the navigator. Its next `start` then gets an error. So the task cannot
        start a process that nobody would stop. Never raises.
        """
        self._retired = True
        self.close()

    def _watched_pid(self) -> int | None:
        """Return the process the server is told to watch, if it can watch calu's.

        A server ends when the process its client names is gone. It finds that out by
        sending signal 0 to the process, and takes every error for "gone".

        Returns:
            calu's process id. None in two cases, in which the server would end although
            calu runs. Inside a sandbox with its own process namespace the server cannot
            see calu's process. A server that was started as another user than calu's
            process (`Launch.options` names a `user` that is not calu's) may not signal
            it: basedpyright ended within 6 s under `calu serve --user` (measured
            2026-12-10). Such a server ends when its input closes.
        """
        launched = self.launched
        if launched is not None:
            if launched.sandboxed or launched.options.get("user") not in (None, os.getuid()):
                return None
        return os.getpid()

    def _initialize(self) -> dict[str, Any]:
        """Build the parameters of the `initialize` request.

        Returns:
            The process id for the server to watch (`_watched_pid`), the project directory
            and `init_options` if there are any. The client's capabilities name the request
            the navigator uses. They also ask for work-done progress and for rust-analyzer's
            status notification, which `ready` reads.
        """
        options = {"initializationOptions": dict(self.init_options)} if self.init_options else {}
        return {
            **options,
            "processId": self._watched_pid(),
            "rootUri": self.root.as_uri(),
            "workspaceFolders": [{"uri": self.root.as_uri(), "name": self.root.name}],
            "capabilities": {
                "textDocument": {"definition": {}},
                "workspace": {"workspaceFolders": True},
                "window": {"workDoneProgress": True},
                "experimental": {"serverStatusNotification": True},
            },
        }

    def _id_of(self, path: str) -> str:
        """Return the protocol's language id of one file.

        One server reads several languages that the protocol tells apart. TypeScript's
        server parses a file by the id it is opened with.

        Args:
            path: The file's name or path.

        Returns:
            The id in `LANGUAGE_IDS` for the file's ending; `language` for any other ending.
        """
        return LANGUAGE_IDS.get(os.path.splitext(path)[1], self.language)

    def _client_or_fail(self) -> LspClient:
        """Return the running server.

        Returns:
            The client.

        Raises:
            LspError: If the server was not started.
        """
        if self._client is None:
            raise LspError("The language server is not running.")
        return self._client

    def _ask(self, method: str, at: Position, extra: dict[str, Any] | None = None) -> Any:
        """Ask one question about a position, with the file's present text sent first.

        Side effects: `textDocument/didOpen` with the file's text before the request and
        `textDocument/didClose` after it.

        Args:
            method: The protocol method.
            at: The position.
            extra: Further parameters of the request.

        Returns:
            The `result` of the answer.

        Raises:
            LspError: If the file cannot be read or the server fails.
        """
        client = self._client_or_fail()
        uri = (self.root / at.path).as_uri()
        try:
            text = (self.root / at.path).read_text("utf-8", errors="replace")
        except OSError as exc:
            raise LspError(f"{at.path} cannot be read ({exc}).") from exc
        document = {"uri": uri, "languageId": self._id_of(at.path), "version": 1, "text": text}
        client.notify("textDocument/didOpen", {"textDocument": document})
        try:
            return client.request(
                method,
                {
                    "textDocument": {"uri": uri},
                    "position": {"line": at.line - 1, "character": at.column},
                    **(extra or {}),
                },
            )
        finally:
            client.notify("textDocument/didClose", {"textDocument": {"uri": uri}})

    def _positions(self, answer: Any) -> list[Position]:
        """Turn the locations of an answer into positions.

        Args:
            answer: A `Location`, a `LocationLink`, a list of them, or null.

        Returns:
            One position per location with a file URI; a location outside the project gets
            its absolute path and `outside` set.
        """
        items = answer if isinstance(answer, list) else [answer] if answer else []
        found: list[Position] = []
        for item in items:
            uri = item.get("uri") or item.get("targetUri") or ""
            span = item.get("range") or item.get("targetSelectionRange") or {}
            parsed = urlparse(uri)
            if parsed.scheme != "file" or "start" not in span:
                continue
            line, column = int(span["start"]["line"]) + 1, int(span["start"]["character"])
            path = Path(unquote(parsed.path)).resolve()
            try:
                found.append(Position(str(path.relative_to(self.root.resolve())), line, column))
            except ValueError:
                found.append(Position(str(path), line, column, outside=True))
        return found


def kind_navigator(
    root: Path,
    kind: ServerKind,
    command: tuple[str, ...],
    launcher: Launcher = plain,
) -> LspNavigator:
    """Build the navigator on a known language server (`calu.refindex.servers`).

    Args:
        root: The checkout's root.
        kind: The server, for its language, file endings, readiness rule and options.
        command: The command line to start (`find_server`), which may name the program by
            its path.
        launcher: Decides how the server process is started; `calu.refindex.launch.confined`
            starts it inside a sandbox where it can.

    Returns:
        The navigator; the server starts with `LspNavigator.start`.
    """
    return LspNavigator(
        root,
        command,
        kind.ready_log,
        kind.language,
        kind.suffixes,
        launcher=launcher,
        ready_rule=kind.ready_rule,
        init_options=kind.init_options,
    )
