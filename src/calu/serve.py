"""`calu serve`: one process, authenticated once, that runs many sessions.

See agent/records/PLAN.md D208.

    password ──► decrypt the `user` credential ──► kept in one ConnectionSource
    loop:  notified (`session_requested`) or every POLL_S seconds
           claim the oldest pending request for this host and OS user
           ──► one task per request:
                 refuse it (too many sessions, no such directory, conversation already runs)
                 or run the session exactly as `calu run` does (`calu.run.run_from`): its own
                 two database connections, its own Claude Code, its own protocol server
                 ──► write "started" with the session id, or "failed" with the reason
    stop:  cancel ──► every session stops in order (`calu.run._run`)

A request is a database row written with the user login (`calu.session_requests`), so who
may start a session is decided by the database's logins, not by who can reach a socket of
this process. The server prints one line per event of a session's life; the conversation is
shown by the session's clients.

The server also listens on one relay port for all its sessions (`calu.relay`, D242). It records
itself in `servers` (`calu.servers`). A client with a server token reaches every session it
runs through that one port. The client may also ask the server for a new session (a request
row filed through the token, `calu.servers.file_request`).

One running session per directory (`serve.one_session_per_directory`, on by default): when a
session of the server starts in a directory, the server stops its other running sessions in
that directory (`Server._starting`). The setting of the starting session's project decides.

The server stamps its row every `herd.HEARTBEAT_S` seconds. Before each look for requests, it
ends the rows of this user's other servers in its process table whose process is gone. A
server that died without ending its row would otherwise keep the requests of its directory
(agent/records/PLAN.md D244).
"""

import getpass
import itertools
import logging
import os
import signal
import socket
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import anyio
import anyio.lowlevel
import psycopg

from calu import asuser, herd, keys, projects_dir, servers, session_requests
from calu.arc.store import DatabaseArcStore
from calu.credentials import wipe
from calu.db import SESSION_REQUESTED, ConnectionSource, Db, Dirty, LoginRefused, Notifier
from calu.db.connection import OlderSchema, require_usable_schema
from calu.harness import registry as harness_registry
from calu.harness.api import Harness
from calu.launch import RunAs
from calu.preflight import LoginProtection
from calu.protocol.messages import Log, RelayServer, RelayStartParams, SessionState
from calu.run import (
    ERRORS,
    LABEL,
    RunOptions,
    harden_process,
    one_line,
    run_from,
    say,
    stop_signals,
)
from calu.servers import Hosted, StartRefused
from calu.session_requests import SessionRequest
from calu.store.config import ConfigStore

if TYPE_CHECKING:
    from pydantic_ai.models import Model

    from calu.protocol.messages import Event
    from calu.relay import Relay
    from calu.session import Session

log = logging.getLogger(__name__)

POLL_S = 5.0
"""Longest time between two looks for pending requests: a notification may be lost while the
listening connection is away."""

ARC_PRUNE_S = 24 * 3600.0
"""How long a server waits between two removals of ARC's old messages (`Server._prune_arc`)."""

FINISH_WAIT_S = 5.0
"""How long a stopping server waits for the database to record a request's outcome."""

EFFORTS = ("low", "medium", "high", "xhigh", "max", "default")
"""The reasoning efforts a request may name (`RunOptions.effort`)."""

RELAY_START_WAIT_S = 120.0
"""How long `relay.start` waits for the session it asked for. A request is claimed within a
minute or never (`calu_claim_session_request`); the rest is the session's start."""

FINISHED_KEPT = 200
"""How many outcomes of requests the server keeps in memory for `relay.start`."""

STARTING_WAIT_S = 120.0
"""How long the stop of a session that is itself still starting waits for its start to end
(`Server._supersede`): a session that is half started cannot be stopped cleanly."""

STOP_WAIT_S = 240.0
"""How long the server waits for the stop of a session that another one replaces in its
directory (`Server._supersede`). After that time the stop is abandoned where it is and the new
session starts. A session whose Claude Code does not end must not keep the next one from
starting.

The time is above what an ordinary `Session.stop` allows itself after the runner ended (120 s
for background work, 60 s for the trace). So only a stop that hangs is abandoned. An ordinary
slow stop is waited for, and two sessions do not run in the directory."""


@dataclass
class Occupant:
    """A session of this server and the directory it works in.

    Several occupants may have the same directory: stopped ones, and also running ones while
    `serve.one_session_per_directory` is off.
    """

    session: Session
    """The session; the server never starts it, only stops it."""
    directory: str
    """Its working directory, resolved (`os.path.realpath`)."""
    start: int = -1
    """The number of its latest start (`Server._starting`), or -1 before its first."""


class RelayPortTaken(Exception):
    """The relay cannot be bound; the message says why.

    Either the port named with `--relay-port` cannot be bound, or, without that option, none
    of the ports derived from the projects directory.
    """


@dataclass(frozen=True)
class ServeOptions:
    """What `calu serve` was asked to do."""

    max_sessions: int = 10
    """How many sessions run at once; a request beyond that is refused. Stopped sessions do
    not count. The server also keeps at most this many sessions in total. A start beyond that
    ends stopped sessions for good, the oldest latest start first (`Server._make_room`).
    Their conversations stay resumable."""
    host: str = "127.0.0.1"
    """Interface the sessions' protocol servers bind; the default accepts only local clients."""
    run_as: RunAs | None = None
    """The user Claude Code runs as in every session (D206); None is calu's own user."""
    idle_timeout_s: float | None = None
    """End a session that has been idle this long with no client attached; None never does."""
    secure: bool = False
    """Every client of every session shows a token, also root on the local socket (D226)."""
    insecure: bool = False
    """Local clients of every session need no token (D227); not together with `secure`."""
    login_protection: LoginProtection | None = None
    """What keeps Claude's commands from calu's logins, passed to every session
    (`RunOptions.login_protection`); None if unknown."""
    projects: Path | None = None
    """The projects directory (D243), resolved and checked (`calu.projects_dir.
    check_projects_dir`): sessions start only in it or below it. None is the current
    directory, resolved (unchecked: the command line checks it)."""
    relay: bool = True
    """Whether the server listens on a relay port (D242); False for `--no-relay`."""
    relay_port: int | None = None
    """The relay's port on 127.0.0.1 as named with `--relay-port` (0: any free port; a named
    port that is taken ends the server); None derives it from the projects directory
    (`calu.projects_dir.relay_ports`, the next one if it is taken)."""


