"""The steps of `calu container` that use only Docker, without Docker.

Design: agent/records/notes/features-architecture.md.

Every docker command goes to `FakeDocker`, which answers from a small state of containers and
records what it was sent; `git clone` and `docker build` go to a recording fake terminal.
"""

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from calu import cli, container_tools, containers
from calu.container_tools import Mount, NewContainer, NewUser
from calu.containers import ContainerError
from calu.db import local as local_db

NAMES = local_db.names({})
"""calu's default Docker names: the project calu-db, the network calu."""


def done(stdout: str = "", code: int = 0) -> subprocess.CompletedProcess[str]:
    """Return a finished command.

    Args:
        stdout: Its output.
        code: Its exit code.

    Returns:
        The finished process.
    """
    return subprocess.CompletedProcess([], code, stdout, "")


@dataclass
class Box:
    """A container of the fake Docker."""

    running: bool = True
    image: str = "ubuntu:24.04"
    networks: tuple[str, ...] = ("bridge",)
    programs: tuple[str, ...] = ("bash", "tmux", "curl")
    users: tuple[str, ...] = ()
    mounts: list[dict[str, str]] = field(default_factory=list)
    labels: str = ""
    calu: str = ""
    logged_in: tuple[str, ...] = ()
    server: str = "none"
    """none, running or ended: the tmux session "calu"; "other": only another session."""
    stops_on_ctrl_c: bool = True


class FakeDocker:
    """A `Runner` that answers docker commands from `boxes` and records them in `sent`."""

    def __init__(self, boxes: dict[str, Box]) -> None:
        """Keep the containers.

        Args:
            boxes: The containers by name.
        """
        self.boxes = boxes
        self.sent: list[list[str]] = []

    def __call__(self, args: list[str], stdin: str | None) -> subprocess.CompletedProcess[str]:
        """Answer one command.

        Args:
            args: The command.
            stdin: Its standard input (unused).

        Returns:
            The answer.
        """
        self.sent.append(args)
        match args:
            case ["docker", "info", *_]:
                return done('["name=seccomp,profile=builtin","name=apparmor"]')
            case ["docker", "ps", *_]:
                return done("\n".join(self._ps_line(name, box) for name, box in self.boxes.items()))
            case ["docker", "container", "inspect", name]:
                return done(code=0 if name in self.boxes else 1)
            case ["docker", "inspect", "--type", "container", "--format", _, name]:
                return done(json.dumps(self.boxes[name].mounts))
            case ["docker", "inspect", "--type", "container", name]:
                box = self.boxes[name]
                networks = {network: {} for network in box.networks}
                found = {"Id": name * 4, "State": {"Running": box.running}}
                return done(json.dumps([{**found, "NetworkSettings": {"Networks": networks}}]))
            case ["docker", "run", *_]:
                self.boxes[args[args.index("--name") + 1]] = Box()
                return done("f" * 64)
            case ["docker", "exec", "-u", "root", "-e", _, name, "tmux", "new-session", *_]:
                self.boxes[name].server = "running"
                return done()
            case ["docker", "exec", "-u", user, name, *command]:
                return self._exec(self.boxes[name], user, command)
            case _:
                return done()

    @staticmethod
    def _ps_line(name: str, box: Box) -> str:
        """Render a container as `docker ps --format '{{json .}}'` does.

        Args:
            name: Its name.
            box: The container.

        Returns:
            One JSON line.
        """
        row = {
            "Names": name,
            "State": "running" if box.running else "exited",
            "Image": box.image,
            "Networks": ",".join(box.networks),
            "Labels": box.labels,
        }
        return json.dumps(row)

    def _exec(self, box: Box, user: str, command: list[str]) -> subprocess.CompletedProcess[str]:
        """Answer a command in a container.

        Args:
            box: The container.
            user: Who runs it.
            command: The command.

        Returns:
            The answer.
        """
        match command:
            case ["sh", "-c", script] if script == containers.PROBE_SCRIPT:
                found = [f"has={program}" for program in box.programs]
                found += ["pkg=apt-get", "userns=yes", *(f"user={u}" for u in box.users)]
                found += [f"calu={box.calu}"] if box.calu else []
                return done("\n".join(found) + "\n")
            case ["id", "-u", name]:
                return done(code=0 if name in ("root", *box.users) else 1)
            case ["getent", "passwd", uid]:
                return done(code=0 if uid == "1000" and box.users else 2)
            case ["calu", "login", "--user", name, "--status"]:
                return done(code=0 if name in box.logged_in else 1)
            case ["tmux", "display-message", *_]:
                if box.server == "none":
                    return done(code=1)
                if box.server == "other":  # what tmux 3.4 does for a session it has not
                    return done("\n")
                return done("1\n" if box.server == "ended" else "0\n")
            case ["tmux", "send-keys", *_]:
                if box.stops_on_ctrl_c:
                    box.server = "ended"
                return done()
            case ["tmux", "kill-session", *_]:
                box.server = "none"
                return done()
            case ["sh", "-c", script] if "apt-get install" in script:
                box.programs = (*box.programs, *script.split()[-1:])
                return done()
            case _:
                return done()


