"""The stored record of a database login, in both of its forms (agent/records/PLAN.md D205)."""

import anyio
import psycopg
import pytest

from calu.db import rds
from calu.db.target import (
    VOLUME_DATA,
    DockerBlock,
    PasswordAuth,
    RdsIamAuth,
    Target,
    TargetError,
    from_fields,
)


def test_a_connection_string_of_an_existing_server_is_read_as_such() -> None:
    target = Target.parse("postgresql://admin:s3cret@db.example.org:6432/calu?sslmode=verify-full")
    assert target.variant == "server" and target.docker is None
    assert target.conninfo == {
        "host": "db.example.org",
        "port": "6432",
        "dbname": "calu",
        "user": "admin",
        "sslmode": "verify-full",
    }
    assert target.auth == PasswordAuth(password="s3cret")
    assert (target.user, target.place) == ("admin", "db.example.org:6432/calu")
    again = Target.parse(bytearray(b"host=h dbname=d user=u password=p"))
    assert Target.parse(again.libpq_string()) == again, "a password login is a string again"


def test_what_an_earlier_calu_db_up_stored_is_the_local_database_in_its_volume() -> None:
    """Existing installations need no conversion: their record names calu's own container."""
    target = Target.parse("postgresql://calu_owner:pw@127.0.0.1:5433/calu")
    assert target.variant == "docker"
    assert target.docker == DockerBlock(port=5433, data=VOLUME_DATA)
    # The same host with another database or user is somebody's own server.
    assert Target.parse("postgresql://calu_owner:pw@127.0.0.1:5433/other").variant == "server"
    assert Target.parse("postgresql://me:pw@127.0.0.1:5433/calu").variant == "server"


def test_the_new_form_round_trips_and_shows_no_secret() -> None:
    owner = Target(
        variant="docker",
        conninfo={"host": "127.0.0.1", "port": "5433", "dbname": "calu", "user": "calu_owner"},
        auth=PasswordAuth(password="s3cret"),
        docker=DockerBlock(port=5433, data="/var/lib/calu/db"),
    )
    stored = owner.dump()
    assert stored.startswith(b"{") and b'"calu_db": 2' in stored and b'"schema": "public"' in stored
    assert Target.parse(stored) == owner
    assert "s3cret" not in repr(owner) and "s3cret" not in str(owner)
    assert repr(owner) == "Target(docker, calu_owner@127.0.0.1:5433/calu, password)"


@pytest.mark.parametrize(
    ("secret", "message"),
    [
        ("{not json", "damaged"),
        ('{"calu_db": 3, "variant": "server"}', "format this version of calu does not know"),
        (
            '{"calu_db": 2, "variant": "cloud", "conninfo": {}, "auth": {"method": "password",'
            ' "password": "p"}}',
            "invalid",
        ),
        (
            '{"calu_db": 2, "variant": "server", "conninfo": {"host": "h", "options": "-c x=1"},'
            ' "auth": {"method": "password", "password": "p"}}',
            "does not store",
        ),
        (
            '{"calu_db": 2, "variant": "server", "conninfo": {"host": "h"}, "auth": {"method":'
            ' "password", "password": "p"}, "schema": "team_a"}',
            "only the schema `public`",
        ),
        (
            '{"calu_db": 2, "variant": "server", "conninfo": {"host": "h"}, "auth": {"method":'
            ' "password", "password": "p"}, "docker": {"port": 1, "data": "/d"}}',
            "mixes",
        ),
        (
            '{"calu_db": 2, "variant": "server", "conninfo": {"host": "h"}, "auth": {"method":'
            ' "rds-iam", "region": "r", "profile": "p"}}',
            "rds-iam only",
        ),
        (
            '{"calu_db": 2, "variant": "rds-iam", "conninfo": {"host": "h", "user": "u",'
            ' "sslmode": "require"}, "auth": {"method": "rds-iam", "region": "r",'
            ' "profile": "p"}}',
            "needs sslmode verify-full",
        ),
        (
            '{"calu_db": 2, "variant": "rds-iam", "conninfo": {"host": "h", "user": "u"},'
            ' "auth": {"method": "rds-iam", "region": "r", "profile": "p"}}',
            "needs sslmode verify-full",
        ),
        (
            '{"calu_db": 2, "variant": "rds-iam", "conninfo": {"user": "u",'
            ' "sslmode": "verify-full"}, "auth": {"method": "rds-iam", "region": "r",'
            ' "profile": "p"}}',
            "needs a host and a user",
        ),
        (
            '{"calu_db": 2, "variant": "rds-iam", "conninfo": {"host": "h",'
            ' "sslmode": "verify-full"}, "auth": {"method": "rds-iam", "region": "r",'
            ' "profile": "p"}}',
            "needs a host and a user",
        ),
        ("not a =connection = string", "no connection string"),
    ],
)
def test_a_record_this_version_cannot_use_is_refused_with_a_reason(
    secret: str, message: str
) -> None:
    with pytest.raises(TargetError, match=message):
        Target.parse(secret)


