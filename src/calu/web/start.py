"""The "new session" dialog of `calu web`: choose a folder, make one, or clone a repository.

See agent/records/PLAN.md D270 (the owner's request of 2026-11-24).

    /start?at=<folder>          the dialog, in a window of its own: the folders below the
                                projects directory of the `calu serve` of this host and user
    POST /start                 makes the folder (a new name, or a `git clone`), files a
                                session request there if asked (`calu.session_requests`), and
                                turns the window into the chat pane of that folder if asked;
                                or continues a conversation of the folder (`check_resume`)

What may happen on disk is bounded twice. Every folder is checked against the server's projects
directory with the server's own rule (`calu.projects_dir.served_path`: below it, no hidden
part), before and after it is made. The web interface does its file access as the user it
works for (`calu web --sudo`, `calu serve`: `calu.asuser.enter`). So a folder or a clone
belongs to that user and goes only where that user may write. `git` runs as that user too
(`calu.asuser.child`).

A clone takes `https://`, `ssh://` and `user@host:path` addresses only: git's other transports
include `ext::`, which runs a command. Git asks nothing (no terminal prompt, ssh in batch
mode), and a clone that takes longer than `CLONE_TIMEOUT_S` is stopped and its folder removed.
"""

import os
import pwd
import re
import shutil
import signal
import subprocess
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from calu import asuser
from calu.harness import registry as harness_registry
from calu.harness.api import Transcript
from calu.harness.choices import AgentChoice
from calu.projects_dir import NotServed, served_path

CLONE_TIMEOUT_S = 300.0
"""How long a `git clone` may take before it is stopped."""

KILLED_END_S = 10.0
"""How long to wait for the processes of a stopped clone to end after they were killed."""

MAX_LISTED = 300
"""How many folders the dialog lists at one level."""

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
"""A new folder's name: no path separator, not hidden, no leading dash, at most 100 chars."""

_SCP = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[A-Za-z0-9._~/+-]+$")
"""An scp-like git address, e.g. `git@github.com:kadeng/calu.git`."""


class StartRefused(Exception):
    """The folder or the agent cannot be used; the message is for the person in the dialog."""


def agent_of(offered: Sequence[AgentChoice], key: str) -> AgentChoice:
    """Find the coding agent and model a form names.

    Args:
        offered: What a session in the folder can run on (`calu.harness.choices.choices_in`).
        key: The value of the form's field `agent` (`AgentChoice.key`).

    Returns:
        The choice.

    Raises:
        StartRefused: If it is not on offer, for example because the settings changed after
            the form was shown.
    """
    for choice in offered:
        if choice.key == key:
            return choice
    raise StartRefused(f"no coding agent {key!r} is enabled here")


def web_user() -> str:
    """Name the user whose files the web interface works with.

    Returns:
        The user `calu.asuser.enter` switched to (a root `calu web` working for a user), else
        the user this process runs as.
    """
    active = asuser.active()
    if active is not None:
        return active.user or str(active.uid)
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        return str(os.geteuid())


def folder(projects: Path, at: str) -> Path:
    """Resolve a folder of the dialog, given relative to the projects directory.

    Args:
        projects: The server's projects directory (resolved).
        at: The folder below it, e.g. "shop/api"; "" for the projects directory itself.

    Returns:
        The resolved folder; it may not exist.

    Raises:
        StartRefused: If it lies outside the projects directory or in a hidden folder
            (`served_path`), or holds a NUL character.
    """
    if "\0" in at:
        raise StartRefused("a folder name holds no NUL character")
    try:
        return served_path(projects, str(projects / at.strip("/")), "this machine")
    except NotServed as exc:
        raise StartRefused(str(exc)) from exc


def listing(projects: Path, at: str) -> list[str]:
    """List the folders the dialog offers at one level.

    Args:
        projects: The server's projects directory (resolved).
        at: The folder below it whose folders are listed.

    Returns:
        The names of its folders, without hidden ones, sorted, at most `MAX_LISTED`.

    Raises:
        StartRefused: If `at` is outside the projects directory, hidden, no folder,
            or cannot be read.
    """
    base = folder(projects, at)
    if not base.is_dir():
        raise StartRefused(f"{base} is no folder")
    try:
        names = [
            entry.name
            for entry in os.scandir(base)
            if entry.is_dir() and not entry.name.startswith(".")
        ]
    except OSError as exc:
        raise StartRefused(f"{base} cannot be read: {exc.strerror}") from exc
    return sorted(names, key=str.lower)[:MAX_LISTED]


