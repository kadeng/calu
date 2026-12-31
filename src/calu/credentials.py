"""Encrypted store for database credentials (agent/records/PLAN.md D12).

The store is one JSON file, by default `~/.config/calu/credentials.json` (directory mode 0700,
file mode 0600). It maps a credential name (`user`, `db-admin`) to an encrypted secret, usually
a PostgreSQL connection URL:

    password ──Argon2id(salt, t, m, p)──► 32-byte key
    secret ──AES-256-GCM(key, nonce, associated data = name)──► ciphertext

File format (version 1):

    {"version": 1,
     "entries": {"user": {"kdf": "argon2id", "time_cost": 3, "memory_cost": 65536,
                          "parallelism": 4, "salt": "<base64>", "nonce": "<base64>",
                          "ciphertext": "<base64>"}}}

An entry can also be stored **unprotected** (`calu credential set <name> --no-password`), and
then only the file's permissions protect it:

    {"version": 1, "entries": {"user": {"kdf": "none", "secret": "<base64>"}}}

That is the trade every database client makes with `~/.pgpass`. Calu offers it because a
password that must be typed for every `calu sessions` is often removed altogether. The cost is
stated where the choice is made and reported by `calu doctor`: anyone who
can read the file -- another process of the same user, a backup, a synchronised dotfile
directory -- has the credential. calu stores its two logins this way when the calu user password
is empty (agent/records/PLAN.md D265).

The name is the associated data of the encryption, so an entry copied under another name does
not decrypt. Decrypted secrets are returned as `bytearray`, so callers can overwrite them with
`wipe` once they are no longer needed. Python and the libraries used here may keep further
copies in memory; 45923e43:agent/records/PLAN.md §5 explains why that is accepted.
"""

import base64
import json
import os
import secrets
import tempfile
from dataclasses import dataclass
from pathlib import Path

from argon2.exceptions import HashingError
from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FILE_VERSION = 1


def default_path() -> Path:
    """Return the default location of the credential store.

    Returns:
        `$XDG_CONFIG_HOME/calu/credentials.json`, or `~/.config/calu/credentials.json` if
        `XDG_CONFIG_HOME` is not set.
    """
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "calu" / "credentials.json"


class CredentialError(Exception):
    """Base class of the errors of this module."""


class WrongPassword(CredentialError):
    """The password does not decrypt the entry (or the entry was modified)."""


class UnknownCredential(CredentialError):
    """The store has no entry of that name."""


class CorruptStore(CredentialError):
    """The store file is not valid JSON or does not have the expected format."""


@dataclass(frozen=True)
class KdfParams:
    """Argon2id cost parameters.

    The defaults (3 passes, 64 MiB, 4 lanes) take roughly 0.1-0.5 s on current machines.
    Tests use smaller values to stay fast.
    """

    time_cost: int = 3
    memory_cost: int = 64 * 1024
    """Memory in KiB."""
    parallelism: int = 4


def wipe(buffer: bytearray) -> None:
    """Overwrite a secret in place with zero bytes.

    Args:
        buffer: The secret; its length is unchanged, every byte becomes 0.
    """
    buffer[:] = bytes(len(buffer))


def _as_bytes(value: str | bytes | bytearray) -> bytes:
    """Convert a password or secret to bytes (UTF-8 for strings).

    Args:
        value: The value.

    Returns:
        The value as bytes (a copy for `bytearray`).
    """
    return value.encode() if isinstance(value, str) else bytes(value)


def _derive_key(password: str | bytes | bytearray, salt: bytes, params: KdfParams) -> bytes:
    """Derive a 32-byte AES key from a password with Argon2id.

    Args:
        password: The password.
        salt: A random salt of at least 16 bytes.
        params: The Argon2id cost parameters.

    Returns:
        The key.

    Raises:
        HashingError: If Argon2 refuses the salt or a cost parameter.
        OverflowError: If a cost parameter does not fit Argon2's integers.
    """
    return hash_secret_raw(
        secret=_as_bytes(password),
        salt=salt,
        time_cost=params.time_cost,
        memory_cost=params.memory_cost,
        parallelism=params.parallelism,
        hash_len=32,
        type=Type.ID,
    )