def test_another_role_takes_over_where_the_database_is_and_nothing_else() -> None:
    """The session login takes the role and keeps where the database is and its TLS mode.
    The owner's other parameters (password, options, application_name) are not copied."""
    owner = Target.parse(
        "host=db port=5432 dbname=calu user=boss password=pw sslmode=require "
        "options='-c role=postgres' application_name=mine"
    )
    session = owner.for_role("calu_session", PasswordAuth(password="other"))
    assert session.conninfo == {
        "host": "db",
        "port": "5432",
        "dbname": "calu",
        "sslmode": "require",
        "user": "calu_session",
    }
    assert session.variant == "server" and Target.parse(session.dump()) == session
    local = Target.parse("postgresql://calu_owner:pw@127.0.0.1:5433/calu")
    assert local.for_role("calu_session", PasswordAuth(password="x")).docker == local.docker


def test_the_questions_of_setup_become_a_record_with_a_sensible_tls_mode() -> None:
    password = PasswordAuth(password="pw")
    assert "sslmode" not in from_fields("127.0.0.1", 5432, "calu", "u", password).conninfo
    assert "sslmode" not in from_fields("/var/run/postgresql", 5432, "calu", "u", password).conninfo
    remote = from_fields("db.example.org", 5432, "calu", "u", password)
    assert remote.conninfo["sslmode"] == "require" and remote.variant == "server"
    assert from_fields("db", 5432, "c", "u", password, "disable").conninfo["sslmode"] == "disable"
    with pytest.raises(TargetError, match="needs the CA file"):
        from_fields("db", 5432, "c", "u", password, "verify-full")
    with pytest.raises(TargetError, match="must not be empty"):
        from_fields("", 5432, "c", "u", password)
    with pytest.raises(TargetError, match="no port number"):
        from_fields("db", 70000, "c", "u", password)
    iam = RdsIamAuth(region="eu-central-1", profile="calu")
    with pytest.raises(TargetError, match="needs the CA file"):
        from_fields("x.rds.amazonaws.com", 5432, "c", "u", iam)
    rds_target = from_fields("x.rds.amazonaws.com", 5432, "c", "u", iam, None, "/ca.pem")
    assert rds_target.variant == "rds-iam" and rds_target.conninfo["sslmode"] == "verify-full"
    assert Target.parse(rds_target.dump()) == rds_target, "a valid IAM record is read back"
    with pytest.raises(TargetError, match="verify-full"):
        from_fields("x.rds.amazonaws.com", 5432, "c", "u", iam, "require", "/ca.pem")
    with pytest.raises(TargetError, match="no connection string"):
        rds_target.libpq_string()


def test_a_login_with_iam_gets_a_new_token_for_every_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, int, str, str, str]] = []

    def provider(host: str, port: int, user: str, region: str, profile: str) -> str:
        asked.append((host, port, user, region, profile))
        return f"token-{len(asked)}"

    monkeypatch.setattr(rds, "token_provider", provider)
    target = from_fields(
        "calu.abc.eu-central-1.rds.amazonaws.com",
        5432,
        "calu",
        "calu_session",
        RdsIamAuth(region="eu-central-1", profile="calu-prod"),
        None,
        "/etc/calu/db-ca.pem",
    )
    first = anyio.run(target.conninfo_now)
    second = anyio.run(target.conninfo_now)
    assert "password=token-1" in first and "password=token-2" in second
    assert "sslmode=verify-full" in first and "sslrootcert=/etc/calu/db-ca.pem" in first
    assert asked[0] == (
        "calu.abc.eu-central-1.rds.amazonaws.com",
        5432,
        "calu_session",
        "eu-central-1",
        "calu-prod",
    )
    assert b"token" not in target.dump(), "a token is never stored"

    def expired(*_args: object) -> str:
        raise RuntimeError("the SSO session has expired")

    monkeypatch.setattr(rds, "token_provider", expired)
    # Not a refused login: the server was never asked, so nothing gives up for good.
    with pytest.raises(psycopg.OperationalError, match="cannot get an RDS login token"):
        anyio.run(target.conninfo_now)


