"""`calu doctor`: what is in place, and what a session would miss.

The start-up warnings of `calu.preflight` only reach someone who already got a session to run.
This answers the question before that: is `claude` there, can the sandbox be built, where do the
credentials live, which checker keys are set, and — with the user login — does the
database answer and is its schema current.

    calu doctor               # everything that needs no password
    calu doctor --db          # ... and the database, with the user login
    calu doctor --user ada    # as root: also what Claude Code would find as that user
    calu doctor --sudo        # the same for you, through sudo

The checks change no file and no setting. They read, and they say what to do about what they
find. To find out, some of them start programs or contact services:

- `claude --version`, and `claude sandbox status` in the project directory, as the session's
  user;
- `agy --version`;
- bubblewrap, a few times with a small test sandbox, to see whether it can build one here: for
  Claude Code, for calu's own agent and for codalu;
- for a project directory, `git ls-files` there. The codalu program, if there is one, is
  started once for its protocol version and once as a worker that reads the project
  (`codalu_findings`). It runs as the session's user, inside bubblewrap if that can start a
  sandbox;
- with `--db`, the database, with the user login. A local Docker database that does not
  answer is started first, also with `--keys`;
- with `--keys`, the database with the user login, to read the checker keys kept there
  (`calu.keys`), each provider of `KEY_PROBES` whose checker key is set, with that key, and
  AWS STS with the credentials boto3 finds.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from calu import __version__, admin, asuser, launch, logins, preflight
from calu.changes import default_root
from calu.codalu import binary as codalu_binary
from calu.codalu.oracle import oracles
from calu.codalu.scope import scope_of
from calu.codalu.service import REQUEST_TIMEOUT_S as CODALU_REQUEST_TIMEOUT_S
from calu.codalu.worker import CodaluError, CodaluRefused, Worker
from calu.config import (
    PROVIDER_KEYS_BY_PREFIX,
    SETTINGS_KEY,
    CodaluConfig,
    Config,
    claude_cli_path,
    user_env_file,
)
from calu.credentials import CredentialStore
from calu.db import Db, applied_versions, earlier_migrations, migrations
from calu.db import place as db_place
from calu.db.connection import EARLIER_SCHEMA, NEWER_SCHEMA, newer_migrations
from calu.db.connection import open_stored as connect
from calu.db.target import PasswordAuth
from calu.defaults.instructions import TEST_TRIGGERS_HEADING, holds_test_triggers
from calu.harness import registry as harness_registry
from calu.keys import DatabaseKeys, key_sources
from calu.launch import RunAs
from calu.refindex import launch as server_launch
from calu.refindex.launch import Launcher
from calu.refindex.search import checkout_files
from calu.refindex.servers import CHECKED_LANGUAGES, KNOWN

VERSION_TIMEOUT_S = 10.0
"""How long `claude --version` may take before it is reported as not answering."""


@dataclass(frozen=True)
class Finding:
    """One line of the report.

    `ok` False marks something that has to be fixed for the matching feature to work; `advice`
    says what to do about it. `essential` marks what no session can run without.
    """

    name: str
    ok: bool
    detail: str
    advice: str = ""
    essential: bool = False

    def line(self) -> str:
        """Render the finding as one terminal line.

        Returns:
            A mark, the name, what was found and, when something is wrong, the advice.
        """
        mark = "ok  " if self.ok else ("MISSING" if self.essential else "note")
        tail = f"\n      {self.advice}" if self.advice and not self.ok else ""
        return f"{mark:7} {self.name}: {self.detail}{tail}"


def claude_executable() -> str | None:
    """Return the Claude Code executable a session starts.

    The same lookup as the session's (`calu.launch.claude_path`): the path `CALU_CLAUDE_PATH`
    names, else the executable bundled with the Agent SDK, else the `claude` on `PATH`. A
    check that looked at `PATH` alone called Claude Code missing on a machine whose sessions
    run the bundled one. The bridge an editor starts is one example: its `PATH` has no
    `~/.local/bin`.

    Returns:
        The path, or None when there is none of the three. A path from `CALU_CLAUDE_PATH` is
        returned without a check that the file exists.
    """
    try:
        return launch.claude_path(claude_cli_path())
    except launch.LaunchError:
        return None


def claude_version() -> tuple[bool, str]:
    """Ask the Claude Code CLI for its version.

    Returns:
        (whether it answered, the version or the reason it did not). Never raises: a missing or
        broken CLI is a finding, not an error.
    """
    path = claude_executable()
    if path is None:
        return False, "not bundled with the Agent SDK and not on PATH"
    try:
        done = subprocess.run(  # a fixed program, no shell
            [path, "--version"],
            capture_output=True,
            text=True,
            timeout=VERSION_TIMEOUT_S,
            check=False,
            **asuser.child(),  # as the user calu works for; a no-op without --user
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{path} did not answer ({type(exc).__name__})"
    if done.returncode != 0:
        return False, f"{path} exited {done.returncode}"
    return True, f"{done.stdout.strip()} ({path})"


def tool_findings() -> list[Finding]:
    """Check the programs calu starts or depends on.

    Side effects: starts `claude --version`, and bubblewrap once or twice with a test
    sandbox (`namespace_findings`).

    Returns:
        One finding for `claude`, the two sandbox programs and `git`; then the finding of
        `namespace_findings`, when bubblewrap is installed and cannot start a sandbox here.
    """
    answered, detail = claude_version()
    found = [
        Finding(
            "claude",
            answered,
            detail,
            "Install it (https://claude.ai/install.sh) and run `claude` once in a project to "
            "sign in and trust the folder; calu runs it exactly as it is set up there.",
            essential=True,
        )
    ]
    for tool, why in (
        ("bwrap", "the sandbox's namespaces"),
        ("socat", "the sandbox's network proxy"),
    ):
        path = shutil.which(tool)
        found.append(
            Finding(
                tool,
                path is not None,
                path or f"not on PATH, and the sandbox needs it for {why}",
                "apt install bubblewrap socat — or switch the sandbox off with "
                "`calu config set claude.sandbox.enabled false`, at the cost of its protection.",
            )
        )
    git = shutil.which("git")
    found.append(
        Finding(
            "git",
            git is not None,
            git or "not on PATH",
            "apt install git — the changeset checker and the write sets of a step need it.",
        )
    )
    return found + namespace_findings()


def namespace_findings() -> list[Finding]:
    """Check that bubblewrap can actually create a sandbox here, as the session's user.

    `bwrap` on `PATH` says nothing about the kernel. In a Docker container without extra
    rights, and on a distribution that keeps user namespaces from unprivileged programs,
    every sandboxed command fails although the program is installed. (Run in the root box,
    2026-11-18; `claude sandbox status` does not notice it either.) This starts the sandbox
    that Claude Code builds around a command, with `true` in it
    (`calu.preflight.sandbox_start_problem`).

    Returns:
        One finding when bubblewrap is installed and the start failed, with what it printed:
        "sandbox start" when no sandbox can start here, "sandbox /proc" when only the
        sandbox's own `/proc` is refused, which `claude.sandbox.weaker_nested_sandbox` does
        without. [] when it worked, when bubblewrap is missing (`tool_findings` says so) or
        when the attempt itself could not be made.
    """
    said = preflight.sandbox_start_problem(weaker=False)
    if not said:
        return []
    if not preflight.sandbox_start_problem(weaker=True):
        return [
            Finding(
                OWN_PROC_FINDING,
                False,
                f"Claude Code's sandbox cannot get a /proc of its own here ({said})",
                "With the sandbox on and claude.sandbox.weaker_nested_sandbox off (the "
                f"defaults), every command Claude runs fails. {preflight.OWN_PROC_REMEDY}. "
                "This check does not know whether the setting is on already.",
            )
        ]
    return [
        Finding(
            "sandbox start",
            False,
            f"bubblewrap is installed but cannot create a sandbox here ({said})",
            "With the sandbox on (the default), every command Claude runs fails. "
            f"{preflight.NAMESPACE_REMEDY}.",
        )
    ]


OWN_PROC_FINDING = "sandbox /proc"
"""The name of the finding of `namespace_findings` for a sandbox that starts only without a
`/proc` of its own."""


def credential_findings(store: CredentialStore) -> list[Finding]:
    """Check the encrypted credential store.

    Args:
        store: The store to inspect; nothing is decrypted, only the names and the kind of
            protection are read.

    Returns:
        The findings about the store:

        - One finding for the user login (`calu.logins.USER`).
        - One finding for the database owner's login (`calu.logins.DB_ADMIN`).
        - One more finding when the store holds the user login and also logins of before
          D265. Those are unused then. Without the user login, the advice of the user login's
          finding says what to do with them (`calu.logins.old_logins`).
        - One finding when the `user` or the `db-admin` entry is stored without a password
          (an empty user password). It reports this also when it is the user's choice. In a
          store that only root can read and change (`calu.asuser.only_root_writes`), it is a plain
          statement. Elsewhere it also says what the missing password costs.

        An empty store on a machine whose calu runs as root (a trustworthy place file,
        `calu.db.place`) gives one finding instead: this user needs no credential of their
        own.
    """
    names = set(store.names())
    if not names:
        try:
            root_db = db_place.read()
        except db_place.PlaceError:
            root_db = None
        if root_db is not None:
            return [
                Finding(
                    "credentials",
                    True,
                    f"none in this account; calu runs as root here (database {root_db.place}). "
                    "`calu attach --sudo` needs none; the editor and your own `calu attach` "
                    "ask for the calu user password",
                )
            ]
    old = [name for name in logins.OLD_ENTRIES if name in names]
    found = [
        Finding(
            "calu login ('user')",
            logins.USER in names,
            "stored" if logins.USER in names else "not stored",
            logins.old_logins("admin" in old) if old else logins.no_login(),
            essential=True,
        ),
        Finding(
            "database admin login ('db-admin')",
            logins.DB_ADMIN in names or logins.USER in names,
            "stored"
            if logins.DB_ADMIN in names
            else "not stored here; migrations run where it is"
            if logins.USER in names
            else "not stored",
            "`calu setup` stores it with the user login.",
        ),
    ]
    if old and logins.USER in names:
        found.append(
            Finding(
                "logins of an earlier calu",
                False,
                f"{', '.join(old)} still stored, unused",
                f"`calu credential remove NAME` removes each ({', '.join(old)}).",
            )
        )
    unprotected = sorted(
        name for name in names & {logins.USER, logins.DB_ADMIN} if not store.needs_password(name)
    )
    if unprotected:
        if asuser.only_root_writes(store.path):
            # `sudo calu setup --no-password` (D228): the store is root's alone, which is
            # what protects these entries; nothing Claude Code runs as its user reads it.
            found.append(
                Finding(
                    "credential protection",
                    True,
                    f"{', '.join(unprotected)} stored without a password; only root can "
                    f"read {store.path}",
                )
            )
        else:
            found.append(
                Finding(
                    "credential protection",
                    True,
                    f"{', '.join(unprotected)} stored without a password (an empty calu user "
                    "password): calu asks for none, and every program that runs as you can "
                    "use the login; `calu setup --set-password` sets a password",
                )
            )
    return found


def self_approval_findings(store: CredentialStore) -> list[Finding]:
    """Report a password-free credential on a machine where the sandbox cannot run (D164).

    The start-up warning of D162 says the same for a session; doctor runs before any password
    is entered, so it cannot read whether the sandbox is switched on, only whether it can run
    here at all (`bwrap` and `socat`). Without it, any program Claude runs can read a
    credential that has no password and resolve its own escalations.

    Side effects: starts bubblewrap once or twice with a test sandbox (`namespace_findings`),
    when a credential has no password, the store is not root's alone
    (`calu.asuser.only_root_writes`), and both programs are installed.

    Args:
        store: The credential store; only names and kinds of protection are read.

    Returns:
        One failed finding for that combination, or []: also when the store is one that only
        root can read (`calu.asuser.only_root_writes`), which Claude Code's user cannot. "Cannot
        run" covers a missing program and a bubblewrap that the kernel refuses
        (`namespace_findings`). A sandbox that is refused only its own `/proc` counts as able
        to run: with the weaker setting it runs and hides the store, and without the setting
        no command runs at all.
    """
    unprotected = sorted(name for name in store.names() if not store.needs_password(name))
    if not unprotected or asuser.only_root_writes(store.path):
        # A store only root reads is out of reach of what Claude Code runs as its user.
        return []
    missing = [tool for tool in ("bwrap", "socat") if shutil.which(tool) is None]
    if missing:
        why = f"{' and '.join(missing)} missing"
    elif any(finding.name != OWN_PROC_FINDING for finding in namespace_findings()):
        why = "bubblewrap is installed but cannot create a sandbox"
    else:
        return []
    return [
        Finding(
            "self-approval",
            False,
            f"{', '.join(unprotected)} {'has' if len(unprotected) == 1 else 'have'} no password "
            f"and the sandbox cannot run here ({why})",
            "Any program Claude runs could read "
            f"{'it' if len(unprotected) == 1 else 'them'} and resolve its own escalations. "
            "Make the sandbox work (bubblewrap and socat, and the right to create user "
            f"namespaces), or put passwords back ({preflight.password_commands(unprotected)}).",
        )
    ]


def key_findings(environ: Sequence[str] | None = None) -> list[Finding]:
    """Check which model provider keys are available to the checkers.

    Args:
        environ: Names to treat as set; None uses the environment.

    Returns:
        One finding naming the providers whose keys are present, and one for the env file.
    """
    present = (
        set(environ)
        if environ is not None
        else {name for name in os.environ if os.environ.get(name)}
    )
    have = sorted(
        prefix
        for prefix, names in PROVIDER_KEYS_BY_PREFIX.items()
        if any(name in present for name in names)
    )
    env_file = user_env_file()
    return [
        Finding(
            "checker keys",
            bool(have),
            (
                f"{', '.join(have)} (present; `calu doctor --keys` asks whether they are accepted)"
                if have
                else "none of the known providers has a key in the environment or the env file"
            ),
            f"Put one in {env_file}, e.g. ANTHROPIC_API_KEY (an Anthropic subscription "
            "with API credits covers it) or MISTRAL_API_KEY, or keep it in the database "
            "(`calu keys set NAME`). This check does not read the database's keys; `calu "
            "doctor --keys` does. Without a key every check fails and escalates to you.",
        ),
        Finding(
            "env file",
            env_file.is_file(),
            str(env_file) if env_file.is_file() else f"{env_file} does not exist",
            "Optional: calu also reads the keys from its own environment.",
        ),
    ]


def key_value_findings(environ: Mapping[str, str] | None = None) -> list[Finding]:
    r"""Check that no provider key carries leading or trailing whitespace.

    A key with a stray carriage return is what a `.env` written on Windows gives a shell that
    sources it (`. .env` keeps the `\r`), and what a Windows environment variable can carry.
    The provider then refuses the request at the HTTP layer, and the error a user sees is
    "Connection error." with nothing about a carriage return -- measured while writing this
    check, against Fireworks. calu's own env file is safe (python-dotenv strips the line end);
    this is about a key handed to calu from the outside.

    Args:
        environ: Variables to inspect; None uses the environment.

    Returns:
        One finding per provider key whose value is not stripped, or an empty list when every
        key is clean (nothing is reported when all is well, since the check only reports a
        trap). The findings are not marked essential: a session with such a key starts and
        runs, but every check of that provider's checkers fails and escalates.
    """
    values = os.environ if environ is None else environ
    names = [name for names in PROVIDER_KEYS_BY_PREFIX.values() for name in names]
    found: list[Finding] = []
    for name in names:
        value = values.get(name)
        if value is None or value == value.strip():
            continue
        what = (
            "carries a carriage return"
            if value.rstrip("\r\n") != value
            else "carries leading or trailing whitespace"
        )
        found.append(
            Finding(
                f"{name} value",
                False,
                what,
                f'Every model call will fail with a bare "Connection error.". Set {name} '
                "without it -- a `.env` written on Windows does this to a shell that sources "
                "it; `tr -d '\\r' < .env > .env.unix` repairs the file.",
            )
        )
    return found


def place_findings(owner: int = 0) -> list[Finding]:
    """Report what the place file of root's database gives away (D228).

    Args:
        owner: The uid that must own the file (root; a test passes its own).

    Returns:
        [] if there is no place file. One finding otherwise: a note when the file cannot be
        trusted (clients then ignore it); a note when the password of the role `calu_admin`
        can be read (`calu setup --no-password`): by every user of the machine from a place
        file of before D279, else by this user from `calu.db.place.login_path`; else a line
        that says where root's database is.
    """
    path = db_place.default_path()
    if not path.exists() and not path.is_symlink():
        return []
    try:
        shared = db_place.read(path, owner)
    except db_place.PlaceError as exc:
        return [
            Finding(
                "place file",
                False,
                f"clients do not use it: {exc}",
                "`sudo calu setup` writes it again.",
            )
        ]
    if db_place.holds_password(path):
        return [
            Finding(
                "settings login",
                False,
                f"{path} holds the password of the role that changes calu's settings, and "
                "every user and every program of this machine can read it (`calu setup "
                "--no-password` of before D279)",
                "`sudo calu setup` moves it into a file only your user can read; without "
                "--no-password it gives the role a new password and keeps it in no file.",
            )
        ]
    if isinstance(shared.auth, PasswordAuth) and shared.auth.password:
        return [
            Finding(
                "settings login",
                False,
                f"{db_place.login_path(path)} holds the password of the role that changes "
                "calu's settings, and your programs can read it (`calu setup --no-password`)",
                "Nothing but the checkers then keeps a program of yours, Claude Code's "
                "commands included, from changing the checkers; other users cannot. `sudo "
                "calu setup` without --no-password gives the role a new password and removes "
                "the file.",
            )
        ]
    return [Finding("place file", True, f"{path} names {shared.place} and holds no secret")]


def user_findings(run_as: RunAs, state_root: Path = asuser.STATE_ROOT) -> list[Finding]:
    """Check what calu as root needs to run Claude Code as another user (D206).

    Call it before `calu.asuser.enter`: it looks at calu's installation and at root's
    directories. Nothing is created.

    Args:
        run_as: The user Claude Code is to run as (`calu.asuser.resolve`).
        state_root: The root of calu's state for other users.

    Returns:
        Findings for the user and its home directory, for calu's installation (only root may
        be able to change what runs as root) and for the launcher `calu-claude`. The state
        directory of the user is named, not created.
    """
    who = run_as.user or f"uid {run_as.uid}"
    home = Path(run_as.home)
    identity = f"uid {run_as.uid}, gid {run_as.gid}"
    if run_as.groups:
        identity += f", groups {' '.join(str(group) for group in run_as.groups)}"
    if run_as.user is None:
        # A bare uid: calu creates the home at the first run (`calu.asuser.prepare`).
        exists = home.is_dir()
        user = Finding(
            "session user",
            True,
            f"{who} ({identity}); the agent's home is {home}"
            + ("" if exists else ", which calu creates at the first run"),
        )
    else:
        user = Finding(
            "session user",
            home.is_dir(),
            f"{who} ({identity}); home {home}" + ("" if home.is_dir() else " does not exist"),
            "The agent keeps its login and its conversations in that user's home "
            "directory; a number (`--user UID`) names a user without one.",
            essential=True,
        )
    state = asuser.state_home(run_as, state_root)
    script = Path(sys.executable).parent / "calu"
    problems = asuser.writable_by_others(
        [script, Path(sys.executable), Path(asuser.__file__).parent]
    )
    install = Finding(
        "installation",
        not problems,
        "only root can change it"
        if not problems
        else "can be changed without root: " + "; ".join(problems[:2]),
        "calu as root must not run code another user can edit, and `--sudo` refuses it. "
        f"Install calu for root: {asuser.INSTALL_HINT}",
    )
    try:
        launcher: Finding = Finding("launcher", True, str(launch.launcher_path()))
    except launch.LaunchError as exc:
        launcher = Finding(
            "launcher",
            False,
            str(exc),
            "Without it Claude Code cannot be started as another user.",
            essential=True,
        )
    return [
        user,
        Finding("state directory", True, f"{state} (snapshots; created at the first run)"),
        install,
        launcher,
    ]


def root_without_user_findings() -> list[Finding]:
    """Say what a report as root, without `--user`, did not look at.

    Returns:
        One note: sessions of a root calu need `--user`, and this report read root's own
        Claude Code settings, not those of the user Claude Code will run as.
    """
    return [
        Finding(
            "session user",
            False,
            "calu runs as root here, and this report looked at root's own account",
            "`calu run` and `calu serve` need `--user NAME` or `--user UID[:GID]` as root. "
            "`calu doctor --user NAME` also checks that user's side: its home directory, "
            "Claude Code's settings and sandbox as that user, and calu's installation.",
        )
    ]


def directory_findings() -> list[Finding]:
    """Check where calu puts its runtime files.

    Returns:
        Findings for the socket directory and the snapshot directory, both of which calu
        creates when it needs them.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    return [
        Finding(
            "socket directory",
            bool(runtime),
            f"{runtime}/calu" if runtime else "XDG_RUNTIME_DIR is not set; /tmp is used instead",
            "Only matters for `calu run --socket`.",
        ),
        Finding("snapshot directory", True, str(default_root()), ""),
    ]


