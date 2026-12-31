"""`calu.codalu.service` and `calu.codalu.binary` against a scripted worker.

The worker is `tests/unit/fake_codalu.py`, a child process of the test. A test that uses it
gives it a control file in its temporary directory and can read the log the worker writes
next to it. Two tests of `calu.codalu.worker` start a small Python program that never answers
instead, one of them also in calu's sandbox. No codalu program is needed.
"""

import json
import logging
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.codalu.binary import SHIPPED, locate
from calu.codalu.service import CodaluService, Services
from calu.codalu.worker import CodaluLost, CodaluRefused, CodaluUnusable, Worker, descendants
from calu.refindex.launch import Launch, Launcher, confined, plain, sandbox_problem

pytestmark = pytest.mark.anyio

FAKE = Path(__file__).with_name("fake_codalu.py")


def scripted(control: Path) -> Launcher:
    """Build a launcher that starts the scripted worker in place of a codalu program.

    Args:
        control: The worker's control file.

    Returns:
        A launcher that keeps codalu's arguments and replaces the program.
    """

    def launcher(command: tuple[str, ...], root: Path) -> Launch:
        """Start `fake_codalu.py` with the arguments meant for codalu.

        Args:
            command: The command line calu built; its first element is dropped.
            root: The project directory, unused.

        Returns:
            The start of the scripted worker.
        """
        return Launch((sys.executable, str(FAKE), str(control), *command[1:]))

    return launcher


def sent(control: Path) -> list[dict[str, Any]]:
    """Read what the scripted workers of a test were sent so far.

    Args:
        control: The control file of the test.

    Returns:
        One entry per request, oldest first, with `pid`, `method` and `params`; empty
        if no worker got a request.
    """
    log = control.with_name(control.name + ".log")
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text("utf-8").splitlines()]


def service_on(control: Path, timeout: float = 20.0) -> CodaluService:
    """Make a service whose worker is the scripted one.

    Args:
        control: The control file.
        timeout: Seconds one request may take.

    Returns:
        The service for the control file's directory.
    """
    return CodaluService(control.parent, FAKE, scripted(control), request_timeout_s=timeout)


async def test_requests_go_to_one_worker_and_carry_its_generation(tmp_path: Path) -> None:
    """The first request starts the worker; later ones reach the same process. Each reply
    names generation 1."""
    control = tmp_path / "control.json"
    service = service_on(control)
    try:
        opened = await service.call("open", {"root": str(tmp_path)})
        asked = await service.call("stats", {"view": opened.result["view"]}, opened.generation)
        assert (opened.generation, asked.generation, service.generation) == (1, 1, 1)
        assert asked.result["echo"] == {"view": opened.result["view"]}
        assert len({entry["pid"] for entry in sent(control)}) == 1
    finally:
        await service.close()


async def test_a_worker_that_ends_gives_no_answer_and_the_next_one_has_no_old_views(
    tmp_path: Path,
) -> None:
    """A worker that exits on a request raises `CodaluLost`, not an empty result. A request
    about a view of that worker is then not sent (`stale`). A request that names no view
    starts a second worker with generation 2."""
    control = tmp_path / "control.json"
    service = service_on(control)
    try:
        opened = await service.call("open", {"root": str(tmp_path)})
        view = opened.result["view"]
        control.write_text(json.dumps({"die_on": "impact"}), "utf-8")
        with pytest.raises(CodaluLost) as lost:
            await service.call("impact", {"view": view, "targets": ["a.f"]}, opened.generation)
        assert lost.value.stale is False
        control.write_text("{}", "utf-8")
        before = len(sent(control))
        with pytest.raises(CodaluLost) as stale:
            await service.call("outline", {"view": view, "path": "a.py"}, opened.generation)
        assert stale.value.stale is True
        # Nothing was sent and no worker was started for a view that is gone.
        assert len(sent(control)) == before
        assert service.generation == 1
        again = await service.call("open", {"root": str(tmp_path)})
        assert again.generation == 2
        first, last = sent(control)[0]["pid"], sent(control)[-1]["pid"]
        assert first != last
    finally:
        await service.close()


