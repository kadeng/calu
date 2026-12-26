"""calu as root, everything it does in the project as the unprivileged user.

See agent/records/PLAN.md D206 and D363.

When calu runs as root and the coding agent as another user, the project directory belongs to that
user. Whatever calu itself does there must not carry root's rights: git runs programs a
repository configures, and a symbolic link in the project can point at a file only root may
read. Four things take care of that:

    file access of the calu process  ── file-system uid, gid and groups of the user
                                        (per thread on Linux; threads started later inherit
                                        them; measured in `spikes/spike_fs_identity.py`,
                                        commit `0f3ccaeb`)
    programs calu starts (git, ...)  ── uid, gid, groups and an environment built for the
                                        user (`child`)
    Claude Code                      ── calu's launcher (`calu.launch`), because the Agent SDK
                                        starts it and not calu
    Antigravity CLI                  ── the same as for git, with more variables (`agent`)

`enter` sets the file identity and the user that `child` and `agent` use. The launcher takes
the user from the launch record it is started with. So does the process of calu's own agent,
which gets its environment from `agent` and changes to the user itself.

The process itself stays root: the user can neither signal nor trace it, nor read its memory.
What calu keeps for the user outside the project (snapshots, and Claude Code's state for a
uid without a home directory) lives below `STATE_ROOT`, in directories owned by that user.
"""

import ctypes
import errno
import os
import pwd
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import Any

from calu.launch import BASE_KEEP, RunAs, environment

STATE_ROOT = Path("/var/lib/calu")
"""Below it: `claude/<uid>`, the home calu gives Claude Code for a uid without one, and
`state/<uid>`, calu's own state for that user (the snapshots of the project)."""

CHILD_KEEP = (*BASE_KEEP, "GIT_*")
"""Environment variables a program calu starts as the user keeps, as shell patterns: what git
and calu's helper programs need to run (`calu.launch.BASE_KEEP`) and git's own settings.
Unlike Claude Code's `calu.launch.DEFAULT_KEEP`, it keeps no `ANTHROPIC_*` or
`CLAUDE_*` variable. Git runs hooks, filters and an fsmonitor that the project configures, and
Claude can write those. So no key of a model provider may reach these programs."""

SYS_SETGROUPS = {"x86_64": 116, "aarch64": 159}
"""Number of the `setgroups` system call per machine type. The C library's `setgroups` changes
every thread of the process; the system call changes the calling thread only."""

LOGIN_SHELL_S = 5.0
"""How long the user's login shell may take to say its `PATH` (`login_path`)."""

_active: RunAs | None = None
_hidden: set[str] = set()
"""Names of variables that no program gets which this process starts for itself (`hide`)."""


class UserError(Exception):
    """The user the agent is to run as cannot be used; the message says why."""


def resolve(text: str, state_root: Path = STATE_ROOT) -> RunAs:
    """Read `--user`: a number is a bare uid, anything else a login name (requirement 26).

        "1000" or "1000:1000"  ──► that uid (gid: the second number, else the same number),
                                   no name, no supplementary groups, the home
                                   `<state_root>/claude/<uid>` that `prepare` creates. Also
                                   when the uid has a name on this machine: the rule is
                                   the same everywhere.
        "ada"                  ──► uid, gid, groups and home directory from the system's
                                   user database

    Args:
        text: The option's value.
        state_root: Where the home of a bare uid is created.

    Returns:
        The user.

    Raises:
        UserError: If a number is negative or malformed, or the name is unknown.
    """
    head, _, tail = text.partition(":")
    if head.isdigit():
        if tail and not tail.isdigit():
            raise UserError(f"--user {text!r}: a uid takes a numeric gid, as in 1000:1000")
        uid = int(head)
        gid = int(tail) if tail else uid
        return RunAs(uid=uid, gid=gid, home=str(state_root / "claude" / str(uid)))
    try:
        entry = pwd.getpwnam(text)
    except KeyError:
        raise UserError(
            f"--user {text!r}: no such user on this machine (a number names a uid without one)"
        ) from None
    groups = tuple(sorted(set(os.getgrouplist(entry.pw_name, entry.pw_gid)) - {entry.pw_gid}))
    return RunAs(
        uid=entry.pw_uid, gid=entry.pw_gid, home=entry.pw_dir, groups=groups, user=entry.pw_name
    )


