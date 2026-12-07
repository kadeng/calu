"""Tests of calu's debug log (`calu.debuglog`).

They check the levels, the file, the current log and the lines a session writes. The tests
write only below `tmp_path`.
"""

import re
import stat
import sys
from pathlib import Path

import anyio
import pytest

from calu import debuglog
from calu.config import Config, DebugLogConfig
from calu.debuglog import Level, open_log
from calu.protocol.messages import ChatSendParams, TurnResult
from tests.unit.helpers import make_session

pytestmark = pytest.mark.anyio

LINE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} (WARNING|INFO|DEBUG) +demo  (.*)$")
"""A line of the log holds the time with milliseconds, the level, the label and the text."""


def lines(path: Path) -> list[tuple[str, str]]:
    """Read the log file as (level, text) pairs.

    Args:
        path: The file.

    Returns:
        One pair per line; the test fails on a line of another form.
    """
    found = []
    for line in path.read_text(encoding="utf-8").splitlines():
        matched = LINE.match(line)
        assert matched, line
        found.append((matched.group(1), matched.group(2)))
    return found


def test_the_debug_log_is_off_by_default_and_then_writes_nothing(tmp_path: Path) -> None:
    """The setting's default is OFF. A log at OFF opens no file and writes no line."""
    assert Config().debug_log == DebugLogConfig(level="OFF", path="")
    path = tmp_path / "logs" / "trace.log"
    log = open_log("OFF", str(path), "demo")
    log.warning("w")
    log.info("i")
    with log.timed("block"):
        pass
    assert not log.warning_on and not path.exists() and not path.parent.exists()


def test_each_level_writes_its_lines_and_durations_only_at_debug(tmp_path: Path) -> None:
    """WARNING writes failures only, INFO adds the events, DEBUG adds the details and the
    durations. Line breaks in a text become spaces."""
    for level, expected in (
        ("WARNING", [("WARNING", "w")]),
        ("INFO", [("WARNING", "w"), ("INFO", "i two")]),
        ("DEBUG", [("WARNING", "w (took 1.500 s)"), ("INFO", "i two"), ("DEBUG", "d")]),
    ):
        path = tmp_path / f"{level}.log"
        log = open_log(level, str(path), "demo")
        log.warning("w", 1.5)
        log.info("i\ntwo")
        log.debug("d")
        assert lines(path) == expected, level


def test_the_file_and_its_directory_are_private(tmp_path: Path) -> None:
    """The log holds commands and paths: the file has mode 0600, a new directory 0700."""
    path = tmp_path / "new" / "trace.log"
    open_log("INFO", str(path), "demo").info("x")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_a_blank_path_puts_the_log_next_to_calus_own_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blank `debug_log.path`: `trace.log` in `$XDG_STATE_HOME/calu/log/`, one of calu's own
    directories."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert debuglog.default_path() == tmp_path / "state" / "calu" / "log" / "trace.log"
    open_log("INFO", "  ", "demo").info("here")
    assert lines(tmp_path / "state" / "calu" / "log" / "trace.log") == [("INFO", "here")]


def test_an_unknown_level_is_refused() -> None:
    """A level outside OFF, WARNING, INFO and DEBUG raises; case does not matter."""
    assert debuglog.parse_level("debug") is Level.DEBUG
    with pytest.raises(ValueError, match="unknown debug log level"):
        debuglog.parse_level("TRACE")


def test_a_timed_block_writes_its_start_and_end_or_its_failure(tmp_path: Path) -> None:
    """`timed` writes "start" at DEBUG and "done" at the chosen level with the duration; a
    block that raises writes "failed" at WARNING and lets the error through."""
    path = tmp_path / "trace.log"
    log = open_log("DEBUG", str(path), "demo")
    with log.timed("plan", Level.INFO):
        pass
    with pytest.raises(KeyError), log.timed("broken"):
        raise KeyError("x")
    texts = [(level, re.sub(r"\d+\.\d{3}", "N", text)) for level, text in lines(path)]
    assert texts == [
        ("DEBUG", "plan: start"),
        ("INFO", "plan: done (took N s)"),
        ("DEBUG", "broken: start"),
        ("WARNING", "broken: failed: KeyError (took N s)"),
    ]


async def test_the_current_log_reaches_tasks_and_worker_threads_started_inside_use(
    tmp_path: Path,
) -> None:
    """`use` makes a log current for its block; a task or a worker thread started inside
    keeps it, also after the block. Outside, `current` is `OFF`."""
    log = open_log("INFO", str(tmp_path / "trace.log"), "demo")
    seen: list[debuglog.DebugLog] = []

    async def task() -> None:
        await anyio.sleep(0.01)
        seen.append(debuglog.current())

    assert debuglog.current() is debuglog.OFF
    async with anyio.create_task_group() as tg:
        with debuglog.use(log):
            tg.start_soon(task)
            seen.append(await anyio.to_thread.run_sync(debuglog.current))
        assert debuglog.current() is debuglog.OFF
    assert seen == [log, log]


def test_run_names_the_program_its_exit_code_and_duration_at_debug(tmp_path: Path) -> None:
    """`debuglog.run` behaves as `subprocess.run` and writes one DEBUG line per call; at
    level INFO it writes none."""
    path = tmp_path / "trace.log"
    program = [sys.executable, "-c", "raise SystemExit(3)"]
    with debuglog.use(open_log("DEBUG", str(path), "demo")):
        done = debuglog.run(program, cwd=tmp_path, check=False)
    with debuglog.use(open_log("INFO", str(tmp_path / "info.log"), "demo")):
        debuglog.run(program, cwd=tmp_path, check=False)
    assert done.returncode == 3
    [(level, text)] = lines(path)
    assert level == "DEBUG" and f"-c raise SystemExit(3) in {tmp_path}: exit code 3" in text
    assert re.search(r"\(took \d+\.\d{3} s\)$", text)
    assert not (tmp_path / "info.log").read_text()


def test_a_program_that_cannot_start_is_written_at_warning(tmp_path: Path) -> None:
    """A missing program raises as with `subprocess.run`, and the log names it at WARNING."""
    path = tmp_path / "trace.log"
    with debuglog.use(open_log("WARNING", str(path), "demo")), pytest.raises(OSError):
        debuglog.run([str(tmp_path / "no-such-program")], check=False)
    [(level, text)] = lines(path)
    assert level == "WARNING" and "FileNotFoundError" in text


async def test_a_session_writes_its_start_and_each_tool_call_to_the_debug_log(
    tmp_path: Path,
) -> None:
    """With `debug_log.level` DEBUG a session's start, each tool call's decision with its
    input, the checker's start and answer, and the call's result go to the file. The
    settings are read at the start of the run."""
    path = tmp_path / "debug" / "trace.log"
    workspace = tmp_path / "demo"
    workspace.mkdir()
    config = Config(debug_log=DebugLogConfig(level="DEBUG", path=str(path)))
    turn = [{"tool": "Bash", "input": {"command": "make"}, "result": "ok"}, {"text": "Done."}]
    session, rec, _store = make_session(workspace, [turn], config)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        session.config.debug_log = DebugLogConfig(level="OFF")  # read once, at the start
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult, 1)
        await session.stop()
        tg.cancel_scope.cancel()
    texts = [text for _level, text in lines(path)]
    assert texts[0].startswith(f"session: run starts in {workspace}: debug_log.level DEBUG")
    assert any(text.startswith("checker command: started for Bash") for text in texts)
    assert any(text.startswith("checker command: answered") for text in texts)
    assert any("tool call: Bash command=make: " in text for text in texts)
    assert any(text.startswith("tool result: Bash: done (took") for text in texts)
