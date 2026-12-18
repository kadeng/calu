"""The language-server client (`calu.refindex.lsp`) against a scripted language server.

`tests/unit/fake_lsp_server.py` plays the server: a child process of the test that answers
from a JSON file and reads no project file.
"""

import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from calu.refindex.lsp import LspClient, LspError, LspNavigator, Position

SERVER = Path(__file__).with_name("fake_lsp_server.py")


def project(tmp_path: Path, script: dict[str, Any]) -> LspNavigator:
    """Write a small project and the server's script, and build the navigator on them.

    Args:
        tmp_path: The test's temporary directory.
        script: What the scripted server answers.

    Returns:
        The navigator, not started; the caller closes it.
    """
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.py").write_text("class Store:\n    def save(self, x):\n        return x\n", "utf-8")
    (root / "base.py").write_text("class Base:\n    def save(self, x): ...\n", "utf-8")
    (root / "b.py").write_text("store.save(1)\nbase.save(2)\n", "utf-8")
    plan = tmp_path / "script.json"
    plan.write_text(json.dumps(script), "utf-8")
    return LspNavigator(root, command=(sys.executable, str(SERVER), str(plan)))


def test_the_navigator_asks_where_the_name_at_a_position_is_defined(tmp_path: Path) -> None:
    """`definitions` gives the server's answer for the name at a position, per position: the
    two calls of `b.py` are defined in two files, and a position the server knows nothing
    about has no definition."""
    script = {
        "ready": True,
        "definitions": {"b.py:1": [["a.py", 2, 8]], "b.py:2": [["base.py", 2, 8]]},
    }
    navigator = project(tmp_path, script)
    try:
        navigator.start()
        assert navigator.ready
        assert navigator.definitions(Position("b.py", 1, 6)) == [Position("a.py", 2, 8)]
        assert navigator.definitions(Position("b.py", 2, 5)) == [Position("base.py", 2, 8)]
        assert navigator.definitions(Position("a.py", 3, 15)) == []
    finally:
        navigator.close()


def test_a_server_that_never_reports_ready_is_not_ready(tmp_path: Path, monkeypatch: Any) -> None:
    """Measured with basedpyright: asked before it has read the project, the server answers
    with an empty list. Without the ready message the navigator is started and not ready,
    so its caller does not read an empty list as an answer."""
    monkeypatch.setattr("calu.refindex.lsp.START_TIMEOUT_S", 0.5)
    navigator = project(tmp_path, {"ready": False})
    try:
        navigator.start()
        assert not navigator.ready
    finally:
        navigator.close()


def test_a_missing_server_is_an_error_and_an_unstarted_one_answers_nothing(tmp_path: Path) -> None:
    """Without the server's program `start` fails with the reason, and a question to a
    navigator that was not started fails too: neither is an empty answer."""
    navigator = LspNavigator(tmp_path, command=("calu-no-such-language-server",))
    with pytest.raises(LspError, match="is not installed"):
        navigator.start()
    with pytest.raises(LspError, match="is not running"):
        navigator.definitions(Position("a.py", 1, 0))


def test_a_server_that_ended_is_started_again_with_the_next_start(tmp_path: Path) -> None:
    """A server process that ended by itself is replaced by a new one at the next `start`,
    and the navigator answers again. Before, the dead process stayed the navigator's server
    and every later question failed (`calu serve --user`, 2026-12-10). The test starts the
    scripted server twice as child processes and kills the first."""
    script = {"ready": True, "definitions": {"b.py:1": [["a.py", 2, 8]]}}
    navigator = project(tmp_path, script)
    try:
        navigator.start()
        first = navigator._client  # pyright: ignore[reportPrivateUsage]
        assert first is not None and not first.ended
        process = first._process  # pyright: ignore[reportPrivateUsage]
        assert process is not None
        process.kill()
        process.wait(timeout=10)
        assert first.ended
        navigator.start()
        second = navigator._client  # pyright: ignore[reportPrivateUsage]
        assert second is not None and second is not first and not second.ended
        assert navigator.definitions(Position("b.py", 1, 6)) == [Position("a.py", 2, 8)]
    finally:
        navigator.close()


def test_a_retired_server_is_not_started_again(tmp_path: Path) -> None:
    """`retire` stops the server for good: a later `start` fails, so a task that still
    holds the navigator cannot start a process that nobody would stop. A server that was
    only closed starts again."""
    navigator = project(tmp_path, {"ready": True})
    navigator.start()
    navigator.close()
    navigator.start()
    assert navigator.ready
    navigator.retire()
    with pytest.raises(LspError, match="was stopped for good"):
        navigator.start()


def test_a_server_that_ends_by_itself_does_not_stay_a_zombie(tmp_path: Path) -> None:
    """A server process that exits right after its start ends its output. The reader thread
    then collects the process, so it does not stay a zombie until `close` (test plan AB6,
    where a language server under `calu serve --sudo` stayed `<defunct>`). The test starts
    a Python process that prints nothing and exits."""
    client = LspClient((sys.executable, "-c", "pass"), tmp_path)
    client.start()
    process = client._process  # pyright: ignore[reportPrivateUsage]
    assert process is not None
    deadline = time.monotonic() + 10
    while process.returncode is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert process.returncode == 0
    client.close()