def state_home(run_as: RunAs, state_root: Path = STATE_ROOT) -> Path:
    """Return the directory calu keeps its own state for a user in (the snapshots).

    Args:
        run_as: The user.
        state_root: The root of calu's state.

    Returns:
        `<state_root>/state/<uid>`; `enter` makes it the process's `XDG_STATE_HOME`.
    """
    return state_root / "state" / str(run_as.uid)


def prepare(run_as: RunAs, state_root: Path = STATE_ROOT) -> None:
    """Create the directories calu provides for a user. Needs root; call before `enter`.

    Side effects: creates `state_home(run_as)` and, for a uid without a name, its home; both
    owned by the user, mode 0700. An existing directory keeps its content (whose owners are
    not changed) and gets owner and mode set again. A symbolic link in the place of one of
    the two is refused and not followed: following it would give the user the link's target.
    Missing directories above them (`state_root` and its `state/` and `claude/`) are created
    as root's, with the umask's mode. A named user's own home is not changed.

    Args:
        run_as: The user.
        state_root: The root of calu's state.

    Raises:
        UserError: If a named user's home directory does not exist, a directory cannot be
            created, or one of the two is something other than a directory (a symbolic link
            included); a directory handled before the failing one may already be the user's.
    """
    wanted = [state_home(run_as, state_root)]
    if run_as.user is None:
        wanted.append(Path(run_as.home))
    elif not Path(run_as.home).is_dir():
        raise UserError(
            f"the home directory {run_as.home} of {run_as.user} does not exist; the agent "
            "keeps its login and its conversations there"
        )
    for directory in wanted:
        try:
            directory.parent.mkdir(parents=True, exist_ok=True)
            if not directory.is_symlink():
                directory.mkdir(exist_ok=True)
            # Owner and mode are set through a descriptor opened without following a link,
            # so they reach the directory that was checked and nothing a link points to.
            descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as exc:
            if isinstance(exc, NotADirectoryError) or exc.errno == errno.ELOOP:
                raise UserError(f"cannot prepare {directory}: it is not a directory") from exc
            raise UserError(f"cannot prepare {directory}: {exc}") from exc
        try:
            os.fchown(descriptor, run_as.uid, run_as.gid)
            os.fchmod(descriptor, 0o700)
        except OSError as exc:
            raise UserError(f"cannot prepare {directory}: {exc}") from exc
        finally:
            os.close(descriptor)


def fs_identity(uid: int, gid: int, groups: tuple[int, ...]) -> None:
    """Set the calling thread's file-system uid, gid and supplementary groups (Linux).

    Only file access is affected; the process's real and effective ids stay as they are. A
    thread started by this one afterwards inherits the three.

    Args:
        uid: The file-system uid.
        gid: The file-system gid.
        groups: The supplementary groups.

    Raises:
        UserError: If the platform is not supported, or the kernel refuses (the process is
            not root) or did not apply the change.
    """
    number = SYS_SETGROUPS.get(os.uname().machine)
    if sys.platform != "linux" or number is None:
        raise UserError(
            f"running an agent as another user is not supported on {sys.platform} "
            f"{os.uname().machine}"
        )
    libc = ctypes.CDLL(None, use_errno=True)
    members = (ctypes.c_uint32 * len(groups))(*groups)
    if libc.syscall(number, len(groups), members) != 0:
        raise UserError(f"setgroups failed: {os.strerror(ctypes.get_errno())}")
    libc.setfsgid(gid)
    libc.setfsuid(uid)
    # Both calls return the previous value and report no error: ask again to see the result.
    if (libc.setfsuid(uid), libc.setfsgid(gid)) != (uid, gid):
        raise UserError(f"the file-system identity could not be set to {uid}:{gid}")


THREADS_END_S = 5.0
"""How long `enter` waits for threads that are just ending, such as the worker threads of an
event loop that was closed a moment ago. They are not told to stop; `enter` refuses if any
still runs after this time."""


def _other_threads(wait_s: float) -> list[str]:
    """Wait for the threads beside the calling one to end, and name those that did not.

    Args:
        wait_s: How long to wait in all.

    Returns:
        The names of the threads that still run; empty if the calling thread is alone.
    """
    deadline = time.monotonic() + wait_s
    current = threading.current_thread()
    for thread in threading.enumerate():
        if thread is not current:
            thread.join(max(0.0, deadline - time.monotonic()))
    return [thread.name for thread in threading.enumerate() if thread is not current]