class Terminal:
    """A `Terminal` that records the commands, sees the build's Dockerfile, and answers 0."""

    def __init__(self) -> None:
        """Start with no commands."""
        self.ran: list[list[str]] = []
        self.dockerfiles: list[str] = []

    def __call__(self, args: list[str]) -> int:
        """Record a command; for `docker build`, read the Dockerfile in its directory.

        Args:
            args: The command.

        Returns:
            0.
        """
        self.ran.append(args)
        if args[:2] == ["docker", "build"]:
            self.dockerfiles.append(Path(args[-1], "Dockerfile").read_text())
        return 0


def test_the_list_leaves_out_calus_database_and_puts_running_containers_first() -> None:
    """The database's compose project is not listed; the network `calu` means joined."""
    docker = FakeDocker(
        {
            "calu-db-postgres-1": Box(labels="com.docker.compose.project=calu-db,x=y"),
            "shop": Box(networks=("bridge", "calu")),
            "attic": Box(running=False),
        }
    )
    found = container_tools.list_containers(docker, NAMES)
    assert [(c.name, c.state, c.joined) for c in found] == [
        ("shop", "running", True),
        ("attic", "exited", False),
    ]
    assert found[0].line() == "shop  (running, ubuntu:24.04)  joined"


def test_the_projects_directory_proposed_is_the_parent_of_the_first_bind_mount() -> None:
    """A checkout at /projects/shop proposes /projects; one at /work proposes /work."""
    shop = Mount("bind", "/home/ada/shop", "/projects/shop")
    volume = Mount("volume", "x", "/root")
    assert container_tools.projects_default([volume, shop]) == "/projects"
    assert container_tools.projects_default([Mount("bind", "/w", "/work")]) == "/work"
    assert container_tools.projects_default([volume]) == "/projects"


def test_the_details_of_a_running_container_name_users_programs_logins_and_server() -> None:
    """Everything `status NAME` shows, read without changing anything."""
    mount = {"Type": "bind", "Source": "/home/ada/shop", "Destination": "/projects/shop"}
    box = Box(
        users=("dev",), mounts=[mount], calu="calu 0.1.0", logged_in=("dev",), server="running"
    )
    docker = FakeDocker({"shop": box})
    found = container_tools.details(docker, NAMES, "shop")
    assert (found.users, found.projects, found.server) == (["dev"], "/projects", "running")
    assert found.logins == {"root": False, "dev": True}
    assert found.user_namespaces == "yes"
    assert (
        json.loads(container_tools.as_json(found))["mounts"][0]["destination"] == "/projects/shop"
    )
    assert not any(args[:2] in (["docker", "run"], ["docker", "start"]) for args in docker.sent)
    text = found.text()
    assert "Claude Code logged in for dev: yes" in text
    assert "calu serve in tmux session 'calu': running" in text


def test_a_stopped_container_is_described_by_name_state_and_image_only() -> None:
    """Nothing is run in it, and it is not started."""
    docker = FakeDocker({"attic": Box(running=False)})
    found = container_tools.details(docker, NAMES, "attic")
    assert (found.state, found.mounts, found.logins) == ("exited", [], {})
    assert not any(args[:2] == ["docker", "exec"] for args in docker.sent)
    with pytest.raises(ContainerError, match="no container 'nope'"):
        container_tools.details(docker, NAMES, "nope")


