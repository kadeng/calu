"""The steps of setting up a long-running container for calu (requirements 105 and 106).

Each is one command of `calu container` (`agent/records/notes/features-architecture.md`).
Every step asks nothing on the terminal: its choices are arguments, so that a person or an
agent (the skill of `calu wizard`) can call it. Nothing here needs the calu user password;
`calu container join` and `calu serve`, which do, stay with the person.

    status    the host's containers; one container in detail
    create    a new container from calu's image, with a project folder mounted
    add-user  an unprivileged user in a container
    install   tmux, bubblewrap, socat or curl in a container
    serve     `calu serve` in the container's tmux session "calu": start, state, stop

Docker goes through a `calu.containers.Runner`; `git clone` and `docker build`, whose
progress a person watches, go through a `Terminal`. Tests pass fakes of both.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from importlib import resources
from pathlib import Path, PurePosixPath

from calu import containers
from calu.containers import ContainerError, Runner
from calu.db.local import DockerNames

Terminal = Callable[[list[str]], int]
"""Runs a command with this process's standard input and output and returns its exit code.
Raises `ContainerError` if the program is missing."""

SESSION = "calu"
"""The tmux session in the container that runs `calu serve`."""

DETACH_KEYS = "Ctrl-b d"
"""tmux's default keys to detach from a session."""

IMAGE = "calu-container"
"""The repository name of the images `create` builds."""

PROJECTS = "/projects"
"""Where a new container mounts its project folder by default."""

NAME_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")
"""A name Docker accepts for a container."""

USER_PATTERN = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
"""A login name `useradd` accepts on Debian and Ubuntu without `--badname`."""

STOP_WAIT = 30.0
"""Seconds `stop_server` waits for `calu serve` to end after Ctrl-C."""


def run_on_terminal(args: list[str]) -> int:
    """Run a command with this process's standard streams (the default `Terminal`).

    Args:
        args: The command.

    Returns:
        Its exit code.

    Raises:
        ContainerError: If the program is not installed.
    """
    try:
        return subprocess.call(args)
    except FileNotFoundError as exc:
        raise ContainerError(f"{args[0]} is not installed or not on PATH") from exc


def _ok(done: subprocess.CompletedProcess[str], what: str) -> str:
    """Return a command's output, or raise if it failed.

    Args:
        done: The finished command.
        what: What it was for, for the message.

    Returns:
        Its standard output.

    Raises:
        ContainerError: If the exit code is not 0.
    """
    if done.returncode != 0:
        said = (done.stderr or done.stdout).strip()
        raise ContainerError(f"{what} failed (exit {done.returncode}): {said}")
    return done.stdout


def _exec(name: str, *command: str, user: str = "root") -> list[str]:
    """Build `docker exec` of a command in a container, without a terminal.

    Args:
        name: The container.
        *command: The command in it.
        user: Who runs it there.

    Returns:
        The argument list.
    """
    return ["docker", "exec", "-u", user, name, *command]


def check_docker(run: Runner) -> None:
    """Make sure Docker answers.

    Args:
        run: Runs the command.

    Raises:
        ContainerError: If `docker info` fails or docker is missing.
    """
    _ok(
        run(["docker", "info", "--format", "{{.ServerVersion}}"], None),
        "`docker info` (is Docker running, and may you use it?)",
    )


@dataclass(frozen=True)
class Listed:
    """A container as `status` lists it."""

    name: str
    state: str
    """Docker's state, such as running, exited, created or paused."""
    image: str
    joined: bool
    """Whether it is on calu's network. `calu container join` connects it, except a container on
    the host's network, for which this stays False."""

    def line(self) -> str:
        """Render it as one line.

        Returns:
            Name, state, image, and "joined" when it is.
        """
        joined = "  joined" if self.joined else ""
        return f"{self.name}  ({self.state}, {self.image}){joined}"


def _labels(text: str) -> dict[str, str]:
    """Read the labels of `docker ps --format '{{json .}}'` ("k=v,k=v").

    Args:
        text: The field `Labels`.

    Returns:
        The labels.
    """
    pairs = (part.partition("=") for part in text.split(",") if part)
    return {key: value for key, _, value in pairs}