def test_only_what_an_earlier_calu_wrote_is_taken_for_calus_own_container() -> None:
    """A string this version hands out for the local database (it carries require_auth) was
    read as the old named volume, and a stopped database was then "started" from the wrong
    place. And an owner record that finds its server through a service file cannot be taken
    over: the session login would point somewhere else."""
    handed_out = (
        "host=127.0.0.1 port=5433 dbname=calu require_auth=scram-sha-256 "
        "user=calu_operator password=p"
    )
    assert Target.parse(handed_out).variant == "server"
    by_address = Target.parse("hostaddr=10.0.0.5 dbname=calu user=boss password=p")
    assert by_address.for_role("calu_session", PasswordAuth(password="x")).conninfo == {
        "hostaddr": "10.0.0.5",
        "dbname": "calu",
        "user": "calu_session",
    }
    with pytest.raises(TargetError, match="names a libpq service"):
        Target.parse("service=calu").for_role("calu_session", PasswordAuth(password="x"))
    # A port that is no number is somebody's string, not calu's own container.
    assert Target.parse("host=127.0.0.1 port=x dbname=calu user=calu_owner").variant == "server"
    # A mistyped port in a string for calu's own container is refused like any bad record.
    # "²" is a digit for Python's `isdigit` and no number for `int`.
    for port in ("54333333", "0", "²"):
        with pytest.raises(TargetError, match="invalid"):
            Target.parse(f"host=127.0.0.1 port={port} dbname=calu user=calu_owner password=p")
    with pytest.raises(TargetError, match="invalid"):
        Target.parse('{"calu_db": 2, "variant": "docker"}')


def test_the_region_is_read_from_an_endpoint_name() -> None:
    assert rds.region_of("calu.abc.rds.cn-north-1.amazonaws.com.cn") == "cn-north-1"
    assert rds.region_of("calu.abc.rds.cn-northwest-1.amazonaws.com.cn") == "cn-northwest-1"
    assert rds.region_of("calu.c9akciq32.eu-central-1.rds.amazonaws.com.") == "eu-central-1"
    assert rds.region_of("calu.c9akciq32.eu-central-1.rds.amazonaws.com") == "eu-central-1"
    assert rds.region_of("db.cluster-x.us-gov-west-1.rds.amazonaws.com") == "us-gov-west-1"
    assert rds.region_of("db.example.org") is None