def extra_findings() -> list[Finding]:
    """Check that the packages of the web interface are installed, without importing them.

    They are ordinary dependencies of calu (no optional extra since 2026-11-13), so a missing
    one means a damaged installation. Every other command works without them, which is worth
    saying here rather than only when `calu web` is run.

    Returns:
        One finding for the web interface; never essential, because a session does not need it.
    """
    missing = [name for name in ("starlette", "jinja2", "uvicorn") if find_spec(name) is None]
    if missing:
        return [
            Finding(
                "web interface",
                False,
                f"its packages are not installed ({', '.join(missing)} missing)",
                "install calu again: `uv tool install --reinstall calu` (or `uv sync` in a "
                "clone); every other command works without it.",
            )
        ]
    return [Finding("web interface", True, "its packages are installed", "")]


async def database_findings(url: str) -> list[Finding]:
    """Check that the database answers and that its schema is current.

    Side effect: starts the local Docker database if it does not answer
    (`calu.db.connection.open_stored`).

    Args:
        url: The connection string of the user login.

    Returns:
        Findings for the connection and for the migrations: current, missing ones, a schema
        of an earlier calu whose migrations were replaced (`calu db reset`), a schema of a
        newer calu (`calu upgrade`), or a schema that cannot be read. A connection that
        fails is one finding and the migrations are not checked.

    Raises:
        nothing: a failure to connect or to read the migrations is reported as a finding.
    """
    try:
        conn = await connect(url)
    except Exception as exc:
        return [
            Finding(
                "database",
                False,
                f"cannot connect ({type(exc).__name__}: {exc})",
                "`calu setup` sets a database up; for a server, check the stored `user` login.",
                essential=True,
            )
        ]
    try:
        try:
            if await earlier_migrations(conn):
                return [
                    Finding("database", True, "answers", ""),
                    Finding("schema", False, "set up by an earlier calu", f"{EARLIER_SCHEMA}."),
                ]
            applied = await applied_versions(conn)
            if await newer_migrations(conn):
                return [
                    Finding("database", True, "answers", ""),
                    Finding("schema", False, "migrated by a newer calu", f"{NEWER_SCHEMA}."),
                ]
        except Exception as exc:
            return [
                Finding("database", True, "answers", ""),
                Finding(
                    "schema",
                    False,
                    f"cannot be read ({type(exc).__name__}: {exc})",
                    "`calu db migrate` sets the schema up; check the rights of the `user` login.",
                ),
            ]
        known = {migration.version for migration in migrations()}
        missing = sorted(known - applied)
        return [
            Finding("database", True, "answers", ""),
            Finding(
                "schema",
                not missing,
                "current" if not missing else f"{len(missing)} migration(s) not applied",
                "`calu db migrate` applies them.",
            ),
        ]
    finally:
        await conn.close()