def list_containers(run: Runner, names: DockerNames) -> list[Listed]:
    """List the host's containers, without calu's own database container.

    Args:
        run: Runs `docker ps`.
        names: calu's Docker names: the database's compose project is left out, and its
            network marks a container as joined.

    Returns:
        The containers: the running ones first, each group by name.

    Raises:
        ContainerError: If `docker ps` fails or its output cannot be read.
    """
    out = _ok(run(["docker", "ps", "-a", "--format", "{{json .}}"], None), "`docker ps`")
    found: list[Listed] = []
    for line in out.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            name = str(row["Names"]).split(",")[0]
            networks = set(str(row.get("Networks", "")).split(","))
            labels = _labels(str(row.get("Labels", "")))
            state = str(row.get("State", "unknown"))
            image = str(row.get("Image", ""))
        except (ValueError, KeyError, TypeError) as exc:
            raise ContainerError(f"cannot read a line of `docker ps`: {exc}") from exc
        if labels.get("com.docker.compose.project") == names.project:
            continue
        found.append(Listed(name, state, image, names.network in networks))
    return sorted(found, key=lambda listed: (listed.state != "running", listed.name))


def exists(run: Runner, name: str) -> bool:
    """Say whether Docker has a container of that name.

    Args:
        run: Runs `docker container inspect`.
        name: The name.

    Returns:
        True if it exists.
    """
    return run(["docker", "container", "inspect", name], None).returncode == 0


@dataclass(frozen=True)
class Mount:
    """A mount of a container."""

    kind: str
    """The kind of mount: bind, volume or tmpfs."""
    source: str
    destination: str


def mounts(run: Runner, name: str) -> list[Mount]:
    """Read a container's mounts.

    Args:
        run: Runs `docker inspect`.
        name: The container.

    Returns:
        Its mounts, in Docker's order.

    Raises:
        ContainerError: If `docker inspect` fails or its output cannot be read.
    """
    out = _ok(
        run(
            ["docker", "inspect", "--type", "container", "--format", "{{json .Mounts}}", name], None
        ),
        f"`docker inspect {name}`",
    )
    try:
        rows = json.loads(out) or []
        return [
            Mount(str(row.get("Type", "")), str(row.get("Source", "")), str(row["Destination"]))
            for row in rows
        ]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ContainerError(f"cannot read the mounts of {name}: {exc}") from exc


def projects_default(found: Sequence[Mount]) -> str:
    """Propose the projects directory of a container.

    Args:
        found: Its mounts.

    Returns:
        The parent of the first bind mount (the mount itself when its parent is /), or
        `PROJECTS` without a bind mount.
    """
    for mount in found:
        if mount.kind == "bind":
            parent = str(PurePosixPath(mount.destination).parent)
            return mount.destination if parent == "/" else parent
    return PROJECTS


def server_state(run: Runner, name: str) -> str:
    """Say what the tmux session `SESSION` in a container holds.

    Args:
        run: Runs tmux there.
        name: The container.

    Returns:
        "none" without the session (or without tmux), "running" while its command runs,
        "ended" after.
    """
    done = run(_exec(name, "tmux", "display-message", "-p", "-t", SESSION, "#{pane_dead}"), None)
    if done.returncode != 0:
        return "none"
    # Without the session, tmux still exits with 0 and prints an empty line when its server
    # runs for another session.
    return {"0": "running", "1": "ended"}.get(done.stdout.strip(), "none")


def claude_login(run: Runner, name: str, user: str) -> bool:
    """Say whether Claude Code is logged in for a user of a container.

    Args:
        run: Runs `calu login --status` in the container.
        name: The container.
        user: The user ("root" for root).

    Returns:
        True if logged in; False if not, or if calu is not installed there.
    """
    status = _exec(name, "calu", "login", "--user", user, "--status")
    return run(status, None).returncode == 0