def os_user() -> str:
    """Name the OS user this process runs as, as a session records it.

    Returns:
        The user name, or "unknown" if the system does not tell it.
    """
    try:
        return getpass.getuser() or "unknown"
    except OSError, KeyError:
        return "unknown"


class Refused(Exception):
    """A request the server does not start; the message is the reason for the requester."""


class Server:
    """Answers the session requests of one host and one OS user.

    `sessions` maps the id of each request whose session the server hosts to the request:
    sessions that start or run, and stopped ones that a client may start again. The server
    changes it; a caller may read it.
    """

    def __init__(
        self,
        source: ConnectionSource,
        hidden: set[str],
        options: ServeOptions | None = None,
        harness: Harness | None = None,
        checker_models: dict[str, str | Model] | None = None,
        hostname: str | None = None,
        user: str | None = None,
    ) -> None:
        """Prepare a server; nothing is opened until `run`.

        Args:
            source: Where database connections with the user login come from.
            hidden: Names of environment variables the coding agent must not see.
            options: Limits and addresses; None uses the defaults.
            harness: Coding harness adapter override for every session; None resolves each
                session's harness from `calu.harness.registry` (tests pass a `FakeHarness`).
            checker_models: Replacements for the configured checker models, or None.
            hostname: The host whose requests are answered; None uses this machine's name.
            user: The OS user whose requests are answered; None uses this process's user.
        """
        self.source = source
        self.hidden = hidden
        self.options = options or ServeOptions()
        self.harness = harness
        self.checker_models = checker_models
        self.hostname = hostname or socket.gethostname()
        self.user = user or os_user()
        self.projects = self.options.projects or Path(os.path.realpath(Path.cwd()))
        """The resolved projects directory: sessions start only in it or below it (D243)."""
        self.sessions: dict[int, SessionRequest] = {}
        self.listening = anyio.Event()
        """Set once the server is subscribed to new requests and has looked for old ones."""
        self.running: dict[str, Hosted] = {}
        """Session row id -> the session as the relay reaches it, for every session that a
        client can attach to."""
        self.relay: Relay | None = None
        """The relay, once it is bound (`_start_up`); None without one."""
        self.server_id: str | None = None
        """Id of this server's `servers` row; None until recorded, or if it could not be."""
        self._db: Db | None = None
        self._finished: OrderedDict[int, tuple[str | None, str]] = OrderedDict()
        """Request id -> (session id or None, message) of the requests this server finished."""
        self._finished_changed = anyio.Event()
        self.occupants: dict[int, Occupant] = {}
        """Request id -> its session and directory, for every session that was created and
        has not ended (`_host`)."""
        self._starts = itertools.count()
        """The numbers of the sessions' starts, in the order the starts began (`_starting`)."""
        self._stops_open: set[anyio.CancelScope] = set()
        """The scopes of the stops `_supersede` waits for now. Cancellation from outside does
        not reach them; `_abandon_stops` cancels them when the server ends."""
        self._session_scopes: dict[int, anyio.CancelScope] = {}
        """Request id -> the scope its session runs in (`_host`); cancelling it ends the
        session for good."""

    async def run(self) -> None:
        """Answer requests until the caller cancels; then stop every session.

        Side effects: opens two database connections (requests, notifications) and closes
        them at the end; starts one task per claimed request; prints the lines of the
        server's and the sessions' life.

        Raises:
            psycopg.Error: If the database cannot be reached at the start or refuses the
                user login (then or later: a refused login ends the server).
            OlderSchema: If the database has to be migrated first (`require_usable_schema`).
            RelayPortTaken: If the relay cannot be bound at the start: the port named with
                `--relay-port`, or every port of the derived range (`_start_up`).
        """
        conn = await self.source.open()
        db = Db(conn, source=self.source)
        try:
            await require_usable_schema(conn)
            notifier = Notifier(await self.source.open(), source=self.source)
            try:
                await self._serve(db, notifier)
            finally:
                with anyio.CancelScope(shield=True):
                    await notifier.aclose()
        finally:
            with anyio.CancelScope(shield=True):
                await db.aclose()

    async def _serve(self, db: Db, notifier: Notifier) -> None:
        """Claim requests and start their sessions until cancelled.

        Beside that loop it runs the server's own tasks:

        - the notifications and the relay;
        - the heartbeat (`_beat`);
        - `_prune_arc`, once a day. It deletes old messages of ARC's chat channels, ended
          memberships and empty archived channels.

        Args:
            db: The connection for claiming and finishing requests.
            notifier: The connection that hears of new requests.

        Raises:
            LoginRefused: If the database refuses the user login for good.
            RelayPortTaken: If the relay cannot be bound at the start (`_start_up`).
        """
        wake = Dirty()
        refused: list[LoginRefused] = []
        notifier.on(SESSION_REQUESTED, lambda _payload: wake.set())
        notifier.on_listening(wake.hint)
        self._db = db
        await self._start_up(db)
        async with anyio.create_task_group() as tg:

            def stop(exc: LoginRefused) -> None:
                """End the server: waiting does not bring a refused login back.

                Args:
                    exc: The server's refusal.
                """
                refused.append(exc)
                tg.cancel_scope.cancel()

            db.on_refused(stop)
            notifier.on_refused(stop)
            tg.start_soon(notifier.run)
            if self.relay is not None:
                tg.start_soon(self.relay.run)
            if self.server_id is not None:
                tg.start_soon(self._beat, db)
            tg.start_soon(self._prune_arc, db)
            say(
                f"[serve] answering session requests for {self.user}@{self.hostname} in "
                f"{self.projects}; start one with `calu start` in a project directory there"
            )
            try:
                while True:
                    try:
                        await self._end_gone_peers(db)
                        while (request := await self._claim(db)) is not None:
                            self.sessions[request.id] = request
                            tg.start_soon(self._host, db, request)
                    except (psycopg.Error, TimeoutError) as exc:
                        log.warning("looking for session requests failed: %s", exc)
                    self.listening.set()
                    with anyio.move_on_after(POLL_S):
                        await wake.wait()
            finally:
                # A stop that hangs must not hold the end of the server; each session is
                # stopped by its own task anyway (`calu.run`).
                self._abandon_stops()
                if self.sessions:
                    say(f"[serve] stopping {len(self.sessions)} session(s)")
                if self.server_id is not None:
                    with anyio.CancelScope(shield=True), anyio.move_on_after(FINISH_WAIT_S):
                        try:
                            await servers.record_end(db, self.server_id)
                        except (psycopg.Error, TimeoutError) as exc:
                            log.warning("recording the end of the server failed: %s", exc)
        if refused:
            raise refused[0]

    async def _prune_arc(self, db: Db) -> None:
        """Remove old messages of ARC's chat channels, now and then once a day, until cancelled.

        It removes what `calu arc prune` removes (`calu.arc.store.ArcStore.prune`). These
        are the messages older than `arc.keep_days` days, the memberships that ended before
        then, and archived channels without a message. The setting is the global one, not
        a project's. It is read before every removal.

        Side effects: deletes rows of `arc_messages`, `arc_members` and `arc_channels`; logs
        how many messages went. A failure is logged and tried again a day later.

        Args:
            db: The server's connection.
        """
        while True:
            try:
                settings = await ConfigStore(db, self.projects, None).load()
                removed = await DatabaseArcStore(db).prune(settings.config.arc.keep_days)
                if removed:
                    log.info("removed %d old message(s) of ARC's channels", removed)
            except (psycopg.Error, TimeoutError, ValueError) as exc:
                log.warning("removing old messages of ARC's channels failed: %s", exc)
            await anyio.sleep(ARC_PRUNE_S)

    async def _beat(self, db: Db) -> None:
        """Stamp this server's heartbeat every `herd.HEARTBEAT_S` seconds until cancelled.

        A server that stops stamping counts as not running after `herd.STALE_AFTER_S`
        (agent/records/PLAN.md D244). If the row has ended while the server runs (an operator
        ended it, or another server took its process for gone), the server records a new row,
        so that it claims requests again; the tokens of the old row stay revoked.

        Side effects: writes `servers.last_seen`; may insert a new `servers` row and change
        `server_id`; prints a line when it does. A failed stamp is logged and tried again at
        the next beat.

        Args:
            db: The server's connection.
        """
        while True:
            await anyio.sleep(herd.HEARTBEAT_S)
            server_id = self.server_id
            if server_id is None:
                return
            try:
                with anyio.fail_after(FINISH_WAIT_S):
                    if await servers.beat(db, server_id):
                        continue
                    self.server_id = await servers.record_start(
                        db,
                        self.hostname,
                        self.user,
                        self.relay.address if self.relay is not None else "",
                        str(self.projects),
                    )
            except (psycopg.Error, TimeoutError) as exc:
                log.warning("the heartbeat of the server failed: %s", exc)
                continue
            if self.relay is not None:
                self.relay.server = self._relay_server()
            say(
                f"[serve] the row of this server ({server_id}) was ended while it ran; it "
                f"recorded itself again as {self.server_id}. Its server tokens were revoked: "
                "`calu token mint --server` prints a new one",
                error=True,
            )

    async def _end_gone_peers(self, db: Db) -> None:
        """End the rows of this host's and user's other servers whose process is gone.

        So a request in the directory of a server that died without ending its row is
        claimed at once (`calu.servers.end_gone_peers`) rather than after the row is stale.
        Errors are logged only (a schema before migration 0040 has no such function).

        Args:
            db: The server's connection.
        """
        if self.server_id is None:
            return
        try:
            with anyio.fail_after(FINISH_WAIT_S):
                ended = await servers.end_gone_peers(db, self.server_id)
        except (psycopg.Error, TimeoutError) as exc:
            log.info("looking for gone servers failed: %s", exc)
            return
        for other in ended:
            say(f"[serve] the server {other} of this user is gone; its row is ended")

    async def session_details(
        self, sha: str | None, session_ids: list[str]
    ) -> dict[str, tuple[str, datetime]]:
        """Read the names and state times of sessions of this server for `relay.sessions`.

        Args:
            sha: SHA-256 of the asking client's server token; None for a client without one
                (`--insecure`), which gets nothing.
            session_ids: The sessions' row ids.

        Returns:
            Session id -> (name, when it entered its current state); empty when the database
            cannot be asked (no token, no row, a schema before migration 0040, an error).
        """
        if sha is None or self._db is None or self.server_id is None:
            return {}
        try:
            with anyio.fail_after(FINISH_WAIT_S):
                return await servers.session_details(self._db, self.server_id, sha, session_ids)
        except (psycopg.Error, TimeoutError) as exc:
            log.info("the names of the sessions could not be read: %s", exc)
            return {}

    async def _claim(self, db: Db) -> SessionRequest | None:
        """Claim the next request meant for this server.

        A recorded server claims through its row (`session_requests.claim_served`, D243): its
        relay's requests, and the operators' requests in its projects directory or in no
        other server's. A server without a row (a schema before migration 0039) claims every
        request of its host and user; `_options` refuses those outside its directory.

        Args:
            db: The server's connection.

        Returns:
            The claimed request, or None if nothing is pending.

        Raises:
            psycopg.Error: On database errors.
        """
        if self.server_id is not None:
            return await session_requests.claim_served(db, self.server_id, os.getpid())
        return await session_requests.claim(db, self.hostname, self.user, os.getpid())

    async def _start_up(self, db: Db) -> None:
        """Bind the relay port (unless `--no-relay`) and record this server (D242, D243).

        Side effects: binds a port on 127.0.0.1 (the named one, or the first free one of the
        ports derived from the projects directory); inserts the `servers` row with the relay's
        address and the projects directory; prints where the relay listens and how a client
        on another machine reaches it. Without the row (a schema older than migration 0039)
        the relay runs, but no server token can be checked, and requests are claimed as
        before (`_claim`).

        Args:
            db: The server's connection.

        Raises:
            RelayPortTaken: If the port named with `--relay-port` cannot be bound, or every
                port of the derived range is taken.
        """
        relay = await self._bind_relay() if self.options.relay else None
        try:
            with anyio.fail_after(FINISH_WAIT_S):
                self.server_id = await servers.record_start(
                    db,
                    self.hostname,
                    self.user,
                    relay.address if relay is not None else "",
                    str(self.projects),
                )
        except (psycopg.Error, TimeoutError) as exc:
            log.info("recording the server failed", exc_info=True)
            say(
                f"[serve] this server could not record itself ({one_line(str(exc))}); its relay "
                "checks no server token, so only `--insecure` clients of this machine use it. "
                "`calu setup` brings the database up to date",
                error=True,
            )
        if relay is None:
            return
        relay.server = self._relay_server()
        self.relay = relay
        relay_port = relay.address.rsplit(":", 1)[-1]
        say(f"[serve] relay for every session of this server: {relay.address}")
        say(
            "[serve] from another machine: `calu token mint --server` here prints a token; "
            f"there: ssh -N -L {relay_port}:127.0.0.1:{relay_port} {self.hostname}, then "
            f"calu attach ws://127.0.0.1:{relay_port}"
        )

    def _relay_server(self) -> RelayServer:
        """Describe this server for the relay's `initialize`.

        Returns:
            Its row id (None if not recorded), host, user and projects directory.
        """
        return RelayServer(
            server_id=self.server_id,
            hostname=self.hostname,
            os_user=self.user,
            projects_directory=str(self.projects),
        )

    async def _bind_relay(self) -> Relay:
        """Bind the relay's port.

            --relay-port N  ──► N, or RelayPortTaken
            (none)          ──► the first free port of relay_ports(projects)

        Without `--relay-port`, a taken first port is printed, and so is the port the relay
        takes instead. Later ports that are taken are skipped without a message.

        Returns:
            The bound relay (not yet running).

        Raises:
            RelayPortTaken: If the named port, or every derived one, cannot be bound.
        """
        # Imported here: the relay imports the protocol server and with it the session, which
        # `calu.cli` must not pay for at its start (`tests/unit/test_startup_imports.py`).
        from calu.relay import Relay

        db = self._db

        async def check(sha: str) -> str | None:
            """Ask the database about a server token of this server.

            The database refuses every token of a server whose heartbeat was silent for a
            minute, for example after a suspend of the machine. The relay takes a refusal
            for a revocation. So after a refusal this stamps the heartbeat, which shows that
            the server runs, and asks once more.

            Side effects: as `servers.token_label`; may stamp `servers.last_seen`.

            Args:
                sha: The token's hash.

            Returns:
                Its label if valid, else None.

            Raises:
                psycopg.Error: On database errors.
            """
            if self.server_id is None or db is None:
                return None
            server_id = self.server_id
            label = await servers.token_label(db, server_id, sha)
            if label is None and await servers.beat(db, server_id):
                label = await servers.token_label(db, server_id, sha)
            return label

        relay = Relay(self, check, self._relay_server(), insecure=self.options.insecure)
        named = self.options.relay_port
        if named is not None:
            try:
                await relay.open("127.0.0.1", named)
            except OSError as exc:
                raise RelayPortTaken(
                    f"the relay port {named} cannot be bound ({exc}); name another one with "
                    "--relay-port, or 0 for any free port"
                ) from exc
            return relay
        ports = projects_dir.relay_ports(self.projects)
        for index, port in enumerate(ports):
            try:
                await relay.open("127.0.0.1", port)
            except OSError as exc:
                if index == 0:
                    say(
                        f"[serve] the relay port {port} of {self.projects} is taken ({exc}); "
                        "taking the next free one",
                        error=True,
                    )
                continue
            if index > 0:
                say(
                    f"[serve] the relay takes port {port} instead of {ports[0]}; an SSH forward "
                    f"of {ports[0]} does not reach it",
                    error=True,
                )
            return relay
        raise RelayPortTaken(
            f"every relay port from {projects_dir.RELAY_PORT_FIRST} to "
            f"{projects_dir.RELAY_PORT_LAST} is taken; name one with --relay-port, or 0 for any "
            "free port"
        )

    def hosted(self) -> list[Hosted]:
        """List the sessions a relay client can attach to, newest first.

        Returns:
            The sessions.
        """
        return sorted(self.running.values(), key=lambda one: one.started_at, reverse=True)

    async def relay_start(self, sha: str, label: str, params: RelayStartParams) -> str:
        """Ask this server for a session through a server token, and wait until it runs.

        The request is a `session_requests` row filed through the token
        (`calu.servers.file_request`), which this server then claims like any other.

        Args:
            sha: SHA-256 of the client's server token.
            label: The token's label, for the request's label.
            params: What to start.

        Returns:
            The id of the started session's row.

        Raises:
            StartRefused: If the directory is not in the projects directory
                (`calu.projects_dir.served_path`), the request cannot be filed, the server
                refused or failed to start the session, or nothing happened within
                `RELAY_START_WAIT_S`.
        """
        if self._db is None or self.server_id is None:
            raise StartRefused("this server has no record in the database to file a request with")
        try:
            workspace = projects_dir.served_path(self.projects, params.directory, self.hostname)
        except projects_dir.NotServed as exc:
            raise StartRefused(str(exc)) from None
        wanted = SessionRequest(
            hostname=self.hostname,
            os_user=self.user,
            directory=str(workspace),
            kind=params.kind,
            conversation_id=params.conversation_id,
            fork_before_turn=params.fork_before_turn,
            prompt=params.prompt,
            model=params.model,
            effort=params.effort,
            project=params.project,
            label=f"relay: {label}" if label else "relay",
            harness=params.harness,
        )
        try:
            with anyio.fail_after(FINISH_WAIT_S):
                request_id = await servers.file_request(self._db, self.server_id, sha, wanted)
        except psycopg.errors.InsufficientPrivilege as exc:
            raise StartRefused("the server token is not valid any more") from exc
        except (psycopg.Error, TimeoutError) as exc:
            raise StartRefused(f"the request could not be filed: {one_line(str(exc))}") from exc
        with anyio.move_on_after(RELAY_START_WAIT_S):
            while request_id not in self._finished:
                changed = self._finished_changed
                await changed.wait()
        if request_id not in self._finished:
            raise StartRefused("calu serve did not start the session in time")
        session_id, message = self._finished[request_id]
        if session_id is None:
            raise StartRefused(message or "the session did not start")
        return session_id

    def _record_outcome(self, request_id: int, session_id: str | None, message: str) -> None:
        """Remember a request's outcome for a `relay_start` that waits for it.

        Args:
            request_id: The request.
            session_id: The started session's row id, or None if it failed.
            message: The reason of a failure.
        """
        self._finished[request_id] = (session_id, message)
        while len(self._finished) > FINISHED_KEPT:
            self._finished.popitem(last=False)
        changed, self._finished_changed = self._finished_changed, anyio.Event()
        changed.set()

    def _options(self, request: SessionRequest) -> RunOptions:
        """Translate a request into what `calu.run` runs, or refuse it.

        Args:
            request: The claimed request.

        Returns:
            The options of a session that stays until a client shuts it down.

        Raises:
            Refused: If `max_sessions` other sessions run (stopped ones do not count), the
                directory is not in the projects directory (D243) or does not exist, an id is
                no UUID, the effort or the coding harness is unknown, or a running session of
                this server holds the conversation that is to be resumed (`_holders`; a
                stopped or failed one does not count, `_host` ends it).
        """
        running = [key for key in self.sessions if key != request.id and not self._stopped(key)]
        if len(running) >= self.options.max_sessions:
            raise Refused(
                f"this server already runs {len(running)} sessions, its limit (`calu serve "
                '--max-sessions`); end one first, e.g. with "Stop the session" in its live '
                "view (`calu web`)"
            )
        try:
            workspace = projects_dir.served_path(self.projects, request.directory, self.hostname)
        except projects_dir.NotServed as exc:
            raise Refused(str(exc)) from None
        if not workspace.is_dir():
            raise Refused(f"{request.directory} is not a directory on {self.hostname}")
        if request.conversation_id is not None:
            try:
                uuid.UUID(request.conversation_id)
            except ValueError:
                raise Refused(
                    f"{request.conversation_id!r} is no conversation id (a UUID)"
                ) from None
        if request.effort is not None and request.effort not in EFFORTS:
            raise Refused(f"unknown effort {request.effort!r}; one of {', '.join(EFFORTS)}")
        if request.harness is not None and request.harness not in harness_registry.known():
            available = ", ".join(harness_registry.known())
            raise Refused(f"unknown coding harness {request.harness!r}; one of {available}")
        if any(not self._stopped(key) for key in self._holders(request)):
            raise Refused(
                f"{session_requests.ALREADY_RUNS} {request.conversation_id}; "
                "attach to it, or fork it"
            )
        return RunOptions(
            workspace=workspace,
            project=request.project,
            prompt=request.prompt,
            resume_id=request.conversation_id if request.kind == "resume" else None,
            fork_id=request.conversation_id if request.kind == "fork" else None,
            fork_before_turn=request.fork_before_turn,
            model=request.model,
            effort=request.effort,  # type: ignore[arg-type]  # checked against EFFORTS above
            harness=request.harness,
            interactive=False,
            host=self.options.host,
            stay=True,
            stay_idle_s=self.options.idle_timeout_s,
            quiet=True,
            run_as=self.options.run_as,
            secure=self.options.secure,
            insecure=self.options.insecure,
            login_protection=self.options.login_protection,
        )

    def _stopped(self, key: int) -> bool:
        """Say whether the session of a request is stopped or failed.

        Args:
            key: The request id.

        Returns:
            True if its session has begun a start and is "stopped" or "failed". One that is not
            created yet, or whose first start has not begun, counts as running: a new
            `Session` has the state "stopped" until then.
        """
        occupant = self.occupants.get(key)
        return (
            occupant is not None
            and occupant.start >= 0
            and occupant.session.state in ("stopped", "failed")
        )

    def _holders(self, request: SessionRequest) -> list[int]:
        """Find the other sessions that continue the conversation a request resumes.

        A session that has begun counts for the conversation it has now: a person can start
        another one in it (`/start new`), and the first one is free again then.

        Args:
            request: A request.

        Returns:
            The ids of the other requests in `sessions` that hold the same conversation,
            running or stopped, however they began; [] unless `request` is a resume without a
            fork.
        """
        if request.kind != "resume" or request.fork_before_turn is not None:
            return []
        return [
            key
            for key, other in self.sessions.items()
            if key != request.id and self._conversation(key, other) == request.conversation_id
        ]

    def _conversation(self, key: int, request: SessionRequest) -> str | None:
        """Name the conversation a session of this server has.

        Args:
            key: The id of its request.
            request: The request.

        Returns:
            The id of its present conversation. While a session without an id is not up, that
            of the request if it resumes one; a fork gets another one. None for a conversation
            that has no id yet.
        """
        resumes = request.kind == "resume" and request.fork_before_turn is None
        wanted = request.conversation_id if resumes else None
        occupant = self.occupants.get(key)
        if occupant is None:
            return wanted
        session = occupant.session
        up = occupant.start >= 0 and session.state not in ("starting", "stopped", "failed")
        return session.session_id or (None if up else wanted)

    def _end_stopped_holders(self, request: SessionRequest) -> None:
        """End for good the stopped sessions that hold the conversation a request resumes.

        So two sessions of the server never hold one conversation. Ending one works as in
        `_make_room`: it cancels the scope the session runs in; the session's row stays,
        closed as "stopped".

        Side effects: removes the ended sessions from `sessions` and `occupants` at once.
        Prints one line for each.

        Args:
            request: The request that is about to start; `_options` accepted it, so no
                running session holds its conversation.
        """
        for key in self._holders(request):
            if not self._stopped(key) or key not in self._session_scopes:
                continue
            occupant = self.occupants.pop(key)
            self.sessions.pop(key, None)
            say(
                f"[serve] ended stopped session {occupant.session.store.session_id or '?'} in "
                f"{occupant.directory} for good: the conversation {request.conversation_id} "
                "is resumed in a new session"
            )
            self._session_scopes[key].cancel()

    def _make_room(self, request: SessionRequest) -> None:
        """End stopped sessions for good until the server holds at most `max_sessions`.

            others + request <= max_sessions   ──► nothing
            otherwise                          ──► end stopped sessions, the oldest latest
                                                   start first, until it fits or none is left

        A running session is never ended. Ending one cancels the scope it runs in (`_host`).
        `_host` does the same for a session whose start cannot be reported. `calu.run` then
        calls `Session.stop`, which has nothing left to do, and closes the session's protocol
        server and connections. The session's row stays, closed as "stopped". Its Claude Code
        conversation is not touched, so a resume or a fork takes it up again.

        Side effects: removes the ended sessions from `sessions` and `occupants` at once.
        So they are not counted or stopped again while their tasks end. Prints one line for
        each.

        Args:
            request: The request that is about to start; it is in `sessions` already.
        """
        others = [key for key in self.sessions if key != request.id]
        excess = len(others) + 1 - self.options.max_sessions
        if excess <= 0:
            return
        stopped = sorted(
            (key for key in others if self._stopped(key) and key in self._session_scopes),
            key=lambda key: self.occupants[key].start,
        )
        for key in stopped[:excess]:
            occupant = self.occupants.pop(key)
            self.sessions.pop(key, None)
            say(
                f"[serve] ended stopped session {occupant.session.store.session_id or '?'} in "
                f"{occupant.directory} for good: the server keeps at most "
                f"{self.options.max_sessions} sessions; its conversation can be resumed"
            )
            self._session_scopes[key].cancel()

    async def _host(self, db: Db, request: SessionRequest) -> None:
        """Run the session of one claimed request until it ends; never raises.

        Side effects: writes the request's outcome ("started" once a client can find the
        session, "failed" with the reason otherwise), prints the session's lines with a label
        of its own, and removes the request from `sessions` at the end. A session whose start
        cannot be reported (no session row, or "started" not written) is stopped at once. Its
        requester would never learn of it, and no client would ever attach to it. A start
        that would exceed `max_sessions` sessions in total first ends stopped sessions for
        good (`_make_room`); their conversations stay resumable. A resume first ends for
        good a stopped session that holds the same conversation (`_end_stopped_holders`).
        The scope the session runs in is kept in `_session_scopes` while the session lives.

        Args:
            db: The server's connection, for the request's outcome.
            request: The claimed request.
        """
        LABEL.set(f"[{Path(request.directory).name}#{request.id}] ")
        errors: list[str] = []
        ERRORS.set(errors)
        answered = False
        session_scope = anyio.CancelScope()
        own_token: list[str] = []
        registered: list[str] = []

        async def serving(_address: str, token: str) -> None:
            """Keep the session's own client token for the relay (never printed).

            Args:
                _address: Where the session listens (`ready` gets it again).
                token: The session's client token.
            """
            own_token[:] = [token]

        async def ready(session_id: str | None, address: str) -> None:
            """Tell the requester that the session can be attached to, or stop the session.

            Side effects: if the session has its own token, adds it to `running` so that the
            relay reaches it. Then writes "started" for the request. If there is no session
            row or that write fails, prints the reason as an error (which collects it in
            `errors`) and cancels the session, so that `_host` writes "failed" instead.

            Args:
                session_id: The id of the session's row, or None if it could not be written.
                address: Where the session's protocol server listens.
            """
            nonlocal answered
            if session_id is None:
                reason = "the session's row could not be written to the database"
            else:
                if own_token:
                    # Before "started" is written: a relay client told of the session may
                    # attach at once.
                    self.running[session_id] = Hosted(
                        session_id,
                        address,
                        own_token[0],
                        request.directory,
                        datetime.now(UTC),
                    )
                    registered.append(session_id)
                answered = await self._finish(db, request.id, "started", session_id)
                if answered:
                    say(f"[serve] started: session {session_id} in {request.directory}")
                    return
                reason = f"the start of session {session_id} could not be recorded for the request"
            # An error line is also collected in `errors`; its last entry is the reason
            # `_host` writes with "failed".
            say(f"[serve] {reason}", error=True)
            say("[serve] stopping the session: nobody can learn that it runs")
            session_scope.cancel()

        def created(session: Session) -> None:
            """Note the session and its directory for the rule of one session per directory.

            Args:
                session: The request's session, before its first start.
            """
            self.occupants[request.id] = Occupant(session, os.path.realpath(request.directory))

        async def watch(event: Event) -> None:
            """Apply the rule of one session per directory at each start of the session.

            Args:
                event: An event of the session; only `session.state` "starting" counts.
            """
            if isinstance(event, SessionState) and event.state == "starting":
                await self._starting(request.id)

        what = request.kind + (f" {request.conversation_id}" if request.conversation_id else "")
        say(f"[serve] requested by {request.label or 'a client'}: {what}")
        self._session_scopes[request.id] = session_scope
        try:
            options = self._options(request)
            self._end_stopped_holders(request)
            self._make_room(request)
            # `ready`, `_end_stopped_holders` and `_make_room` cancel this scope only; a
            # stop of the whole server still reaches the caller as a cancellation.
            with session_scope:
                await run_from(
                    self.source,
                    self.hidden,
                    options,
                    self.harness,
                    self.checker_models,
                    on_serving=serving,
                    on_ready=ready,
                    on_event=watch,
                    on_session=created,
                )
        except Refused as exc:
            say(f"[serve] refused: {exc}", error=True)
        except Exception as exc:
            # One session's failure must not end the server and the other sessions.
            # The traceback to the log file only; the line below is what stderr shows.
            log.info("the session of request %d failed", request.id, exc_info=True)
            say(f"[serve] failed: {exc}", error=True)
        finally:
            with anyio.CancelScope(shield=True):
                for session_id in registered:
                    self.running.pop(session_id, None)
                if not answered:
                    reason = errors[-1] if errors else "the session ended before it was ready"
                    await self._finish(db, request.id, "failed", None, reason)
                self.sessions.pop(request.id, None)
                self.occupants.pop(request.id, None)
                self._session_scopes.pop(request.id, None)
                say("[serve] ended")

    async def _starting(self, key: int) -> None:
        """Stop the other running sessions in the directory of a session that starts.

            K emits "starting"                        ──► K gets the next start number n
            K's serve.one_session_per_directory off   ──► nothing more
            other occupant O: same directory,
              0 <= O's latest start number < n        ──► stop O (`_supersede`)

        The newest start wins. An occupant without a start number has not begun its first
        start. It is left alone: when its start begins, it gets a higher number and stops K.
        So two sessions that start at the same time never stop each other: only the earlier
        start is stopped. calu does not resume a session it stopped, because `Session.stop`
        counts as calu's own stop (D282). That holds for an occupant whose run has already
        ended, too. `_supersede` calls `Session.stop` for it, so a resume that was pending
        after Claude Code ended by itself does not happen. The starting session waits for
        these stops, each at most `STOP_WAIT_S` seconds, so its Claude Code begins after the
        others have ended, or after a stop was given up. Never raises: a failed stop is
        logged.

        Args:
            key: The request id of the session that starts (`occupants`).
        """
        me = self.occupants.get(key)
        if me is None:
            return
        me.start = next(self._starts)
        if not me.session.config.serve.one_session_per_directory:
            return
        for other_key, other in list(self.occupants.items()):
            if other_key == key or other.directory != me.directory:
                continue
            if 0 <= other.start < me.start:
                await self._supersede(other, me)

    async def _supersede(self, old: Occupant, new: Occupant) -> None:
        """Stop `old` because `new` started in its directory, and say why.

            old is "starting"       ──► wait for the end of its start, at most STARTING_WAIT_S
            old runs                ──► `log` warning to its clients, one printed line
            old runs or has ended   ──► `Session.stop`, at most STOP_WAIT_S

        Side effects:

        - The warning to `old`'s clients names the new session and says how to take the
          conversation up again.
        - An `old` that is stopped or failed gets no warning and no line, only the call of
          `Session.stop`. The call counts as calu's stop. It also drops the pending reviews
          of `old`, clears its write log and gives back its codalu ledgers. The session may have had
          a resume pending, because its Claude Code ended by itself (D282). That resume does not
          happen, so `old` cannot stop `new` that way.
        - A stop that takes longer than `STOP_WAIT_S` seconds is abandoned where it is, and
          a warning is logged. `old` may then still run.

        Cancellation reaches the wait for `old`'s start, and nothing is stopped then. It
        does not reach the warning and the stop: a stop that has begun is finished or runs
        into its time limit. Only the end of the server abandons it earlier
        (`_abandon_stops`). Never raises: a failure is logged.

        Args:
            old: The session to stop.
            new: The session that started.
        """
        with anyio.move_on_after(STARTING_WAIT_S):
            # A session has no event for the end of its start; the state is polled.
            while old.session.state == "starting":  # ruff: ignore[async-busy-wait]
                await anyio.sleep(0.05)
        # The task of a server that ends is cancelled: it begins no stop.
        await anyio.lowlevel.checkpoint_if_cancelled()
        with anyio.CancelScope(shield=True) as scope:
            self._stops_open.add(scope)
            try:
                old_id = old.session.store.session_id or "?"
                if old.session.state not in ("stopped", "failed"):
                    await self._say_superseded(old, new)
                with anyio.move_on_after(STOP_WAIT_S) as limit:
                    try:
                        await old.session.stop()
                    except Exception:
                        log.warning("stopping session %s failed", old_id, exc_info=True)
                if limit.cancelled_caught:
                    log.warning(
                        "session %s in %s did not stop within %.0f s; it may still run",
                        old_id,
                        old.directory,
                        STOP_WAIT_S,
                    )
            finally:
                self._stops_open.discard(scope)

    async def _say_superseded(self, old: Occupant, new: Occupant) -> None:
        """Tell `old`'s clients and the server's output that `new` replaces `old`.

        Side effects: sends `old`'s clients a `log` warning that names the new session and
        says how to take the conversation up again; prints one line. Never raises: a
        failure of the warning is logged.

        Args:
            old: The session that is about to be stopped.
            new: The session that started in its directory.
        """
        old_id = old.session.store.session_id or "?"
        new_id = new.session.store.session_id or "?"
        claude_id = old.session.session_id
        again = (
            f"`/start {claude_id}` in a client takes this conversation up again"
            if claude_id
            else "`/start` in a client starts this session again"
        )
        message = (
            f"calu stopped this session. Session {new_id} started in the same directory "
            f"({old.directory}), and calu serve runs one session per directory "
            f"(`serve.one_session_per_directory`). {again}. That stops session {new_id}."
        )
        say(
            f"[serve] stopped session {old_id} in {old.directory}: session {new_id} "
            "started there (one session per directory)"
        )
        try:
            await old.session.emit(Log(level="warning", message=message))
        except Exception:
            log.warning("telling session %s why it stops failed", old_id, exc_info=True)

    def _abandon_stops(self) -> None:
        """Give up the stops of replaced sessions that `_supersede` still waits for.

        Called when the server ends. Side effect: cancels those waits, so the tasks that
        wait in `_supersede` end with the server. The sessions themselves are stopped by
        the tasks that host them.
        """
        for scope in list(self._stops_open):
            scope.cancel()

    async def _finish(
        self, db: Db, request_id: int, outcome: str, session_id: str | None, message: str = ""
    ) -> bool:
        """Write a request's outcome, waiting at most `FINISH_WAIT_S` seconds for the database.

        A database error, or no answer within that time, is logged and not raised.

        Side effect: remembers the outcome for a `relay_start` that waits for it, whether or
        not it was written.

        Args:
            db: The server's connection.
            request_id: The request.
            outcome: "started" or "failed".
            session_id: The session's row id, or None.
            message: The reason of a failure.

        Returns:
            True if the outcome was written.
        """
        text = message.removeprefix("calu: ").removeprefix("[serve] ")
        written = False
        try:
            with anyio.fail_after(FINISH_WAIT_S):
                written = await session_requests.finish(
                    db,
                    request_id,
                    outcome,  # type: ignore[arg-type]
                    session_id,
                    text,
                )
        except (psycopg.Error, TimeoutError) as exc:
            log.warning("recording the outcome of session request %d failed: %s", request_id, exc)
        self._record_outcome(
            request_id, session_id if written and outcome == "started" else None, text
        )
        return written