def encrypt_entry(
    name: str, secret: str | bytes | bytearray, password: str | bytes | bytearray, kdf: KdfParams
) -> dict[str, object]:
    """Encrypt one secret into an entry of the store's format (`kdf` "argon2id").

    The name is the associated data, so the entry decrypts only under the same name.
    `calu.keys` stores the same entries in the database.

    Args:
        name: The entry's name.
        secret: The secret.
        password: The password the entry will need.
        kdf: The Argon2id cost parameters, recorded in the entry.

    Returns:
        The entry: kdf, cost parameters, salt, nonce and ciphertext (base64), as JSON values.
    """
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    key = _derive_key(password, salt, kdf)
    ciphertext = AESGCM(key).encrypt(nonce, _as_bytes(secret), name.encode())
    return {
        "kdf": "argon2id",
        "time_cost": kdf.time_cost,
        "memory_cost": kdf.memory_cost,
        "parallelism": kdf.parallelism,
        "salt": base64.b64encode(salt).decode(),
        "nonce": base64.b64encode(nonce).decode(),
        "ciphertext": base64.b64encode(ciphertext).decode(),
    }


def plain_entry(secret: str | bytes | bytearray) -> dict[str, object]:
    """Build an unprotected entry of the store's format (`kdf` "none").

    Args:
        secret: The secret.

    Returns:
        The entry: the secret in base64, not encrypted. Only the mode of the file it is
        written to protects it.
    """
    return {"kdf": "none", "secret": base64.b64encode(_as_bytes(secret)).decode()}


def check_entry(entry: object) -> dict[str, object]:
    """Check that a value has the shape of a store entry, without decrypting it.

    For an entry that arrives from another machine (`calu credential set user --entry`):
    an encrypted entry can only be opened with its password, so only its fields are
    checked here.

    Args:
        entry: The value, as read from JSON.

    Returns:
        The entry, unchanged.

    Raises:
        CorruptStore: If it is not an object, its `kdf` is neither "argon2id" nor "none", a
            field is missing or is not base64, or a cost parameter is not a positive integer.
    """
    if not isinstance(entry, dict):
        raise CorruptStore("the entry is no JSON object")
    kdf = entry.get("kdf")
    if kdf == "none":
        fields, numbers = ("secret",), ()
    elif kdf == "argon2id":
        fields = ("salt", "nonce", "ciphertext")
        numbers = ("time_cost", "memory_cost", "parallelism")
    else:
        raise CorruptStore(f"the entry has an unknown kdf {kdf!r}")
    for key in fields:
        value = entry.get(key)
        try:
            decoded = base64.b64decode(value, validate=True) if isinstance(value, str) else b""
        except ValueError:
            decoded = b""
        if not decoded:
            raise CorruptStore(f"the entry's field {key!r} is missing or not base64")
    for key in numbers:
        value = entry.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise CorruptStore(f"the entry's field {key!r} is not a positive integer")
    return entry


