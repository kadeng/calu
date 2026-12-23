"""Fixtures of the unit layer."""

import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from calu.harness.adapters.claude.sdk_runner import SdkRunner
from calu.session import codalu_link
from tests.unit.helpers import PythonOutline


@pytest.fixture(autouse=True)
def no_user_settings(tmp_path_factory: pytest.TempPathFactory, monkeypatch) -> Path:
    """Keep the SDK runner from reading the `~/.claude/settings.json` of whoever runs the tests.

    The runner inspects that file for sandbox entries before it starts and before a command
    runs. A unit test must give the same result on every machine, so the runner is pointed at
    an empty directory; a test that wants a user settings file sets `runner.home` itself.

    Returns:
        The empty directory that stands for the home directory.
    """
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(SdkRunner, "home", home)
    return home


@pytest.fixture(autouse=True)
def isolated_container_registry(tmp_path_factory: pytest.TempPathFactory, monkeypatch) -> Path:
    """Point the registry of joined containers at a file of the test's own.

    `calu container join` and `calu upgrade` read and write it; without this a test would
    change the registry in the state directory of whoever runs the tests.

    Returns:
        The registry file's path; it does not exist until a test writes it.
    """
    from calu import container_registry

    path = tmp_path_factory.mktemp("state") / "calu" / container_registry.FILE_NAME
    monkeypatch.setattr(container_registry, "default_path", lambda: path)
    return path


@pytest.fixture
def covered_proc(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Let bubblewrap run as in a container that covers parts of `/proc`, as Docker does.

    The kernel gives an unprivileged user no new `/proc` there: `bwrap: Can't mount proc on
    /newroot/proc: Operation not permitted`. The `bwrap` this puts first on the path starts
    the real one inside a sandbox whose `/proc/kcore` is covered. Skips the test where
    bubblewrap is missing or cannot run inside itself.

    Returns:
        The program that stands for `bwrap`.
    """
    real = shutil.which("bwrap")
    if real is None:
        pytest.skip("bubblewrap is not installed")
    outer = [real, "--unshare-user", "--unshare-pid", "--dev-bind", "/", "/", "--proc", "/proc"]
    outer += ["--ro-bind", "/dev/null", "/proc/kcore", "--", real]
    if subprocess.run([*outer, "--ro-bind", "/", "/", "true"], check=False).returncode != 0:
        pytest.skip("bubblewrap cannot run inside itself here")
    program = tmp_path_factory.mktemp("bin") / "bwrap"
    program.write_text(f'#!/bin/sh\nexec {shlex.join(outer)} "$@"\n', encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}{os.pathsep}{os.environ['PATH']}")
    return program


@pytest.fixture
def units_named(monkeypatch: pytest.MonkeyPatch) -> PythonOutline:
    """Name the units that an edit of a Python file touches, without codalu.

    calu parses no code: codalu names the units of a file. For a test that needs the names
    and not codalu itself, `PythonOutline.edited` answers in its place.

    Returns:
        The stand-in.
    """
    index = PythonOutline()
    monkeypatch.setattr(codalu_link, "_edited_units", index.edited)
    return index


@pytest.fixture(autouse=True)
def usual_umask():
    """Run every unit test with the umask 022, whatever the umask of whoever runs the tests.

    Tests compare the modes of files they create (644) and create socket directories that
    calu trusts only when nobody else may write them. Under a umask of 002 both would differ
    from what the tests assume. The umask is the process's; it is restored after the test.

    Yields:
        Nothing.
    """
    before = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(before)