@dataclass(frozen=True)
class Details:
    """What `status NAME` reports about one container."""

    name: str
    state: str
    image: str
    joined: bool
    mounts: list[Mount] = field(default_factory=list)
    users: list[str] = field(default_factory=list)
    """The unprivileged users (uid 1000 to 59999); root is always there."""
    programs: list[str] = field(default_factory=list)
    """Which of claude, socat, bwrap, curl, bash and tmux are installed."""
    user_namespaces: str = "unknown"
    """Whether Claude Code's sandbox can create its namespaces: "yes", "no" or "unknown"."""
    calu: str = ""
    """What `calu --version` prints there; "" without calu."""
    projects: str = PROJECTS
    """It holds the projects directory that `projects_default` proposes."""
    server: str = "none"
    """The state of the tmux session `SESSION` is "none", "running" or "ended"."""
    logins: dict[str, bool] = field(default_factory=dict)
    """Whether Claude Code is logged in for root and each user; empty without calu."""

    def text(self) -> str:
        """Render the details for a person.

        Returns:
            One line per fact.
        """
        lines = [Listed(self.name, self.state, self.image, self.joined).line()]
        if self.state != "running":
            return lines[0]
        lines += [
            f"  mount {m.kind}: {m.source or '(anonymous)'} -> {m.destination}" for m in self.mounts
        ]
        lines += [
            f"  users: root{''.join(', ' + user for user in self.users)}",
            f"  programs: {', '.join(self.programs) or 'none of those calu looks for'}",
            f"  user namespaces (Claude Code's sandbox): {self.user_namespaces}",
            f"  calu: {self.calu or 'not installed'}",
            f"  projects directory proposed: {self.projects}",
            f"  calu serve in tmux session {SESSION!r}: {self.server}",
        ]
        lines += [
            f"  Claude Code logged in for {user}: {'yes' if ok else 'no'}"
            for user, ok in self.logins.items()
        ]
        return "\n".join(lines)


def details(run: Runner, names: DockerNames, name: str) -> Details:
    """Find out everything `status NAME` reports about a container; changes nothing.

    Args:
        run: Runs docker (`ps`, `inspect`, and commands as root in a running container).
        names: calu's Docker names.
        name: The container.

    Returns:
        The details; for a container that does not run, only its name, state and image.

    Raises:
        ContainerError: If Docker has no such container or its answers cannot be read.
    """
    listed = {item.name: item for item in list_containers(run, names)}
    if name not in listed:
        raise ContainerError(f"Docker has no container {name!r} (or it is calu's database)")
    item = listed[name]
    if item.state != "running":
        return Details(item.name, item.state, item.image, item.joined)
    found = containers.inspect(name, run)
    present = mounts(run, name)
    logins: dict[str, bool] = {}
    if found.calu:
        logins = {user: claude_login(run, name, user) for user in ("root", *found.users)}
    return Details(
        name=item.name,
        state=item.state,
        image=item.image,
        joined=item.joined,
        mounts=present,
        users=list(found.users),
        programs=sorted(found.programs),
        user_namespaces=found.userns,
        calu=found.calu,
        projects=projects_default(present),
        server=server_state(run, name),
        logins=logins,
    )


def as_json(value: Listed | Details | Sequence[Listed]) -> str:
    """Render what `status` found as JSON for a program that reads it.

    Args:
        value: One container, its details, or the list.

    Returns:
        The JSON text, indented.
    """
    if isinstance(value, Listed | Details):
        return json.dumps(asdict(value), indent=2)
    return json.dumps([asdict(item) for item in value], indent=2)


@dataclass(frozen=True)
class NewUser:
    """An unprivileged user to create."""

    name: str
    uid: int
    gid: int


def default_ids(folder: Path | None) -> tuple[int, int]:
    """Propose the uid and gid of a new unprivileged user.

    Args:
        folder: The project folder on the host it is to write, or None.

    Returns:
        The folder's owner when that is not root; else this process's ids when they are not
        root's; else 1000 and 1000.
    """
    if folder is not None:
        try:
            found = folder.stat()
            if found.st_uid != 0:
                return found.st_uid, found.st_gid
        except OSError:
            pass
    if os.getuid() != 0:
        return os.getuid(), os.getgid()
    return 1000, 1000


def add_user_command(name: str, user: NewUser) -> list[str]:
    """Build the command that creates a user in an existing container.

    Args:
        name: The container.
        user: The user.

    Returns:
        `docker exec` of `groupadd` (when the gid has no group) and `useradd`, with the name
        and the ids as arguments of the script, not as parts of it.
    """
    script = (
        'getent group "$3" >/dev/null || groupadd --gid "$3" "$1"; '
        'useradd --create-home --shell /bin/bash --uid "$2" --gid "$3" "$1"'
    )
    return _exec(name, "sh", "-c", script, "sh", user.name, str(user.uid), str(user.gid))