def decrypt_entry(
    name: str, entry: dict[str, object], password: str | bytes | bytearray
) -> bytearray:
    """Decrypt an encrypted entry (`encrypt_entry`) with its password.

    Args:
        name: The entry's name; it must be the name the entry was encrypted under.
        entry: The entry.
        password: The password.

    Returns:
        The secret. The caller should `wipe` it after use.

    Raises:
        WrongPassword: If the password is wrong, or the entry or its name was changed.
        CorruptStore: If the entry is not an "argon2id" entry, lacks a field, or holds a
            value the algorithms refuse, such as a salt or nonce that is too short.
    """
    try:
        if entry["kdf"] != "argon2id":
            raise CorruptStore(f"{name}: unknown kdf {entry['kdf']!r}")
        params = KdfParams(
            time_cost=int(entry["time_cost"]),  # type: ignore[arg-type]
            memory_cost=int(entry["memory_cost"]),  # type: ignore[arg-type]
            parallelism=int(entry["parallelism"]),  # type: ignore[arg-type]
        )
        salt = base64.b64decode(str(entry["salt"]))
        nonce = base64.b64decode(str(entry["nonce"]))
        ciphertext = base64.b64decode(str(entry["ciphertext"]))
    except (KeyError, ValueError, TypeError) as exc:
        raise CorruptStore(f"{name}: {exc}") from exc
    try:
        key = _derive_key(password, salt, params)
    except (HashingError, OverflowError) as exc:
        raise CorruptStore(f"{name}: {exc}") from exc
    try:
        return bytearray(AESGCM(key).decrypt(nonce, ciphertext, name.encode()))
    except InvalidTag as exc:
        raise WrongPassword(name) from exc
    except (ValueError, OverflowError) as exc:
        raise CorruptStore(f"{name}: {exc}") from exc


