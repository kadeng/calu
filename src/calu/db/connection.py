"""Database connections and schema migrations (45923e43:agent/records/PLAN.md §7, D13).

`Db` wraps one connection so that several tasks of a session can use it one after another.
Given a `ConnectionSource`, it also replaces a connection that was lost (a restarted server, a
dropped socket): statements then wait until the database answers again instead of failing.

    statement ──► lock ──► connection alive? ──yes──► run it (shielded, bounded by `timeout`)
                               │ no
                               └► reconnect with backoff, run the `on_connect` hooks, then run it

A failed reconnect is one of two kinds. The server did not answer, or answered that it cannot
take connections right now: waiting may help, so the wrapper tries again without a limit. The
server answered and refused this login (the password no longer matches, the role may not log
in, the database does not exist): waiting does not help, so after `REFUSED_ATTEMPTS` such
answers in a row the wrapper gives up with `LoginRefused` (see `ConnectionSource.open`).

Migrations are the files `calu/db/migrations/NNNN_name.sql`, applied in the order of their
number. Each runs in its own transaction and is recorded in `schema_migrations`. A
transaction-level advisory lock keeps two processes from migrating at the same time.
"""

import ctypes
import functools
import logging
import os
import re
import select
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from importlib import resources
from pathlib import Path
from typing import Any

import anyio
import anyio.to_thread
import psycopg
from psycopg import pq
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from calu import asuser
from calu.db.target import RdsIamAuth, Target, TargetError

log = logging.getLogger(__name__)

MIGRATION_LOCK = 0x6361_6C75  # "calu"
"""Key of the advisory lock held while migrating."""

_MIGRATION_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


@dataclass(frozen=True)
class Migration:
    """One migration file."""

    version: int
    name: str
    sql: str


def migrations() -> list[Migration]:
    """Return the migrations shipped with calu, sorted by version.

    Returns:
        The migrations; file names that do not match `NNNN_name.sql` are ignored.

    Raises:
        ValueError: If two files have the same version number.
    """
    found: dict[int, Migration] = {}
    for entry in resources.files("calu.db").joinpath("migrations").iterdir():
        match = _MIGRATION_NAME.match(entry.name)
        if not match:
            continue
        version = int(match.group(1))
        if version in found:
            raise ValueError(f"duplicate migration version {version}: {entry.name}")
        found[version] = Migration(version, entry.name, entry.read_text(encoding="utf-8"))
    return [found[v] for v in sorted(found)]


LIVENESS: dict[str, Any] = {
    "connect_timeout": 30,
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
    "tcp_user_timeout": 60000,
}
"""libpq parameters that make a dead peer noticed within about a minute.

Without them an idle connection whose peer vanished without a TCP reset (NAT or firewall
timeout, suspended machine, cut VPN) reports nothing for about two hours, and a connection
attempt to an unreachable host can block for minutes. `connect_timeout` is in seconds and
covers the whole login, the client's SCRAM computation included. That computation takes
about 0.5 s on a CPU without SHA instructions. With 3,000,000 iterations a limit of 10 s was
too short (D279). A parameter that the
connection string sets itself wins over the value here. `tcp_user_timeout` is in milliseconds."""

RECONNECT_FIRST_S = 0.5
"""Pause after the first failed attempt to reopen a lost connection; doubled per attempt."""

RECONNECT_MAX_S = 30.0
"""Upper bound of the pause between two attempts to reopen a lost connection."""


REFUSED_ATTEMPTS = 3
"""Reconnect attempts in a row that the server may refuse before `Db` and `Notifier` give up.
More than one, because a server that is being reconfigured can refuse a login for a moment."""

REFUSAL_PROBE_S = 5.0
"""Upper bound for asking the server why it refused a login (`ConnectionSource.refusal`)."""

LAST_ATTEMPT_S = 2.0
"""How long one reconnect attempt may still take once `Db.limit_reconnect` has run out."""

REFUSED_CLASSES = ("28", "3D")
"""SQLSTATE classes of a refused login that waiting does not change: 28 "invalid authorization
specification" (wrong password, role missing or without LOGIN, no pg_hba.conf entry) and 3D
"invalid catalog name" (the database does not exist)."""

REFUSED_STATES = ("42501",)
"""Further SQLSTATEs of that kind: 42501 "insufficient privilege" (CONNECT was revoked)."""

_ERROR_CODE = re.compile(rb'\tErrorResponse\t.*? C "([0-9A-Z]{5})"')
"""The SQLSTATE field of a server error in libpq's protocol trace."""


class LoginRefused(psycopg.OperationalError):
    """The server answered a login and refused it for a reason that waiting does not change.

    Raised by `ConnectionSource.open`. `Db` and `Notifier` stop reconnecting after
    `REFUSED_ATTEMPTS` of these in a row; every other connection error is retried.
    """

    def __init__(self, message: str, code: str) -> None:
        """Create the error.

        Args:
            message: The server's message, as libpq reports it.
            code: The SQLSTATE the server answered with, e.g. "28P01".
        """
        super().__init__(message)
        self.code = code
        """The SQLSTATE the server answered the login with."""


