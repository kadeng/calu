"""Bubblewrap shell sandboxing and clean environment construction for `calu.harness.pydantic_ai`.

Design (`agent/records/notes/pydantic-ai-harness-design.md` §4):
- Strips `PROVIDER_KEYS`, `CALU_SECRET_ENV`, `ANTHROPIC_API_KEY`, `BASH_ENV`, and `hidden_env`
  from every shell subprocess, refuses to let `pass_env` pass secret variables, and sets
  `CALU_INSIDE_SESSION=1`.
- Runs `/bin/bash --noprofile --norc -c <command>` so login profiles cannot re-export keys.
- When `sandbox=True`, mounts `/` read-only, `/tmp` tmpfs, binds `workspace` read-write AFTER
  `/tmp`, then hides `calu_private_paths()`, `DEFAULT_DENY_READ`, `~/.gemini/antigravity-cli`,
  and `/etc/calu` (`--tmpfs` for existing directories, `--ro-bind /dev/null` for existing files).
- Kills the entire process group on timeout or cancellation when running unsandboxed.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

import anyio

from calu.configbase import CALU_SECRET_ENV, DEFAULT_DENY_READ, PROVIDER_KEYS
from calu.paths import INSIDE_SESSION_ENV, calu_private_dirs

SECRET_ENV_NAMES: frozenset[str] = frozenset(
    {*PROVIDER_KEYS, *CALU_SECRET_ENV, "ANTHROPIC_API_KEY", "BASH_ENV"}
)
"""Environment variable names never passed into a supervised shell command."""

MAX_OUTPUT_CHARS = 32_000
"""Maximum combined stdout/stderr characters returned from one `shell` call."""


def clean_shell_env(
    *,
    hidden_env: frozenset[str] = frozenset(),
    pass_env: Sequence[str] = (),
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a sanitized environment for a supervised shell command.

    Secret keys and `hidden_env` are stripped even if listed in `pass_env`. `CALU_INSIDE_SESSION`
    is always set to `"1"`.

    Args:
        hidden_env: Additional variable names configured in `Config.hidden_env`.
        pass_env: Non-secret variable names explicitly kept if present in `base_env`.
        base_env: Source environment mapping; defaults to `os.environ`.

    Returns:
        Sanitized environment dictionary for subprocess execution.
    """
    src = os.environ if base_env is None else base_env
    blocked = SECRET_ENV_NAMES | hidden_env
    env = {k: v for k, v in src.items() if k not in blocked}
    for name in pass_env:
        if name not in blocked and name in src:
            env[name] = src[name]
    env[INSIDE_SESSION_ENV] = "1"
    return env


def _hidden_host_paths(home: Path) -> list[Path]:
    """Collect existing sensitive host paths to mask inside the bubblewrap sandbox.

    Args:
        home: User home directory for expanding `~` entries.

    Returns:
        Deduplicated list of existing paths to hide (`--tmpfs` for dirs, `/dev/null` for files).
    """
    candidates: list[Path] = list(calu_private_dirs())
    for raw in DEFAULT_DENY_READ:
        expanded = Path(home / raw[2:]) if raw.startswith("~/") else Path(raw)
        candidates.append(expanded)
    candidates.append(home / ".gemini" / "antigravity-cli")
    candidates.append(Path("/etc/calu"))

    seen: set[Path] = set()
    existing: list[Path] = []
    for path in candidates:
        try:
            if not path.exists() and not path.is_symlink():
                continue
            resolved = path.resolve()
        except OSError:
            continue
        for item in (path, resolved):
            if item not in seen and item.exists():
                seen.add(item)
                existing.append(item)
    return existing


def sandbox_prefix(
    workspace: Path,
    *,
    network: bool = False,
    home: Path | None = None,
) -> list[str]:
    """Build the bubblewrap (`bwrap`) argv prefix for running a shell command in `workspace`.

    Mount order is deliberate:
    1. `--ro-bind / /`, `--dev /dev`, `--proc /proc`, `--tmpfs /tmp`
    2. `--bind <ws> <ws>` after `--tmpfs /tmp` so workspaces under `/tmp` remain writable
    3. Sensitive paths hidden after `--bind <ws> <ws>` (`--tmpfs` for dirs, `/dev/null` for files)

    Args:
        workspace: Project workspace directory (bound read-write and set as `--chdir`).
        network: When False (default), passes `--unshare-net` to block outgoing network access.
        home: Override for user home directory; defaults to `Path.home()`.

    Returns:
        Command list starting with `"bwrap"` and ending with `"--"`.
    """
    ws = workspace.resolve()
    user_home = Path.home() if home is None else home
    cmd: list[str] = [
        "bwrap",
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/tmp",
        "--bind",
        str(ws),
        str(ws),
    ]
    for target in _hidden_host_paths(user_home):
        if target == ws:
            continue
        if target.is_dir():
            cmd.extend(["--tmpfs", str(target)])
        elif target.is_file():
            cmd.extend(["--ro-bind", "/dev/null", str(target)])
    cmd.extend(["--unshare-pid", "--unshare-ipc", "--die-with-parent", "--new-session"])
    if not network:
        cmd.append("--unshare-net")
    cmd.extend(["--chdir", str(ws), "--"])
    return cmd