def enter(run_as: RunAs, state_root: Path = STATE_ROOT) -> None:
    """Make this process work as the user wherever it touches files or starts programs.

    Side effects, for the rest of the process: sets the calling thread's file-system identity
    (`fs_identity`), so call it in the main thread before any other thread exists. It sets
    `XDG_STATE_HOME` to `state_home(run_as)`, so that the user's git can write calu's
    snapshots there. It sets `CLAUDE_CONFIG_DIR` to `<home>/.claude`, so that calu reads the
    conversations Claude Code keeps for that user. It makes `child` return that user. Everything
    that needs root's files (the credential store, the checker keys) must have been read first.

    Args:
        run_as: The user; `prepare` has been called for it.
        state_root: The root of calu's state.

    Raises:
        UserError: If other threads still run after `THREADS_END_S` seconds, or the identity
            cannot be set. In the second case the calling thread has been given root's file
            identity back as far as the kernel allows, and nothing else was changed.
    """
    global _active
    others = _other_threads(THREADS_END_S)
    if others:
        raise UserError(
            "the user cannot be switched while other threads of this process run, because "
            f"they would keep root's file access: {', '.join(others)}"
        )
    try:
        fs_identity(run_as.uid, run_as.gid, (run_as.gid, *run_as.groups))
    except UserError:
        # `fs_identity` may have changed the groups or the gid before its check failed: a
        # thread with half the user's identity must not go on as if nothing had happened.
        try:
            fs_identity(0, 0, (0,))
        except UserError:
            pass  # the first error is the one to report; the caller ends the process
        raise
    os.environ["XDG_STATE_HOME"] = str(state_home(run_as, state_root))
    from calu.harness import registry as harness_registry

    installation = harness_registry.get("claude").installation
    if installation is not None:
        os.environ.update(installation.config_env(Path(run_as.home)))
    _active = run_as


def as_root[T](work: Callable[..., T], *arguments: Any) -> T:
    """Run a function with root's file access, also after `enter`.

    Before `enter` the function is simply called. After it, the function runs in a thread of
    its own whose file-system identity is set back to root; the calling thread and every
    other thread keep the user's (measured: `spikes/spike_fs_identity.py` in the commit
    `0f3ccaeb`). Blocks until the function returns. Use it only for calu's own files, never
    for a path the user controls.

    Args:
        work: The function.
        *arguments: Its arguments.

    Returns:
        What the function returned.

    Raises:
        UserError: If the thread cannot get root's identity.
        BaseException: Whatever `work` raises is raised again here, after the thread ends.
    """
    if _active is None:
        return work(*arguments)
    outcome: list[T] = []
    failure: list[BaseException] = []

    def body() -> None:
        """Take root's file identity, call the function and keep its outcome."""
        try:
            fs_identity(0, 0, (0,))
            outcome.append(work(*arguments))
        except BaseException as exc:
            failure.append(exc)

    thread = threading.Thread(target=body, name="calu-as-root")
    thread.start()
    thread.join()
    if failure:
        raise failure[0]
    return outcome[0]


def active() -> RunAs | None:
    """Return the user `enter` switched to.

    Returns:
        The user, or None while calu works as the user it runs as.
    """
    return _active


def home() -> Path:
    """Return the home directory of the user calu works for, which is the agent's.

    Returns:
        The home of the user `enter` switched to; otherwise `Path.home()`, which after `enter`
        is still root's.
    """
    return Path.home() if _active is None else Path(_active.home)


def expanduser(text: str) -> Path:
    """Expand a leading `~` the way a shell of the agent does.

    Args:
        text: A path as the agent or a setting writes it.

    Returns:
        The path, with `~` as `home` and `~name` as that user's home. Several slashes after
        the `~` count as one. A name nobody has stays as written, and so does a path without
        a `~`.
    """
    head, _, rest = text.partition("/")
    # Joined with a path that begins with a slash, the home would be dropped.
    return home() / rest.lstrip("/") if head == "~" else Path(os.path.expanduser(text))


def hide(names: Iterable[str]) -> None:
    """Keep variables of this process's environment from the programs it starts (`child`).

    Args:
        names: The variables, such as the keys that calu's env file brought in.
    """
    _hidden.update(names)