def clone_refusal(url: str) -> str | None:
    """Tell whether a git address may be cloned.

    Args:
        url: The address as typed.

    Returns:
        None for `https://…`, `ssh://…` and `user@host:path`; otherwise why not.
    """
    if url.startswith("-") or "::" in url or any(c.isspace() for c in url):
        return "that is no git address calu clones"
    if url.startswith(("https://", "ssh://")) or _SCP.match(url):
        return None
    return "calu clones https://, ssh:// and user@host:path addresses only"


def repository_name(url: str) -> str:
    """Derive a folder name from the last part of a git address.

    Args:
        url: The address, e.g. `https://github.com/kadeng/calu.git`.

    Returns:
        The last part without `.git`, e.g. "calu"; "" if nothing is left, also for an address
        that ends in `/.git`, where `git clone` takes the part before it.
    """
    last = re.split(r"[/:]", url.rstrip("/"))[-1]
    return last.removesuffix(".git")


Runner = Callable[..., subprocess.CompletedProcess[str]]
"""`run_group`, or a fake of it in tests."""


def run_group(
    command: Sequence[str], *, timeout: float, **options: Any
) -> subprocess.CompletedProcess[str]:
    """Run a program in a session of its own and stop it with its children at a time limit.

    `subprocess.run` kills only the program itself at its limit. The `git index-pack` that
    `git clone` starts would go on and write into the folder after it was removed.

    Args:
        command: The program and its arguments.
        timeout: How long it may take, in seconds.
        **options: Passed on to `subprocess.Popen` (`env`, `user` and the like).

    Returns:
        The exit code and what the program wrote to stdout and stderr, as text.

    Raises:
        subprocess.TimeoutExpired: If the limit passed. The program and its process group have
            been killed. The call has then waited, for at most `KILLED_END_S`, until no process
            held the program's output open any more.
        OSError: If the program could not be started.
    """
    with subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        **options,
    ) as process:
        try:
            out, err = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            with suppress(subprocess.TimeoutExpired):
                process.communicate(timeout=KILLED_END_S)
            raise
    return subprocess.CompletedProcess(command, process.returncode, out, err)


def transcripts(directory: Path) -> list[Transcript]:
    """List the conversations Claude Code itself keeps for `directory`.

    Args:
        directory: Project directory.

    Returns:
        Stored transcripts, newest first, or empty list if unavailable.
    """
    archive = harness_registry.get("claude").conversations
    return archive.list_conversations(directory) if archive is not None else []


def check_resume(
    projects: Path, at: str, name: str, url: str, session_id: str, known: Mapping[str, str]
) -> str:
    """Check a conversation the dialog is asked to continue, before anything is filed.

    A conversation is continued in the folder it was started in. Claude Code keeps its
    transcripts per folder, so for one of its conversations the transcripts of the folder are
    read, as the user the web interface works for. For the other harnesses calu's own record
    decides. Writes nothing.

    Args:
        projects: The server's projects directory (resolved).
        at: The chosen folder below it.
        name: The dialog's new folder name; must be "".
        url: The dialog's git address; must be "".
        session_id: The conversation's id, typed or chosen from the list.
        known: The conversations calu has recorded for the folder and the harness of each
            (`calu.herd.known_conversations`).

    Returns:
        The id in its usual form (lower case, with dashes).

    Raises:
        StartRefused: With a new folder or a repository; for an id that is no UUID; or when
            the folder has no conversation with that id that can be continued.
    """
    if name.strip() or url.strip():
        raise StartRefused(
            "A conversation is continued in the folder it belongs to: leave the new folder "
            "and the repository empty to continue one."
        )
    try:
        wanted = str(uuid.UUID(session_id.strip()))
    except ValueError:
        raise StartRefused(f"{session_id!r} is no conversation id (a UUID)") from None
    target = folder(projects, at)
    if known.get(wanted, "claude") != "claude":
        return wanted
    if wanted not in {found.session_id for found in transcripts(target)}:
        raise StartRefused(
            f"Claude Code keeps no conversation {wanted} for {target}, and calu knows of none "
            "on another harness there. A conversation is continued in the folder it was "
            "started in; the list offers the conversations of this folder."
        )
    return wanted