def refuses_for_good(code: str | None) -> bool:
    """Tell whether a login refused with this SQLSTATE stays refused however long one waits.

    Args:
        code: The SQLSTATE of the server's answer, or None if the server gave none.

    Returns:
        True for the classes in `REFUSED_CLASSES` and the states in `REFUSED_STATES`. False
        for None and for everything else, among them 57P03 (the server is starting up or
        shutting down) and 53300 (too many connections), which pass.
    """
    return code is not None and (code[:2] in REFUSED_CLASSES or code in REFUSED_STATES)


SYS_MEMFD_CREATE = {"x86_64": 319, "aarch64": 279}
"""Number of the `memfd_create` system call per machine type, for a Python whose `os` module
lacks the function (the standalone build of Python 3.14.0 that uv installs does)."""

MFD_CLOEXEC = 1
"""Flag of `memfd_create`: a program started by this process does not inherit the file."""


def _memory_file(name: str) -> int:
    """Create an anonymous file in memory that no other process can open by a name.

    Args:
        name: A label for the file, shown in `/proc/<pid>/fd`; it names nothing on disk.

    Returns:
        The file descriptor; the caller closes it.

    Raises:
        OSError: If neither Python nor the kernel offers such a file here.
    """
    create = getattr(os, "memfd_create", None)
    if create is not None:
        return create(name)
    number = SYS_MEMFD_CREATE.get(os.uname().machine)
    if number is None:
        raise OSError(f"no memfd_create on {os.uname().machine}")
    libc = ctypes.CDLL(None, use_errno=True)
    descriptor = libc.syscall(number, name.encode(), MFD_CLOEXEC)
    if descriptor < 0:
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
    return descriptor


def _login_answer(conninfo: str, timeout: float) -> str | None:
    """Try one login and return the SQLSTATE of the server's refusal; blocks the thread.

    psycopg reports a failed login as text only, in the language of the server, so the code is
    read from libpq's protocol trace of one more attempt. The trace is written to an anonymous
    memory file that no other process can open, and is discarded.

    Args:
        conninfo: The libpq connection string.
        timeout: Upper bound in seconds for the attempt.

    Returns:
        The SQLSTATE of the error the server answered with, or None if the login worked, the
        server did not answer in time, it could not be reached at all, or this machine
        offers no memory file for the trace.
    """
    try:
        trace = _memory_file("calu-login-trace")
    except OSError:
        return None
    conn = None
    try:
        conn = pq.PGconn.connect_start(conninfo.encode())
        conn.trace(trace)
        deadline = time.monotonic() + timeout
        status = pq.PollingStatus.WRITING
        while status in (pq.PollingStatus.READING, pq.PollingStatus.WRITING):
            left = deadline - time.monotonic()
            if left <= 0 or conn.status == pq.ConnStatus.BAD:
                break
            reading = status == pq.PollingStatus.READING
            select.select(
                [conn.socket] if reading else [], [] if reading else [conn.socket], [], left
            )
            status = conn.connect_poll()
        conn.untrace()
        os.lseek(trace, 0, os.SEEK_SET)
        found = _ERROR_CODE.search(os.read(trace, 1 << 20))
        return found.group(1).decode() if found else None
    except psycopg.Error, OSError, ValueError:
        return None
    finally:
        if conn is not None:
            conn.finish()
        os.close(trace)


@functools.cache
def _authority_in_memory(path: str) -> str:
    """Copy root's certificate authority file into memory, where libpq can read it.

    Side effects: reads the file with root's file access (`asuser.as_root`) and keeps the
    copy open until the process ends. A path is read once.

    Args:
        path: The file, from a login in root's credential store.

    Returns:
        The path of the copy, valid in this process only.

    Raises:
        OSError: If the file cannot be read or this machine offers no memory file.
    """
    content = asuser.as_root(Path(path).read_bytes)
    descriptor = _memory_file("calu-db-ca")
    with os.fdopen(os.dup(descriptor), "wb") as file:
        file.write(content)
    return f"/proc/self/fd/{descriptor}"


def _parameters(conninfo: str) -> dict[str, Any]:
    """Return what libpq is given for a login: the string's own parameters over `LIVENESS`.

    After `asuser.enter` this process is root with the user's file access, and `HOME` is still
    root's. libpq would look there for a client certificate and give up, because it may not
    look. calu's logins use none, so none is sent then. The file with the server's certificate
    authority is in root's directory too and is passed on as a copy.

    Args:
        conninfo: A libpq connection string or URL.

    Returns:
        The parameters.

    Raises:
        psycopg.ProgrammingError: If the string cannot be parsed.
        psycopg.OperationalError: If the authority file cannot be read.
    """
    params: dict[str, Any] = {**LIVENESS, **conninfo_to_dict(conninfo)}
    if asuser.active() is not None:
        params["sslcertmode"] = "disable"
        authority = params.get("sslrootcert")
        if authority and authority != "system":
            try:
                params["sslrootcert"] = _authority_in_memory(authority)
            except OSError as exc:
                raise psycopg.OperationalError(
                    f"cannot read the CA file {authority}: {exc}"
                ) from exc
    return params


