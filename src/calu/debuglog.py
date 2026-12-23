"""calu's debug log: chosen events of a session with their times, written to one file.

The log shows where a session spends its time: when calu found a file modified, when a
honesty review became due, started and ended, when a checker or a reviewer was started and
when it answered, and, at the most verbose level, how long each phase and each program call
took. The settings `debug_log.level` and `debug_log.path` choose the level and the file. A
session reads them when it starts and keeps them until it ends.

Levels, from quiet to verbose. Each level writes what the levels above it in this table
write, and more:

    OFF      nothing; the file is not opened
    WARNING  failures: a review that failed, a model call that raised, a program calu runs
             that could not start
    INFO     the events: a file found modified, a review due, started and finished, a
             checker or reviewer started and returned, a tool call and its decision
    DEBUG    durations ("took 1.234 s"), the phases of a review, every model call, the
             arguments of Claude's tool calls, and every program calu runs itself with its
             arguments, working directory, exit code and duration

One line per event:

    2026-12-07 14:03:12.345 INFO    shop  honesty: review started: 1 file(s) to judge
    <local time, ms>        <level> <the session's folder>  <text> [(took 1.234 s)]

The module does not use the `logging` package. Libraries log through that package, and
none of their records reaches this file.

Code reaches the log of its session with `current()`. A session makes its log current
with `use` at its entry points: its run, the hook of a tool call, the handling of a tool
result, its honesty review jobs and its background tasks (`calu.session.events._tracked`).
Tasks and worker threads started from there inherit it (a context variable). Code that runs
outside these points gets `OFF` and writes nothing.

The file is created with mode 0600 in a directory with mode 0700, since it holds Claude's
command lines and the paths of the project. By default it is `trace.log` next to calu's own
log, in a directory that Claude Code's sandbox hides from Claude's commands (`default_path`).
The sessions of one process that name the same file share one open handle. The session
never sends a line of the log to Claude.
"""

import contextlib
import os
import subprocess
import threading
import time
from collections.abc import Generator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum
from pathlib import Path
from typing import Any, TextIO

ARGUMENT_CHARS = 2_000
"""Longest text of a program's argument list or of a tool call's input in one line; the
rest is cut and marked with "…"."""


class Level(IntEnum):
    """How much the debug log writes. A higher value writes more."""

    OFF = 0
    WARNING = 1
    INFO = 2
    DEBUG = 3


class _Writer:
    """One open log file, shared by the sessions of the process that name it."""

    def __init__(self, path: Path) -> None:
        """Open `path` for appending, and create it and its directory if needed.

        Side effects: creates the directory with mode 0700 and the file with mode 0600 when
        they do not exist. Existing modes are left as they are.

        Args:
            path: The file, absolute.

        Raises:
            OSError: If the directory or the file cannot be created or opened.
        """
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        self.stream: TextIO = os.fdopen(descriptor, "a", encoding="utf-8", errors="replace")
        self.lock = threading.Lock()

    def write(self, line: str) -> None:
        """Append one line and flush it, so that a reader sees it at once.

        Errors of the write are dropped: a full disk must not stop a session.

        Args:
            line: The line without its line end.
        """
        with self.lock, contextlib.suppress(OSError, ValueError):
            self.stream.write(line + "\n")
            self.stream.flush()


_writers: dict[Path, _Writer] = {}
"""The open files of this process, by absolute path."""

_writers_lock = threading.Lock()
"""Guards `_writers`."""


def _writer(path: Path) -> _Writer:
    """Return the shared writer of `path`, opening the file the first time.

    Args:
        path: The file, absolute.

    Returns:
        The writer.

    Raises:
        OSError: As `_Writer`.
    """
    with _writers_lock:
        writer = _writers.get(path)
        if writer is None:
            writer = _writers[path] = _Writer(path)
        return writer