async def instruction_findings(url: str) -> list[Finding]:
    """Compare the stored checker instructions and text settings with the shipped texts (D248).

    Side effect: starts the local Docker database if it does not answer
    (`calu.db.connection.open_stored`).

    Args:
        url: The connection string of the user login.

    Returns:
        One finding per stored text: ok for the present shipped text; a note for an older
        shipped one, unchanged, with the command that updates it; ok with the remark that it
        differs for the user's own text, which is never replaced. After them, a note for each
        checker whose instructions hold the test triggers (`trigger_findings`). Empty if the
        database cannot be reached or read (`database_findings` reports that).

    Raises:
        nothing: a failure to read is left to `database_findings`.
    """
    try:
        conn = await connect(url)
    except Exception:
        return []
    try:
        db = Db(conn)
        states = await admin.instruction_states(db)
        texts = {
            row.name: await admin.instructions(db, row.name) for row in await admin.checkers(db)
        }
    except Exception:
        return []
    finally:
        await conn.close()
    found = []
    for state in states:
        kind = state.status.kind
        found.append(
            Finding(
                f"checker {state.checker}"
                if state.checker
                else state.key + (f" of project {state.project}" if state.project else ""),
                kind != "outdated",
                state.sentence() if kind != "current" else "the text calu ships now",
                f"{state.update_command} replaces it; nothing of yours is in it",
            )
        )
    return found + trigger_findings(texts)