def test_a_new_container_gets_the_sandbox_options_only_when_asked() -> None:
    """seccomp and systempaths with the sandbox, apparmor where Docker uses it, none without."""
    spec = NewContainer("shop", Path("/home/ada/shop"), "/projects/shop", None, True, True)
    args = spec.run_command()
    assert args[:3] == ["docker", "run", "-d"]
    for option in ("seccomp=unconfined", "systempaths=unconfined", "apparmor=unconfined"):
        assert option in args
    assert "type=bind,source=/home/ada/shop,target=/projects/shop" in args
    assert "type=volume,source=shop-home,target=/root" in args
    assert args[args.index("--restart") + 1] == "unless-stopped"
    assert args[-1] == "calu-container:root"
    bare = NewContainer("shop", Path("/s"), "/projects/s", None, False, True).run_command()
    assert not any("unconfined" in word for word in bare)


def test_a_new_container_with_a_user_builds_its_own_image_and_volume() -> None:
    """The tag names user and ids; the volume holds that user's home; the build passes them."""
    spec = NewContainer("shop", Path("/s"), "/projects/s", NewUser("dev", 1001, 1002), True, False)
    assert (spec.image, spec.home, spec.projects) == (
        "calu-container:dev-1001-1002",
        "/home/dev",
        "/projects",
    )
    assert spec.build_command("/tmp/ctx")[4:] == [
        "--build-arg",
        "CALU_USER=dev",
        "--build-arg",
        "CALU_UID=1001",
        "--build-arg",
        "CALU_GID=1002",
        "/tmp/ctx",
    ]
    assert "apparmor=unconfined" not in spec.run_command()


def test_the_image_is_ubuntu_with_uv_and_tmux_and_nothing_of_calu() -> None:
    """The shipped Dockerfile: the base the owner chose, uv, tmux, tzdata; no calu, no claude."""
    text = container_tools.dockerfile()
    assert "FROM ubuntu:24.04" in text
    assert "COPY --from=uv /uv /uvx /usr/local/bin/" in text
    assert " tmux tzdata" in text
    assert "install.sh" not in text and "claude.ai" not in text


def test_create_clones_builds_from_a_copy_of_the_dockerfile_and_runs(tmp_path: Path) -> None:
    """In order: the clone on the host, the build, the container, the safe git directory."""
    folder = tmp_path / "shop"
    spec = NewContainer("shop", folder, "/projects/shop", None, True, False)
    docker, terminal = FakeDocker({}), Terminal()
    container_tools.check_new(docker, spec, "https://github.com/octocat/Hello-World")
    docker.sent.clear()
    container_tools.create(spec, docker, terminal, "https://github.com/octocat/Hello-World")
    assert terminal.ran[0] == [
        "git",
        "clone",
        "--",
        "https://github.com/octocat/Hello-World",
        str(folder),
    ]
    assert terminal.ran[1][:4] == ["docker", "build", "-t", "calu-container:root"]
    assert terminal.dockerfiles == [container_tools.dockerfile()]
    assert not Path(terminal.ran[1][-1]).exists()
    assert [args[:2] for args in docker.sent] == [["docker", "run"], ["docker", "exec"]]
    assert docker.sent[1][-2:] == ["safe.directory", "/projects/shop"]


@pytest.mark.parametrize(
    ("folder", "target", "clone", "message"),
    [
        ("a:b", "/projects/x", None, "without ',' and ':'"),
        ("shop", "projects", None, "absolute path below /"),
        ("full", "/projects/full", "https://example.org/r", "is not empty"),
    ],
)
def test_check_new_refuses_choices_that_cannot_work(
    tmp_path: Path, folder: str, target: str, clone: str | None, message: str
) -> None:
    """Nothing is created: the check comes before every step."""
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "README").write_text("x")
    spec = NewContainer("shop", tmp_path / folder, target, None, True, False)
    with pytest.raises(ContainerError, match=message):
        container_tools.check_new(FakeDocker({}), spec, clone)
    taken = NewContainer("shop", tmp_path / "shop", "/projects/shop", None, True, False)
    with pytest.raises(ContainerError, match="exists already"):
        container_tools.check_new(FakeDocker({"shop": Box()}), taken, None)