@dataclass
class DebugLog:
    """The debug log of one session: its level, its file and the label of its lines.

    A log at `Level.OFF` has no file and writes nothing; every method then returns at once.
    """

    level: Level = Level.OFF
    """The most verbose kind of line that is written."""
    label: str = ""
    """What names the session in each line: its folder's name."""
    _writer: _Writer | None = field(default=None, repr=False)

    @property
    def warning_on(self) -> bool:
        """Say whether warnings are written.

        Returns:
            True from level WARNING on.
        """
        return self.level >= Level.WARNING and self._writer is not None

    @property
    def info_on(self) -> bool:
        """Say whether events are written.

        Returns:
            True from level INFO on.
        """
        return self.level >= Level.INFO and self._writer is not None

    @property
    def debug_on(self) -> bool:
        """Say whether durations and the details of level DEBUG are written.

        Returns:
            True at level DEBUG.
        """
        return self.level >= Level.DEBUG and self._writer is not None

    def write(self, level: Level, text: str, took: float | None = None) -> None:
        """Write one line if the log's level includes `level`.

        Args:
            level: The kind of line: WARNING, INFO or DEBUG.
            text: What happened, on one line; line breaks are replaced by spaces.
            took: A duration in seconds. It is added as "(took 1.234 s)" at level DEBUG
                only; the other levels leave it out.
        """
        writer = self._writer
        if writer is None or level > self.level or level is Level.OFF:
            return
        now = datetime.now()
        stamp = now.strftime("%Y-%m-%d %H:%M:%S.") + f"{now.microsecond // 1000:03d}"
        line = f"{stamp} {level.name:<7} {self.label}  {' '.join(text.split())}"
        if took is not None and self.level >= Level.DEBUG:
            line += f" (took {took:.3f} s)"
        writer.write(line)

    def warning(self, text: str, took: float | None = None) -> None:
        """Write a failure at level WARNING.

        Args:
            text: What failed.
            took: How long it ran before it failed, in seconds; written at level DEBUG.
        """
        self.write(Level.WARNING, text, took)

    def info(self, text: str, took: float | None = None) -> None:
        """Write an event at level INFO.

        Args:
            text: What happened.
            took: How long it took, in seconds; written at level DEBUG.
        """
        self.write(Level.INFO, text, took)

    def debug(self, text: str, took: float | None = None) -> None:
        """Write a detail at level DEBUG.

        Args:
            text: What happened.
            took: How long it took, in seconds.
        """
        self.write(Level.DEBUG, text, took)

    @contextlib.contextmanager
    def timed(self, text: str, level: Level = Level.DEBUG) -> Generator[None]:
        """Measure a block and write its end with its duration.

        At level DEBUG a line "<text>: start" is written first, so that a block that never
        ends shows in the file. The end is written at `level` as "<text>: done". A block
        that raises writes "<text>: failed: <error type>" at WARNING and lets the error
        through. A cancelled block writes "<text>: cancelled" at DEBUG.

        Args:
            text: What the block does.
            level: The level of the end line.

        Yields:
            Nothing; the block runs inside.
        """
        if self._writer is None:
            yield
            return
        self.debug(f"{text}: start")
        started = time.monotonic()
        try:
            yield
        except BaseException as exc:
            if isinstance(exc, Exception):
                self.warning(f"{text}: failed: {type(exc).__name__}", time.monotonic() - started)
            else:
                self.debug(f"{text}: cancelled", time.monotonic() - started)
            raise
        self.write(level, f"{text}: done", time.monotonic() - started)


OFF = DebugLog()
"""The log that writes nothing: what `current` returns outside a session."""

_current: ContextVar[DebugLog] = ContextVar("calu_debug_log", default=OFF)
"""The log of the session whose code runs in this task or thread."""


def parse_level(name: str) -> Level:
    """Turn a level's name into the level.

    Args:
        name: "OFF", "WARNING", "INFO" or "DEBUG", in any capitalization.

    Returns:
        The level.

    Raises:
        ValueError: For any other name.
    """
    try:
        return Level[name.strip().upper()]
    except KeyError:
        raise ValueError(f"unknown debug log level {name!r}") from None


def default_path() -> Path:
    """Return where the debug log goes when `debug_log.path` is blank.

    Returns:
        The path of the file `trace.log` next to the log of `calu run` and `calu serve`
        (`calu.logfile.log_path`), that is `$XDG_STATE_HOME/calu/log/trace.log`. Its
        directory is one of calu's own, which Claude Code's sandbox hides from Claude's
        commands. The path is not created.
    """
    from calu.logfile import log_path

    return log_path("trace")


