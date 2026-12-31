import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import psycopg
import pytest

# Textual's test driver waits for the app to be idle by sleeping in steps of 1/50 s, about
# 2800 times in one of the client's test files. A shorter step saves over a minute of the unit
# layer (measured 2026-11-18: the six `test_tui_*` files 169 s -> 95 s). The attribute is
# private to Textual: if a release renames it, the assertion says so instead of the tests
# silently getting slow again.
import textual._wait as _textual_wait
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic_ai import models

from calu.config import PROVIDER_KEYS, PROVIDER_KEYS_BY_PREFIX, load_secrets
from calu.credentials import CredentialStore, KdfParams
from calu.defaults import instructions

assert hasattr(_textual_wait, "SLEEP_GRANULARITY"), "Textual renamed its idle sleep step"
_textual_wait.SLEEP_GRANULARITY = 0.004

# Keep every test, and every `calu` process a test starts, away from
# `/var/lib/calu/database.json` of the machine the tests run on: where calu is set up for
# root, that file names the real database, and after `calu setup --no-password` it holds a
# login for it (D228).
os.environ["CALU_PLACE_FILE"] = "/nonexistent/calu-tests/database.json"

# The SCRAM rounds of `calu_admin` (D279: 300,000 in use, up to 0.5 s per login) would make
# the database layer twenty times slower: every test sets the role up again and logs in as it
# many times. Tests use PostgreSQL's default; the one test of the rounds removes this.
os.environ["CALU_SCRAM_ITERATIONS"] = "4096"

LIVE_CHECKER_MODEL = "anthropic:claude-haiku-5-5"
"""Default checker model of live tests: the model calu's checkers use by default."""


def _selects_live(config: pytest.Config) -> bool:
    """Tell whether the run selects the live tests.

    Args:
        config: The run's configuration.

    Returns:
        True if the marker expression (`-m`) names `live` and not `not live`.
    """
    markexpr = config.getoption("markexpr") or ""
    return "live" in markexpr and "not live" not in markexpr


INSTRUCTION_TEXTS = Path(__file__).parents[1] / "test-scenarios" / "instructions"
"""The tests' own copy of the checker instructions; its README says when to change it."""

_shipped_text = instructions._read
"""The reader of the texts calu ships."""


def _frozen_text(relative: str) -> str:
    """Read an instruction text from the tests' own copy (stands for `instructions._read`).

    Args:
        relative: The path below `src/calu/defaults/checkers/`, e.g. "system/edit.md".

    Returns:
        The text of the copy; the shipped file's if the copy has none of that name, such as
        `shipped.json` and the texts of earlier versions.

    Raises:
        FileNotFoundError: If neither has it.
    """
    path = INSTRUCTION_TEXTS / relative
    return path.read_text(encoding="utf-8") if path.is_file() else _shipped_text(relative)