async def serve(
    url: str | bytearray,
    options: ServeOptions | None = None,
    harness: Harness | None = None,
    checker_models: dict[str, str | Model] | None = None,
    user: str | None = None,
    database_keys: Mapping[str, str] | None = None,
) -> int:
    """Answer session requests until a signal, then stop every session.

    The signals are SIGINT and those of `calu.run.stop_signals`.

    Side effects: with `options.run_as`, switches the process's file access and the programs
    it starts to that user for good (`calu.asuser.enter`). Clears the process's "dumpable"
    flag (`calu.run.harden_process`), loads the checker keys once, at its start
    (`calu.keys.load`: the environment's, then the env file's, then `database_keys` for the
    names still unset; all their names hidden from the coding agent), installs handlers for
    those signals for the time it runs, and
    everything `Server.run` does. A `bytearray` passed as `url` is wiped; a copy of the
    connection string stays in this process's memory, so that sessions can be started and
    lost connections reopened.

    Args:
        url: The user login's connection string or record.
        options: Limits and addresses; None uses the defaults.
        harness: Coding harness adapter override; None resolves each session from
            `calu.harness.registry`.
        checker_models: Replacements for the configured checker models, or None.
        user: The OS user whose requests are answered; None is the user of this process, or
            with `options.run_as` the name or the number of that user.
        database_keys: The decrypted checker keys of the database (`calu.keys.fetch`); None
            for none. Every session of this server uses the keys loaded at its start.

    Returns:
        0 after a stop by signal; 1 if the database refused the user login for good or has to
        be migrated first (`OlderSchema`), or the relay cannot be bound (`RelayPortTaken`).

    Raises:
        ExceptionGroup: With the `psycopg.Error`, if the database cannot be reached at the
            start.
        calu.asuser.UserError: With `options.run_as`, if the process cannot be switched to
            that user (`calu.asuser.enter`).
    """
    hidden = keys.load(database_keys or {})
    asuser.hide(hidden)
    harden_process()
    if options is not None and options.run_as is not None:
        asuser.enter(options.run_as)
    source = ConnectionSource(url)
    if isinstance(url, bytearray):
        wipe(url)
    run_as = options.run_as if options is not None else None
    if user is None and run_as is not None:
        user = run_as.user or str(run_as.uid)
    server = Server(source, hidden, options, harness, checker_models, user=user)
    code = 0
    async with anyio.create_task_group() as tg:

        async def until_signal() -> None:
            """Cancel the server at the first of the signals."""
            with anyio.open_signal_receiver(signal.SIGINT, *stop_signals()) as signals:
                async for _ in signals:
                    tg.cancel_scope.cancel()
                    return

        tg.start_soon(until_signal)
        try:
            await server.run()
        except LoginRefused as exc:
            say(
                f"calu: the database refuses the user login ({exc}); the session "
                "credential was probably replaced by a later `calu setup`. The server stops.",
                error=True,
            )
            code = 1
        except (RelayPortTaken, OlderSchema) as exc:
            say(f"calu: {exc}", error=True)
            code = 1
        tg.cancel_scope.cancel()
    return code