def add_user(run: Runner, name: str, user: NewUser) -> None:
    """Create an unprivileged user in a running container.

    Args:
        run: Runs the commands as root in the container.
        name: The container.
        user: The user.

    Raises:
        ContainerError: If the name or the uid is taken there, or `useradd` fails.
    """
    if run(_exec(name, "id", "-u", user.name), None).returncode == 0:
        raise ContainerError(f"{name} has a user {user.name} already")
    if run(_exec(name, "getent", "passwd", str(user.uid)), None).returncode == 0:
        raise ContainerError(f"the uid {user.uid} is taken in {name}")
    _ok(run(add_user_command(name, user), None), f"creating the user {user.name} in {name}")


def install(run: Runner, name: str, programs: Sequence[str]) -> list[str]:
    """Install programs in a running container with its package manager, as root.

    Args:
        run: Runs the commands.
        name: The container.
        programs: Keys of `containers.PACKAGES` (socat, bwrap, curl, tmux).

    Returns:
        The programs that were missing and are installed now; [] if none was missing.

    Raises:
        ContainerError: If a program is unknown, the container does not run or has no
            apt-get, dnf or apk, or the installation fails.
    """
    unknown = [program for program in programs if program not in containers.PACKAGES]
    if unknown:
        known = ", ".join(sorted(containers.PACKAGES))
        raise ContainerError(f"cannot install {', '.join(unknown)}; known: {known}")
    found = containers.inspect(name, run)
    containers.require_running(found)
    missing = [program for program in programs if program not in found.programs]
    if not missing:
        return []
    commands, note = containers.install_commands(found, missing)
    if note:
        raise ContainerError(note)
    for command in commands:
        _ok(run(command, None), f"installing {', '.join(missing)} in {name}")
    return missing


@dataclass(frozen=True)
class NewContainer:
    """A container `create` makes from calu's image."""

    name: str
    folder: Path
    """The project folder on the host."""
    target: str
    """Where the container mounts it."""
    user: NewUser | None
    """The unprivileged user, or None for root only."""
    sandbox: bool
    """Whether it gets the options Claude Code's sandbox needs."""
    apparmor: bool
    """Whether Docker uses AppArmor (then the sandbox needs `apparmor=unconfined` too)."""

    @property
    def image(self) -> str:
        """The image's tag.

        Returns:
            `calu-container:root`, or `calu-container:<user>-<uid>-<gid>`.
        """
        if self.user is None:
            return f"{IMAGE}:root"
        return f"{IMAGE}:{self.user.name}-{self.user.uid}-{self.user.gid}"

    @property
    def home(self) -> str:
        """The home of the user Claude Code runs as, where the volume goes.

        Returns:
            `/root`, or `/home/<user>`.
        """
        return "/root" if self.user is None else f"/home/{self.user.name}"

    @property
    def projects(self) -> str:
        """The projects directory of `calu serve`.

        Returns:
            The parent of the mount, or the mount itself when its parent is /.
        """
        parent = str(PurePosixPath(self.target).parent)
        return self.target if parent == "/" else parent

    def build_command(self, context: str) -> list[str]:
        """Build the `docker build` of the image.

        Args:
            context: The directory that holds the Dockerfile.

        Returns:
            The argument list.
        """
        args = ["docker", "build", "-t", self.image]
        if self.user is not None:
            args += ["--build-arg", f"CALU_USER={self.user.name}"]
            args += ["--build-arg", f"CALU_UID={self.user.uid}"]
            args += ["--build-arg", f"CALU_GID={self.user.gid}"]
        return [*args, context]

    def run_command(self) -> list[str]:
        """Build the `docker run` of the container.

        Returns:
            The argument list: detached, `--init`, `--restart unless-stopped`, the sandbox's
            options when asked for, the folder bind-mounted, the volume `<name>-home`.
        """
        security: list[str] = []
        if self.sandbox:
            security = ["--security-opt", "seccomp=unconfined"]
            security += ["--security-opt", "systempaths=unconfined"]
            if self.apparmor:
                security += ["--security-opt", "apparmor=unconfined"]
        return [
            "docker",
            "run",
            "-d",
            "--name",
            self.name,
            "--hostname",
            self.name,
            "--init",
            "--restart",
            "unless-stopped",
            *security,
            "--mount",
            f"type=bind,source={self.folder},target={self.target}",
            "--mount",
            f"type=volume,source={self.name}-home,target={self.home}",
            "--workdir",
            self.target,
            self.image,
        ]

    def safe_directory_command(self) -> list[str]:
        """Build the command that lets git work in the mount for every user.

        Returns:
            `git config --system --add safe.directory <target>` in the container.
        """
        return _exec(self.name, "git", "config", "--system", "--add", "safe.directory", self.target)


