"""Starting the local PostgreSQL container (`calu db up`), without Docker.

`calu db up` is how someone with nothing set up gets a database (REQUIREMENTS 18), and the
calls it makes were untested, because testing them looked like it needed Docker. It does not.
A stub `docker` on PATH records what calu asks of it. The recorded calls show the compose file,
the project name, the port and the password, which reaches the container as an environment
variable. A failing command must become a `DockerError`, not a traceback.
"""

import json
import os
import stat
from pathlib import Path

import pytest

from calu.db import local

STUB = """#!/usr/bin/env python3
import json
import os
import sys

record = {
    "args": sys.argv[1:],
    "env": {k: v for k, v in os.environ.items() if k.startswith("CALU_DB_")},
}
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(record) + "\\n")
sys.stderr.write(os.environ.get("STUB_STDERR", ""))
sys.exit(int(os.environ.get("STUB_EXIT", "0")))
"""


@pytest.fixture
def docker_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a stub `docker` on PATH and return the file it records calls in.

    Args:
        tmp_path: A directory for the stub and its log.
        monkeypatch: Used to change PATH and the stub's environment.

    Returns:
        The log file; one JSON object per call.
    """
    binary = tmp_path / "docker"
    binary.write_text(STUB, encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_LOG", str(log))
    return log


def calls(log: Path) -> list[dict]:
    """Read the recorded calls.

    Args:
        log: The log file.

    Returns:
        One entry per call; empty if nothing was called.
    """
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]


def composed(log: Path) -> list[dict]:
    """Read the recorded `docker compose` calls, without the questions about containers.

    Args:
        log: The log file.

    Returns:
        One entry per `docker compose` call.
    """
    return [call for call in calls(log) if "compose" in call["args"]]


def test_a_start_never_replaces_a_database_that_keeps_its_files_elsewhere(
    docker_log: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On 2026-11-13 a setup as root replaced the user's running database. A start must not.

    Uses a stub `docker` that records its calls in `tmp_path`; nothing is started.
    """
    data = str(local.prepare_data_dir(tmp_path / "db"))
    monkeypatch.setattr(local, "container_data", lambda: "volume:calu-db_data")
    with pytest.raises(local.DockerError, match="already exists on this machine"):
        local.up(5544, "owner-pw", data)
    assert composed(docker_log) == []
    # The same location is the same database: a restart, or a repeated first start.
    monkeypatch.setattr(local, "container_data", lambda: f"{data}/pg")
    local.up(5544, "owner-pw", data)
    assert len([call for call in composed(docker_log) if "up" in call["args"]]) == 2


def test_a_first_start_without_a_password_is_refused_before_any_compose_call(
    docker_log: Path,
) -> None:
    """Without a volume the password makes the owner, so it must not be silently skipped.

    The start raises `ValueError`, and the only call to the stub `docker` is `volume inspect`.
    Test `test_up_starts_the_compose_project_and_waits` checks the password's way into the
    container.
    """
    # The stub answers "no such volume" (exit 1) for the inspect, so this is a first start.
    os.environ["STUB_EXIT"] = "1"
    try:
        with pytest.raises(ValueError, match="needs the owner password"):
            local.up(port=55432)
        assert [call["args"][:3] for call in calls(docker_log)] == [
            ["volume", "inspect", local.VOLUME]
        ]
    finally:
        del os.environ["STUB_EXIT"]


def test_up_starts_the_compose_project_and_waits(docker_log: Path) -> None:
    """The command has to name calu's own compose file and project, and wait for health."""
    local.up(port=5599, owner_password="secret")
    recorded = calls(docker_log)
    started = [call for call in recorded if "up" in call["args"]]
    assert len(started) == 2, "the first start, then once more without the password"
    args = started[0]["args"]
    assert args[:2] == ["compose", "-f"]
    assert args[2].endswith("local-compose.yml")
    assert Path(args[2]).is_file(), "the compose file must ship with the package"
    assert "-p" in args and local.PROJECT in args
    assert args[-3:] == ["up", "-d", "--wait"], "a start that does not wait is not a start"
    # The port, the password and the network's names reach compose, and nothing else does.
    assert started[0]["env"] == {
        "CALU_DB_PORT": "5599",
        "CALU_DB_OWNER_PASSWORD": "secret",
        "CALU_DB_NETWORK": "calu",
        "CALU_DB_ALIAS": "calu-db",
    }