class CredentialStore:
    """Reads and writes the encrypted credential file.

    Every method reads the file anew, so several processes see each other's changes. Writes
    replace the file atomically (write a temporary file, then rename).
    """

    def __init__(self, path: Path | None = None, kdf: KdfParams | None = None) -> None:
        """Create a store object; the file is not touched until a method needs it.

        Args:
            path: The store file; None uses `default_path()`.
            kdf: Argon2id parameters for new entries; None uses `KdfParams()`. Existing entries
                keep the parameters they were written with.
        """
        self.path = path or default_path()
        self.kdf = kdf or KdfParams()

    def _read(self) -> dict[str, dict[str, object]]:
        """Read all entries of the file.

        Returns:
            The entries by name; empty if the file does not exist.

        Raises:
            CorruptStore: If the file is not UTF-8 text, is not valid JSON or has an unknown
                format.
            OSError: If the file exists but cannot be read.
        """
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except ValueError as exc:  # UnicodeDecodeError or json.JSONDecodeError
            raise CorruptStore(f"{self.path}: {exc}") from exc
        if not isinstance(data, dict) or data.get("version") != FILE_VERSION:
            raise CorruptStore(f"{self.path}: unknown format")
        entries = data.get("entries")
        if not isinstance(entries, dict):
            raise CorruptStore(f"{self.path}: no entries")
        return entries

    def _write(self, entries: dict[str, dict[str, object]]) -> None:
        """Replace the file with the given entries.

        Creates the directory with mode 0700 if needed; the file gets mode 0600.

        Args:
            entries: All entries by name.

        Raises:
            OSError: If the directory or file cannot be written.
        """
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        text = json.dumps({"version": FILE_VERSION, "entries": entries}, indent=2)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".credentials-")
        try:
            os.chmod(tmp, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text + "\n")
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def names(self) -> list[str]:
        """Return the names of all stored credentials.

        Returns:
            The names, sorted.

        Raises:
            CorruptStore: If the file has an unknown format.
            OSError: If the file exists but cannot be read.
        """
        return sorted(self._read())

    def __contains__(self, name: object) -> bool:
        """Tell whether an entry of this name exists.

        Args:
            name: The credential name.

        Returns:
            True if the store has the entry.

        Raises:
            CorruptStore: If the file has an unknown format.
            OSError: If the file exists but cannot be read.
        """
        return name in self._read()

    def needs_password(self, name: str) -> bool:
        """Tell whether `load` of this entry needs a password.

        A caller asks this **before** prompting: an unprotected entry (`save` with
        `password=None`) is read without one, and prompting for a password that is then thrown
        away would teach the user that the prompt means nothing.

        Args:
            name: The credential name.

        Returns:
            True if the entry is encrypted, False if it is unprotected.

        Raises:
            UnknownCredential: If there is no entry `name`.
            CorruptStore: If the file has an unknown format.
            OSError: If the file cannot be read.
        """
        entries = self._read()
        if name not in entries:
            raise UnknownCredential(name)
        return entries[name].get("kdf") != "none"

    def save(
        self,
        name: str,
        secret: str | bytes | bytearray,
        password: str | bytes | bytearray | None,
    ) -> None:
        """Store `secret` as `name`, encrypted under `password` or protected by the file mode.

        An existing entry of the same name is replaced; other entries are kept.

        Args:
            name: The credential name, e.g. "user" or "db-admin". Must not be empty.
            secret: The secret, e.g. a connection URL.
            password: The password that will be needed to decrypt it; a blank one is a
                password like any other (the entry is encrypted, and `load` needs it).
                `None` writes the secret **unprotected** (base64, no encryption), so that
                `load` returns it without asking anything. Only the file's mode (0600) and the
                directory's (0700) then stand between the secret and another process of the
                same user. See the module docstring.

        Raises:
            ValueError: If `name` is empty.
            CorruptStore: If the existing file has an unknown format.
            OSError: If the file cannot be read or written.
        """
        if not name:
            raise ValueError("name must not be empty")
        if password is None:
            entries = self._read()
            entries[name] = plain_entry(secret)
            self._write(entries)
            return
        encrypted = encrypt_entry(name, secret, password, self.kdf)
        entries = self._read()
        entries[name] = encrypted
        self._write(entries)

    def put_entry(self, name: str, entry: object) -> None:
        """Store an entry that was built elsewhere, as it is.

        It serves a login that another machine encrypted with its user password (`calu container
        join` sends it to a container). Nothing is decrypted: an encrypted entry is checked for its
        fields only (`check_entry`), and the password is asked when a command first uses it.
        An existing entry of the same name is replaced; other entries are kept.

        Args:
            name: The credential name. It must be the name the entry was encrypted under,
                or the entry will not decrypt. Must not be empty.
            entry: The entry, as read from JSON.

        Raises:
            ValueError: If `name` is empty.
            CorruptStore: If the entry has not the shape of a store entry, or the existing
                file has an unknown format.
            OSError: If the file cannot be read or written.
        """
        if not name:
            raise ValueError("name must not be empty")
        checked = check_entry(entry)
        entries = self._read()
        entries[name] = checked
        self._write(entries)

    def load(self, name: str, password: str | bytes | bytearray | None = None) -> bytearray:
        """Return the secret of the entry `name`, decrypting it with `password` if it has one.

        Args:
            name: The credential name.
            password: The password the entry was saved with, or None for an unprotected entry.
                A password given for an unprotected entry is ignored, and `needs_password` says
                beforehand which kind an entry is.

        Returns:
            The secret. The caller should `wipe` it after use.

        Raises:
            UnknownCredential: If there is no entry `name`.
            WrongPassword: If the password is wrong or the entry was modified.
            CorruptStore: If the file or the entry has an unknown format or is damaged, or if
                an encrypted entry is read without a password.
            OSError: If the file cannot be read.
        """
        entries = self._read()
        if name not in entries:
            raise UnknownCredential(name)
        entry = entries[name]
        if entry.get("kdf") == "none":
            try:
                return bytearray(base64.b64decode(str(entry["secret"]), validate=True))
            except (KeyError, ValueError, TypeError) as exc:
                raise CorruptStore(f"{name}: {exc}") from exc
        if password is None:
            raise CorruptStore(f"{name} is encrypted and was read without a password")
        return decrypt_entry(name, entry, password)

    def remove(self, name: str) -> bool:
        """Delete the entry `name`.

        Args:
            name: The credential name.

        Returns:
            True if the entry existed.

        Raises:
            CorruptStore: If the file has an unknown format.
            OSError: If the file cannot be read or written.
        """
        entries = self._read()
        if name not in entries:
            return False
        del entries[name]
        self._write(entries)
        return True