def child(env: Mapping[str, str] | None = None, keep: Sequence[str] = CHILD_KEEP) -> dict[str, Any]:
    """Return the keyword arguments that start a program as the user calu works for.

    For `subprocess.run`, `subprocess.Popen` and `anyio.run_process`:
    `subprocess.run(command, cwd=..., **child(environment))`.

    Args:
        env: The environment the caller wants the program to have; None means calu's own.
        keep: The shell patterns of the variables the program keeps after `enter`. A caller
            that starts Claude Code's CLI and needs its login variables passes a wider list.

    Returns:
        Without `enter`: `env` with the given variables, or calu's. After `enter`: `user`,
        `group`, `extra_groups`, and an `env` built from an empty one: the given variables that
        match `keep`, with `HOME`, `USER` and `LOGNAME` of the user. Left out of it are
        variables with an empty value and `CLAUDE_CONFIG_DIR`, also if they match, and `USER`
        and `LOGNAME` for a uid without a name (`calu.launch.environment`). Never in it, before
        and after: the names of `hide`, `calu.config.PROVIDER_KEYS` and `CALU_SECRET_ENV`. git runs
        programs that a repository configures, and an agent can write that configuration.
    """
    # Imported here, so that importing this module does not load `calu.config`.
    from calu.config import CALU_SECRET_ENV, PROVIDER_KEYS

    secret = _hidden | PROVIDER_KEYS | CALU_SECRET_ENV
    given = {n: v for n, v in (os.environ if env is None else env).items() if n not in secret}
    if _active is None:
        return {"env": given}
    built = environment(_active.spec("").model_copy(update={"keep": tuple(keep)}), given)
    return {
        "user": _active.uid,
        "group": _active.gid,
        "extra_groups": list(_active.groups),
        "env": built,
    }


def login_path() -> str:
    """Return the `PATH` for an agent: that of the user's login shell, then calu's own.

    sudo gives root a `PATH` of the system's directories only. The programs in the user's home
    (`~/.local/bin`, a rustup's) are not on it, and an agent needs them. What calu was started
    with stays behind them: a container may name its tools there.

    Side effect: with calu as root for a user, starts that user's shell once, as the user, which
    runs the user's profile.

    Returns:
        The directories, each once. calu's own `PATH` alone if nobody was switched to, for a uid
        without a name, and if the shell gave none within `LOGIN_SHELL_S`.
    """
    own = os.environ.get("PATH", os.defpath)
    if _active is None or _active.user is None:
        return own
    try:
        done = subprocess.run(
            [pwd.getpwnam(_active.user).pw_shell or "/bin/sh", "-lc", "echo; printenv PATH"],
            cwd=_active.home,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=LOGIN_SHELL_S,
            check=True,
            **child(),
        )
    except KeyError, OSError, ValueError, subprocess.SubprocessError:
        return own
    # A profile may print something of its own before.
    theirs = done.stdout.splitlines()[-1] if done.stdout else ""
    parts = [*theirs.split(os.pathsep), *own.split(os.pathsep)]
    return os.pathsep.join(dict.fromkeys(filter(None, parts)))


def agent(env: Mapping[str, str], keep: Sequence[str] = ()) -> dict[str, Any]:
    """Return the keyword arguments that start a coding agent, or a command of one.

    Side effect: that of `login_path`; it can block for `LOGIN_SHELL_S`.

    Args:
        env: The environment the program is to have. An empty value hides a variable.
        keep: Shell patterns of the variables it keeps after `enter`, besides `BASE_KEEP`.

    Returns:
        Without `enter`: `{"env": env}`. After it, as `child`, with `login_path` as `PATH`.
    """
    if _active is None:
        return {"env": dict(env)}
    return child({**env, "PATH": login_path()}, (*BASE_KEEP, *keep))


SYSTEM_CONFIG = "/etc"
"""`XDG_CONFIG_HOME` of a calu that runs as root: its credentials are in `/etc/calu`."""

SYSTEM_STATE = "/var/lib"
"""`XDG_STATE_HOME` of a calu that runs as root: its state is in `/var/lib/calu`."""

INSTALL_HINT = (
    "curl -fsSL https://raw.githubusercontent.com/kadeng/calu/main/install.sh "
    "| sudo bash -s -- --with-sandbox"
)
"""How to install calu where only root can change it, as the README does."""