async def test_a_worker_outside_a_sandbox_is_said_once_in_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A launch that names why it has no sandbox gets one info line in calu's log at the
    first start, with the checkout and the reason. A second worker of the same service
    says nothing more, and a launch without such a note says nothing at all."""
    control = tmp_path / "control.json"
    plain_start = scripted(control)

    def unconfined(command: tuple[str, ...], root: Path) -> Launch:
        """Start the scripted worker as a launch that could not get a sandbox.

        Args:
            command: The command line calu built.
            root: The project directory.

        Returns:
            The scripted worker's start, with a note.
        """
        return replace(plain_start(command, root), note="bubblewrap is not installed")

    said = f"codalu reads {tmp_path} without a sandbox: bubblewrap is not installed"
    caplog.set_level(logging.INFO, logger="calu.codalu.service")
    service = CodaluService(tmp_path, FAKE, unconfined)
    try:
        opened = await service.call("open", {"root": str(tmp_path)})
        control.write_text(json.dumps({"die_on": "impact"}), "utf-8")
        with pytest.raises(CodaluLost):
            await service.call("impact", {"view": "v", "targets": ["a.f"]}, opened.generation)
        control.write_text("{}", "utf-8")
        assert (await service.call("open", {"root": str(tmp_path)})).generation == 2
    finally:
        await service.close()
    assert [record.getMessage() for record in caplog.records] == [said]

    caplog.clear()
    confined_service = CodaluService(tmp_path, FAKE, plain_start)
    try:
        await confined_service.call("open", {"root": str(tmp_path)})
    finally:
        await confined_service.close()
    assert caplog.records == []


async def test_freeing_a_view_after_the_close_starts_no_worker(tmp_path: Path) -> None:
    """A task that still holds a view when its service is closed frees it afterwards. That
    request is stale: it starts no second worker, which nobody would stop."""
    control = tmp_path / "control.json"
    service = service_on(control)
    opened = await service.call("open", {"root": str(tmp_path)})
    await service.close()
    before = len(sent(control))
    with pytest.raises(CodaluLost) as stale:
        await service.call("release", {"view": opened.result["view"]}, opened.generation)
    assert stale.value.stale is True
    assert (service.generation, len(sent(control))) == (1, before)


async def test_a_request_over_its_time_stops_the_worker(tmp_path: Path) -> None:
    """A worker that does not answer within the request time is killed, and the request
    raises `CodaluLost` that names the time."""
    control = tmp_path / "control.json"
    control.write_text(json.dumps({"hang_on": "changes"}), "utf-8")
    service = service_on(control, timeout=0.5)
    try:
        opened = await service.call("open", {"root": str(tmp_path)})
        started = time.monotonic()
        with pytest.raises(CodaluLost, match=r"within 0\.5 s"):
            await service.call(
                "changes", {"old": opened.result["view"], "new": opened.result["view"]}, 1
            )
        assert time.monotonic() - started < 10
        control.write_text("{}", "utf-8")
        assert (await service.call("open", {"root": str(tmp_path)})).generation == 2
    finally:
        await service.close()


async def test_a_refused_request_leaves_the_worker_and_its_views(tmp_path: Path) -> None:
    """A JSON-RPC error raises `CodaluRefused` with the worker's code and message. The same
    worker answers the next request about the same view."""
    control = tmp_path / "control.json"
    service = service_on(control)
    try:
        opened = await service.call("open", {"root": str(tmp_path)})
        view = opened.result["view"]
        control.write_text(json.dumps({"refuse": "outline"}), "utf-8")
        with pytest.raises(CodaluRefused) as refused:
            await service.call("outline", {"view": view, "path": "c.java"}, 1)
        assert (refused.value.code, refused.value.message) == (-32602, "unknown file")
        asked = await service.call("stats", {"view": view}, 1)
        assert asked.generation == 1 and asked.result["handles"] == {view: 1}
        assert len({entry["pid"] for entry in sent(control)}) == 1
    finally:
        await service.close()


async def test_a_program_of_another_protocol_version_is_never_started(tmp_path: Path) -> None:
    """A program that prints protocol version 1 is not used: every request raises
    `CodaluUnusable` with both versions, and no worker is started."""
    control = tmp_path / "control.json"
    control.write_text(json.dumps({"version": 1}), "utf-8")
    service = service_on(control)
    for _ in range(2):
        with pytest.raises(CodaluUnusable, match="version 1; this calu needs version 5"):
            await service.call("open", {"root": str(tmp_path)})
    assert service.unusable and service.generation == 0
    assert sent(control) == []


async def test_a_program_that_cannot_be_started_is_unusable(tmp_path: Path) -> None:
    """A path that holds no program raises `CodaluUnusable`, which is a `CodaluLost`: a
    caller that only handles lost workers falls back as well."""
    service = CodaluService(tmp_path, tmp_path / "no-codalu", plain)
    with pytest.raises(CodaluLost) as unusable:
        await service.call("open", {"root": str(tmp_path)})
    assert isinstance(unusable.value, CodaluUnusable)
    assert "could not be started" in str(unusable.value)


async def test_a_caller_that_stops_waiting_for_a_query_does_not_stop_the_worker(
    tmp_path: Path,
) -> None:
    """A cancelled query returns to its caller at once. The worker finishes it and then
    answers the next request: same process, same generation, the view still there."""
    control = tmp_path / "control.json"
    service = service_on(control)
    try:
        opened = await service.call("open", {"root": str(tmp_path)})
        view = opened.result["view"]
        control.write_text(json.dumps({"slow": {"impact": 1.0}}), "utf-8")
        started = time.monotonic()
        with anyio.move_on_after(0.1) as scope:
            await service.call("impact", {"view": view, "targets": ["a.f"]}, 1)
        assert scope.cancelled_caught and time.monotonic() - started < 0.8
        asked = await service.call("stats", {"view": view}, 1)
        assert asked.generation == 1 and asked.result["handles"] == {view: 1}
        assert [entry["method"] for entry in sent(control)] == ["open", "impact", "stats"]
        assert len({entry["pid"] for entry in sent(control)}) == 1
    finally:
        await service.close()


async def test_a_caller_waits_for_a_request_that_makes_a_view(tmp_path: Path) -> None:
    """A cancelled `view` request is not left alone: the caller gets the reply after the
    worker's delay, so the view it made is known and can be freed."""
    control = tmp_path / "control.json"
    service = service_on(control)
    try:
        opened = await service.call("open", {"root": str(tmp_path)})
        control.write_text(json.dumps({"slow": {"view": 0.4}}), "utf-8")
        started = time.monotonic()
        made = None
        with anyio.move_on_after(0.05):
            made = await service.call(
                "view", {"base": opened.result["view"], "files": {"a.py": "x = 1\n"}}, 1
            )
        assert time.monotonic() - started >= 0.4
        assert made is not None and made.result["view"] != opened.result["view"]
    finally:
        await service.close()


