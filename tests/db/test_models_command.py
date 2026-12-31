"""`calu config models` and `calu setup` choosing a model (D129, D194), against a real database."""

import io
from pathlib import Path
from typing import cast

import anyio
import pytest

from calu import admin, cli
from calu.config import default_model
from calu.credentials import CredentialStore
from calu.db import Db, connect
from calu.model_choice import ModelChoice
from calu.setup import setup
from calu.store import ConfigStore

pytestmark = [pytest.mark.db, pytest.mark.anyio]


async def _run(store: CredentialStore, argv: list[str]) -> int:
    """Run the CLI in a worker thread, as it runs for real.

    Args:
        store: The credential store.
        argv: The arguments after the program name.

    Returns:
        The exit code.
    """
    return await anyio.to_thread.run_sync(
        lambda: cli.main(argv, store_factory=lambda: cast(CredentialStore, store))
    )


async def test_one_model_for_every_role_reaches_both_places_it_is_kept(
    db_url: str, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The configuration's role keys **and** every checker definition, or `honesty` lags behind.

    D51 makes the configuration win over a definition. An extra checker on a route takes its
    model from its definition alone (D81). So a command that set only the keys would leave the
    honesty checker on the old model, with nothing saying so.
    """
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "mistral:mistral-small-2603")
        store = CredentialStore(tmp_path / "credentials.json")
        store.save("user", db_url, None)

        assert (
            await _run(store, ["config", "models", "anthropic:claude-haiku-4-5", "--effort", "low"])
            == 0
        )
        said = capsys.readouterr().out
        assert (
            "redaction agent of the global scope now use anthropic:claude-haiku-4-5 (as given); "
            "the honesty reviewer and the appeal judge keep theirs:"
        ) in said

        db = Db(conn)
        stored = await admin.settings(db)
        for key in admin.MODEL_KEYS:
            section, field = key.split(".")
            assert stored[section][field] == "anthropic:claude-haiku-4-5", key
        assert stored["command_checker"]["effort"] == "low"
        assert {row.model for row in await admin.checkers(db)} == {"anthropic:claude-haiku-4-5"}, (
            "every definition, the honesty checker's included"
        )

        # Switching models removes an effort that was chosen for the old one.
        assert await _run(store, ["config", "models", "fireworks:accounts/x/models/y"]) == 0
        capsys.readouterr()
        stored = await admin.settings(db)
        assert "effort" not in stored.get("command_checker", {}), (
            "'low' chosen for Haiku must not reach another model as a thinking setting"
        )
    finally:
        await conn.close()


async def test_a_project_without_a_model_of_its_own_is_said_to_use_the_global_one(
    db_url: str, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`config models default --project` removes the project's values; the global model and
    effort then apply, not the defaults. A model without an effort inherits the effort too."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "")
        db = Db(conn)
        await admin.add_project(db, "shop")
        await admin.set_all_models(db, "anthropic:claude-sonnet-4-5", "low")
        store = CredentialStore(tmp_path / "credentials.json")
        store.save("user", db_url, None)

        assert await _run(store, ["config", "models", "default", "--project", "shop"]) == 0
        said = capsys.readouterr().out
        assert "agent of the shop project now use the models of the global scope;" in said
        assert "command_checker.model: the global scope's value applies" in said
        assert "checker effort: the global scope's value applies" in said
        assert "default" not in said

        argv = ["config", "models", "mistral:mistral-small-2603", "--project", "shop"]
        assert await _run(store, argv) == 0
        said = capsys.readouterr().out
        assert "command_checker.model = mistral:mistral-small-2603" in said
        assert "checker effort: the global scope's value applies" in said

        # In the global scope there is nothing to inherit.
        assert await _run(store, ["config", "models", "default"]) == 0
        said = capsys.readouterr().out
        assert "command_checker.model: the default" in said
        assert "checker effort: the provider's default" in said
    finally:
        await conn.close()


async def test_unset_of_a_checker_model_leaves_the_default_not_the_definitions_model(
    db_url: str, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """After `config models`, `config unset` removes the model in both places that hold it.

    A project's scope, another key of the same section and the other checkers' definitions
    change nothing there. The name of a whole section counts for the model in it.
    """
    haiku = "anthropic:claude-haiku-4-5"
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "")
        db = Db(conn)
        await admin.add_project(db, "shop")
        await admin.set_all_models(db, haiku, "low")
        await admin.set_setting(db, "command_checker.model", haiku, "shop")
        store = CredentialStore(tmp_path / "credentials.json")
        store.save("user", db_url, None)

        async def without_model() -> set[str]:
            """Return the names of the checker definitions that store no model."""
            return {row.name for row in await admin.checkers(db) if not row.model}

        for argv in (["command_checker.model", "--project", "shop"], ["command_checker.effort"]):
            assert await _run(store, ["config", "unset", *argv]) == 0
            assert "definition" not in capsys.readouterr().out
            assert await without_model() == set()

        assert await _run(store, ["config", "unset", "command_checker.model"]) == 0
        assert "checker definition command: its own model is removed too" in capsys.readouterr().out
        assert await without_model() == {"command"}

        assert await _run(store, ["config", "unset", "edit_checker"]) == 0
        assert "checker definition edit: its own model" in capsys.readouterr().out
        assert await without_model() == {"command", "edit"}

        config = (await ConfigStore(db, tmp_path).load()).config
        fallback = default_model(use_bedrock=False)
        assert config.command_checker.model == config.edit_checker.model == fallback
        assert config.changeset_checker.model == haiku
    finally:
        await conn.close()


async def test_setup_chooses_the_model_on_a_fresh_database_only(
    db_url: str, tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Setup stores no model (the default applies, D194) and never overwrites a chosen one."""
    monkeypatch.setattr(
        cli,
        "detect_model",
        lambda _environ: ModelChoice(
            "Anthropic", "anthropic:claude-haiku-5-5", "medium", "ANTHROPIC_API_KEY is set"
        ),
    )
    store = CredentialStore(tmp_path / "credentials.json")
    # An empty user password (D265): the `db-admin` entry without one, so nothing is asked.
    store.save("db-admin", db_url, None)

    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert await _run(store, ["setup"]) == 0
    said = capsys.readouterr().out
    assert "models: the default for every role -- anthropic:claude-haiku-5-5" in said

    conn = await connect(db_url)
    try:
        db = Db(conn)
        assert "context" not in await admin.settings(db), "no model is stored"
        loaded = await ConfigStore(db, Path("/w")).load()
        assert loaded.config.command_checker.model == "anthropic:claude-haiku-5-5"
        assert loaded.config.context.narrator_model == "anthropic:claude-haiku-5-5"
        # Bedrock mode moves every blank model to Haiku on Bedrock's EU profile, the extra
        # checker included, which has no configuration section of its own.
        await admin.set_setting(db, "claude.use_bedrock", True)
        await admin.set_checker(db, "honesty", enabled=True)
        loaded = await ConfigStore(db, Path("/w")).load()
        bedrock = "bedrock:eu.anthropic.claude-haiku-4-5-20251001-v1:0"
        assert loaded.config.edit_checker.model == bedrock
        assert loaded.config.context.summarizer_model == bedrock
        assert loaded.checkers["honesty"].model == bedrock
        # Someone chooses another model; setup runs again and leaves it alone.
        await admin.set_all_models(db, "anthropic:claude-sonnet-4-5")
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        assert await _run(store, ["setup"]) == 0
        capsys.readouterr()
        assert (await admin.settings(db))["context"][
            "narrator_model"
        ] == "anthropic:claude-sonnet-4-5"
        # `--checker-model auto` is the detection of D129, now only on request.
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        assert await _run(store, ["setup", "--checker-model", "auto"]) == 0
        assert "anthropic:claude-haiku-5-5, effort medium (Anthropic" in capsys.readouterr().out
        # `calu config models default` removes every stored model again.
        assert await _run(store, ["config", "models", "default"]) == 0
        assert "narrator_model" not in (await admin.settings(db)).get("context", {})
        assert all(row.model == "" for row in await admin.checkers(db))
    finally:
        await conn.close()