def test_a_failing_docker_becomes_an_error_with_its_output(docker_log: Path) -> None:
    """`calu db up` has to say what docker said, not raise a traceback at the user."""
    os.environ["STUB_EXIT"] = "1"
    os.environ["STUB_STDERR"] = "no space left on device"
    try:
        with pytest.raises(local.DockerError, match="no space left on device"):
            local.up(port=55432, owner_password="secret")
    finally:
        del os.environ["STUB_EXIT"]
        del os.environ["STUB_STDERR"]


def test_down_keeps_the_volume(docker_log: Path) -> None:
    """The data survives `calu db down`: no `-v` in the command."""
    local.down()
    args = calls(docker_log)[0]["args"]
    assert args[:2] == ["compose", "-f"]
    assert args[-1] == "down"
    assert "-v" not in args and "--volumes" not in args


def test_a_missing_docker_is_reported_as_such(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first thing a new user can get wrong is not having Docker."""
    monkeypatch.setenv("PATH", str(tmp_path))  # an empty directory: no docker
    with pytest.raises(local.DockerError, match="not installed"):
        local.volume_exists()


def test_the_owner_url_and_password_are_usable(tmp_path: Path) -> None:
    """The generated password goes into a connection string, so it must survive quoting."""
    password = local.new_owner_password()
    assert len(password) > 20
    url = local.owner_url(password, port=5599)
    assert "5599" in url and "calu_owner" in url
    # A libpq URL must not be broken by the password's characters.
    from psycopg.conninfo import conninfo_to_dict

    parsed = conninfo_to_dict(url)
    assert parsed["password"] == password
    assert parsed["port"] == "5599"


def test_up_removes_trust_from_the_containers_authentication(docker_log: Path) -> None:
    """D163: the image trusts connections from inside the container, so `docker exec ... psql`
    got in without a password. Every start converts pg_hba.conf, after the container is up."""
    local.up(port=5599, owner_password="secret")
    recorded = [call["args"] for call in calls(docker_log)]
    started = next(i for i, args in enumerate(recorded) if args[-3:] == ["up", "-d", "--wait"])
    hardened = next(i for i, args in enumerate(recorded) if "exec" in args)
    assert hardened > started
    args = recorded[hardened]
    assert local.PROJECT in args and "postgres" in args
    script = args[-1]
    assert "scram-sha-256" in script and "pg_ctl reload" in script
    assert script.startswith("grep -qE"), "a no-op once no trust line is left"


def test_new_volumes_are_created_without_trust() -> None:
    """D163: the compose file asks initdb for passwords on every connection."""
    text = local.compose_file().read_text(encoding="utf-8")
    assert "--auth-local=scram-sha-256 --auth-host=scram-sha-256" in text


def test_the_health_check_does_not_see_the_servers_initialization() -> None:
    """The image initializes a new cluster with a temporary server that listens on the Unix
    socket only (`listen_addresses=''` in the entrypoint of postgres:18). `up` recreates the
    container when the check succeeds, so the check has to ask over TCP. This reads the
    compose file and starts nothing."""
    text = local.compose_file().read_text(encoding="utf-8")
    (check,) = [line for line in text.splitlines() if "pg_isready" in line]
    assert "pg_isready -h 127.0.0.1 " in check


def test_a_new_database_gets_a_private_directory_with_a_mountable_one_inside(
    tmp_path: Path,
) -> None:
    """The cluster's files go into a host directory the user chose (agent/records/PLAN.md D205).
    The container's PostgreSQL has a user id of its own and must reach the mount. So the mounted
    directory is a subdirectory, and the chosen one stays private to the host user. Measured
    with postgres:18, the cluster ends up owned by the container's user, mode 0700."""
    chosen = local.prepare_data_dir(tmp_path / "state" / "db")
    assert chosen == tmp_path / "state" / "db"
    assert stat.S_IMODE(chosen.stat().st_mode) == 0o700
    assert stat.S_IMODE((chosen / "pg").stat().st_mode) == 0o755
    assert (
        local.mount_of(str(chosen)) == chosen / "pg" and local.mount_of(local.VOLUME_DATA) is None
    )
    assert not local.initialized(str(chosen))
    (chosen / "pg" / "18").mkdir()
    assert local.initialized(str(chosen))
    # A directory that holds a database is never taken for a new one.
    with pytest.raises(local.DockerError, match="not an empty directory"):
        local.prepare_data_dir(chosen)
    # What an unfinished setup left behind (a mistyped password) is taken again.
    again = local.prepare_data_dir(tmp_path / "retry")
    assert local.prepare_data_dir(tmp_path / "retry") == again
    for bad in (Path("relative/dir"), Path("/"), Path.home(), Path.home().parent):
        with pytest.raises(local.DockerError):
            local.prepare_data_dir(bad)
    with pytest.raises(local.DockerError, match="colon"):
        local.prepare_data_dir(tmp_path / "a:b")


def test_the_container_mounts_the_chosen_directory(docker_log: Path, tmp_path: Path) -> None:
    data = str(local.prepare_data_dir(tmp_path / "db"))
    with pytest.raises(ValueError, match="owner password"):
        local.up(5544, None, data)  # nothing initialized there: never create a database unasked
    local.up(5544, "owner-pw", data)
    first, second = composed(docker_log)[:2]
    assert first["env"] == {
        "CALU_DB_PORT": "5544",
        "CALU_DB_OWNER_PASSWORD": "owner-pw",
        "CALU_DB_NETWORK": "calu",
        "CALU_DB_ALIAS": "calu-db",
        "CALU_DB_DATA": f"{data}/pg",
    }
    # Once the cluster exists the container is created again without the password, so that
    # `docker inspect` does not show it for as long as the container lives.
    assert second["args"] == first["args"]
    assert second["env"] == {**first["env"], "CALU_DB_OWNER_PASSWORD": ""}
    compose = local.compose_file().read_text(encoding="utf-8")
    assert "${CALU_DB_DATA:-data}:/var/lib/postgresql" in compose


def _no_docker() -> bool:
    """Stand in for `local.volume_exists` on a machine without docker."""
    raise local.DockerError("docker is not installed or not on PATH")


def test_a_stopped_local_database_is_started_when_it_is_needed(
    docker_log: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`calu run` starts the local database itself (the owner's request of 2026-11-13)."""
    data = str(local.prepare_data_dir(tmp_path / "db"))
    block = local.DockerBlock(port=5544, data=data)
    monkeypatch.setattr(local, "listening", lambda port, timeout_s=0.5: True)
    assert local.ensure_running(block) is False and calls(docker_log) == [], "it answers: no docker"
    monkeypatch.setattr(local, "listening", lambda port, timeout_s=0.5: False)
    # Nothing was ever initialized there: an on-demand start does not create a database.
    with pytest.raises(local.DockerError, match="`calu db up` creates it"):
        local.ensure_running(block)
    assert calls(docker_log) == []
    # A record of the old form on a volume that does not exist may be somebody's own server:
    # nothing is started, and the connection attempt reports what is wrong.
    monkeypatch.setenv("STUB_EXIT", "1")  # `docker volume inspect` finds no volume
    assert local.ensure_running(local.DockerBlock(port=5544, data=local.VOLUME_DATA)) is False
    monkeypatch.delenv("STUB_EXIT")
    # The same record on a machine without docker (a server or a tunnel on this machine's
    # address): the root box got "docker is not installed" in place of "connection refused".
    with monkeypatch.context() as patch:
        patch.setattr(local, "volume_exists", _no_docker)
        assert local.ensure_running(local.DockerBlock(port=5544, data=local.VOLUME_DATA)) is False
    docker_log.unlink()
    (Path(data) / "pg" / "18").mkdir()
    assert local.ensure_running(block) is True
    started = composed(docker_log)[0]
    assert started["args"][-3:] == ["up", "-d", "--wait"]
    assert started["env"]["CALU_DB_DATA"] == f"{data}/pg"
    assert started["env"]["CALU_DB_OWNER_PASSWORD"] == "", "no secret goes to docker"


def test_the_owner_record_of_the_local_database_requires_proof_from_the_server() -> None:
    """A session refuses another listener on the port, or a cluster in a replaced directory:
    neither can complete SCRAM without knowing the password (measured with libpq 18)."""
    owner = local.owner_target("pw", 5544, "/var/lib/calu/db")
    assert owner.variant == "docker" and owner.user == "calu_owner"
    assert owner.conninfo["require_auth"] == "scram-sha-256"
    assert owner.docker == local.DockerBlock(port=5544, data="/var/lib/calu/db")
    session = owner.for_role("calu_session", local.PasswordAuth(password="s"))
    assert session.conninfo["require_auth"] == "scram-sha-256" and session.docker == owner.docker
    assert local.default_data_dir().parts[-2:] == ("calu", "db")


def _fake_docker(monkeypatch: pytest.MonkeyPatch, inspect_stdout: str) -> None:
    """Replace `local._run` with answers of `docker ps` and `docker inspect`.

    Args:
        monkeypatch: Used to replace `_run`.
        inspect_stdout: What `docker inspect` prints.
    """
    import subprocess

    def run(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        out = "abc123\n" if args[1] == "ps" else inspect_stdout
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(local, "_run", run)


def test_container_data_reads_a_bind_source_with_a_space(monkeypatch: pytest.MonkeyPatch) -> None:
    """A data directory under `/home/a b` is one path, not two words."""
    mounts = [
        {"Type": "bind", "Source": "/etc/other", "Destination": "/etc/x"},
        {"Type": "bind", "Source": "/home/a b/db/pg", "Destination": "/var/lib/postgresql"},
    ]
    _fake_docker(monkeypatch, json.dumps(mounts) + "\n")
    assert local.container_data() == "/home/a b/db/pg"


def test_container_data_reads_a_named_volume(monkeypatch: pytest.MonkeyPatch) -> None:
    """A named volume is reported as `volume:<name>`."""
    mounts = [
        {
            "Type": "volume",
            "Name": "calu-db_data",
            "Source": "/var/lib/docker/volumes/calu-db_data/_data",
            "Destination": "/var/lib/postgresql",
        }
    ]
    _fake_docker(monkeypatch, json.dumps(mounts) + "\n")
    assert local.container_data() == "volume:calu-db_data"


@pytest.mark.parametrize("stdout", ["[]\n", "null\n", "not json\n"])
def test_container_data_without_a_data_mount_is_none(
    monkeypatch: pytest.MonkeyPatch, stdout: str
) -> None:
    """No mount of the data directory, or unreadable output, says nothing."""
    _fake_docker(monkeypatch, stdout)
    assert local.container_data() is None


def test_the_restart_policy_follows_the_stop_with_server_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D269: a database that stops with the server is left stopped after a restart of the
    machine (`--restart=no`); one that keeps running comes back (`unless-stopped`). Only the
    compose project's containers are updated, and without a container no `docker update` is
    called."""
    import subprocess

    calls: list[list[str]] = []

    def run(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        out = "c1\nc2\n" if args[:2] == ["docker", "ps"] else ""
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr(local, "_run", run)
    local.set_restart(True)
    assert calls[-1] == ["docker", "update", "--restart=no", "c1", "c2"]
    local.set_restart(False)
    assert calls[-1] == ["docker", "update", "--restart=unless-stopped", "c1", "c2"]

    calls.clear()

    def run_without_containers(
        args: list[str], env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(local, "_run", run_without_containers)
    local.set_restart(True)
    assert [call for call in calls if call[:2] == ["docker", "update"]] == []


def test_the_stored_record_keeps_the_stop_with_server_setting() -> None:
    """D269: the setting travels inside the encrypted login and its derived user login, and
    a record written before it reads as "keeps running"."""
    from calu.db.target import Target

    owner = local.owner_target("pw", 5544, "/srv/db", stop_with_server=True)
    again = Target.parse(owner.dump())
    assert again.docker is not None and again.docker.stop_with_server
    from calu.setup import user_login

    derived = user_login(again, "user-pw")
    assert derived.docker is not None and derived.docker.stop_with_server
    old = (
        local.owner_target("pw", 5544, "/srv/db")
        .dump()
        .replace(b', "stop_with_server": false', b"")
    )
    assert b"stop_with_server" not in old
    parsed = Target.parse(old).docker
    assert parsed is not None and not parsed.stop_with_server


def test_the_docker_names_come_from_one_place_and_a_variable_selects_a_second_set() -> None:
    """45923e43:agent/records/notes/dev-containers-design.md section 3: the network `calu`, the
    alias `calu-db`. A second, throwaway database beside the real one gets names derived from its
    project."""
    assert local.names({}) == local.DockerNames(
        project="calu-db", network="calu", alias="calu-db", volume="calu-db_data"
    )
    assert local.names({local.PROJECT_ENV: "calutest-db"}) == local.DockerNames(
        project="calutest-db", network="calutest", alias="calutest-db", volume="calutest-db_data"
    )
    for bad in ("calutest", "Calu-db", "-db", "a b-db", "../x-db"):
        with pytest.raises(local.DockerError, match="ends in -db"):
            local.names({local.PROJECT_ENV: bad})


def _recording(
    monkeypatch: pytest.MonkeyPatch, missing_network: bool = False
) -> list[tuple[list[str], dict[str, str] | None]]:
    """Replace `local._run` with a fake that records every command and runs none.

    Args:
        monkeypatch: Used to replace `_run`.
        missing_network: Whether `docker network inspect` answers "no such network".

    Returns:
        The recorded (arguments, environment) pairs, filled as calls come in.
    """
    import subprocess

    seen: list[tuple[list[str], dict[str, str] | None]] = []

    def run(args: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        seen.append((args, env))
        failing = missing_network and args[:3] == ["docker", "network", "inspect"]
        return subprocess.CompletedProcess(args, 1 if failing else 0, "", "")

    monkeypatch.setattr(local, "_run", run)
    return seen


def test_a_start_creates_the_network_first_and_names_it_to_compose(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The compose file names the network as external, so it must exist before `up`; an
    existing network is left as it is.

    No command runs: `_run` is a recording fake and `container_data` a stub that names the
    test's own data directory, created in `tmp_path`.
    """
    data = str(local.prepare_data_dir(tmp_path / "db"))
    (Path(data) / "pg" / "18").mkdir()
    monkeypatch.setattr(local, "container_data", lambda: f"{data}/pg")
    seen = _recording(monkeypatch, missing_network=True)
    local.up(5544, None, data)
    args = [call for call, _ in seen]
    assert args[0] == ["docker", "network", "inspect", "calu"]
    assert args[1] == ["docker", "network", "create", "calu"]
    started = next(i for i, call in enumerate(args) if call[-3:] == ["up", "-d", "--wait"])
    assert started == 2
    env = seen[started][1] or {}
    assert env["CALU_DB_NETWORK"] == "calu" and env["CALU_DB_ALIAS"] == "calu-db"

    seen = _recording(monkeypatch)
    local.up(5544, None, data)
    assert ["docker", "network", "create", "calu"] not in [call for call, _ in seen]


def test_a_second_project_uses_its_own_names_everywhere(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With `CALU_DB_PROJECT` set, no command names the real project or network.

    Runs `up`, `set_restart` and `down` through a fake `_run` that records the commands and
    runs none; `CALU_DB_PROJECT` is set for this test only.
    """
    monkeypatch.setenv(local.PROJECT_ENV, "calutest-db")
    data = str(local.prepare_data_dir(tmp_path / "db"))
    (Path(data) / "pg" / "18").mkdir()
    seen = _recording(monkeypatch)
    monkeypatch.setattr(local, "container_data", lambda: f"{data}/pg")
    local.up(5544, None, data)
    local.set_restart(False)
    local.down()
    for args, env in seen:
        assert "calu-db" not in args and "calu" not in args, args
        assert "label=com.docker.compose.project=calu-db" not in args
        if env:
            assert env["CALU_DB_NETWORK"] == "calutest" and env["CALU_DB_ALIAS"] == "calutest-db"
    assert ["docker", "network", "inspect", "calutest"] in [args for args, _ in seen]


def test_the_compose_file_puts_the_database_on_the_external_network() -> None:
    """Section 3: the network `calu` is calu's own (external), the alias comes from
    `CALU_DB_ALIAS`, and the loopback port stays."""
    text = local.compose_file().read_text(encoding="utf-8")
    assert "${CALU_DB_ALIAS:-calu-db}" in text
    assert "name: ${CALU_DB_NETWORK:-calu}" in text and "external: true" in text
    assert '"127.0.0.1:${CALU_DB_PORT:-5433}:5432"' in text


def test_a_dev_container_gets_the_same_login_at_the_network_address() -> None:
    """Section 5.2 step 4: the role, the database and the password stay; the address is
    `calu-db:5432`, and the server still has to prove it knows the password."""
    owner = local.owner_target("owner-pw", 5544, "/srv/db")
    from calu.setup import user_login

    user = user_login(owner, "user-pw")
    joined = local.network_login(user)
    assert joined.variant == "server" and joined.docker is None
    assert joined.conninfo == {
        "host": "calu-db",
        "port": "5432",
        "dbname": "calu",
        "user": user.user,
        "require_auth": "scram-sha-256",
    }
    assert joined.auth == user.auth
    assert local.Target.parse(joined.dump()) == joined


@pytest.mark.parametrize("project", ["calu-db", "calutest-db"])
def test_a_start_accepts_the_projects_own_volume_and_no_other(
    monkeypatch: pytest.MonkeyPatch, project: str
) -> None:
    """A container on the named volume of its own project is the same database. One on the
    volume of another project, or on a directory, is refused before anything starts.

    `_run` is a recording fake; no command runs.
    """
    monkeypatch.setenv(local.PROJECT_ENV, project)
    seen = _recording(monkeypatch)
    monkeypatch.setattr(local, "container_data", lambda: f"volume:{project}_data")
    local.up(5544, None)
    assert next(args[-3:] for args, _ in seen if "compose" in args) == ["up", "-d", "--wait"]

    for elsewhere in ("volume:other-db_data", "/var/lib/calu/db/pg"):
        seen.clear()
        monkeypatch.setattr(local, "container_data", lambda found=elsewhere: found)
        with pytest.raises(local.DockerError, match=f"in volume:{project}_data would replace"):
            local.up(5544, None)
        assert [args for args, _ in seen if "compose" in args] == []