@pytest.fixture
def shipped_texts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a test read the instructions calu ships instead of the tests' own copy.

    For a test of the shipped files themselves: that they are in the package, or that they name
    the answer fields, tools and sections the code relies on. A test of their wording has the
    marker `wording`, which includes this fixture.
    """
    monkeypatch.setattr(instructions, "_read", _shipped_text)


@pytest.fixture(autouse=True)
def _wording_reads_the_shipped_texts(request: pytest.FixtureRequest) -> None:
    """Give a test with the marker `wording` the fixture `shipped_texts`."""
    if request.node.get_closest_marker("wording") is not None:
        request.getfixturevalue("shipped_texts")


def pytest_configure(config: pytest.Config) -> None:
    """Give the checker API keys to a run of the live tests only (the owner, 2026-11-28).

    A run that selects the live tests (`-m live`) copies every variable of
    `~/.config/calu/.env` into `os.environ`, without replacing one that is set. Every other
    run removes the provider keys and `ANTHROPIC_API_KEY` from `os.environ`, so that a test
    which reaches a real provider by mistake has no key to spend. Such a run also sets
    `XDG_CONFIG_HOME` to a directory that does not exist: `calu.cli.main` loads calu's env file
    before most commands, and a test that calls it, or a `calu` process a test starts, would
    otherwise get the keys back. A test that needs calu's configuration directory sets the
    variable itself.

    Every other run also reads the checker instructions from the frozen copy (`_frozen_text`):
    a live test measures the shipped ones, any other test must not depend on their wording.

    Args:
        config: The run's configuration.
    """
    if _selects_live(config):
        load_secrets()
    else:
        instructions._read = _frozen_text
        for name in (*PROVIDER_KEYS, "ANTHROPIC_API_KEY"):
            os.environ.pop(name, None)
        os.environ["XDG_CONFIG_HOME"] = "/nonexistent/calu-tests/config"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Block real model requests unless the run selects live tests (`-m live`), and skip the
    fuzz tests unless it selects them (`-m fuzz`), also when a `-m` given on the command line
    replaces the default one (as in CI). Leave out the tests of the shipped wording in the same
    way unless it selects them (`-m wording`): the owner tunes those texts, and a changed
    sentence is no defect."""
    markexpr = config.getoption("markexpr") or ""
    if "wording" not in markexpr or "not wording" in markexpr:
        left_out = [item for item in items if item.get_closest_marker("wording") is not None]
        items[:] = [item for item in items if item.get_closest_marker("wording") is None]
        config.hook.pytest_deselected(items=left_out)
    models.ALLOW_MODEL_REQUESTS = _selects_live(config)  # pyrefly: ignore[bad-assignment]
    if "fuzz" not in markexpr or "not fuzz" in markexpr:
        skip = pytest.mark.skip(reason="randomized load; run with `-m fuzz`")
        for item in items:
            if item.get_closest_marker("fuzz") is not None:
                item.add_marker(skip)


@pytest.fixture(autouse=True)
def fresh_cli_state() -> Iterator[None]:
    """Give every test the module state of `calu.cli` a fresh process has, and restore it after.

    `calu.cli` keeps what one command learned for the rest of that command in module lists
    (`_held`, `_admin_place`, `_hold`, `_typed`). A test that runs a command leaves them
    filled, and a later test in the same process then behaves as if a database login were
    held. Touches nothing outside `calu.cli`'s module state.

    Yields:
        Nothing; the test runs between emptying and restoring.
    """
    from calu import cli

    saved = (list(cli._held), list(cli._admin_place), list(cli._hold), dict(cli._typed))
    cli._held.clear()
    cli._admin_place.clear()
    cli._hold.clear()
    cli._typed.clear()
    yield
    cli._held[:], cli._admin_place[:], cli._hold[:] = saved[0], saved[1], saved[2]
    cli._typed.clear()
    cli._typed.update(saved[3])


@pytest.fixture
def checker_test_model() -> str:
    """The checker model for live tests: `CALU_TEST_CHECKER_MODEL` or Claude Haiku.

    Skips the test if no key of the model's provider is set. Mistral models: small ones only
    (see AGENTS.md, never Medium or Large).
    """
    model = os.environ.get("CALU_TEST_CHECKER_MODEL", LIVE_CHECKER_MODEL)
    keys = PROVIDER_KEYS_BY_PREFIX.get(model.partition(":")[0], ())
    if keys and not any(os.environ.get(k) for k in keys):
        pytest.skip(f"{' or '.join(keys)} not set")
    return model


TEST_KDF = KdfParams(time_cost=1, memory_cost=8, parallelism=1)
"""Cheap Argon2id parameters, so tests stay fast."""


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def store(tmp_path: Path) -> CredentialStore:
    """A credential store at `tmp_path/calu/credentials.json`, with `TEST_KDF`.

    Args:
        tmp_path: The test's directory.

    Returns:
        A store that writes only below the test's directory.
    """
    return CredentialStore(tmp_path / "calu" / "credentials.json", kdf=TEST_KDF)