def test_a_refused_iam_token_never_ends_a_session_for_good(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session ends after three refused logins, because a password that is wrong stays wrong. A
    refused IAM token is different: the AWS sign-in may have expired, and the next attempt
    signs a new token once the person has signed in again."""
    from calu.db import connection
    from calu.db.connection import ConnectionSource, LoginRefused

    async def refused_connect(_conninfo: str) -> psycopg.AsyncConnection:
        raise psycopg.OperationalError("password authentication failed")

    async def answer(self: ConnectionSource, conninfo: str | None = None) -> str:
        return "28P01"

    monkeypatch.setattr(connection, "connect", refused_connect)
    monkeypatch.setattr(ConnectionSource, "refusal", answer)
    monkeypatch.setattr(rds, "token_provider", lambda *_args: "an-expired-token")

    with pytest.raises(LoginRefused):
        anyio.run(ConnectionSource("host=db dbname=calu user=calu_session password=old").open)

    iam = from_fields(
        "calu.abc.eu-central-1.rds.amazonaws.com",
        5432,
        "calu",
        "calu_session",
        RdsIamAuth(region="eu-central-1", profile="calu-prod"),
        None,
        "/ca.pem",
    )
    with pytest.raises(psycopg.OperationalError, match="sign-in may have expired") as raised:
        anyio.run(ConnectionSource(iam).open)
    assert not isinstance(raised.value, LoginRefused)
    assert "an-expired-token" not in str(raised.value)


def test_a_remote_password_login_takes_only_scram_with_channel_binding() -> None:
    """A remote password login accepts only SCRAM with channel binding (D279).

    Otherwise a machine in the middle with any certificate could ask for a clear-text password.
    """
    password = PasswordAuth(password="pw")
    remote = from_fields("db.example.org", 5432, "calu", "u", password)
    assert remote.conninfo["require_auth"] == "scram-sha-256"
    assert remote.conninfo["channel_binding"] == "require"
    login = remote.for_role("calu_admin", PasswordAuth(password="x"))
    assert login.conninfo["require_auth"] == "scram-sha-256", "the user login inherits it"
    assert login.conninfo["channel_binding"] == "require"
    assert Target.parse(remote.dump()) == remote
    plain = from_fields("db.example.org", 5432, "calu", "u", password, "disable")
    assert plain.conninfo["require_auth"] == "scram-sha-256"
    assert "channel_binding" not in plain.conninfo, "no channel binding without TLS"
    for unchanged in (
        from_fields("127.0.0.1", 5432, "calu", "u", password),
        from_fields("/var/run/postgresql", 5432, "calu", "u", password),
        from_fields(
            "x.rds.amazonaws.com",
            5432,
            "c",
            "u",
            RdsIamAuth(region="eu-central-1", profile="calu"),
            None,
            "/ca.pem",
        ),
    ):
        assert "require_auth" not in unchanged.conninfo
        assert "channel_binding" not in unchanged.conninfo


def test_an_existing_server_may_keep_its_own_login_method_when_a_person_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """By default calu keeps the safe login method (D279).

    A person may let an existing server keep its own method. calu never follows a refusal of
    the safe method silently, because a machine in the middle can cause that refusal.
    """
    import argparse
    import sys

    from calu import cli

    refusals = [
        'connection to server at "db", port 5432 failed: channel binding required, but SSL '
        "not in use",
        'failed: authentication method requirement "scram-sha-256" failed: server requested a '
        "cleartext password",
    ]
    assert all(cli._auth_requirement_refused(message) for message in refusals)
    assert not cli._auth_requirement_refused('password authentication failed for user "u"')

    remote = from_fields("db.example.org", 5432, "calu", "u", PasswordAuth(password="pw"))
    relaxed = remote.with_server_auth()
    assert "require_auth" not in relaxed.conninfo and "channel_binding" not in relaxed.conninfo
    assert relaxed.conninfo["sslmode"] == "require", "only the login method is relaxed"

    attempts: list[dict[str, str]] = []

    async def check(owner: Target) -> None:
        conninfo = owner.conninfo
        attempts.append(dict(conninfo))
        if "channel_binding" in conninfo:
            raise cli.CliError(f"cannot connect: {refusals[0]}")

    monkeypatch.setattr(cli, "_check_owner_login", check)
    monkeypatch.setattr(cli, "read_password", lambda prompt: bytearray(b"pw"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    args = argparse.Namespace(
        host="db.example.org",
        port=5432,
        dbname="calu",
        user="u",
        sslmode=None,
        sslrootcert=None,
        keep_server_auth=None,
    )
    with pytest.raises(cli.CliError, match="channel binding"):
        cli._setup_server(args, None)  # type: ignore[arg-type]  # no terminal: the answer is no
    assert "can keep its own method" in capsys.readouterr().out
    attempts.clear()
    args.keep_server_auth = True
    kept = cli._setup_server(args, None)  # type: ignore[arg-type]
    assert "channel_binding" in attempts[0] and "channel_binding" not in attempts[1]
    assert "require_auth" not in kept.conninfo


@pytest.mark.parametrize(
    "secret",
    [
        "postgresql://calu_admin:p%40%20w@db.example/calu?connect_timeout=10",
        "service=calu user=calu_admin password=pw",
        r"host=db user=calu_admin password='' application_name='it\'s mine'",
        "postgresql://calu_owner:pw@127.0.0.1:5433/calu?connect_timeout=10",
        "postgresql://calu_admin:pw@db.example/calu?sslmode=require",
    ],
)
def test_every_accepted_connection_string_survives_being_handed_on(secret: str) -> None:
    """Commands hand a login on as `dump()`. A parameter that `parse` accepted in a
    connection string, but that form 2 does not hold, must not make that unreadable."""
    target = Target.parse(secret)
    assert Target.parse(target.dump()) == target


def test_a_login_that_neither_form_can_hold_is_refused_and_not_changed() -> None:
    """Form 1 has no place for `stop_with_server` and form 2 none for `connect_timeout`."""
    target = Target.parse("postgresql://calu_owner:s3cret@127.0.0.1:5433/calu?connect_timeout=10")
    block = DockerBlock(port=5433, data=VOLUME_DATA, stop_with_server=True)
    with pytest.raises(TargetError, match="connect_timeout") as refused:
        target.model_copy(update={"docker": block}).dump()
    assert "s3cret" not in str(refused.value)
