"""`calu instructions reset` (D407), run as a command against a real database."""

from collections.abc import AsyncGenerator
from pathlib import Path
from typing import cast

import anyio
import pytest

from calu import admin, cli
from calu.credentials import CredentialStore
from calu.db import Db, connect
from calu.defaults.instructions import default_instructions
from calu.setup import setup

pytestmark = [pytest.mark.db, pytest.mark.anyio]


class Terminal:
    """Standard input that is a terminal."""

    def isatty(self) -> bool:
        """Say that there is a terminal to ask on.

        Returns:
            True.
        """
        return True


@pytest.fixture
async def edited(db_url: str, tmp_path: Path) -> AsyncGenerator[tuple[Db, CredentialStore]]:
    """Give a database with an own text for the command checker, and a store with the login."""
    conn = await connect(db_url)
    await setup(conn, db_url, "test:model")
    store = CredentialStore(tmp_path / "credentials.json")
    store.save("user", db_url, None)
    db = Db(conn)
    await admin.set_checker(db, "command", instructions_text="Our own rules.")
    yield db, store
    await conn.close()


async def run(store: CredentialStore, *argv: str) -> int:
    """Run `calu instructions` in a worker thread, as it runs for real.

    Args:
        store: The credential store.
        argv: The arguments after `instructions`.

    Returns:
        The exit code.
    """
    return await anyio.to_thread.run_sync(
        lambda: cli.main(
            ["instructions", *argv], store_factory=lambda: cast(CredentialStore, store)
        )
    )


async def test_yes_resets_without_a_question_and_a_second_run_finds_nothing(
    edited: tuple[Db, CredentialStore], capsys: pytest.CaptureFixture[str]
) -> None:
    """The list names the own text; a checker calu ships no text for is named as kept."""
    db, store = edited
    await admin.set_checker(db, "extra", instructions_text="Extra rules.", route="command")
    assert await run(store, "reset", "--yes") == 0
    said = capsys.readouterr().out
    assert "  the command checker's instructions: YOUR OWN TEXT\n" in said
    assert "the edit checker's instructions" not in said, "it was not changed"
    assert "reset 1 text(s)" in said
    assert "answer no" not in said, "nothing is asked, so there is nothing to answer"
    assert "kept, because calu ships no text for them: extra" in said
    assert await admin.instructions(db, "command") == default_instructions("command")
    assert await admin.instructions(db, "extra") == "Extra rules."

    assert await run(store, "reset", "--yes") == 0
    assert "every instruction text is the one the installed calu ships" in capsys.readouterr().out


@pytest.mark.parametrize(("answer", "is_reset"), [("yes", True), ("no", False), ("", False)])
async def test_on_a_terminal_only_yes_resets(
    edited: tuple[Db, CredentialStore],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    is_reset: bool,
) -> None:
    """An empty answer means no."""
    db, store = edited
    monkeypatch.setattr(cli.sys, "stdin", Terminal())
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)
    assert await run(store, "reset") == 0
    said = capsys.readouterr().out
    assert "answer no and save it first" in said
    assert ("nothing was changed" in said) is not is_reset
    expected = default_instructions("command") if is_reset else "Our own rules."
    assert await admin.instructions(db, "command") == expected


async def test_without_a_terminal_and_without_yes_nothing_changes(
    edited: tuple[Db, CredentialStore],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A script has to say `--yes`; the error names it."""
    db, store = edited
    monkeypatch.setattr(Terminal, "isatty", lambda _self: False)
    monkeypatch.setattr(cli.sys, "stdin", Terminal())
    assert await run(store, "reset") != 0
    assert "--yes is needed" in capsys.readouterr().err
    assert await admin.instructions(db, "command") == "Our own rules."
