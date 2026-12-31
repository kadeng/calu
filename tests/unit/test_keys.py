"""Checker keys through the database, without a database (`calu.keys`).

The design is section 14 of
`45923e43:agent/records/notes/dev-containers-design.md`; the rows and their
audit entries are tested in `tests/db/test_keys_db.py`. Every key here is made up. The tests
write temporary env files under pytest's `tmp_path`, and print nothing they read. `keys.load`
writes `os.environ`; its test registers each name with `monkeypatch` first, so that every
variable is restored or removed afterwards.
"""

import contextlib
import io
import os
from collections.abc import AsyncGenerator, Sequence
from pathlib import Path
from typing import Any

import pytest

from calu import cli, keys, logins
from calu.config import PROVIDER_KEYS, user_env_file
from calu.credentials import CredentialStore, WrongPassword, encrypt_entry
from calu.db.target import Target
from tests.conftest import TEST_KDF

FAKE = "sk-test-not-a-real-key-0001"
"""A made-up key."""


def test_the_tests_do_not_use_the_env_file_of_whoever_runs_them() -> None:
    """`tests/conftest.py` points calu at a configuration directory that does not exist, so
    `cli.main` in a test loads no real key. The test reads no file."""
    assert user_env_file() == Path("/nonexistent/calu-tests/config/calu/.env")
    assert not user_env_file().exists()


def test_a_key_is_encrypted_in_the_credential_stores_format_and_decrypts_again() -> None:
    """14.2: a row holds what an entry of the credential store holds; nothing in plain text."""
    entry = keys.seal("ANTHROPIC_API_KEY", FAKE, "user-pw", TEST_KDF)
    assert set(entry) == set(encrypt_entry("X", "y", "pw", TEST_KDF))
    assert entry["kdf"] == "argon2id"
    assert FAKE not in repr(entry)
    assert keys.unseal("ANTHROPIC_API_KEY", entry, "user-pw") == FAKE


def test_a_changed_moved_or_foreign_row_is_refused_and_named() -> None:
    """14.2: the encryption authenticates; a row that does not decrypt is never used."""
    entry = keys.seal("MISTRAL_API_KEY", FAKE, "user-pw", TEST_KDF)
    text = str(entry["ciphertext"])
    changed = dict(entry, ciphertext=("B" if text[0] == "A" else "A") + text[1:])
    foreign = keys.seal("OPENAI_API_KEY", "planted", "not-the-password", TEST_KDF)
    with pytest.raises(WrongPassword):
        keys.unseal("MISTRAL_API_KEY", changed, "user-pw")
    with pytest.raises(WrongPassword):
        keys.unseal("GROQ_API_KEY", entry, "user-pw")  # moved to another name
    found = keys.decrypt_rows(
        [
            ("GROQ_API_KEY", entry),
            ("MISTRAL_API_KEY", entry),
            ("OPENAI_API_KEY", foreign),
            ("PATH", entry),
        ],
        "user-pw",
    )
    assert found.values == {"MISTRAL_API_KEY": FAKE}
    assert found.refused == ["GROQ_API_KEY", "OPENAI_API_KEY"]
    assert found.unknown == ["PATH"]
    notes = found.notes(Path("/x/.env"))
    assert any("GROQ_API_KEY" in note and "does not decrypt" in note for note in notes)
    assert not any(FAKE in note for note in notes)


def test_only_anthropic_and_the_provider_keys_are_accepted() -> None:
    """14.2: no base URL and no other variable comes from the database."""
    assert keys.ACCEPTED_NAMES == PROVIDER_KEYS | {"ANTHROPIC_API_KEY"}
    for name in keys.ACCEPTED_NAMES:
        assert keys.check_name(name) == name
    for name in ("ANTHROPIC_BASE_URL", "MISTRAL_BASE_URL", "CALU_CLAUDE_PATH", "PATH", ""):
        with pytest.raises(keys.KeysError):
            keys.check_name(name)


def test_the_environment_wins_over_the_env_file_and_both_over_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """14.2, order of sources; every name of the database is hidden from Claude Code."""
    env_file = tmp_path / ".env"
    env_file.write_text("MISTRAL_API_KEY=from-file\nGROQ_API_KEY=from-file\n", encoding="utf-8")
    monkeypatch.setenv("MISTRAL_API_KEY", "from-env")
    for name in ("GROQ_API_KEY", "ANTHROPIC_API_KEY"):
        # setenv first, so that monkeypatch removes what `keys.load` sets after the test.
        monkeypatch.setenv(name, "placeholder")
        monkeypatch.delenv(name)
    database = {
        "MISTRAL_API_KEY": "from-db",
        "GROQ_API_KEY": "from-db",
        "ANTHROPIC_API_KEY": "from-db",
    }
    hidden = keys.load(database, env_file)
    assert os.environ["MISTRAL_API_KEY"] == "from-env"
    assert os.environ["GROQ_API_KEY"] == "from-file"
    assert os.environ["ANTHROPIC_API_KEY"] == "from-db"
    assert {"MISTRAL_API_KEY", "GROQ_API_KEY", "ANTHROPIC_API_KEY"} <= hidden


def test_doctor_names_the_source_of_each_key() -> None:
    """14.3: `calu doctor --keys` says where each key comes from."""
    sources = keys.key_sources(
        {"MISTRAL_API_KEY": "own", "GROQ_API_KEY": "file-value"},
        {"MISTRAL_API_KEY": "file-value", "GROQ_API_KEY": "file-value"},
        ["GROQ_API_KEY", "OPENAI_API_KEY"],
    )
    assert [(s.name, s.source, s.unused) for s in sources] == [
        ("GROQ_API_KEY", "env file", ("database",)),
        ("MISTRAL_API_KEY", "environment", ("env file",)),
        ("OPENAI_API_KEY", "database", ()),
    ]