def test_a_user_is_created_with_its_ids_as_arguments_and_not_twice() -> None:
    """The name and the ids are arguments of the script; a taken name or uid is refused."""
    args = container_tools.add_user_command("shop", NewUser("dev", 1000, 1000))
    assert args[:6] == ["docker", "exec", "-u", "root", "shop", "sh"]
    assert args[-4:] == ["sh", "dev", "1000", "1000"]
    docker = FakeDocker({"shop": Box()})
    container_tools.add_user(docker, "shop", NewUser("dev", 1000, 1000))
    assert docker.sent[-1] == args
    with pytest.raises(ContainerError, match="has a user dev already"):
        container_tools.add_user(
            FakeDocker({"shop": Box(users=("dev",))}), "shop", NewUser("dev", 1001, 1001)
        )
    with pytest.raises(ContainerError, match="uid 1000 is taken"):
        container_tools.add_user(
            FakeDocker({"shop": Box(users=("ada",))}), "shop", NewUser("dev", 1000, 1000)
        )


def test_install_installs_only_what_is_missing_and_knows_its_programs() -> None:
    """tmux is installed with the package manager; one already there is left; others refused."""
    docker = FakeDocker({"shop": Box(programs=("bash",))})
    assert container_tools.install(docker, "shop", ["tmux"]) == ["tmux"]
    assert container_tools.install(docker, "shop", ["tmux"]) == []
    with pytest.raises(ContainerError, match="cannot install vim"):
        container_tools.install(docker, "shop", ["vim"])


def test_the_server_starts_detached_in_tmux_and_its_window_stays_after_it_ends() -> None:
    """One tmux command: a detached session "calu" running calu serve, then remain-on-exit."""
    args = container_tools.start_server_command("shop", "dev", "/projects")
    tmux = args[args.index("tmux") :]
    assert tmux[:6] == ["tmux", "new-session", "-d", "-s", "calu", "-c"]
    assert "calu serve --no-web --user dev --projects /projects" in tmux
    assert tmux[tmux.index(";") + 1 :] == ["set-option", "-w", "-t", "calu", "remain-on-exit", "on"]
    docker = FakeDocker({"shop": Box()})
    container_tools.start_server(docker, "shop", "dev", "/projects")
    assert docker.boxes["shop"].server == "running"
    with pytest.raises(ContainerError, match="exists \\(running\\); stop it first"):
        container_tools.start_server(docker, "shop", "dev", "/projects")
    with pytest.raises(ContainerError, match="has no tmux"):
        container_tools.start_server(
            FakeDocker({"bare": Box(programs=("bash",))}), "bare", "root", "/p"
        )


def test_stopping_the_server_sends_ctrl_c_and_waits_before_closing_the_session() -> None:
    """Ctrl-C first, the session closed only once its command ended; no session: False."""
    docker = FakeDocker({"shop": Box(server="running")})
    assert container_tools.stop_server(docker, "shop", lambda _: None)
    tmux = [args[5:7] for args in docker.sent if "tmux" in args]
    assert tmux.index(["tmux", "send-keys"]) < tmux.index(["tmux", "kill-session"])
    assert docker.boxes["shop"].server == "none"
    assert not container_tools.stop_server(docker, "shop", lambda _: None)


def test_another_tmux_session_of_root_is_not_taken_for_the_server() -> None:
    """tmux then exits with 0 and prints an empty line: there is nothing to stop, and the
    server can be started."""
    docker = FakeDocker({"shop": Box(server="other")})
    assert container_tools.server_state(docker, "shop") == "none"
    assert not container_tools.stop_server(docker, "shop", lambda _: None)
    assert not any("send-keys" in args for args in docker.sent)
    container_tools.start_server(docker, "shop", "dev", "/projects")
    assert container_tools.server_state(docker, "shop") == "running"
    docker.boxes["shop"].server = "ended"
    assert container_tools.server_state(docker, "shop") == "ended"