def trigger_findings(texts: Mapping[str, str]) -> list[Finding]:
    """Name the checkers whose instructions hold the test triggers.

    The triggers let anyone who writes a step decide about it (`calu:test-deny`), so they are
    for trying calu out and not for a project that relies on its checkers.

    Args:
        texts: The stored instructions by checker name, of every checker.

    Returns:
        One note per checker whose text holds a trigger, in the order of `texts`.
    """
    return [
        Finding(
            f"checker {name}",
            False,
            "its instructions hold the test triggers (`calu:test-deny`, ...), which are for "
            "testing only",
            f'`calu checker edit {name}`: remove the section "{TEST_TRIGGERS_HEADING}"',
        )
        for name, text in texts.items()
        if holds_test_triggers(text)
    ]


async def stored_sandbox(url: str) -> bool | None:
    """Read `claude.sandbox.enabled` from the global settings of the database.

    Side effect: starts the local Docker database if it does not answer
    (`calu.db.connection.open_stored`).

    Args:
        url: The connection string of the user login.

    Returns:
        The stored value; True (the default) if the settings hold none; None if the database
        cannot be reached or read (`database_findings` reports that), or if the stored
        settings do not validate as a `Config`.
    """
    try:
        conn = await connect(url)
    except Exception:
        return None
    try:
        cur = await conn.execute(
            "SELECT value FROM config WHERE scope = 'global' AND scope_id = '' AND key = %s",
            (SETTINGS_KEY,),
        )
        row = await cur.fetchone()
    except Exception:
        return None
    finally:
        await conn.close()
    stored = row[0] if row else {}
    try:
        cfg = Config.model_validate(stored if isinstance(stored, dict) else {})
        return harness_registry.get("claude").settings.sandbox_enabled(cfg)
    except ValueError:
        return None