def prepare(projects: Path, at: str, name: str, url: str, run: Runner = run_group) -> Path:
    """Make the folder a session is to start in, as the dialog asked.

        url given      ──► `git clone url <at>/<name or the repository's name>`
        name given     ──► a new, empty folder <at>/<name>
        neither        ──► the folder <at> itself, which must exist

    Side effects: creates a folder, or runs `git clone` as the user the web interface works
    for (`calu.asuser.child`), with no terminal prompt, ssh in batch mode and a limit of
    `CLONE_TIMEOUT_S`. A clone stopped at that limit has its folder removed. Nothing is
    written when a check fails.

    Args:
        projects: The server's projects directory (resolved).
        at: The folder below it the new folder goes in, or the chosen folder.
        name: The new folder's name; "" for the repository's name or for no new folder.
        url: The git address; "" for no clone.
        run: Runs git (`run_group`).

    Returns:
        The folder, resolved; it exists.

    Raises:
        StartRefused: If a folder is outside the projects directory or hidden, a name or an
            address is refused, no folder name is given and none can be derived from the
            address, the new folder exists already, or git or the file system fails (the
            message says which and why).
    """
    base = folder(projects, at)
    name, url = name.strip(), url.strip()
    if url:
        why = clone_refusal(url)
        if why:
            raise StartRefused(why)
        name = name or repository_name(url)
        if not name:
            raise StartRefused("that address names no repository; give the new folder a name")
    if name and not _NAME.match(name):
        raise StartRefused(
            f"{name!r} is no folder name calu makes: letters, digits, '.', '_' and '-', not "
            "starting with '.' or '-'"
        )
    if not name:
        if not base.is_dir():
            raise StartRefused(f"{base} is no folder")
        return base
    if not base.is_dir():
        raise StartRefused(f"{base} is no folder to make {name} in")
    target = folder(projects, str(base.relative_to(projects) / name))
    if target.exists():
        raise StartRefused(f"{target} exists already; choose it in the list instead")
    if not url:
        try:
            target.mkdir(mode=0o755)
        except OSError as exc:
            raise StartRefused(f"{target} cannot be made: {exc.strerror}") from exc
        return folder(projects, str(target.relative_to(projects)))
    _clone(url, target, run)
    return folder(projects, str(target.relative_to(projects)))


def _clone(url: str, target: Path, run: Runner) -> None:
    """Run `git clone` as the user the web interface works for.

    A clone that takes too long is killed with the processes it started, so git cannot remove
    what it wrote. This function then removes `target` itself, so that the same clone can be
    tried again.

    Args:
        url: A checked address (`clone_refusal`).
        target: The folder to clone into; it does not exist.
        run: Runs git.

    Raises:
        StartRefused: If git is missing, fails or takes longer than `CLONE_TIMEOUT_S`. The
            message names `target` if it could not be removed.
    """
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_SSH_COMMAND": "ssh -o BatchMode=yes",
    }
    command: Sequence[str] = [
        "git",
        "-c", "protocol.allow=never",
        "-c", "protocol.https.allow=always",
        "-c", "protocol.ssh.allow=always",
        "clone", "--", url, str(target),
    ]  # fmt: skip
    keep = (*asuser.CHILD_KEEP, "GIT_TERMINAL_PROMPT", "GIT_SSH_COMMAND")
    try:
        done = run(list(command), timeout=CLONE_TIMEOUT_S, **asuser.child(env, keep))
    except FileNotFoundError as exc:
        raise StartRefused("git is not installed on this machine") from exc
    except subprocess.TimeoutExpired as exc:
        shutil.rmtree(target, ignore_errors=True)
        left = f"; remove the incomplete {target} before you try again" if target.exists() else ""
        raise StartRefused(f"git clone took longer than {CLONE_TIMEOUT_S:.0f} s{left}") from exc
    if done.returncode != 0:
        said = (done.stderr or done.stdout).strip().splitlines()
        raise StartRefused("git clone failed: " + (said[-1] if said else f"exit {done.returncode}"))
