"""The helper scripts of the test desktop, the root box and the manual runs, run without them.

The scripts under test have fixed paths below `/tmp` and `/var/tmp`. A test runs a copy of a shell
script in which those paths point into its own directory. Docker, sudo and PostgreSQL's cluster
programs are stand-ins. `uitest/desktop.py` is loaded as it is,
and its commands run in the shell of this machine. The test that starts a program with it passes
a log name that leads into the test's directory. So nothing outside that directory is written.
"""

import asyncio
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).parents[2]
WORKTREES = ROOT / "scripts" / "manual" / "worktrees_l.sh"
STANDIN = ROOT / "uitest" / "rootbox" / "claude-standin"


@pytest.fixture
def desktop(monkeypatch: pytest.MonkeyPatch) -> Any:
    """`uitest/desktop.py` with an empty stand-in for the Cua SDK, which calu does not install."""
    # The module sets both on import; monkeypatch restores them after the test.
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setenv("CUA_HOME", "/nonexistent")
    monkeypatch.setitem(sys.modules, "cua", types.ModuleType("cua"))
    spec = importlib.util.spec_from_file_location("desktop_test", ROOT / "uitest" / "desktop.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LocalShell:
    """The part of the SDK's client that `desktop.shell` uses, with the shell of this machine."""

    async def sh(self, command: str, timeout_ms: int) -> types.SimpleNamespace:
        """Run `command` with bash and answer in the shape of the SDK."""
        done = subprocess.run(
            ["bash", "-c", command], capture_output=True, timeout=timeout_ms / 1000, check=False
        )
        return types.SimpleNamespace(
            stdout=done.stdout,
            stderr=done.stderr,
            exit=types.SimpleNamespace(code=done.returncode, timed_out=False),
        )


@pytest.fixture
def local_desktop(desktop: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """`desktop`, connected to `LocalShell` instead of a container."""

    async def connect() -> tuple[None, LocalShell]:
        return None, LocalShell()

    monkeypatch.setattr(desktop, "connect", connect)
    return desktop


def test_a_missing_launcher_is_an_error(
    local_desktop: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`setsid -f` exits with 0 for a missing program, so its status alone does not tell."""
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    with pytest.raises(local_desktop.DesktopError, match=r"could not start uitest-.*not found"):
        asyncio.run(local_desktop.open_vscode())


def test_a_program_that_is_there_starts(local_desktop: Any, tmp_path: Path) -> None:
    """The path of the program and its argument need quoting."""
    program = tmp_path / "my launcher"
    program.write_text('#!/bin/sh\necho "opened $1"\n')
    program.chmod(0o755)
    log = tmp_path / "launcher.log"
    line = asyncio.run(local_desktop.start_detached([str(program), "a b"], f"..{log}"))
    assert line.startswith("started: ")
    deadline = time.monotonic() + 10
    while not (log.exists() and log.read_text()) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert log.read_text() == "opened a b\n"


@pytest.mark.parametrize("state", ["missing", "empty", "unreachable"])
def test_the_hint_names_the_script_that_starts_the_desktop(
    desktop: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str
) -> None:
    """The helper runs from the repository root, so the hint is a path from there."""
    token = tmp_path / "token"
    if state != "missing":
        token.write_text("" if state == "empty" else "secret")
    monkeypatch.setenv("CALU_UITEST_TOKEN_FILE", str(token))
    # The empty stand-in for the SDK makes every connection fail.
    with pytest.raises(desktop.DesktopError) as raised:
        asyncio.run(desktop.connect())
    named = re.search(r"\S+/run\.sh", str(raised.value))
    assert named is not None
    assert (ROOT / named.group()).is_file()


@pytest.mark.parametrize(
    ("arguments", "recorded"),
    [
        (["-p", "one line"], "-p one line"),
        (["--system-prompt", "first\nsecond\n", "--last"], "--system-prompt first second --last"),
        (["tab\there", 'quote " and \\ and \x1b[1m'], "tab here quote and and [1m"),
        (["x" * 9000 + "\nnext", "--last"], "x" * 8000 + " next --last"),
    ],
)
def test_the_stand_in_records_json(tmp_path: Path, arguments: list[str], recorded: str) -> None:
    """Control characters of the arguments become spaces; each line is cut on its own."""
    records = tmp_path / "standin"
    records.mkdir()
    script = tmp_path / "claude"
    script.write_text(STANDIN.read_text().replace("/var/tmp/standin", str(records)))
    subprocess.run(["bash", str(script), *arguments], check=True, stdin=subprocess.DEVNULL)
    (record,) = records.glob("*.json")
    assert json.loads(record.read_text())["args"].split() == recorded.split()


def run_worktrees(tmp_path: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run a copy of `worktrees_l.sh` with a home below `tmp_path` and no real tmux or uv."""
    script = tmp_path / "worktrees_l.sh"
    script.write_text(WORKTREES.read_text().replace("/tmp/wtl-", f"{tmp_path}/wtl-"))
    tools = tmp_path / ".local" / "bin"
    tools.mkdir(parents=True)
    for name, body in {
        "uv": "echo /nonexistent",
        # No session runs, and starting one does nothing.
        "tmux": '[ "$1" != has-session ]',
    }.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    return subprocess.run(
        ["bash", str(script), *arguments],
        env={**os.environ, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )


def project_with_worktrees(tmp_path: Path, *names: str) -> Path:
    """Make the project of the runs with one clean subagent worktree per name, in this order."""
    project = tmp_path / "work" / "wtl-ign"
    project.mkdir(parents=True)

    def git(*arguments: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *arguments],
            cwd=project,
            check=True,
            capture_output=True,
        )

    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "base")
    for name in names:
        git("worktree", "add", "-q", f".claude/worktrees/{name}")
    return project


def test_s3_says_that_no_worktree_has_changes(tmp_path: Path) -> None:
    """A clean last worktree made the script end without a word."""
    project = project_with_worktrees(tmp_path, "agent-a1", "agent-b2")
    done = run_worktrees(tmp_path, "s3", "ign")
    assert done.returncode == 1
    assert done.stderr == f"no subagent worktree with uncommitted changes in {project}\n"


def test_s3_takes_the_worktree_with_changes(tmp_path: Path) -> None:
    """The worktree with changes stands between two clean ones."""
    project = project_with_worktrees(tmp_path, "agent-a1", "agent-b2", "agent-c3")
    (project / ".claude" / "worktrees" / "agent-b2" / "new.py").write_text("")
    done = run_worktrees(tmp_path, "s3", "ign")
    assert (done.returncode, done.stderr) == (0, "")
    prompt = (tmp_path / "wtl-out" / "s3-ign.txt").read_text()
    assert set(re.findall(r"agent-\w+", prompt)) == {"agent-b2"}


def test_the_usage_names_every_subcommand(tmp_path: Path) -> None:
    """The subcommands are the branches of the script's outer `case`."""
    subcommands = set(re.findall(r"^([a-z][a-z0-9-]*)\)$", WORKTREES.read_text(), re.MULTILINE))
    assert {"setup", "s1", "leakcheck"} <= subcommands
    done = run_worktrees(tmp_path)
    assert done.returncode == 2
    assert subcommands <= set(re.split(r"[ |\n]+", done.stderr))


# ------------------------------------------------------- setup-demo.sh and the containers' run.sh


@pytest.mark.parametrize(
    ("clusters", "starts"),
    [
        ("18 main 5432 down\n18 pw 5433 online", True),
        ("18 main 5432 online\n18 pw 5433 down", False),
        ("18 main 5432 down", True),
    ],
)
def test_the_demo_starts_its_own_cluster(tmp_path: Path, clusters: str, starts: bool) -> None:
    """Step 1 of `setup-demo.sh` starts the cluster `main` unless that one is online; the
    cluster `pw` of `setup-password-store.sh` does not count. Only step 1 runs, with stand-ins
    for sudo and the cluster programs."""
    tools = tmp_path / ".local" / "bin"
    tools.mkdir(parents=True)
    (tmp_path / "postgresql" / "18").mkdir(parents=True)
    for name, body in {
        "sudo": f'echo "$*" >>"{tmp_path}/sudo.log"',
        "pg_ctlcluster": "exit 1",
        "pg_lsclusters": f"echo '{clusters}'",
    }.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    text = (ROOT / "uitest" / "setup-demo.sh").read_text()
    step, rest = text.split('\nsay "2. ', 1)
    assert rest
    step = step.replace("/usr/lib/postgresql", str(tmp_path / "postgresql"))
    done = subprocess.run(
        ["bash", "-c", step],
        env={**os.environ, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    log = tmp_path / "sudo.log"
    assert (log.read_text() if log.exists() else "") == (
        "pg_ctlcluster 18 main start\n" if starts else ""
    )


@pytest.mark.parametrize("box", ["sshbox", "rootbox"])
@pytest.mark.parametrize(
    ("state", "options", "hint"),
    [("running", ["--rebuild"], True), ("running", [], False), ("", ["--rebuild"], False)],
)
def test_a_rebuild_says_that_an_existing_container_keeps_its_image(
    tmp_path: Path, box: str, state: str, options: list[str], hint: bool
) -> None:
    """`run.sh --rebuild` builds the image and changes no container that exists, so it names the
    command that deletes it. A stand-in for docker records what the script asks of it. The
    test keys go into a home below `tmp_path`."""
    docker = tmp_path / "bin" / "docker"
    docker.parent.mkdir()
    docker.write_text(
        f'#!/bin/sh\necho "$1" >>"{tmp_path}/docker.log"\n'
        f'case "$*" in\n    *State.Status*" calu-{box}") echo "{state}" ;;\n'
        '    *ssh_host*) echo "ssh-ed25519 AAAA" ;;\nesac\n'
    )
    docker.chmod(0o755)
    ours = {k: v for k, v in os.environ.items() if not k.startswith("CALU_SSHBOX_")}
    done = subprocess.run(
        ["bash", str(ROOT / "uitest" / box / "run.sh"), "--no-install", *options],
        env={**ours, "HOME": str(tmp_path), "PATH": f"{docker.parent}:{os.environ['PATH']}"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert (f"docker rm -f calu-{box} " in done.stderr) is hint
    called = (tmp_path / "docker.log").read_text().split()
    assert ("build" in called) is bool(options)
    assert ("run" in called) is (state == "") and "rm" not in called