def sandbox_off_findings(
    enabled: bool | None, protection: preflight.LoginProtection
) -> list[Finding]:
    """Report the sandbox setting and, with it off, the recommendation of requirement 42.

    The same judgement as a session's start-up warning (`calu.preflight.sandbox_off_warnings`),
    with the setting read from the global settings of the database (`--db`); a project's own
    setting is not looked at.

    Args:
        enabled: `claude.sandbox.enabled` (`stored_sandbox`); None if it was not read.
        protection: What keeps Claude's commands from calu's logins, collected before the
            switch to the user (`calu.preflight.login_protection`).

    Returns:
        [] when the setting was not read; one ok finding "sandbox" when it is on, or off with
        the recommendation met; otherwise one note with the recommendation.
    """
    if enabled is None:
        return []
    if enabled:
        return [Finding("sandbox", True, "on (claude.sandbox.enabled in the global settings)")]
    off = Config.model_validate({"claude": {"sandbox": {"enabled": False}}})
    said = preflight.sandbox_off_warnings(off, protection)
    if not said:
        return [
            Finding(
                "sandbox",
                True,
                "off; calu's logins are protected (passwords, or calu runs as root for "
                "another user)",
            )
        ]
    return [
        Finding(
            "sandbox",
            False,
            "off (claude.sandbox.enabled in the global settings)",
            said[0],
        )
    ]


def report(findings: Sequence[Finding]) -> str:
    """Render the whole report.

    Args:
        findings: What was found, in the order to print it.

    Returns:
        The lines, followed by one summary line.
    """
    lines = [finding.line() for finding in findings]
    missing = [finding for finding in findings if not finding.ok and finding.essential]
    notes = [finding for finding in findings if not finding.ok and not finding.essential]
    summary = f"\ncalu {__version__}: "
    if missing:
        summary += "a session cannot run without " + ", ".join(f.name for f in missing)
    elif notes:
        summary += f"ready, with {len(notes)} note(s) above"
    else:
        summary += "everything in place"
    return "\n".join(lines) + "\n" + summary


def permission_mode_findings(
    workspace: Path | None = None, home: Path | None = None, config: Config | None = None
) -> list[Finding]:
    """State the permission mode a session would start in, as information.

    See agent/records/PLAN.md D5 and D241.

    A step needs the checkers **and** the classifier only in Claude Code's permission mode
    "auto"; in every other mode the checkers decide alone. calu starts Claude Code in "auto"
    unless calu's `claude.permission_mode` or `permissions.defaultMode` of Claude Code's
    settings files chooses another mode (`calu.preflight.expected_permission_mode`). Another
    mode is the user's choice, so the finding is never a problem: it is "ok" and says what
    follows. `calu doctor` runs without the database, so without `config` it reports what the
    settings files say, which is what holds while `claude.permission_mode` is unset.

    Args:
        workspace: The project directory, whose `.claude/settings.json` and
            `.claude/settings.local.json` have precedence over the user's file; None reads the
            user's file only.
        home: The home directory; None uses `Path.home()`.
        config: The configuration to judge; None uses the defaults (`claude.permission_mode`
            unset, `claude.require_auto_mode` false).

    Returns:
        One finding named "permission mode", always ok, whose detail is the line of
        `calu.preflight.permission_mode_line`, with a note that it is judged with
        `claude.permission_mode` unset when `config` is None.
    """
    inst = harness_registry.get("claude").installation
    assert inst is not None
    _, line = inst.permission_mode_line(config or Config(), home, workspace)
    return [
        Finding(
            "permission mode",
            True,
            line + ("" if config else " (Judged with claude.permission_mode unset.)"),
        )
    ]


def harness_findings() -> list[Finding]:
    """Say for each harness but Claude Code whether a session on it could work here.

    `calu doctor` runs without the database, so this is judged with the default settings.
    Claude Code has findings of its own (`tool_findings`, `permission_mode_findings`).

    Side effect: starts `agy --version`, and a test process in bubblewrap.

    Returns:
        One finding per harness, never essential: a machine needs the one it uses.
    """
    found: list[Finding] = []
    for name in harness_registry.known():
        if name == "claude":
            continue
        harness = harness_registry.get(name)
        missing = harness.missing(Config())
        found.append(
            Finding(
                f"harness {name}",
                not missing,
                # Without the settings, this can name another model than the one a session gets.
                f"with calu's default settings, not yours: {' '.join(missing)}"
                if missing
                else f"{harness.product_name} is ready",
                essential=False,
            )
        )
    return found


def local_findings(store: CredentialStore, harnesses: bool = True) -> list[Finding]:
    """Collect everything that needs no password.

    Args:
        store: The credential store.
        harnesses: As for `machine_findings`.

    Returns:
        The tool, permission-mode, harness, credential, self-approval, place-file, key,
        key-value, directory and web-interface findings, in that order (`machine_findings`
        around `store_findings`).
    """
    machine = machine_findings(harnesses)
    cut = next(
        (i for i, finding in enumerate(machine) if finding.name == "socket directory"),
        len(machine),
    )
    return [*machine[:cut], *store_findings(store), *machine[cut:]]


def store_findings(store: CredentialStore) -> list[Finding]:
    """Collect what is read from calu's own files: credentials, the place file, the keys.

    As root these are root's files (`/etc/calu`, `/var/lib/calu`), so `calu doctor --user`
    calls this before it switches its file access to the user.

    Args:
        store: The credential store.

    Returns:
        The credential, self-approval, place-file, key and key-value findings, in that
        order.
    """
    return [
        *credential_findings(store),
        *self_approval_findings(store),
        *place_findings(),
        *key_findings(),
        *key_value_findings(),
    ]


def machine_findings(harnesses: bool = True) -> list[Finding]:
    """Collect what is asked of the machine and of Claude Code's own settings.

    After `calu.asuser.enter` these are answered as the user Claude Code runs as: the
    programs are started as that user, and the settings files are that user's.

    Args:
        harnesses: Whether to ask what the coding agents besides Claude Code lack. calu's own
            agent answers that with its model library, whose import takes seconds.

    Returns:
        A note if calu's program files can be changed without root (not after `enter`, where
        `run_as_findings` tells), then the tool, permission-mode, harness, directory and
        web-interface findings, in that order.
    """
    own = asuser.own_files_warning() if asuser.active() is None else ""
    return [
        *([Finding("installation", False, "belongs to your own user", own)] if own else []),
        *tool_findings(),
        *permission_mode_findings(),
        *(harness_findings() if harnesses else []),
        *directory_findings(),
        *extra_findings(),
    ]