def open_log(level: str, path: str, label: str) -> DebugLog:
    """Create the debug log of a session.

    Side effects: unless the level is OFF, opens the file for appending (`_Writer`), and
    creates it and its directory if needed. A `~` at the start of `path` is the home of the
    user calu runs as.

    Args:
        level: The level's name (`parse_level`).
        path: The file; blank for `default_path()`. Absolute after `~` is expanded, or
            relative to calu's working directory.
        label: The name of the session in each line.

    Returns:
        The log. For level OFF it is a log without a file, which writes nothing.

    Raises:
        ValueError: If `level` names no level.
        OSError: If the file cannot be opened.
    """
    chosen = parse_level(level)
    if chosen is Level.OFF:
        return DebugLog(label=label)
    file = default_path() if not path.strip() else Path(os.path.abspath(Path(path).expanduser()))
    return DebugLog(level=chosen, label=label, _writer=_writer(file))


def current() -> DebugLog:
    """Return the debug log of the session whose code runs now.

    Returns:
        The log made current with `use`, or `OFF` outside every session.
    """
    return _current.get()


@contextlib.contextmanager
def use(log: DebugLog) -> Generator[DebugLog]:
    """Make `log` the current one for a block, and restore the one before afterwards.

    Tasks and worker threads started inside the block keep it after the block ends.

    Args:
        log: The session's log.

    Yields:
        `log`.
    """
    token = _current.set(log)
    try:
        yield log
    finally:
        _current.reset(token)


def cut(text: str, limit: int = ARGUMENT_CHARS) -> str:
    """Shorten a text for a line of the log.

    Args:
        text: The text.
        limit: Its longest length.

    Returns:
        `text`, or its first `limit` characters followed by "…".
    """
    return text if len(text) <= limit else text[:limit] + "…"


def run(args: Sequence[str | os.PathLike[str]], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """Run a program with `subprocess.run`, and log the call in the current debug log.

    At level DEBUG a line names the arguments, the working directory, the exit code and the
    duration. A program that could not be started or that ran over its timeout is written
    at WARNING, and its error is raised unchanged. The program's output is not written.

    Args:
        args: The program and its arguments.
        **kwargs: Passed on to `subprocess.run` unchanged (`cwd`, `capture_output`, `check`,
            `timeout` and the rest).

    Returns:
        What `subprocess.run` returns.

    Raises:
        subprocess.CalledProcessError: With `check=True`, for an exit code other than 0.
        subprocess.TimeoutExpired: If `timeout` passed.
        OSError: If the program could not be started.
    """
    log = current()
    if not log.warning_on:
        return subprocess.run(args, **kwargs)
    command = cut(" ".join(str(arg) for arg in args))
    where = f"program: {command} in {kwargs.get('cwd') or os.getcwd()}"
    started = time.monotonic()
    try:
        done = subprocess.run(args, **kwargs)
    except subprocess.CalledProcessError as exc:
        log.debug(f"{where}: exit code {exc.returncode}", time.monotonic() - started)
        raise
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning(f"{where}: {type(exc).__name__}", time.monotonic() - started)
        raise
    log.debug(f"{where}: exit code {done.returncode}", time.monotonic() - started)
    return done


def describe_input(tool: str, data: Mapping[str, Any]) -> str:
    """Describe a tool call's input for a line at level DEBUG.

    Args:
        tool: The tool's name.
        data: The tool call's input.

    Returns:
        `<tool> <key>=<value>` for the first of `command`, `file_path`, `path`, `pattern`,
        `url` and `description` that is a non-empty string; the other fields are left out.
        Without any of them, the tool's name and the whole input. A text longer than
        `ARGUMENT_CHARS` is cut (`cut`).
    """
    for key in ("command", "file_path", "path", "pattern", "url", "description"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return cut(f"{tool} {key}={value}")
    return cut(f"{tool} {dict(data)}")