def test_a_server_that_does_not_stop_is_left_running_with_a_message() -> None:
    """No kill-session after the wait: the session is left for a person to look at."""
    docker = FakeDocker({"shop": Box(server="running", stops_on_ctrl_c=False)})
    with pytest.raises(ContainerError, match="did not end within 2 s") as raised:
        container_tools.stop_server(docker, "shop", lambda _: None, wait=2)
    assert "docker exec -it -u root shop tmux attach -t calu" in str(raised.value)
    assert not any("kill-session" in args for args in docker.sent)


def run_cli(words: list[str], docker: FakeDocker, terminal: Terminal | None = None) -> None:
    """Run `calu container ...` with the fakes.

    Args:
        words: The arguments after `calu`.
        docker: The fake Docker.
        terminal: The fake terminal; a new one if None.
    """
    args = cli.build_parser().parse_args(words)
    cli.cmd_container(
        args,
        None,  # type: ignore[arg-type]
        docker,
        lambda url: "",
        terminal or Terminal(),
        lambda _: None,
    )


def test_the_container_actions_parse_and_join_and_list_stay() -> None:
    """Each action is a subcommand with its own options; an action is required."""
    parser = cli.build_parser()
    given = parser.parse_args(["container", "join", "shop", "--calu-ref", "main"])
    assert (given.action, given.name, given.calu_ref, given.yes) == ("join", "shop", "main", False)
    assert parser.parse_args(["container", "list"]).action == "list"
    given = parser.parse_args(["container", "install", "shop", "tmux", "socat"])
    assert given.programs == ["tmux", "socat"]
    with pytest.raises(SystemExit):
        parser.parse_args(["container"])
    with pytest.raises(SystemExit):
        parser.parse_args(["container", "install", "shop", "vim"])


def test_status_prints_the_list_or_one_container_as_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`--json` is valid JSON a program can read; it changes nothing."""
    docker = FakeDocker({"shop": Box(calu="calu 0.1.0")})
    run_cli(["container", "status", "--json"], docker)
    assert json.loads(capsys.readouterr().out)[0]["name"] == "shop"
    run_cli(["container", "status", "shop", "--json"], docker)
    assert json.loads(capsys.readouterr().out)["calu"] == "calu 0.1.0"


def test_serve_starts_and_names_the_attach_command_and_the_keys(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The person attaches to type the password; without --user and --projects it refuses."""
    docker = FakeDocker({"shop": Box()})
    with pytest.raises(cli.CliError, match="needs --user and --projects"):
        run_cli(["container", "serve", "shop"], docker)
    run_cli(["container", "serve", "shop", "--user", "root", "--projects", "/projects"], docker)
    out = capsys.readouterr().out
    assert "docker exec -it -u root shop tmux attach -t calu" in out and "Ctrl-b d" in out
    run_cli(["container", "serve", "shop", "--status"], docker)
    assert "running" in capsys.readouterr().out
    run_cli(["container", "serve", "shop", "--stop"], docker)
    assert "stopped" in capsys.readouterr().out


def test_create_from_the_command_line_takes_the_folders_owner_for_the_user(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--user dev` without ids: the folder's owner (here this test's user, unless root)."""
    folder = tmp_path / "shop"
    folder.mkdir()
    docker, terminal = FakeDocker({}), Terminal()
    run_cli(
        ["container", "create", "shop", "--folder", str(folder), "--user", "dev"], docker, terminal
    )
    owner = container_tools.default_ids(folder)
    assert terminal.ran[0][3] == f"calu-container:dev-{owner[0]}-{owner[1]}"
    out = capsys.readouterr().out
    assert "next, on the host: calu container join shop" in out
    with pytest.raises(cli.CliError, match="--uid and --gid go with --user"):
        run_cli(["container", "create", "x", "--folder", str(folder), "--uid", "5"], docker)


def test_install_and_serve_name_a_stopped_container_as_the_cause() -> None:
    """Nothing can be read in a stopped container, so neither claims that a program is missing."""
    docker = FakeDocker({"shop": Box(running=False)})
    with pytest.raises(ContainerError, match=r"shop does not run; start it \(`docker start shop`"):
        container_tools.install(docker, "shop", ["tmux"])
    with pytest.raises(ContainerError, match=r"shop does not run; start it \(`docker start shop`"):
        container_tools.start_server(docker, "shop", "dev", "/projects")
    assert not any("new-session" in args for args in docker.sent)