def essential_missing(findings: Sequence[Finding]) -> bool:
    """Tell whether something essential is missing.

    Args:
        findings: The findings to judge.

    Returns:
        True if any essential finding failed, which the command turns into exit code 1.
    """
    return any(not finding.ok and finding.essential for finding in findings)


def sandbox_posture(workspace: Path) -> dict[str, Any] | None:
    """Ask the Claude Code CLI what sandbox it would build in `workspace`.

    `claude sandbox status` prints one JSON line and needs neither a session nor a login, so it
    is the authoritative answer to "would the sandbox come up here?" -- it knows which
    dependencies the installed CLI requires and whether a managed settings policy locks the
    posture. It reads the settings files of the current directory, so it is run **in** the
    workspace.

    What it does **not** tell (measured,
    `45923e43:agent/records/notes/spike-results.md`): whether the
    kernel will actually let bubblewrap create the namespaces. Inside a default Docker
    container, where `bwrap --unshare-user` fails, it still reports the sandbox as enabled
    with no reason against it.

    Args:
        workspace: The project directory whose settings should be taken into account.

    Returns:
        The first line of the CLI's output that starts with "{", parsed as a JSON object,
        whatever the CLI's exit code. None if the CLI is missing, if `workspace` is not a
        directory, if the CLI could not be started or
        timed out, if no line starts with "{", or if that line is not a JSON object. Never
        raises.
    """
    path = claude_executable()
    if path is None or not workspace.is_dir():
        return None
    try:
        done = subprocess.run(  # a fixed program, no shell
            [path, "sandbox", "status"],
            capture_output=True,
            text=True,
            timeout=VERSION_TIMEOUT_S,
            cwd=workspace,
            check=False,
            # In the project, which the user controls: never with root's rights or keys.
            **asuser.child(),
        )
    except OSError, subprocess.SubprocessError:
        return None
    for line in done.stdout.splitlines():
        if line.startswith("{"):
            try:
                found = json.loads(line)
            except json.JSONDecodeError:
                return None
            return found if isinstance(found, dict) else None
    return None


def posture_findings(workspace: Path) -> list[Finding]:
    """Report what the CLI's own sandbox posture says and nothing more.

    The posture is about the **project's** settings, not calu's: calu asks for the sandbox with
    its own `--settings` when it starts a session. Measured consequences
    (`45923e43:agent/records/notes/spike-results.md`): the CLI names a missing dependency only when
    the project's settings switch the sandbox on. So silence there means nothing. `calu doctor`'s
    own `bwrap`/`socat` checks are the honest answer to "are the tools here". What the posture
    adds that nothing else sees is a **managed settings policy that locks it**, which would
    override what calu asks for.

    So this reports two things and stays quiet otherwise: a locked policy, and a reason the CLI
    itself gives against building a sandbox.

    Args:
        workspace: The project directory a session would run in.

    Returns:
        A finding per thing worth saying; an empty list when the CLI did not answer or had
        nothing to report.
    """
    posture = sandbox_posture(workspace)
    if posture is None:
        return []
    findings: list[Finding] = []
    if posture.get("policyLocked"):
        findings.append(
            Finding(
                "sandbox policy",
                False,
                "a managed settings policy locks the sandbox posture",
                "calu's own `--settings` may not win against it; check the managed settings "
                "before trusting `claude.sandbox` in calu's configuration.",
            )
        )
    reason = str(posture.get("unavailableReason") or "")
    if reason:
        findings.append(
            Finding(
                "sandbox here",
                False,
                reason.split(" · ")[0],
                "From `claude sandbox status` in the workspace, which knows what the installed "
                "CLI needs.",
            )
        )
    return findings


def codalu_findings(
    workspace: Path, setting: str | None = None, launcher: Launcher = server_launch.confined
) -> list[Finding]:
    """Report the codalu program and what it reads of a project.

    codalu names the units of a file for the honesty review and finds the code that uses a
    changed unit (`calu.codalu`). A session uses it with every `honesty.codalu.mode` but
    "off"; this report is made whatever that setting says.

    Side effects: runs `git ls-files` in the directory. Runs the program once for its
    protocol version. Then starts it as a worker, lets it read the project once and stops
    it. The program runs as `launcher` decides: by default as the session's user, without
    calu's keys, inside bubblewrap if that can start a sandbox.

    Args:
        workspace: The project directory.
        setting: The value of `honesty.codalu.binary`; None for that setting's default.
        launcher: How the program is started; another one for tests.

    Returns:
        One finding. It is not ok when no program is at the place the setting names, when
        the program speaks another protocol version, and when it could not read the
        project. A missing program with `setting` None is reported with the note that it
        was judged with the setting unset. Otherwise its detail has the time of the first
        read, the number of files read and of units found, the coverage gaps by cause (the
        three most frequent), which of the project's languages (`CHECKED_LANGUAGES`) the
        program reads, and for which of them there is no type checker for codalu
        to ask (`calu.codalu.oracle`).
    """
    given = setting is not None
    if setting is None:
        setting = Config().honesty.codalu.binary
    binary = codalu_binary.locate(setting)
    if binary is None:
        where = setting or str(codalu_binary.SHIPPED)
        # `calu doctor DIRECTORY` reads no stored setting, so say which place was judged.
        unset = "" if given else " (judged with honesty.codalu.binary unset)"
        return [
            Finding(
                "codalu",
                False,
                f"no program at `{where}`{unset}",
                "Without it an honesty review judges every changed file whole "
                "(honesty.codalu.mode `off` says the same without this finding). `install.sh` "
                "builds it into calu's package, and `calu upgrade` runs that script again; "
                "its output says why a build failed. In a checkout of calu's "
                "repository: `cargo build --locked --release` in `lib/codalu`, then set "
                "honesty.codalu.binary to `lib/codalu/target/release/codalu`.",
            )
        ]
    problem = codalu_binary.unusable(binary, workspace, launcher)
    if problem:
        return [Finding("codalu", False, problem, "Install the codalu that belongs to this calu.")]
    files = checkout_files(workspace)
    if files.problem:
        return [Finding("codalu", False, f"`{binary}` is usable. {files.problem}")]
    scope = scope_of(files.names, lambda name: False)
    suffixes = {
        suffix: kind.language
        for kind in KNOWN
        if kind.language in CHECKED_LANGUAGES
        for suffix in kind.suffixes
    }
    first: dict[str, str] = {}
    for name in scope.analysis:
        language = suffixes.get(os.path.splitext(name)[1])
        if language is not None:
            first.setdefault(language, name)
    try:
        worker = Worker(launcher((str(binary), "serve"), workspace), CODALU_REQUEST_TIMEOUT_S)
    except CodaluError as exc:
        return [Finding("codalu", False, str(exc))]
    read, unread = [], []
    try:
        started = time.monotonic()
        opened = worker.call("open", scope.open_params(workspace))
        seconds = time.monotonic() - started
        for language, name in sorted(first.items()):
            try:
                worker.call("outline", {"view": opened["view"], "path": name})
                read.append(CHECKED_LANGUAGES[language])
            except CodaluRefused:
                unread.append(CHECKED_LANGUAGES[language])
    except CodaluError as exc:
        return [Finding("codalu", False, f"`{binary}` could not read the project: {exc}")]
    finally:
        worker.close()
    causes = Counter(str(gap.get("cause") or "read error") for gap in opened["coverage_gaps"])
    gaps = "no coverage gap"
    if causes:
        shown = "; ".join(f"{count} x {cause}" for cause, count in causes.most_common(3))
        gaps = f"{sum(causes.values())} coverage gap(s) ({shown})"
    detail = (
        f"`{binary}` read {opened['files']} of {len(scope.analysis)} file(s) in "
        f"{seconds:.1f} s: {opened['units']} units, {gaps}"
    )
    if read:
        detail += f". It reads {', '.join(read)}"
    if unread:
        detail += f". It does not read {', '.join(unread)}: calu's word search covers those"
    asked = oracles(CodaluConfig(), workspace, workspace, scope.source_roots) or {}
    alone = [
        CHECKED_LANGUAGES[language]
        for language in ("python", "typescript", "rust", "cpp")
        if language in first and language not in asked
    ]
    if alone:
        detail += (
            f". There is no type checker for {', '.join(alone)}, so a model reads more of the "
            "places codalu cannot decide. `calu upgrade` installs those for TypeScript and Rust. "
            "For C, C++ and CUDA install `clangd` with the system's package manager"
        )
    return [Finding("codalu", True, detail)]