async def connect(url: str | bytes | bytearray) -> psycopg.AsyncConnection:
    """Open an async connection in autocommit mode, with the parameters of `_parameters`.

    The login runs in a worker thread. libpq computes the answer to the server's password
    challenge in one go, about a second with calu's number of rounds
    (`agent/records/PLAN.md` D279). On the event loop it stopped every session of `calu serve`.

    Args:
        url: A libpq connection string or URL, e.g. "postgresql://user:pw@host:5432/calu".

    Returns:
        The open connection; the caller closes it.

    Raises:
        psycopg.OperationalError: If the string cannot be parsed, its CA file cannot be read,
            the server cannot be reached within the connect timeout, or it rejects the login.
    """
    conninfo = url if isinstance(url, str) else bytes(url).decode()
    try:
        params = _parameters(conninfo)
    except psycopg.ProgrammingError as exc:
        raise psycopg.OperationalError(f"invalid connection string: {exc}") from exc
    opened = psycopg.AsyncConnection[Any](
        await anyio.to_thread.run_sync(partial(_log_in, params), abandon_on_cancel=True)
    )
    await opened.set_autocommit(True)
    return opened


def _log_in(params: dict[str, Any]) -> pq.abc.PGconn:
    """Connect to the server and log in, blocking (see `connect`).

    Args:
        params: The connection parameters.

    Returns:
        libpq's connection, taken out of psycopg's object for blocking use. It closes itself when
        nobody holds it any more, e.g. when the caller was cancelled meanwhile.

    Raises:
        psycopg.OperationalError: As `connect`.
    """
    connection = psycopg.Connection.connect(autocommit=True, **params)
    raw = connection.pgconn
    del connection.pgconn  # else psycopg warns that the connection was not closed
    return raw


class ConnectionSource:
    """Keeps a database login inside the calu process, so a lost connection can be reopened.

    This object is the one place where a session keeps what it needs to log in again (REQUIREMENTS
    16; this replaces agent/records/PLAN.md D19): the login lives in this process's memory only. It
    is never written to the environment, to a command line or to a file. So the Claude Code
    process that calu starts does not inherit it, and `repr` does not show it.
    """

    def __init__(self, target: Target | str | bytes | bytearray) -> None:
        """Keep the login.

        Args:
            target: The login (`calu.db.target.Target`), or the secret of a credential store
                entry in either of its forms. A `bytearray` is copied, so the caller may wipe
                its own buffer afterwards.

        Raises:
            TargetError: If a secret is given that cannot be read.
        """
        self._target = target if isinstance(target, Target) else Target.parse(target)

    @property
    def target(self) -> Target:
        """The login this source opens connections with.

        Returns:
            The target. It holds the password of a password login.
        """
        return self._target

    async def open(self) -> psycopg.AsyncConnection:
        """Open a new connection (see `connect`), and say when a failure cannot heal.

        The connection string is built once per attempt (`Target.conninfo_now`): a login with
        IAM authentication gets a fresh token each time.

        Side effects: after a failed attempt, one more login attempt that only reads the
        server's answer (`refusal`), with the same connection string. A string that cannot be
        parsed gets no such attempt.

        Returns:
            The open connection in autocommit mode; the caller closes it.

        Raises:
            LoginRefused: If the server answered and refused the login for a reason that
                waiting does not change (`refuses_for_good`). Never for a refused IAM token.
            psycopg.OperationalError: If the server cannot be reached, refuses for a reason
                that may pass (a refused IAM token among them), or no IAM token could be
                obtained (the server was not asked then), or the connection string cannot be
                parsed (the server was not asked then either). `LoginRefused` is a subclass,
                so a caller that does not care about the difference catches this one.
        """
        conninfo = await self._target.conninfo_now()
        try:
            return await connect(conninfo)
        except psycopg.OperationalError as exc:
            code = await self.refusal(conninfo)
            if refuses_for_good(code):
                assert code is not None
                if isinstance(self._target.auth, RdsIamAuth) and code.startswith("28"):
                    # A refused token is not final: the AWS sign-in of the profile may have
                    # expired, and the next attempt signs a new token. Giving up after three
                    # attempts would end a session that a renewed sign-in keeps alive.
                    raise psycopg.OperationalError(
                        f"{' '.join(str(exc).split())} (the server refused the IAM token of "
                        f"the AWS profile {self._target.auth.profile!r}: its sign-in may have "
                        "expired, or the policy does not allow rds-db:connect for "
                        f"{self._target.user})"
                    ) from exc
                raise LoginRefused(" ".join(str(exc).split()), code) from exc
            raise

    async def refusal(self, conninfo: str | None = None) -> str | None:
        """Ask the server how it answers a login of this source.

        Side effects: one login attempt, in a worker thread, bounded by `REFUSAL_PROBE_S`.

        Args:
            conninfo: The connection string of the attempt that failed; None builds a new one
                (for IAM authentication that asks for another token).

        Returns:
            The SQLSTATE of the server's refusal, or None if the login worked, the server
            did not answer, or no connection string could be built.
        """
        try:
            if conninfo is None:
                conninfo = await self._target.conninfo_now()
            params = _parameters(conninfo)
        except psycopg.ProgrammingError, psycopg.OperationalError:
            return None
        return await anyio.to_thread.run_sync(
            _login_answer, make_conninfo("", **params), REFUSAL_PROBE_S, abandon_on_cancel=True
        )

    def __repr__(self) -> str:
        """Return a representation that does not contain the connection string.

        Returns:
            A fixed text.
        """
        return "ConnectionSource(<hidden>)"


