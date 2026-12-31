"""Checker keys through the database.

Design: 45923e43:agent/records/notes/dev-containers-design.md, section 14.

The checkers' provider keys can be rows of the table `secrets` instead of lines of each
machine's env file. A row holds what an entry of the credential store holds: the key
encrypted with a key derived from the calu user password (Argon2id, AES-GCM, the name as
associated data; `calu.credentials.encrypt_entry`). Only the name is plain text.

    calu keys set NAME ──► encrypt with the user password ──► row of `secrets`
    calu run / calu serve: login + user password ──► decrypt in memory ──► os.environ
                                                     (names hidden from Claude Code)

The rules this module keeps:

- Only `ACCEPTED_NAMES` are stored and loaded: `ANTHROPIC_API_KEY` and the names of
  `calu.config.PROVIDER_KEYS`. No base URL and no other variable.
- Without a user password nothing is stored (`NoPassword`).
- A row that does not decrypt with the user password is refused and named, never used.
- Order of sources: the process environment, then the machine's env file, then the
  database (`load`). A key already set is never replaced.
- Decrypted keys stay in memory; nothing here writes them to a file.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg.types.json import Jsonb

from calu.config import PROVIDER_KEYS, load_secrets, user_env_file
from calu.credentials import (
    CorruptStore,
    KdfParams,
    WrongPassword,
    decrypt_entry,
    encrypt_entry,
    wipe,
)
from calu.db import Db
from calu.db.connection import open_stored
from calu.db.target import Target

ACCEPTED_NAMES = frozenset({"ANTHROPIC_API_KEY"}) | PROVIDER_KEYS
"""The names a row may have: `ANTHROPIC_API_KEY` and `calu.config.PROVIDER_KEYS`."""

Password = str | bytes | bytearray
"""The calu user password, as typed."""


class KeysError(Exception):
    """A key that cannot be stored as asked; the message says why."""


class NoPassword(KeysError):
    """The login has no user password, so there is nothing to encrypt a key with."""


def no_password_message(env_file: Path | None = None) -> str:
    """Say why a store without a user password keeps no keys in the database.

    Args:
        env_file: The env file to name; None uses `calu.config.user_env_file()`.

    Returns:
        The sentence, with the env file and the command that sets a password.
    """
    path = env_file or user_env_file()
    return (
        "this calu login has no user password, so calu keeps no keys in the database: there "
        f"is nothing to encrypt them with. Put the key into {path} on each machine instead, "
        "or choose a user password with `calu setup --set-password`."
    )


def check_name(name: str) -> str:
    """Check that a name is one of `ACCEPTED_NAMES`.

    Args:
        name: The variable name as given.

    Returns:
        The name.

    Raises:
        KeysError: If the name is not accepted; the message lists the accepted ones.
    """
    if name not in ACCEPTED_NAMES:
        raise KeysError(
            f"{name!r} is no provider key calu keeps in the database; the names are "
            f"{', '.join(sorted(ACCEPTED_NAMES))}. A base URL or another variable stays in "
            "the machine's env file."
        )
    return name


def seal(
    name: str, value: str, password: Password, kdf: KdfParams | None = None
) -> dict[str, object]:
    """Encrypt one key for a row of `secrets`.

    Args:
        name: The key's name; it is the associated data of the encryption.
        value: The key.
        password: The calu user password; must not be empty.
        kdf: Argon2id cost parameters; None uses `KdfParams()` (tests pass small ones).

    Returns:
        The entry, in the credential store's format.

    Raises:
        NoPassword: If the password is empty.
    """
    if not password:
        raise NoPassword(no_password_message())
    return encrypt_entry(name, value, password, kdf or KdfParams())


def unseal(name: str, entry: Mapping[str, object], password: Password) -> str:
    """Decrypt the entry of one row.

    Args:
        name: The row's name.
        entry: The row's entry.
        password: The calu user password.

    Returns:
        The key.

    Raises:
        WrongPassword: If the entry does not decrypt with the password under this name (another
            password, or a changed or moved row).
        CorruptStore: If the entry is not in the expected format.
    """
    secret = decrypt_entry(name, dict(entry), password)
    try:
        return secret.decode()
    except UnicodeDecodeError as exc:
        raise CorruptStore(f"{name}: the key is no text") from exc
    finally:
        wipe(secret)


@dataclass(frozen=True)
class StoredKey:
    """A row of `secrets` as `calu keys list` shows it: never the value."""

    name: str
    set_at: datetime
    set_by: str

    def line(self) -> str:
        """Render the row as one line.

        Returns:
            The name, when it was set and by whom.
        """
        return f"{self.name}  set {self.set_at:%Y-%m-%d %H:%M %Z} by {self.set_by}"


async def store(
    db: Db, name: str, value: str, password: Password, by: str, kdf: KdfParams | None = None
) -> None:
    """Store a key encrypted, replacing a row of the same name.

    Side effects: inserts or updates a row of `secrets`; the audit trigger records the
    encrypted entry and announces `config_changed`.

    Args:
        db: A connection with the user login.
        name: The key's name (`check_name`).
        value: The key; surrounding white space is removed.
        password: The calu user password.
        by: Who sets it, e.g. "cli:ada@host"; not empty.
        kdf: Argon2id cost parameters; None uses the defaults.

    Raises:
        KeysError: If the name is not accepted, the value is empty, or `by` is empty.
        NoPassword: If the password is empty.
        psycopg.Error: On database errors.
    """
    check_name(name)
    clean = value.strip()
    if not clean:
        raise KeysError(f"{name}: the value is empty; nothing was stored")
    if not by:
        raise KeysError("a key needs the name of who sets it")
    entry = seal(name, clean, password, kdf)
    await db.execute(
        "INSERT INTO secrets (name, entry, set_by) VALUES (%s, %s, %s)"
        " ON CONFLICT (name) DO UPDATE SET entry = excluded.entry, set_at = now(),"
        " set_by = excluded.set_by",
        (name, Jsonb(entry), by),
    )


async def listed(db: Db) -> list[StoredKey]:
    """List the stored keys without their values.

    Args:
        db: A connection with read access to `secrets`.

    Returns:
        The rows, by name.

    Raises:
        psycopg.Error: On database errors.
    """
    rows = await db.all("SELECT name, set_at, set_by FROM secrets ORDER BY name")
    return [StoredKey(*row) for row in rows]


async def remove(db: Db, name: str) -> bool:
    """Remove the row of a key.

    Side effects: deletes the row; the audit trigger records it.

    Args:
        db: A connection with the user login.
        name: The key's name.

    Returns:
        True if there was such a row.

    Raises:
        psycopg.Error: On database errors.
    """
    row = await db.one("DELETE FROM secrets WHERE name = %s RETURNING name", (name,))
    return row is not None


async def rows(db: Db) -> list[tuple[str, dict[str, object]]]:
    """Read the encrypted rows.

    Args:
        db: A connection with read access to `secrets`.

    Returns:
        (name, entry) per row, by name; empty in a database whose schema has no `secrets`
        table yet (`calu setup` adds it).

    Raises:
        psycopg.Error: On database errors.
    """
    if not await db.scalar("SELECT to_regclass('secrets') IS NOT NULL"):
        return []
    found = await db.all("SELECT name, entry FROM secrets ORDER BY name")
    return [(str(name), dict(entry)) for name, entry in found]


def env_file_keys(env_file: Path | None = None) -> dict[str, str]:
    """Read the provider keys of the machine's env file, for `calu keys import`.

    Args:
        env_file: The env file; None uses `calu.config.user_env_file()`.

    Returns:
        The variables of `ACCEPTED_NAMES` with a value that is not blank, by name. Empty if
        the file does not exist. Other variables of the file are left out.
    """
    path = env_file or user_env_file()
    if not path.is_file():
        return {}
    values = dotenv_values(path)
    return {
        name: value.strip()
        for name, value in sorted(values.items())
        if name in ACCEPTED_NAMES and value is not None and value.strip()
    }


@dataclass
class Reencrypted:
    """What `reencrypt` did."""

    done: list[str] = field(default_factory=list)
    """The names encrypted again with the new password."""
    refused: list[str] = field(default_factory=list)
    """The names whose rows did not decrypt with the old password; they were left as they are."""


async def reencrypt(
    db: Db, old: Password, new: Password, kdf: KdfParams | None = None
) -> Reencrypted:
    """Encrypt every row again with a new user password (`calu setup --set-password`).

    The rows are decrypted with the old password and encrypted with the new one; then all of
    them are updated in one transaction. A row that does not decrypt with the old password
    stays as it is. `set_at` and `set_by` stay, because the key did not change.

    Side effects: updates the `entry` of the rows; the audit trigger records each update.

    Args:
        db: A connection that may update `secrets` (the owner's or the user login).
        old: The user password the rows were encrypted with.
        new: The new user password; must not be empty.
        kdf: Argon2id cost parameters for the new entries; None uses the defaults.

    Returns:
        The names done and refused.

    Raises:
        NoPassword: If the new password is empty.
        psycopg.Error: On database errors.
    """
    if not new:
        raise NoPassword(no_password_message())
    outcome = Reencrypted()
    updates: list[tuple[Jsonb, str]] = []
    for name, entry in await rows(db):
        try:
            value = unseal(name, entry, old)
        except WrongPassword, CorruptStore:
            outcome.refused.append(name)
            continue
        updates.append((Jsonb(seal(name, value, new, kdf)), name))
        outcome.done.append(name)
    if updates:
        async with db.exclusive() as conn, conn.transaction():
            for update in updates:
                await conn.execute(b"UPDATE secrets SET entry = %s WHERE name = %s", update)
    return outcome


@dataclass
class DatabaseKeys:
    """The keys a process read from the database, decrypted, and what it could not use."""

    values: dict[str, str] = field(default_factory=dict)
    """The decrypted keys by name. Held in memory only."""
    refused: list[str] = field(default_factory=list)
    """Rows that did not decrypt with the user password."""
    unknown: list[str] = field(default_factory=list)
    """Rows whose name is not in `ACCEPTED_NAMES`."""
    locked: list[str] = field(default_factory=list)
    """Rows that were not decrypted because the login has no user password."""
    error: str = ""
    """Why the rows could not be read at all; "" when they were."""

    def notes(self, env_file: Path | None = None) -> list[str]:
        """Say what of the database's keys is not used, and why.

        Args:
            env_file: The env file to name; None uses `calu.config.user_env_file()`.

        Returns:
            One sentence per problem, naming the keys; empty when every row was used.
        """
        said: list[str] = []
        if self.error:
            said.append(f"the provider keys of the database were not read: {self.error}")
        for name in self.refused:
            said.append(
                f"the key {name} in the database does not decrypt with the calu user password "
                "(set with another password, or changed), so it is not used; `calu keys set "
                f"{name}` stores it again"
            )
        for name in self.unknown:
            said.append(f"the row {name} of the database's keys is no provider key; not used")
        if self.locked:
            said.append(
                f"the database holds provider keys ({', '.join(self.locked)}), but "
                + no_password_message(env_file)
            )
        return said


def decrypt_rows(
    found: Sequence[tuple[str, Mapping[str, object]]], password: Password
) -> DatabaseKeys:
    """Decrypt the rows of `secrets` with the user password, in memory.

    Args:
        found: (name, entry) per row (`rows`).
        password: The calu user password; empty when the login has none.

    Returns:
        The decrypted keys of accepted names. A row of another name is listed in `unknown`,
        one that does not decrypt in `refused`, and without a password every accepted row
        in `locked`.
    """
    result = DatabaseKeys()
    for name, entry in found:
        if name not in ACCEPTED_NAMES:
            result.unknown.append(name)
        elif not password:
            result.locked.append(name)
        else:
            try:
                result.values[name] = unseal(name, entry, password)
            except WrongPassword, CorruptStore:
                result.refused.append(name)
    return result


async def fetch(login: Target | str | bytes | bytearray, password: Password) -> DatabaseKeys:
    """Read and decrypt the database's keys with a connection of their own.

    Side effects: opens one connection with the login (`calu.db.connection.open_stored`,
    which starts a stopped local database) and closes it.

    Args:
        login: The user login.
        password: The calu user password; empty when the login has none.

    Returns:
        The keys. A database error is not raised: it is in `error`, and no key is loaded.
    """
    try:
        conn = await open_stored(login)
        try:
            found = await rows(Db(conn))
        finally:
            await conn.close()
    except psycopg.Error as exc:
        lines = str(exc).strip().splitlines()
        return DatabaseKeys(error=lines[0] if lines else type(exc).__name__)
    return decrypt_rows(found, password)


def load(database: Mapping[str, str], env_file: Path | None = None) -> set[str]:
    """Load the checker keys into `os.environ`: environment, then env file, then database.

    The env file is loaded by `calu.config.load_secrets`, which keeps what is set already.
    Then each key of the database is set where the variable is still unset or empty.

    Args:
        database: The decrypted keys of the database (`DatabaseKeys.values`).
        env_file: The env file; None uses `calu.config.user_env_file()`.

    Returns:
        The names Claude Code must not see: those of `load_secrets` and every name of
        `database`, used or not.
    """
    hidden = load_secrets(env_file)
    for name, value in database.items():
        if not os.environ.get(name):
            os.environ[name] = value
    return hidden | set(database)


@dataclass(frozen=True)
class KeySource:
    """Where the key a process uses for one name comes from, for `calu doctor --keys`."""

    name: str
    source: str
    """"environment", "env file" or "database"."""
    unused: tuple[str, ...] = ()
    """The later sources that hold the name too and are not used."""


def key_sources(
    environ: Mapping[str, str],
    file_values: Mapping[str, str | None],
    database: Iterable[str],
) -> list[KeySource]:
    """Say for each accepted name that is set where its key comes from.

    `environ` is the environment after the env file was loaded into it (as every calu
    command does). A name whose value there equals the env file's counts as from the file.

    Args:
        environ: The process environment.
        file_values: The variables of the env file.
        database: The names the database holds and that decrypt.

    Returns:
        One entry per name of `ACCEPTED_NAMES` that some source holds, by name. A name that
        only the env file holds has none if `environ` has it empty: the env file does not
        replace a variable that is set, so no key is used.
    """
    in_database = set(database)
    found: list[KeySource] = []
    for name in sorted(ACCEPTED_NAMES):
        value = environ.get(name) or ""
        in_file = bool(file_values.get(name))
        if value and not (in_file and file_values.get(name) == value):
            source = "environment"
            unused = (
                *(["env file"] if in_file else []),
                *(["database"] if name in in_database else []),
            )
        elif value:
            source = "env file"
            unused = ("database",) if name in in_database else ()
        elif name in in_database:
            source, unused = "database", ()
        else:
            continue
        found.append(KeySource(name, source, tuple(unused)))
    return found