@pytest.fixture
async def db_url() -> AsyncIterator[str]:
    """A fresh, empty database for one test; dropped afterwards.

    Needs `CALU_TEST_DSN` (owner connection of the test server, see docker-compose.yml);
    default: the `caludb` service as seen from the host.

    Side effect: sets the server-wide role `calu_admin` to NOLOGIN on the test server before
    each test, so every database of that server is affected (see the comment in the body).
    """
    base = os.environ.get("CALU_TEST_DSN", "postgresql://calu_owner:calu-dev@127.0.0.1:55432/calu")
    name = f"calu_test_{uuid.uuid4().hex[:12]}"
    try:
        admin = await psycopg.AsyncConnection.connect(base, autocommit=True)
    except psycopg.OperationalError as exc:
        pytest.skip(f"test database not reachable: {exc}")
    try:
        # Roles belong to the whole test server, not to one test database. A test that ran
        # `calu setup` leaves `calu_admin` with a login, and `calu web` then offers the
        # password login instead of its token (D216): each test starts without that login.
        await admin.execute(
            "DO $$ BEGIN IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'calu_admin') THEN "
            "ALTER ROLE calu_admin NOLOGIN; END IF; END $$"
        )
        await admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        params = conninfo_to_dict(base)
        params["dbname"] = name
        yield make_conninfo("", **params)
    finally:
        await admin.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )
        await admin.close()


@pytest.fixture(autouse=True)
def _outside_a_calu_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test as if outside a calu session, also when the suite runs inside one.

    Claude Code's environment in a calu session carries `CALU_INSIDE_SESSION`
    (`calu.paths.INSIDE_SESSION_ENV`), and `calu honesty trust | untrust | prune` refuse to run
    there. A developer who runs the suite from a calu session ("Developing Calu inside Calu")
    would otherwise see those tests fail. A test about that refusal sets the variable itself.

    Args:
        monkeypatch: Pytest's fixture; the variable comes back after the test.
    """
    monkeypatch.delenv("CALU_INSIDE_SESSION", raising=False)


@pytest.fixture(autouse=True)
def _locks_below_the_test(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Give every test its own default lock directory, below its `tmp_path`.

    With `locking.enabled` and a blank `locking.directory`, the "files" backend would use
    `~/.local/state/calu/locks` and share its locks with every other test and with the
    developer's own Calu (`calu.call_locks.default_directory`).

    Args:
        monkeypatch: Replaces `default_directory` for the test.
        tmp_path: The test's directory.
    """
    from calu import call_locks

    monkeypatch.setattr(call_locks, "default_directory", lambda: tmp_path / "default-locks")