async def open_stored(
    secret: Target | str | bytes | bytearray, start_local: bool = True
) -> psycopg.AsyncConnection:
    """Open a connection with a login as the credential store holds it.

    For calu's commands (`calu setup`, the admin and herd commands, `calu web`): the secret
    may be in either stored form, the local Docker database is started if it does not
    answer, and a login with IAM authentication gets a token.

    Side effects: for the variant `docker` with a port that does not answer, starts the
    container in a worker thread (`calu.db.local.ensure_running`), which takes seconds.

    Args:
        secret: The login, or the secret of a credential store entry.
        start_local: False leaves a stopped local database stopped.

    Returns:
        The open connection in autocommit mode; the caller closes it.

    Raises:
        psycopg.OperationalError: If the server cannot be reached or refuses the login
            (`ConnectionSource.open`), if the local database cannot be started (the message
            holds what docker said), or if the secret holds no database login this version
            can read. One exception type, because the callers report a database that cannot
            be opened and do not care which of these it was.
    """
    try:
        source = ConnectionSource(secret)
    except TargetError as exc:
        raise psycopg.OperationalError(str(exc)) from exc
    block = source.target.docker
    if start_local and block is not None:
        from calu.db import local

        try:
            await anyio.to_thread.run_sync(local.ensure_running, block)
        except local.DockerError as exc:
            raise psycopg.OperationalError(f"the local database is not running: {exc}") from exc
    return await source.open()


def alive(conn: psycopg.AsyncConnection) -> bool:
    """Tell whether an idle connection is still usable, without sending anything.

    A server that shuts down or drops the connection closes the socket, which makes it readable.
    Reading what is pending then shows the broken state before a statement is sent, so the
    caller can reconnect first and no statement is lost to a connection that was already dead.
    The connection must be idle (no statement in flight).

    Args:
        conn: The connection.

    Returns:
        False if the connection is closed, broken, or its peer has closed it; True otherwise,
        including when the socket cannot be examined (the next statement then decides).
    """
    if conn.closed:
        return False
    try:
        pgconn = conn.pgconn
        poller = select.poll()
        poller.register(pgconn.socket, select.POLLIN)
        # A server that shuts down sends a last message and then closes: the first read takes
        # the message, the next one meets the end of the stream, which is what marks the
        # connection as bad. The bound only guards against a peer that keeps sending.
        for _ in range(16):
            if not poller.poll(0):
                break
            pgconn.consume_input()
        return pgconn.status == pq.ConnStatus.OK
    except psycopg.Error:
        return False
    except OSError, ValueError:
        return True


async def applied_versions(conn: psycopg.AsyncConnection) -> set[int]:
    """Return the versions recorded in `schema_migrations`.

    Args:
        conn: An open connection.

    Returns:
        The applied versions; empty if the table does not exist yet.

    Raises:
        psycopg.Error: On database errors.
    """
    cur = await conn.execute("SELECT to_regclass('schema_migrations') IS NOT NULL")
    row = await cur.fetchone()
    if not row or not row[0]:
        return set()
    cur = await conn.execute("SELECT version FROM schema_migrations")
    return {r[0] for r in await cur.fetchall()}


class EarlierSchema(Exception):
    """The database was migrated by a calu whose migrations were replaced (PLAN.md D266).

    Its `schema_migrations` rows name files that calu no longer ships, so the shipped
    migrations cannot be applied on top of it. The message says what to do.
    """


EARLIER_SCHEMA = (
    "this database was set up by an earlier calu, whose migrations were replaced by one "
    "baseline (agent/records/PLAN.md D266), so it cannot be migrated. `calu db reset` "
    "recreates it empty: it deletes every session, setting and checker instruction in it"
)
"""The message of `EarlierSchema`."""


class NewerSchema(ValueError):
    """The database was migrated by a newer calu, which ships migrations this one lacks.

    The message says what to do. It is a `ValueError`, so that the `calu` command reports it
    as one line.
    """


NEWER_SCHEMA = (
    "this database was migrated by a newer calu than this one, so this calu cannot migrate "
    "it. `calu upgrade` installs the newer calu; the data in the database is not affected"
)
"""The message of `NewerSchema`."""


OLDEST_USABLE_SCHEMA = 23
"""The last migration without which this calu does not work: 0023 renamed a column that most
queries name. Raise it with a migration that changes what the code already uses, and not with one
that only adds something: a server would refuse to start for no reason."""

HOW_TO_MIGRATE = (
    "End the running sessions and servers, run `calu db migrate` (`sudo calu db migrate` if calu "
    "was set up as root), and try again. The migration keeps the data"
)
"""What to do about a database that is too old."""


class OlderSchema(ValueError):
    """The database cannot be used by this calu as it is; the message says what to do.

    It is a `ValueError`, so that the `calu` command reports it as one line.
    """