def test_import_reads_only_the_provider_keys_of_the_env_file(tmp_path: Path) -> None:
    """14.3: `calu keys import` takes provider keys, never a base URL or another variable."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "ANTHROPIC_API_KEY=a-key\nANTHROPIC_BASE_URL=http://x\nGROQ_API_KEY=\nOTHER=1\n",
        encoding="utf-8",
    )
    assert keys.env_file_keys(env_file) == {"ANTHROPIC_API_KEY": "a-key"}
    assert keys.env_file_keys(tmp_path / "missing") == {}


def test_without_a_password_nothing_is_encrypted_or_decrypted() -> None:
    """14.2: without a user password a key is not stored, and the database's are not used."""
    with pytest.raises(keys.NoPassword):
        keys.seal("ANTHROPIC_API_KEY", FAKE, "", TEST_KDF)
    entry = keys.seal("ANTHROPIC_API_KEY", FAKE, "user-pw", TEST_KDF)
    found = keys.decrypt_rows([("ANTHROPIC_API_KEY", entry)], "")
    assert found.values == {} and found.locked == ["ANTHROPIC_API_KEY"]
    assert any("no user password" in note for note in found.notes())


def test_keys_set_refuses_a_login_without_a_password_and_names_the_env_file(
    monkeypatch: pytest.MonkeyPatch, store: CredentialStore, capsys: pytest.CaptureFixture[str]
) -> None:
    """14.2: `calu keys set` on a store without a user password refuses before it asks."""
    login = Target.parse(b"postgresql://calu_admin:gen@db.example.org/calu")
    store.save(logins.USER, bytearray(login.dump()), None)
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{FAKE}\n"))
    assert cli.main(["keys", "set", "ANTHROPIC_API_KEY"], store_factory=lambda: store) == 1
    err = capsys.readouterr().err
    assert "no user password" in err and ".env" in err and FAKE not in err


def test_keys_set_refuses_a_name_that_is_no_provider_key(
    monkeypatch: pytest.MonkeyPatch, store: CredentialStore, capsys: pytest.CaptureFixture[str]
) -> None:
    """14.2: the name is checked before anything is asked."""
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.main(["keys", "set", "ANTHROPIC_BASE_URL"], store_factory=lambda: store) == 1
    assert "no provider key" in capsys.readouterr().err


class _Conn:
    """A stand-in for the raw connection in `Db.exclusive`: records the updates."""

    def __init__(self, table: dict[str, dict[str, Any]]) -> None:
        """Keep the table to update.

        Args:
            table: Name to entry.
        """
        self.table = table

    def transaction(self) -> contextlib.AbstractAsyncContextManager[None]:
        """Return a transaction that does nothing.

        Returns:
            An async context manager.
        """
        return contextlib.nullcontext()  # type: ignore[return-value]

    async def execute(self, _statement: bytes, params: Sequence[Any]) -> None:
        """Apply one `UPDATE secrets SET entry = %s WHERE name = %s`.

        Args:
            _statement: The SQL (not parsed).
            params: (Jsonb of the new entry, name).
        """
        self.table[params[1]] = params[0].obj


class _FakeDb:
    """The part of `calu.db.Db` that `calu.keys.reencrypt` uses, on a dict."""

    def __init__(self, table: dict[str, dict[str, Any]]) -> None:
        """Keep the table.

        Args:
            table: Name to entry.
        """
        self.table = table

    async def scalar(self, _statement: str) -> bool:
        """Say that the table exists.

        Args:
            _statement: The SQL (not parsed).

        Returns:
            True.
        """
        return True

    async def all(self, _statement: str) -> list[tuple[str, dict[str, Any]]]:
        """Return the rows by name.

        Args:
            _statement: The SQL (not parsed).

        Returns:
            (name, entry) per row.
        """
        return sorted(self.table.items())

    @contextlib.asynccontextmanager
    async def exclusive(self) -> AsyncGenerator[_Conn]:
        """Hand out the stand-in connection.

        Yields:
            The connection.
        """
        yield _Conn(self.table)


@pytest.mark.anyio
async def test_a_new_password_encrypts_every_row_again() -> None:
    """14.3: `calu setup --set-password` encrypts the rows again; a foreign row stays."""
    table = {
        "ANTHROPIC_API_KEY": keys.seal("ANTHROPIC_API_KEY", FAKE, "old-pw", TEST_KDF),
        "GROQ_API_KEY": keys.seal("GROQ_API_KEY", "other", "someone-else", TEST_KDF),
    }
    foreign = table["GROQ_API_KEY"]
    done = await keys.reencrypt(_FakeDb(table), "old-pw", "new-pw", TEST_KDF)  # type: ignore[arg-type]
    assert done.done == ["ANTHROPIC_API_KEY"] and done.refused == ["GROQ_API_KEY"]
    assert keys.unseal("ANTHROPIC_API_KEY", table["ANTHROPIC_API_KEY"], "new-pw") == FAKE
    with pytest.raises(WrongPassword):
        keys.unseal("ANTHROPIC_API_KEY", table["ANTHROPIC_API_KEY"], "old-pw")
    assert table["GROQ_API_KEY"] is foreign
    with pytest.raises(keys.NoPassword):
        await keys.reencrypt(_FakeDb(table), "new-pw", "", TEST_KDF)  # type: ignore[arg-type]