def workspace_findings(workspace: Path) -> list[Finding]:
    """Check one project directory.

    Args:
        workspace: The directory a session would run in.

    Returns:
        Findings for the directory itself and for whether it is a git repository. The
        changeset checker and the commit links need git. The rest covers the sandbox the CLI
        would build here (`posture_findings`), the sandbox entries of the settings files that
        would keep a session from starting (`settings_file_findings`), the codalu program
        (`codalu_findings`), and the permission mode when a settings file of the project
        sets it, with that file taken into account.
    """
    inst = harness_registry.get("claude").installation
    assert inst is not None
    mode: list[Finding] = []
    if workspace.is_dir() and inst.expected_permission_mode(Config(), workspace=workspace)[
        1
    ].startswith("permissions.defaultMode in .claude/"):
        mode = [
            Finding(f.name + " in this workspace", f.ok, f.detail, f.advice)
            for f in permission_mode_findings(workspace)
        ]
    return [
        Finding(
            "workspace",
            workspace.is_dir(),
            str(workspace) if workspace.is_dir() else f"{workspace} is not a directory",
            "`calu run <directory>` takes it as an argument.",
            essential=True,
        ),
        Finding(
            "git repository",
            (workspace / ".git").exists(),
            "yes" if (workspace / ".git").exists() else "no .git in the workspace",
            "The changeset checker reviews commits, and the write sets name a commit; without "
            "git both simply do less.",
        ),
        *posture_findings(workspace),
        *settings_file_findings(workspace),
        *(codalu_findings(workspace) if workspace.is_dir() else []),
        *mode,
    ]


def settings_file_findings(workspace: Path, home: Path | None = None) -> list[Finding]:
    """Report sandbox entries of Claude Code's settings files that calu would not start with.

    Judged against calu's default sandbox configuration, because `calu doctor` runs without
    the database: an entry that the project's own calu configuration also holds is reported
    here although a session would accept it.

    Args:
        workspace: The project directory a session would run in.
        home: The home directory; None uses `Path.home()`.

    Returns:
        One finding per settings file with such entries
        (`calu.harness.adapters.claude.preflight.settings_file_sandbox_findings`), else [].
    """
    inst = harness_registry.get("claude").installation
    assert inst is not None
    return [
        Finding(
            "sandbox settings",
            False,
            f"{label} holds sandbox entries beyond calu's default configuration "
            f"({'; '.join(beyond)})",
            "A session does not start while a settings file goes beyond calu's own sandbox "
            f"configuration (claude.sandbox.fail_if_unavailable). {preflight.SANDBOX_ENTRY_REMEDY}",
        )
        for label, beyond in inst.settings_sandbox_findings(Config(), home, workspace)
    ]


KEY_PROBES: dict[str, tuple[str, str, Callable[[str], dict[str, str]]]] = {
    "anthropic": (
        "ANTHROPIC_API_KEY",
        "https://api.anthropic.com/v1/models",
        lambda key: {"x-api-key": key, "anthropic-version": "2023-06-01"},
    ),
    "fireworks": (
        "FIREWORKS_API_KEY",
        "https://api.fireworks.ai/inference/v1/models",
        lambda key: {"Authorization": f"Bearer {key}"},
    ),
    "mistral": (
        "MISTRAL_API_KEY",
        "{mistral}/v1/models",
        lambda key: {"Authorization": f"Bearer {key}"},
    ),
    "openai": (
        "OPENAI_API_KEY",
        "https://api.openai.com/v1/models",
        lambda key: {"Authorization": f"Bearer {key}"},
    ),
    "subq": (
        "SUBQ_API_KEY",
        "{subq}/models",
        lambda key: {"Authorization": f"Bearer {key}"},
    ),
}
"""Provider -> (key variable, a model-list URL, the headers that carry the key).

A model list is the cheapest call that proves a key: it generates nothing and costs nothing,
and a rejected key answers it with the provider's own reason ("Your API key expired on ...").
Each key is sent only to the provider it belongs to. `{mistral}` stands for the server that
MISTRAL_BASE_URL names, by default Mistral's EU endpoint, and `{subq}` stands for the server
that SUBQ_BASE_URL names, by default https://api.subq.ai/v1 (`key_validity_findings`)."""


def key_source_findings(
    database: DatabaseKeys,
    environ: Mapping[str, str] | None = None,
    env_file: Path | None = None,
) -> list[Finding]:
    """Say for each checker key where it comes from: environment, env file or database.

    Args:
        database: What the database gave (`calu.keys.fetch`): the decrypted keys and the
            rows that could not be used.
        environ: The environment after the env file was loaded into it; None uses
            `os.environ`.
        env_file: The env file; None uses `calu.config.user_env_file()`. It is read.

    Returns:
        One finding per key that a source holds (ok), naming the sources that hold it too
        and are not used; one finding per problem of the database's keys (not ok), and one
        when no source holds any key.
    """
    path = env_file or user_env_file()
    file_values = dotenv_values(path) if path.is_file() else {}
    sources = key_sources(os.environ if environ is None else environ, file_values, database.values)
    found = [
        Finding(
            f"{source.name} source",
            True,
            source.source
            + (f" (also in: {', '.join(source.unused)}, not used)" if source.unused else ""),
        )
        for source in sources
    ]
    found += [
        Finding(
            "database keys",
            False,
            note,
            "`calu keys list` shows the database's keys; `calu keys set NAME` stores one again.",
        )
        for note in database.notes(path)
    ]
    if not sources:
        found.append(
            Finding(
                "key sources",
                False,
                "no checker key in the environment, the env file or the database",
                f"Put one into {path}, or store one with `calu keys set ANTHROPIC_API_KEY`.",
            )
        )
    return found