async def require_usable_schema(conn: psycopg.AsyncConnection) -> None:
    """Refuse a database that this calu cannot work with yet.

    Args:
        conn: An open connection, with the user login or the owner's.

    Raises:
        OlderSchema: If migration `OLDEST_USABLE_SCHEMA` is not applied. Also if the login is
            not allowed to read the list of applied migrations, because migration 0019, which
            allows it, is then missing too. For a database of the replaced migrations
            (`earlier_migrations`) the message is `EARLIER_SCHEMA`.
        psycopg.Error: On other database errors.
    """
    too_old = f"this database is older than this calu. {HOW_TO_MIGRATE}"
    try:
        if await earlier_migrations(conn):
            raise OlderSchema(EARLIER_SCHEMA)
        applied = await applied_versions(conn)
    except psycopg.errors.InsufficientPrivilege as exc:
        raise OlderSchema(too_old) from exc
    if OLDEST_USABLE_SCHEMA not in applied:
        raise OlderSchema(too_old)


def older_schema_hint(error: BaseException) -> str:
    """Say what to do about a database error that an older schema can cause.

    Args:
        error: The error of a query.

    Returns:
        For a query that named a table, a column or a function the database does not have: the
        first line of the database's own message, and that an old schema is the usual cause.
        Another cause is possible, so the message stays readable. "" for every other error.
    """
    missing = (
        psycopg.errors.UndefinedTable,
        psycopg.errors.UndefinedColumn,
        psycopg.errors.UndefinedFunction,
    )
    if not isinstance(error, missing):
        return ""
    said = (str(error).strip().splitlines() or ["no detail"])[0]
    return (
        f"the database lacks something this calu uses ({said}). Usually the database is older "
        f"than calu. {HOW_TO_MIGRATE}"
    )


IN_USE_S = 60
"""A session or a server that gave a sign of life in the last so many seconds counts as running
(as `calu.herd.STALE_AFTER_S`)."""


class DatabaseInUse(ValueError):
    """Sessions or servers run on a database whose migration would break them.

    It is a `ValueError`, so that the `calu` command reports it as one line.
    """


async def _refuse_while_in_use(conn: psycopg.AsyncConnection) -> None:
    """Refuse to change the schema under running sessions and servers.

    Args:
        conn: An open connection of the owner to a database that has the tables `sessions` and
            `servers`.

    Raises:
        DatabaseInUse: If a session or a server gave a sign of life within `IN_USE_S`.
        psycopg.Error: On database errors.
    """
    cur = await conn.execute(
        "SELECT (SELECT count(*) FROM sessions WHERE ended_at IS NULL"
        "         AND last_seen > now() - make_interval(secs => %s)),"
        "       (SELECT count(*) FROM servers WHERE ended_at IS NULL"
        "         AND last_seen > now() - make_interval(secs => %s))",
        (IN_USE_S, IN_USE_S),
    )
    sessions, servers = await cur.fetchone() or (0, 0)
    if sessions or servers:
        raise DatabaseInUse(
            f"nothing was migrated: {sessions} session(s) and {servers} `calu serve` still run on "
            "this database, and the migration would break them. End them (also on other machines "
            f"and in containers), wait {IN_USE_S} seconds and run this again"
        )


async def _recorded_migrations(conn: psycopg.AsyncConnection) -> dict[int, str]:
    """Return the names recorded in `schema_migrations` by version, in ascending order.

    Args:
        conn: An open connection.

    Returns:
        The names; empty if the table does not exist.

    Raises:
        psycopg.Error: On database errors.
    """
    cur = await conn.execute("SELECT to_regclass('schema_migrations') IS NOT NULL")
    row = await cur.fetchone()
    if not row or not row[0]:
        return {}
    cur = await conn.execute("SELECT version, name FROM schema_migrations ORDER BY version")
    return {int(version): str(name) for version, name in await cur.fetchall()}


async def earlier_migrations(conn: psycopg.AsyncConnection) -> list[str]:
    """Name the applied migrations that calu does not ship under their version any more.

    Args:
        conn: An open connection.

    Returns:
        The names recorded in `schema_migrations` whose version is not above the newest
        shipped one and is not shipped, or is shipped under another name (`migrations`).
        Empty for a database without the table, for one set up from the shipped migrations,
        and for one that a newer calu migrated further (`newer_migrations`).

    Raises:
        psycopg.Error: On database errors.
    """
    shipped = {migration.version: migration.name for migration in migrations()}
    return [
        name
        for version, name in (await _recorded_migrations(conn)).items()
        if version <= max(shipped) and shipped.get(version) != name
    ]


async def newer_migrations(conn: psycopg.AsyncConnection) -> list[str]:
    """Name the applied migrations whose version is above the newest one calu ships.

    They come from a newer calu, unless `earlier_migrations` names some too: the replaced
    migrations had more versions than calu ships now.

    Args:
        conn: An open connection.

    Returns:
        The names recorded in `schema_migrations`; empty for a database without the table.

    Raises:
        psycopg.Error: On database errors.
    """
    newest = max(migration.version for migration in migrations())
    recorded = await _recorded_migrations(conn)
    return [name for version, name in recorded.items() if version > newest]