def dockerfile() -> str:
    """Return the Dockerfile of calu's image.

    Returns:
        The text of `calu/defaults/container/Dockerfile`.
    """
    return resources.files("calu.defaults").joinpath("container", "Dockerfile").read_text("utf-8")


def uses_apparmor(run: Runner) -> bool:
    """Say whether Docker confines containers with AppArmor.

    Args:
        run: Runs `docker info`.

    Returns:
        True if Docker's security options name AppArmor.
    """
    done = run(["docker", "info", "--format", "{{json .SecurityOptions}}"], None)
    return done.returncode == 0 and "apparmor" in done.stdout


def check_new(run: Runner, spec: NewContainer, repository: str | None) -> None:
    """Check a new container's choices before anything is created.

    Args:
        run: Runs `docker container inspect`.
        spec: The container.
        repository: The git repository to clone into the folder, or None.

    Raises:
        ContainerError: If the name is invalid or taken, the folder is unusable for a bind
            mount, the mount point is not an absolute path below /, the user's name is
            invalid, or a repository is to be cloned into a folder that is not empty.
    """
    if not NAME_PATTERN.match(spec.name):
        raise ContainerError(f"{spec.name!r}: letters, digits, '_', '.' and '-' only")
    if exists(run, spec.name):
        raise ContainerError(f"a container {spec.name} exists already")
    text = str(spec.folder)
    if "," in text or ":" in text:
        raise ContainerError(f"{text}: a folder without ',' and ':' (Docker's mount syntax)")
    if spec.folder == Path("/") or (spec.folder.exists() and not spec.folder.is_dir()):
        raise ContainerError(f"{text} is not a folder that can be mounted")
    if not spec.target.startswith("/") or spec.target == "/":
        raise ContainerError(f"{spec.target}: the mount point is an absolute path below /")
    if spec.user is not None and (
        spec.user.name == "root" or not USER_PATTERN.match(spec.user.name)
    ):
        raise ContainerError(f"{spec.user.name!r}: lower-case letters, digits, '_' and '-'")
    if repository and spec.folder.exists() and any(spec.folder.iterdir()):
        raise ContainerError(f"{text} is not empty; cannot clone into it")


def create(spec: NewContainer, run: Runner, terminal: Terminal, repository: str | None) -> None:
    """Create a container from calu's image, with its project folder.

    Side effects, in order: the project folder (cloned with `git clone` on the host when a
    repository is given, else created empty if missing); the image, built from a temporary
    copy of calu's Dockerfile, which is removed afterwards; the container; the mount marked
    as a safe git directory in it. `git clone` and `docker build` print their progress.

    Args:
        spec: The container; `check_new` should have accepted it.
        run: Runs `docker run` and `docker exec`.
        terminal: Runs `git clone` and `docker build`.
        repository: The git repository to clone into the folder, or None.

    Raises:
        ContainerError: If a command of a step fails; the steps before it stay done.
        OSError: If the project folder or the temporary build directory cannot be created.
    """
    if repository:
        spec.folder.parent.mkdir(parents=True, exist_ok=True)
        if terminal(["git", "clone", "--", repository, str(spec.folder)]) != 0:
            raise ContainerError(f"`git clone {repository}` failed")
    else:
        spec.folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="calu-image-") as context:
        Path(context, "Dockerfile").write_text(dockerfile(), encoding="utf-8")
        code = terminal(spec.build_command(context))
    if code != 0:
        raise ContainerError(f"`docker build` of {spec.image} failed (exit {code})")
    _ok(run(spec.run_command(), None), f"`docker run` of {spec.name}")
    _ok(run(spec.safe_directory_command(), None), "marking the mount as a safe git directory")