@pytest.fixture(autouse=True)
def _decoys_below_the_test(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Place the global decoy file of a test's session below its `tmp_path`.

    A session places the global decoy file (`HOME_FILE` in the decoy folder
    `calu.decoys.DIRECTORY`) in the home of the user Claude runs as; a test must not write
    into the developer's home. When a session asks for the home, `tmp_path/home` is created
    if nothing is there yet, as a real home exists. calu creates only the decoy folder in
    it. A test that puts a file there first sees calu fail to write the decoy.

    Args:
        monkeypatch: Replaces `home_directory` for the test.
        tmp_path: The test's directory.
    """
    from calu import decoys

    def home() -> Path:
        """Return the test's home directory, creating it if nothing is at its place.

        Returns:
            `tmp_path/home`.
        """
        path = tmp_path / "home"
        if not path.exists():
            path.mkdir()
        return path

    monkeypatch.setattr(decoys, "home_directory", home)


@pytest.fixture(autouse=True)
def _no_change_to_the_machines_containers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse every `docker update`, `docker exec`, `docker run`, `docker build`,
    `docker start`, `docker compose ... down`, `docker volume rm` and
    `docker network create|connect|disconnect|rm` a test would send to the machine's own
    Docker.

    On a developer's machine the compose project `calu-db` is their real database (PLAN.md
    D269: `calu.db.local.set_restart`; D267: `calu uninstall`). Four places send such
    commands, and all are guarded:

    - `calu.db.local._run`, which is replaced by a wrapper.
    - The uninstaller's `calu.uninstall.run_command`. It is the default runner of
      `calu.uninstall.remove`, bound when that function was defined, so replacing
      `run_command` would not reach it.
    - `calu.containers.run_command`, the default runner of `calu container join`.
    - `calu.container_tools.run_on_terminal`, which runs `git clone` and `docker build` for
      `calu container create`: it is the default of the parameter `terminal` of
      `calu.cli.cmd_container`, which passes it on to `calu.container_tools.create`.

    The last three call `subprocess.run` or `subprocess.call`. In their modules the name
    `subprocess` is replaced by a stand-in that passes everything on to the real module and
    checks `run` and `call` first.

    A test that means to check such a command passes or installs a fake runner of its own,
    or puts a fake `docker` program into a temporary directory on `PATH`. The guard lets
    both through. A command that starts a process in another way is not seen.
    """
    import shutil
    import subprocess
    import tempfile

    from calu import container_tools, containers, uninstall
    from calu.db import local

    def refuse(args: object) -> None:
        """Raise if `args` would change the machine's own Docker.

        Only the leading words are compared, so an option before the subcommand
        (`docker -H host run`) hides it; calu itself sends no such command.

        Args:
            args: The command as a list of words; anything else is not looked at.

        Raises:
            AssertionError: For `docker update`, `docker exec`, `docker run`,
                `docker build`, `docker start`, `docker volume rm`, `docker network
                create`, `connect`, `disconnect` and `rm`, and a `docker compose` command
                with `down`. Not raised when the `docker` on `PATH` is in a temporary
                directory (a test's fake).
        """
        if not isinstance(args, list):
            return
        changing = args[:2] in (
            ["docker", "update"],
            ["docker", "exec"],
            ["docker", "run"],
            ["docker", "build"],
            ["docker", "start"],
        )
        changing = changing or args[:3] == ["docker", "volume", "rm"]
        changing = changing or (args[:2] == ["docker", "compose"] and "down" in args)
        changing = changing or (
            args[:2] == ["docker", "network"]
            and args[2:3] in (["create"], ["connect"], ["disconnect"], ["rm"])
        )
        found = shutil.which("docker") or ""
        if changing and not found.startswith(tempfile.gettempdir()):
            raise AssertionError(f"a test sent {args!r} to the machine's own Docker")

    real = local._run

    def guarded(args: list[str], env: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
        """Refuse a change to the machine's Docker, then run `calu.db.local._run`.

        Args:
            args: The command as a list of words.
            env: The environment for the command, passed on unchanged.

        Returns:
            What `calu.db.local._run` returns.
        """
        refuse(args)
        return real(args, env)

    class GuardedSubprocess:
        """The `subprocess` module as `calu.uninstall`, `calu.containers` and
        `calu.container_tools` see it in a test: `run` and `call` are checked."""

        def __getattr__(self, name: str) -> object:
            """Pass every other name on to the real module.

            Args:
                name: The attribute.

            Returns:
                The real module's attribute.
            """
            return getattr(subprocess, name)

        def run(self, args: object, *more: object, **options: object) -> object:
            """Run a command with the real `subprocess.run` unless `refuse` raises.

            Args:
                args: The command.
                more: Further positional arguments of `subprocess.run`.
                options: Its keyword arguments.

            Returns:
                What `subprocess.run` returns.
            """
            refuse(args)
            return subprocess.run(args, *more, **options)  # type: ignore[call-overload]

        def call(self, args: object, *more: object, **options: object) -> object:
            """Run a command with the real `subprocess.call` unless `refuse` raises.

            Args:
                args: The command.
                more: Further positional arguments of `subprocess.call`.
                options: Its keyword arguments.

            Returns:
                What `subprocess.call` returns.
            """
            refuse(args)
            return subprocess.call(args, *more, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(local, "_run", guarded)
    monkeypatch.setattr(uninstall, "subprocess", GuardedSubprocess())
    monkeypatch.setattr(containers, "subprocess", GuardedSubprocess())
    monkeypatch.setattr(container_tools, "subprocess", GuardedSubprocess())