async def migrate(conn: psycopg.AsyncConnection) -> list[Migration]:
    """Apply all migrations that are not applied yet.

    The connection must belong to the database owner (it creates tables, functions and the
    roles `calu_session`, `calu_operator` and `calu_admin`, migration 0001). Each migration
    runs in one transaction together with its `schema_migrations` row, so a failed migration
    leaves nothing behind.

    Args:
        conn: An open connection in autocommit mode (see `connect`).

    Returns:
        The migrations applied by this call, in order; empty if the schema was up to date.

    Raises:
        EarlierSchema: If the database was migrated by a calu whose migrations were replaced
            (`earlier_migrations`); nothing is changed then.
        NewerSchema: If a newer calu migrated the database further than this one can
            (`newer_migrations`); nothing is changed then.
        DatabaseInUse: If migration `OLDEST_USABLE_SCHEMA` is still to be applied to a database
            on which sessions or servers run; nothing is changed then. A migration that only
            adds something does not ask.
        psycopg.Error: If a migration fails; earlier migrations of this call stay applied.
    """
    if await earlier_migrations(conn):
        raise EarlierSchema(EARLIER_SCHEMA)
    if await newer_migrations(conn):
        raise NewerSchema(NEWER_SCHEMA)
    recorded = await _recorded_migrations(conn)
    if recorded and OLDEST_USABLE_SCHEMA not in recorded:
        await _refuse_while_in_use(conn)
    await conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version integer PRIMARY KEY,"
        " name text NOT NULL,"
        " applied_at timestamptz NOT NULL DEFAULT now())"
    )
    applied: list[Migration] = []
    for migration in migrations():
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK,))
            if migration.version in await applied_versions(conn):
                continue
            await conn.execute(migration.sql.encode())
            await conn.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (%s, %s)",
                (migration.version, migration.name),
            )
        applied.append(migration)
    return applied


STATEMENT_TIMEOUT_S = 30.0
"""Upper bound for one statement of `Db` (the shield below must not last longer)."""