def probe_sandbox(workspace: Path, *, network: bool = False) -> tuple[bool, str]:
    """Check whether `bwrap` can start the exact workspace sandbox on this machine.

    Args:
        workspace: Workspace directory to bind in the probe.
        network: Whether `--unshare-net` is omitted.

    Returns:
        `(True, "")` if the sandbox starts and exits 0, else `(False, reason)`.
    """
    if shutil.which("bwrap") is None:
        return False, "bubblewrap (`bwrap`) is not installed"
    prefix = sandbox_prefix(workspace, network=network)
    try:
        proc = subprocess.run(
            [*prefix, "/bin/true"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if proc.returncode == 0:
        return True, ""
    detail = (proc.stderr or proc.stdout).strip() or f"exit status {proc.returncode}"
    return False, f"bubblewrap could not start a sandbox ({detail})"


def _truncate(text: str) -> str:
    """Truncate command output to `MAX_OUTPUT_CHARS` with a clear suffix.

    Args:
        text: Combined stdout/stderr text.

    Returns:
        Original or truncated text.
    """
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    omitted = len(text) - MAX_OUTPUT_CHARS
    return text[:MAX_OUTPUT_CHARS] + f"\n... [output truncated: {omitted} characters omitted]"


def _kill_process_group(pid: int) -> None:
    """Terminate a child process group cleanly (SIGTERM then SIGKILL fallback).

    Args:
        pid: Process group leader PID.
    """
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        return
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass


async def run_shell_command(
    command: str,
    workspace: Path,
    *,
    sandbox_available: bool,
    sandbox_requested: bool,
    sandbox_fail_if_unavailable: bool,
    sandbox_reason: str = "",
    network: bool = False,
    env: Mapping[str, str] | None = None,
    timeout_s: float = 120.0,
) -> tuple[int, str]:
    """Execute one shell command asynchronously with sandboxing, timeout, and cancel cleanup.

    Args:
        command: Bash command string.
        workspace: Working directory (and read-write bind mount when sandboxed).
        sandbox_available: Result of `probe_sandbox`.
        sandbox_requested: Whether `pydantic_ai.sandbox` is enabled.
        sandbox_fail_if_unavailable: Whether to refuse execution when sandbox cannot start.
        sandbox_reason: Diagnostic from `probe_sandbox` when unavailable.
        network: Allow network inside `bwrap` when True.
        env: Sanitized environment from `clean_shell_env`.
        timeout_s: Maximum execution duration in seconds.

    Returns:
        `(exit_code, combined_output)`.
    """
    if sandbox_requested and not sandbox_available and sandbox_fail_if_unavailable:
        why = sandbox_reason or "bubblewrap sandbox is unavailable"
        return 126, f"Refused to run command: {why} (pydantic_ai.sandbox_fail_if_unavailable=true)."

    bash_argv = ["/bin/bash", "--noprofile", "--norc", "-c", command]
    argv = (
        [*sandbox_prefix(workspace, network=network), *bash_argv]
        if (sandbox_requested and sandbox_available)
        else bash_argv
    )
    proc_env = dict(env) if env is not None else clean_shell_env()

    proc = await anyio.open_process(
        argv,
        cwd=str(workspace),
        env=proc_env,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    chunks: list[bytes] = []

    async def _collect() -> int:
        """Read combined output until EOF and wait for the process exit code.

        Returns:
            Process exit code.
        """
        assert proc.stdout is not None
        async for chunk in proc.stdout:
            chunks.append(chunk)
        return await proc.wait()

    timed_out = False
    exit_code = 1
    try:
        with anyio.move_on_after(max(1.0, float(timeout_s))) as scope:
            exit_code = await _collect()
        if scope.cancelled_caught:
            timed_out = True
            _kill_process_group(proc.pid)
            with anyio.move_on_after(2.0):
                await proc.wait()
    except anyio.get_cancelled_exc_class():
        with anyio.CancelScope(shield=True):
            _kill_process_group(proc.pid)
            with anyio.move_on_after(2.0):
                await proc.wait()
        raise
    finally:
        await proc.aclose()

    output = b"".join(chunks).decode("utf-8", errors="replace")
    if timed_out:
        output = (output + f"\n[command timed out after {timeout_s:g}s]").strip()
        return 124, _truncate(output)
    return exit_code, _truncate(output)
