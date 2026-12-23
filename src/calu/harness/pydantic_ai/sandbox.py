"""How the agent's shell commands run: their environment, their sandbox, their output.

A command runs as `/bin/bash --noprofile --norc -c <command>`, so that no login profile puts a
key back that calu took out. With the sandbox on, bubblewrap makes the project directory the
only place on the machine that a command can change, and hides credentials (`sandbox_prefix`).
Each command also gets a `/tmp` and a `/dev` of its own; what it writes there is gone when it
ends. Where bubblewrap cannot start, the command is refused: whoever wants commands without a
sandbox switches it off, and then the checkers are told so.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
from collections.abc import Mapping
from pathlib import Path

import anyio

from calu import asuser
from calu.configbase import CALU_SECRET_ENV, DEFAULT_DENY_READ, PROVIDER_KEYS
from calu.paths import INSIDE_SESSION_ENV, calu_private_dirs

SECRET_ENV_NAMES: frozenset[str] = frozenset(
    {*PROVIDER_KEYS, *CALU_SECRET_ENV, "ANTHROPIC_API_KEY", "BASH_ENV"}
)
"""Variables no command gets: the providers' keys, calu's own secrets, and the file bash would
run first."""

OUTPUT_HEAD_BYTES = 8_000
"""How much of a long output is kept from its beginning."""

OUTPUT_TAIL_BYTES = 24_000
"""How much of a long output is kept from its end, where errors usually are."""


def clean_shell_env(
    hidden_env: frozenset[str] = frozenset(), base_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Build the environment of the agent's commands.

    Args:
        hidden_env: Names to leave out besides `SECRET_ENV_NAMES` (`SessionSpec.hidden_env`).
        base_env: Where the variables come from; None uses `os.environ`.

    Returns:
        The variables that are not hidden, with `CALU_INSIDE_SESSION` set to "1".
    """
    source = os.environ if base_env is None else base_env
    hidden = SECRET_ENV_NAMES | hidden_env
    return {k: v for k, v in source.items() if k not in hidden} | {INSIDE_SESSION_ENV: "1"}


def _hidden_paths(home: Path) -> list[Path]:
    """List the places on this machine that a sandboxed command must not see.

    Args:
        home: The user's home directory.

    Returns:
        calu's own directories, also those of a calu that runs as root, `DEFAULT_DENY_READ` and
        the login of Antigravity CLI, as far as they exist. A link is given as the place it
        leads to: bubblewrap cannot mount over a link, and the place is hidden under both names.
    """
    named = [
        *calu_private_dirs(),
        *(home / entry.removeprefix("~/") for entry in DEFAULT_DENY_READ),
        home / ".gemini" / "antigravity-cli",
        Path("/etc/calu"),
        # Not all of /var/lib/calu: a uid without a name has its home below it.
        Path("/var/lib/calu/state"),
        Path("/var/lib/calu/user-login.json"),
    ]
    found: dict[Path, None] = {}
    for path in named:
        try:
            if path.exists():
                found[path.resolve()] = None
        except OSError:
            continue  # below a directory this user cannot enter; a command cannot either
    return list(found)


def sandbox_prefix(workspace: Path, *, network: bool, home: Path | None = None) -> list[str]:
    """Build the bubblewrap command line that a command is put behind.

    The order of the mounts matters: the project comes after the empty `/tmp`, so that a
    project below `/tmp` stays writable, and the hidden places come last.

    Args:
        workspace: The project directory, writable and the working directory.
        network: Whether the command reaches the network.
        home: The user's home directory; None uses `calu.asuser.home()`.

    Returns:
        The arguments up to and including "--".
    """
    project = str(workspace.resolve())
    argv = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
    argv += ["--bind", project, project]
    for path in _hidden_paths(home or asuser.home()):
        if str(path) == project:
            continue
        hide = ["--tmpfs"] if path.is_dir() else ["--ro-bind", "/dev/null"]
        argv += [*hide, str(path)]
    argv += ["--unshare-pid", "--unshare-ipc", "--die-with-parent", "--new-session"]
    if not network:
        argv.append("--unshare-net")
    return [*argv, "--chdir", project, "--"]


def sandbox_problem(workspace: Path, *, network: bool) -> str:
    """Say why bubblewrap cannot start the sandbox of a project on this machine.

    Side effect: starts `true` in that sandbox, for at most ten seconds and as the agent's user.

    Args:
        workspace: The project directory.
        network: As for `sandbox_prefix`.

    Returns:
        The reason; "" if the sandbox works.
    """
    if shutil.which("bwrap") is None:
        return "bubblewrap (`bwrap`) is not installed"
    argv = [*sandbox_prefix(workspace, network=network), "/bin/true"]
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=10, check=False, **asuser.child()
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    return "" if done.returncode == 0 else f"bubblewrap failed: {done.stderr.strip()}"


class _Output:
    """The beginning and the end of a command's output; the middle of a long one is dropped."""

    def __init__(self) -> None:
        """Start empty."""
        self._head = bytearray()
        self._tail = bytearray()
        self._size = 0

    def add(self, chunk: bytes) -> None:
        """Take the next piece of the output.

        Args:
            chunk: The bytes.
        """
        self._size += len(chunk)
        room = OUTPUT_HEAD_BYTES - len(self._head)
        self._head += chunk[:room]
        self._tail += chunk[room:]
        del self._tail[:-OUTPUT_TAIL_BYTES]

    def text(self) -> str:
        """Give the output as text.

        Returns:
            All of it, or its beginning and end with a line between them that says how many
            bytes are missing.
        """
        missing = self._size - len(self._head) - len(self._tail)
        if not missing:
            return (self._head + self._tail).decode("utf-8", errors="replace")
        head, tail = (part.decode("utf-8", errors="replace") for part in (self._head, self._tail))
        return f"{head}\n... [{missing} bytes of output left out] ...\n{tail}"


async def run_shell_command(
    command: str,
    workspace: Path,
    *,
    env: Mapping[str, str],
    prefix: list[str],
    timeout_s: float,
) -> tuple[int, str]:
    """Run one command of the agent and wait for its end.

    The command has a process group of its own. The whole group is killed when the time is up
    or this call is cancelled.

    Args:
        command: The command line for bash.
        workspace: The working directory.
        env: The environment (`clean_shell_env`).
        prefix: What to put in front (`sandbox_prefix`); [] runs the command directly.
        timeout_s: The longest it may take, in seconds.

    Returns:
        The exit status (124 when the time was up) and what it wrote to stdout and stderr
        (`_Output`).
    """
    proc = await anyio.open_process(
        [*prefix, "/bin/bash", "--noprofile", "--norc", "-c", command],
        cwd=workspace,
        env=env,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    assert proc.stdout is not None
    output = _Output()
    status: int | None = None
    try:
        with anyio.move_on_after(timeout_s):
            async for chunk in proc.stdout:
                output.add(chunk)
            status = await proc.wait()
    finally:
        if status is None:
            with anyio.CancelScope(shield=True):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()
        with anyio.CancelScope(shield=True):
            await proc.aclose()
    if status is None:
        return 124, f"{output.text()}\n[stopped after {timeout_s:g} s]".strip()
    return status, output.text()