def serve_command(user: str, projects: str) -> list[str]:
    """Build the `calu serve` line of the container.

    Without the web interface: it would listen on the container's own loopback interface, which
    no browser reaches. `calu web` on the host shows the container's sessions too.

    Args:
        user: The user Claude Code runs as.
        projects: The projects directory.

    Returns:
        The argument list.
    """
    return ["calu", "serve", "--no-web", "--user", user, "--projects", projects]


def start_server_command(name: str, user: str, projects: str) -> list[str]:
    """Build the command that starts `calu serve` in the tmux session `SESSION`.

    The session is created detached; its window stays after `calu serve` ends
    (`remain-on-exit`), so that its last output can still be read.

    Args:
        name: The container.
        user: The user Claude Code runs as.
        projects: The projects directory, also the session's working directory.

    Returns:
        `docker exec` of `tmux new-session` and `set-option` in one tmux command.
    """
    return [
        "docker",
        "exec",
        "-u",
        "root",
        "-e",
        "TERM=xterm-256color",
        name,
        "tmux",
        "new-session",
        "-d",
        "-s",
        SESSION,
        "-c",
        projects,
        shlex.join(serve_command(user, projects)),
        ";",
        "set-option",
        "-w",
        "-t",
        SESSION,
        "remain-on-exit",
        "on",
    ]


def attach_command(name: str) -> list[str]:
    """Build the command that attaches a terminal to the session `SESSION`.

    It names root, as `start_server_command` does: each user has a tmux server of their own,
    and an image may have another default user.

    Args:
        name: The container.

    Returns:
        `docker exec -it -u root NAME tmux attach -t calu`.
    """
    return ["docker", "exec", "-it", "-u", "root", name, "tmux", "attach", "-t", SESSION]


def start_server(run: Runner, name: str, user: str, projects: str) -> None:
    """Start `calu serve` detached in the tmux session `SESSION` of a running container.

    The server then waits for the calu user password on the session's terminal: a person
    attaches (`attach_command`), types it, and detaches with `DETACH_KEYS`.

    Args:
        run: Runs tmux in the container.
        name: The container.
        user: The user Claude Code runs as.
        projects: The projects directory.

    Raises:
        ContainerError: If the session exists already, the container does not run, tmux is
            missing, or tmux fails.
    """
    state = server_state(run, name)
    if state != "none":
        raise ContainerError(
            f"the tmux session {SESSION!r} in {name} exists ({state}); stop it first "
            f"(`calu container serve {name} --stop`)"
        )
    found = containers.inspect(name, run)
    containers.require_running(found)
    if "tmux" not in found.programs:
        raise ContainerError(f"{name} has no tmux; `calu container install {name} tmux`")
    _ok(run(start_server_command(name, user, projects), None), f"starting tmux in {name}")


def stop_server(
    run: Runner, name: str, sleep: Callable[[float], None], wait: float = STOP_WAIT
) -> bool:
    """Stop `calu serve` in the session `SESSION` cleanly and close the session.

    Ctrl-C reaches `calu serve` as SIGINT, which ends its sessions and marks them stopped;
    this waits for that before it closes the session.

    Args:
        run: Runs tmux in the container.
        name: The container.
        sleep: Waits a number of seconds (tests pass a fake).
        wait: How long to wait for the server to end.

    Returns:
        False if there was no session; True if it was closed.

    Raises:
        ContainerError: If the server is still running after `wait` seconds; the session is
            left as it is.
    """
    state = server_state(run, name)
    if state == "none":
        return False
    if state == "running":
        run(_exec(name, "tmux", "send-keys", "-t", SESSION, "C-c"), None)
        waited = 0.0
        while server_state(run, name) == "running":
            if waited >= wait:
                raise ContainerError(
                    f"calu serve in {name} did not end within {wait:.0f} s after Ctrl-C; "
                    f"look at it: {shlex.join(attach_command(name))}"
                )
            sleep(0.5)
            waited += 0.5
    run(_exec(name, "tmux", "kill-session", "-t", SESSION), None)
    return True