def own_files_warning() -> str:
    """Say that the coding agent can change calu's program files, if it can.

    Returns:
        One sentence with the command that installs calu as root; "" if only root can change
        the `calu` script, the Python that runs it and calu's package (`writable_by_others`).
    """
    script = Path(sys.executable).parent / "calu"
    if not writable_by_others([script, Path(sys.executable), Path(__file__).parent]):
        return ""
    return (
        "calu's program files can be changed without root, so a coding agent could change the "
        f"program that supervises it. Install calu as root: {INSTALL_HINT}"
    )


def use_system_directories(environ: MutableMapping[str, str], euid: int) -> None:
    """Point a calu that runs as root at the system directories (requirement 26).

        root, started through sudo        ──► always /etc/calu and /var/lib/calu: the
                                              variables sudo let through may be the user's
        root otherwise, variable not set  ──► the same
        root otherwise, variable set      ──► kept: root chose it (a container, a test)
        not root                          ──► nothing changes

    Side effect: sets `XDG_CONFIG_HOME` and `XDG_STATE_HOME` in `environ`.

    Args:
        environ: The process environment.
        euid: The effective uid of the process.
    """
    if euid != 0:
        return
    forced = "SUDO_UID" in environ
    for name, value in (("XDG_CONFIG_HOME", SYSTEM_CONFIG), ("XDG_STATE_HOME", SYSTEM_STATE)):
        if forced or not environ.get(name):
            environ[name] = value


def writable_by_others(paths: Sequence[Path]) -> list[str]:
    """Find what somebody other than root could change among files and all their parents.

    Symbolic links are followed first: checked are the target and the target's parents. The
    directory that holds a link is not checked, so a link that somebody else could replace is
    not reported. Only owner and mode bits are read, no access control lists.

    Args:
        paths: Files or directories of calu's installation.

    Returns:
        One sentence per path, or parent directory of one, that is not owned by root or is
        writable by its group or by everybody; empty if there is none.
        A path that does not exist is reported too.
    """
    problems: list[str] = []
    seen: set[Path] = set()
    for path in paths:
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            problems.append(f"{path}: {exc}")
            continue
        for place in (resolved, *resolved.parents):
            if place in seen:
                continue
            seen.add(place)
            status = place.stat()
            if status.st_uid != 0:
                problems.append(f"{place} belongs to uid {status.st_uid}, not to root")
            elif status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                problems.append(f"{place} is writable by its group or by everybody")
    return problems


def only_root_writes(path: Path, owner: int = 0) -> bool:
    """Tell whether a file of calu can be read and changed by root alone.

    Args:
        path: The file, for example the credential store.
        owner: The uid that stands for root (a test passes its own).

    Returns:
        True if this process runs as `owner`, the file is a regular file that belongs to
        `owner` and grants nothing to its group or to others, and its directory belongs to
        `owner` and cannot be written by its group or by others. False otherwise, also when
        the file does not exist.
    """
    if os.geteuid() != owner:
        return False
    try:
        own, directory = path.lstat(), path.parent.stat()
    except OSError:
        return False
    return (
        stat.S_ISREG(own.st_mode)
        and own.st_uid == owner
        and not own.st_mode & 0o077
        and directory.st_uid == owner
        and not directory.st_mode & 0o022
    )


def sudo_command(arguments: Sequence[str], user: str, executable: Path) -> list[str]:
    """Build the command that runs calu again as root for the invoking user.

    Args:
        arguments: calu's own arguments as they were given, without the program name.
        user: The login name of the invoking user.
        executable: The `calu` console script of this installation.

    Returns:
        `sudo -- <executable> <subcommand> --user <user> --from-sudo <the other arguments>`;
        without arguments the subcommand is left out. The two options follow the subcommand
        (the first argument), so they come before a literal `--` that ends the options.
        `--sudo` is dropped where it is an option, that is before the first `--`; after it,
        every argument is kept as given.

    Example:
        `["start", "--sudo", "--", "DIR"]` becomes
        `["sudo", "--", <executable>, "start", "--user", "ada", "--from-sudo", "--", "DIR"]`.
    """
    if not arguments:
        return ["sudo", "--", str(executable), "--user", user, "--from-sudo"]
    subcommand, *rest = arguments
    end = rest.index("--") if "--" in rest else len(rest)
    kept = [argument for argument in rest[:end] if argument != "--sudo"] + rest[end:]
    return ["sudo", "--", str(executable), subcommand, "--user", user, "--from-sudo", *kept]