def key_validity_findings(
    environ: Mapping[str, str] | None = None, client: Any = None
) -> list[Finding]:
    """Ask the providers of `KEY_PROBES` whether calu's keys for them are accepted.

    See agent/records/PLAN.md D131.

    `key_findings` only sees that a key is **set**. A key that is set and expired passes it.
    Every check on that provider then fails and escalates the step. That is how an expired
    Mistral key went unnoticed on the development machine. This makes one request per key of
    `KEY_PROBES` that is set, to the provider it belongs to. Mistral's key goes to the server that
    MISTRAL_BASE_URL in `environ` names, by default https://api.eu.mistral.ai, and SubQ's key
    goes to SUBQ_BASE_URL, by default https://api.subq.ai/v1.

    Args:
        environ: The environment to read the keys from; None uses `os.environ`, into which the
            CLI has loaded calu's env file.
        client: An `httpx.Client` to send the requests with; None makes one with a 10 s
            timeout. Tests pass one with a mock transport.

    Returns:
        One finding per key of `KEY_PROBES` that is set: accepted, rejected with the provider's
        reason, or not checked. A key is not checked when the provider cannot be reached, limits
        the rate (429) or has an error of its own (5xx); that is not called a bad key. Providers
        whose key is not set are left out; `key_findings` reports those. A key that is set
        for a provider of `PROVIDER_KEYS_BY_PREFIX` without a probe (Google, Groq) gets a
        finding that says it was not checked.
    """
    import httpx

    values = os.environ if environ is None else environ
    own = client is None
    http = client or httpx.Client(timeout=10.0)
    mistral = (values.get("MISTRAL_BASE_URL") or "https://api.eu.mistral.ai").rstrip("/")
    subq = (values.get("SUBQ_BASE_URL") or "https://api.subq.ai/v1").rstrip("/")
    found: list[Finding] = []
    try:
        for provider, (variable, url, headers) in KEY_PROBES.items():
            key = (values.get(variable) or "").strip()
            if not key:
                continue
            name = f"{provider} key"
            try:
                answer = http.get(url.format(mistral=mistral, subq=subq), headers=headers(key))
            except httpx.HTTPError as exc:
                found.append(
                    Finding(
                        name,
                        True,
                        f"not checked: {type(exc).__name__} reaching the provider",
                        "The network decides this one, not the key.",
                    )
                )
                continue
            if answer.status_code == 200:
                found.append(Finding(name, True, f"{variable} is accepted"))
                continue
            if answer.status_code == 429 or answer.status_code >= 500:
                found.append(
                    Finding(
                        name,
                        True,
                        f"not checked: the provider answered {answer.status_code}",
                        "This says nothing about the key. Try again later.",
                    )
                )
                continue
            found.append(
                Finding(
                    name,
                    False,
                    f"{variable} is refused ({answer.status_code}): {_reason(answer)}",
                    f"Every check on {provider} fails and escalates until it is replaced. "
                    f"Renew it in {user_env_file()}, or move the checkers to another provider "
                    "with `calu config models auto`.",
                )
            )
    finally:
        if own:
            http.close()
    probed = {variable for variable, _url, _headers in KEY_PROBES.values()}
    for provider, names in PROVIDER_KEYS_BY_PREFIX.items():
        given = next((name for name in names if (values.get(name) or "").strip()), None)
        if given is not None and given not in probed:
            found.append(
                Finding(
                    f"{provider} key",
                    True,
                    f"not checked: calu has no check for {given}",
                )
            )
    return found


def aws_findings(session_factory: Callable[[], Any] | None = None) -> list[Finding]:
    """Ask AWS STS whether the credentials boto3 finds are accepted (agent/records/PLAN.md D132).

    The Bedrock counterpart of `key_validity_findings`: Bedrock is first in the order calu
    chooses models by (D129), and its credentials are not one key that can be shown to a model
    list. `GetCallerIdentity` needs no permission at all, creates nothing and costs nothing.

    Args:
        session_factory: Builds a `boto3.session.Session`; None uses boto3. Tests pass a
            stand-in.

    Returns:
        One finding when boto3 finds credentials: accepted (with the account's last four
        digits), refused with AWS's reason, or not checked because AWS could not be reached,
        which is not called a refusal. [] when boto3 is missing or finds none -- not
        every installation uses AWS, and `calu run` warns when a Bedrock model is configured
        without them.
    """
    try:
        from botocore.exceptions import ConnectionError as NoConnection
        from botocore.exceptions import HTTPClientError

        if session_factory is None:
            from boto3.session import Session

            session_factory = Session
        session = session_factory()
        if session.get_credentials() is None:
            return []
    except Exception:  # boto3 missing, or a profile file it cannot read
        return []
    try:
        account = str(session.client("sts").get_caller_identity().get("Account", ""))
    except (NoConnection, HTTPClientError) as exc:
        return [
            Finding(
                "aws credentials",
                True,
                f"not checked: {type(exc).__name__} reaching AWS",
                "The network decides this one, not the credentials.",
            )
        ]
    except Exception as exc:
        return [
            Finding(
                "aws credentials",
                False,
                f"found, but STS refuses them: {' '.join(str(exc).split())[:200]}",
                "Checkers on Bedrock fail and escalate every step until they work. Renew them "
                "(e.g. `aws sso login`), or move the checkers with `calu config models auto`.",
            )
        ]
    return [Finding("aws credentials", True, f"accepted by STS (account ...{account[-4:]})")]


def _reason(answer: Any) -> str:
    """Pull the provider's own explanation out of a refusal.

    Args:
        answer: The HTTP response.

    Returns:
        At most 200 characters. For a JSON body: `error.message`, else the first text field
        of `detail`, `message` and `error`, else the whole body as text. For a body that is
        not JSON: the body's text, or the status text if the body is empty.
    """
    try:
        body = answer.json()
    except ValueError:
        return (answer.text or answer.reason_phrase or "").strip()[:200]
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])[:200]
        for field in ("detail", "message", "error"):
            if isinstance(body.get(field), str):
                return str(body[field])[:200]
    return str(body)[:200]