class Db:
    """One connection that several tasks share, serialized with a lock.

    psycopg allows only one statement at a time per connection: a second `execute` while the
    first one is still running fails with "another command is already in progress". A session
    runs checks, narrations and subagent steps at the same time and writes them all through one
    connection, so every statement goes through this wrapper.

    Each method takes the lock for the whole statement, including reading its rows. Work that
    spans several statements (a transaction, an insert whose id the next statement needs) runs
    inside `exclusive`.

    Statements are **shielded from cancellation**: a task that is cancelled while its statement
    is in flight would leave an unread result on the connection, and every later statement of
    every other task would fail. A shielded statement delays the cancellation by at most
    `timeout` seconds; a statement that takes longer raises `TimeoutError`.

    **Lost connections.** Without a `source` the wrapper never reconnects: after a lost
    connection every statement raises `psycopg.OperationalError`. With a `source`:

    - Before each statement the wrapper checks that the connection is alive (`alive`). If it is
      not, or the previous statement timed out, the wrapper opens a new connection, with pauses
      from `RECONNECT_FIRST_S` doubling up to `RECONNECT_MAX_S`, and awaits the `on_connect`
      hooks on it. The statement **waits** for that, without a time limit and cancellable. A
      session's tool calls therefore wait while the database is away (fail closed) instead of
      failing.
    - If the server refuses the login `REFUSED_ATTEMPTS` times in a row for a reason that
      waiting does not change, the wrapper gives up: the `on_refused` callbacks run, the
      waiting statement and every later one raise `LoginRefused`.
    - A statement during which the connection breaks raises `psycopg.OperationalError` and is
      **not** repeated, because the wrapper cannot know whether the server ran it. The next
      statement reconnects first.
    - `limit_reconnect` bounds the waiting, for the end of a process.
    """

    def __init__(
        self,
        conn: psycopg.AsyncConnection,
        timeout: float = STATEMENT_TIMEOUT_S,
        source: ConnectionSource | None = None,
    ) -> None:
        """Wrap an open connection.

        Args:
            conn: An open connection in autocommit mode (see `connect`). The wrapper closes it
                in `aclose`, and with `source` also when it replaces it.
            timeout: Upper bound in seconds for one statement (or one `exclusive` block).
            source: Opens the replacement of a lost connection, or None for no reconnecting.
        """
        self._conn = conn
        self._lock = anyio.Lock()
        self.timeout = timeout
        self._source = source
        self._suspect = False  # the last statement timed out: the connection may be unusable
        self._on_connect: list[Callable[[psycopg.AsyncConnection], Awaitable[None]]] = []
        self._on_lost: list[Callable[[str], None]] = []
        self._on_restored: list[Callable[[], None]] = []
        self._on_refused: list[Callable[[LoginRefused], None]] = []
        self._give_up_at: float | None = None  # on the clock of `anyio.current_time`
        self._gone: psycopg.OperationalError | None = None  # why reconnecting was given up
        self._attempt: anyio.CancelScope | None = None  # the reconnect attempt in flight
        self._wake = anyio.Event()  # ends the pause between two attempts early
        self.waiting = False
        """True while a statement waits for the connection to be reopened."""

    def on_connect(self, hook: Callable[[psycopg.AsyncConnection], Awaitable[None]]) -> None:
        """Register what has to be run on every replacement connection before it is used.

        A session registers the statement that binds the connection to its session row here
        (`DatabaseSessionStore`), because connection settings do not survive the connection.

        Args:
            hook: Awaited with the new raw connection. A `psycopg.Error` from it counts as a
                failed attempt: the connection is closed and the wrapper tries again.
        """
        self._on_connect.append(hook)

    def on_lost(self, callback: Callable[[str], None]) -> None:
        """Register a callback for the moment the wrapper starts to replace its connection.

        Args:
            callback: Called each time a statement starts to wait for a replacement, before
                the first attempt, with the reason in plain words: the connection was lost, or
                a statement did not finish in time and the connection may be unusable. If the
                waiting statement is cancelled, the next statement calls it again for the same
                loss. It must return at once and must not use this wrapper.
        """
        self._on_lost.append(callback)

    def on_restored(self, callback: Callable[[], None]) -> None:
        """Register a callback for the moment a replacement connection is in use.

        Args:
            callback: Called once per replacement, after the `on_connect` hooks succeeded. It
                must return at once and must not use this wrapper.
        """
        self._on_restored.append(callback)

    def on_refused(self, callback: Callable[[LoginRefused], None]) -> None:
        """Register a callback for the moment the wrapper gives up on a refused login.

        Args:
            callback: Called once, with the last refusal, after the server refused
                `REFUSED_ATTEMPTS` reconnect attempts in a row. From then on every statement
                raises `LoginRefused`. It must return at once and must not use this wrapper.
        """
        self._on_refused.append(callback)

    def limit_reconnect(self, seconds: float) -> None:
        """Stop waiting for a lost connection `seconds` from now.

        For the end of a process: its last writes (the session's end) are worth a short wait,
        but a shutdown must not wait for a database that stays away. A statement that is
        waiting between two attempts tries again at once. When the limit has run out, the
        attempt in flight (or the one attempt of a statement that comes later) gets
        `LAST_ATTEMPT_S` more and then the statement raises `psycopg.OperationalError`; every
        later statement raises at once. A waiting statement therefore returns or raises at most
        `seconds + LAST_ATTEMPT_S` after this call.

        Must be called from within the event loop.

        Args:
            seconds: How long statements may still wait, counted from this call.
        """
        self._give_up_at = anyio.current_time() + max(seconds, 0.0)
        if self._attempt is not None:
            self._attempt.deadline = min(self._attempt.deadline, self._give_up_at + LAST_ATTEMPT_S)
        self._wake.set()

    async def aclose(self) -> None:
        """Close the current connection; errors while closing are ignored."""
        try:
            await self._conn.close()
        except psycopg.Error, OSError:
            log.debug("closing the database connection failed", exc_info=True)

    async def _ensure(self) -> None:
        """Make sure `_conn` is usable before a statement; the caller holds the lock.

        Side effects: with a `source`, replaces a lost or suspect connection (see the class
        docstring), which can take as long as the database is away.

        Raises:
            LoginRefused: If the server refused the login `REFUSED_ATTEMPTS` times in a row
                for a reason that waiting does not change, now or before an earlier statement.
            psycopg.OperationalError: If the connection is lost and `limit_reconnect` has run
                out.
        """
        if self._source is None or (not self._suspect and alive(self._conn)):
            return
        if self._gone is not None:
            error = _again(self._gone)
            raise error
        reason = (
            "a statement did not finish in time, so the connection is replaced"
            if self._suspect
            else "the database connection is lost"
        )
        log.warning("%s; reconnecting", reason)
        self.waiting = True
        _call_all(self._on_lost, reason)
        refused = 0
        told: str | None = None
        try:
            pause = RECONNECT_FIRST_S
            while True:
                failure = await self._try_replace()
                if failure is None:
                    break
                # A warning reaches the terminal of `calu run` and `calu serve`: one line
                # per reason, not one per attempt of every connection. The repeats go to
                # the log file only.
                level = logging.INFO if str(failure) == told else logging.WARNING
                told = str(failure)
                log.log(level, "reconnecting to the database failed: %s", failure)
                refused = refused + 1 if isinstance(failure, LoginRefused) else 0
                if isinstance(failure, LoginRefused) and refused >= REFUSED_ATTEMPTS:
                    self._gone = failure
                    _call_all(self._on_refused, failure)
                    error = _again(failure)
                    raise error from failure
                wait = pause
                if self._give_up_at is not None:
                    left = self._give_up_at - anyio.current_time()
                    if left <= 0:
                        self._gone = psycopg.OperationalError(
                            f"the database connection is lost: {failure}"
                        )
                        error = _again(self._gone)
                        raise error from failure
                    wait = min(pause, left)
                self._wake = anyio.Event()
                with anyio.move_on_after(wait):
                    await self._wake.wait()
                pause = min(pause * 2, RECONNECT_MAX_S)
        finally:
            self.waiting = False
        log.warning("the database connection is back")
        _call_all(self._on_restored)

    async def _try_replace(self) -> Exception | None:
        """Make one attempt to replace the connection, bounded once `limit_reconnect` was set.

        Returns:
            None if `_conn` is a new, bound connection; else why the attempt failed: the
            `psycopg.Error` or `OSError` of `_replace`, or a `TimeoutError` if the attempt was
            cut off by the limit.
        """
        with anyio.CancelScope() as scope:
            self._attempt = scope
            if self._give_up_at is not None:
                scope.deadline = max(self._give_up_at, anyio.current_time()) + LAST_ATTEMPT_S
            try:
                await self._replace()
            except (psycopg.Error, OSError) as exc:
                return exc
            finally:
                self._attempt = None
            return None
        return TimeoutError("the attempt to reconnect did not finish before the process ends")

    async def _replace(self) -> None:
        """Open a new connection, run the `on_connect` hooks on it and make it `_conn`.

        Side effects: closes the previous connection.

        Raises:
            psycopg.Error: If the connection cannot be opened or a hook fails; `_conn` is then
                unchanged.
            OSError: If the network refuses the attempt below psycopg.
        """
        assert self._source is not None
        conn = await self._source.open()
        try:
            for hook in self._on_connect:
                await hook(conn)
        except BaseException:
            with anyio.CancelScope(shield=True):
                await conn.close()
            raise
        old, self._conn = self._conn, conn
        self._suspect = False
        try:
            await old.close()
        except psycopg.Error, OSError:
            log.debug("closing the lost connection failed", exc_info=True)

    def _timed_out(self, what: str) -> TimeoutError:
        """Note that a statement was abandoned mid-flight and build its error.

        Side effects: marks the connection as suspect, so that a wrapper with a `source`
        replaces it before the next statement (an abandoned statement can leave an unread
        result behind).

        Args:
            what: The statement, for the message.

        Returns:
            The error to raise.
        """
        self._suspect = True
        return TimeoutError(_slow(what, self.timeout))

    async def execute(self, statement: str, params: Sequence[Any] = ()) -> None:
        """Run a statement and discard any rows it returns.

        Args:
            statement: The SQL statement, with `%s` placeholders.
            params: Its parameters.

        Raises:
            psycopg.Error: On database errors.
            TimeoutError: If the statement takes longer than `timeout`.
        """
        async with self._lock:
            await self._ensure()
            with anyio.move_on_after(self.timeout, shield=True):
                await self._conn.execute(statement.encode(), params)
                return
            raise self._timed_out(statement)

    async def one(self, statement: str, params: Sequence[Any] = ()) -> tuple[Any, ...] | None:
        """Run a query and return its first row.

        Args:
            statement: The query.
            params: Its parameters.

        Returns:
            The first row, or None if the query returned none.

        Raises:
            psycopg.Error: On database errors.
            TimeoutError: If the query takes longer than `timeout`.
        """
        async with self._lock:
            await self._ensure()
            with anyio.move_on_after(self.timeout, shield=True):
                cur = await self._conn.execute(statement.encode(), params)
                return await cur.fetchone()
            raise self._timed_out(statement)

    async def all(self, statement: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
        """Run a query and return all its rows.

        Args:
            statement: The query.
            params: Its parameters.

        Returns:
            The rows in the order the query produced them.

        Raises:
            psycopg.Error: On database errors.
            TimeoutError: If the query takes longer than `timeout`.
        """
        async with self._lock:
            await self._ensure()
            with anyio.move_on_after(self.timeout, shield=True):
                cur = await self._conn.execute(statement.encode(), params)
                return await cur.fetchall()
            raise self._timed_out(statement)

    async def scalar(self, statement: str, params: Sequence[Any] = ()) -> Any:
        """Run a statement with one returned column and return that value.

        Args:
            statement: The statement, e.g. an INSERT with RETURNING id.
            params: Its parameters.

        Returns:
            The single value of the single returned row.

        Raises:
            psycopg.Error: On database errors.
            TimeoutError: If the statement takes longer than `timeout`.
            RuntimeError: If the statement returned no row.
        """
        row = await self.one(statement, params)
        if row is None:
            raise RuntimeError(f"no row returned by {' '.join(statement.split()[:3])}")
        return row[0]

    @asynccontextmanager
    async def exclusive(self) -> AsyncGenerator[psycopg.AsyncConnection]:
        """Hold the lock and hand out the raw connection, for several statements in a row.

        The block is shielded from cancellation and bounded by `timeout`, like a single
        statement, so a cancelled task cannot leave the connection unusable. Statements inside
        it pass their SQL as `bytes`. A lost connection is replaced before the block starts
        (see the class docstring), never inside it.

        Yields:
            The connection; no other task may use it until the block ends.

        Raises:
            psycopg.OperationalError: If the connection is lost and cannot be reopened in time.
            TimeoutError: If the block takes longer than `timeout`.
        """
        async with self._lock:
            await self._ensure()
            with anyio.move_on_after(self.timeout, shield=True) as scope:
                yield self._conn
            if scope.cancelled_caught:
                raise self._timed_out("an exclusive block")


def _again(error: psycopg.OperationalError) -> psycopg.OperationalError:
    """Return a new error like `error`, so that one instance is not raised again and again.

    Args:
        error: Why reconnecting was given up.

    Returns:
        A `LoginRefused` with the same message and code, or an `OperationalError` with the
        same message.
    """
    if isinstance(error, LoginRefused):
        return LoginRefused(str(error), error.code)
    return psycopg.OperationalError(str(error))


def _call_all(callbacks: Sequence[Callable[..., None]], *args: object) -> None:
    """Call every callback; one that raises is logged and the others still run.

    Args:
        callbacks: The callbacks.
        *args: Passed to each.
    """
    for callback in callbacks:
        try:
            callback(*args)
        except Exception:
            log.exception("a connection callback failed")


def _slow(statement: str, timeout: float) -> str:
    """Return the message of a statement that took too long.

    Args:
        statement: The SQL statement (shortened in the message).
        timeout: The bound in seconds.

    Returns:
        The message for the `TimeoutError`.
    """
    return f"the database did not answer within {timeout} s: {' '.join(statement.split())[:80]}"