async def test_sessions_share_the_service_of_a_checkout_until_the_last_gives_it_back(
    tmp_path: Path,
) -> None:
    """Two users of one checkout get one service. Its worker runs on after the first gives
    it back and is stopped after the second. Another checkout has a service of its own."""
    control = tmp_path / "control.json"
    other = tmp_path / "other"
    other.mkdir()
    services = Services()
    first = services.acquire(tmp_path, FAKE, scripted(control))
    second = services.acquire(tmp_path, FAKE, scripted(control))
    apart = services.acquire(other, FAKE, scripted(control))
    assert first is second and apart is not first
    await first.call("open", {"root": str(tmp_path)})
    await services.release(first)
    assert first._worker is not None and first._worker.alive
    worker = first._worker
    await services.release(second)
    assert first._worker is None and not worker.alive
    assert services.acquire(tmp_path, FAKE, scripted(control)) is not first
    await services.release(apart)


def test_the_program_is_the_one_the_setting_names_or_calus_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`locate` returns the file the setting names, and None if that is no file. Without a
    setting it returns calu's own program if that exists. A `codalu` on the `PATH` and the
    variable `CODALU` are not looked at."""
    named = tmp_path / "bin" / "codalu"
    named.parent.mkdir()
    named.write_text("#!/bin/sh\n", "utf-8")
    named.chmod(0o755)
    monkeypatch.setenv("PATH", str(named.parent))
    monkeypatch.setenv("CODALU", str(named))
    assert locate(str(named)) == named
    assert locate(str(tmp_path / "missing")) is None
    assert locate("") == (SHIPPED if SHIPPED.is_file() else None)


def gone(pid: int) -> bool:
    """Wait up to five seconds for a process to end.

    Args:
        pid: The process.

    Returns:
        True once the process no longer exists or is only a zombie.
    """
    for _ in range(50):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text("utf-8")
        except OSError:
            return True
        if stat.rpartition(")")[2].split()[0] == "Z":
            return True
        time.sleep(0.1)
    return False


HANGS = "import sys, time\nsys.stdin.readline()\ntime.sleep(20)\n"
"""A program that reads one request and never answers it."""


@pytest.mark.parametrize("sandboxed", [True, False])
def test_a_hanging_worker_ends_in_time_with_the_processes_below_it(
    tmp_path: Path, sandboxed: bool
) -> None:
    """The worker is a child of the process calu started: inside bubblewrap, or of a shell
    without a sandbox. It holds the output pipe open. The request still ends at its time,
    and none of the processes is left."""
    if sandboxed and sandbox_problem(tmp_path):
        pytest.skip("no sandbox can start here")
    command = (sys.executable, "-c", HANGS)
    launch = (
        confined(command, tmp_path)
        if sandboxed
        else Launch(("/bin/sh", "-c", '"$@"; exit 1', "sh", *command))
    )
    worker = Worker(launch, 1.0)
    started = time.monotonic()
    below: list[int] = []
    while not below and time.monotonic() - started < 5:
        below = descendants(worker._child.pid)
    with pytest.raises(CodaluLost, match="within 1 s"):
        worker.call("open", {})
    assert time.monotonic() - started < 6
    assert below and all(gone(pid) for pid in below) and not worker.alive


def test_a_worker_that_does_not_read_a_large_request_ends_in_time(tmp_path: Path) -> None:
    """A request larger than the pipe's buffer to a worker that reads nothing raises
    `CodaluLost` after the request time."""
    worker = Worker(plain((sys.executable, "-c", "import time; time.sleep(20)"), tmp_path), 0.5)
    started = time.monotonic()
    with pytest.raises(CodaluLost, match=r"within 0\.5 s"):
        worker.call("open", {"files": "x" * 1_000_000})
    assert time.monotonic() - started < 5


def test_a_large_request_and_a_large_reply_arrive_whole(tmp_path: Path) -> None:
    """A text of several megabytes, with characters outside ASCII, comes back as sent. So
    does a short one in the next request to the same worker."""
    control = tmp_path / "control.json"
    worker = Worker(scripted(control)(("codalu", "serve"), tmp_path), 20.0)
    try:
        for size in (3_000_000, 5):
            text = "ä\n" * size
            assert worker.call("types", {"text": text})["echo"] == {"text": text}
    finally:
        worker.close()
