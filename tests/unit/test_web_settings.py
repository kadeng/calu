"""What a save of the settings page stores for an emptied field (`calu.web.settings`).

The configuration of both scopes is kept in a dict in place of the database. `calu.admin` does
the rest as in production, its validation against `Config` included.
"""

from typing import Any, cast

import pytest

pytest.importorskip("starlette", reason="the web interface's packages are missing: uv sync")

from calu import admin, temp_rules
from calu.db import Db
from calu.web.settings import Field, Saved, Sources, panes, save

pytestmark = pytest.mark.anyio

DB = cast(Db, None)
"""No function that a test here reaches uses the connection."""

Scopes = dict[str | None, dict[str, Any]]
"""Project name, or None for the global scope -> the configuration stored there."""


@pytest.fixture
def scopes(monkeypatch: pytest.MonkeyPatch) -> Scopes:
    """Put a dict in place of the tables a save reads and writes.

    Args:
        monkeypatch: Replaces the functions of `calu.admin` that run SQL.

    Returns:
        The stored configuration, empty in the global scope and in the project "demo".
    """
    stored: Scopes = {None: {}, "demo": {}}

    async def settings(db: Db, project: str | None = None) -> dict[str, Any]:
        return stored[project]

    async def write(db: Db, values: dict[str, Any], project: str | None) -> None:
        stored[project] = values

    async def nothing(*args: object) -> list[Any]:
        return []

    monkeypatch.setattr(admin, "settings", settings)
    monkeypatch.setattr(admin, "_write_settings", write)
    monkeypatch.setattr(admin, "checkers", nothing)
    monkeypatch.setattr(admin, "rules", nothing)
    monkeypatch.setattr(temp_rules, "listed", nothing)
    return stored


def shown(scopes: Scopes, name: str, project: str | None = None) -> Field:
    """Build the page of one scope and find a field on it.

    Args:
        scopes: The stored configuration.
        name: The field's key.
        project: The scope, None for the global one.

    Returns:
        The field.
    """
    inherited = scopes[None] if project else {}
    src = Sources(project, scopes[project], inherited, [], {}, [])
    return next(f for pane in panes(src) for f in pane.fields if f.name == name)


@pytest.mark.parametrize(
    ("section", "name", "value"),
    [
        ("command_checker", "model", "mistral:x"),  # emptied by the entry "Default: Haiku"
        ("command_checker", "request_limit", 9),
        ("traces", "directory", "notes/traces"),
        ("honesty", "settle_s", 2.5),
        ("claude", "effort", "high"),
        ("honesty", "mode", "track"),
    ],
)
async def test_an_emptied_field_goes_back_to_the_default(
    scopes: Scopes, section: str, name: str, value: object
) -> None:
    """In the global scope the stored value is removed, whatever the kind of the setting."""
    scopes[None] = {section: {name: value}}
    assert await save(DB, None, {f"{section}.{name}": ""}) == Saved(count=1)
    assert name not in scopes[None].get(section, {})
    assert not shown(scopes, f"{section}.{name}").is_set


async def test_an_emptied_limit_of_a_project_goes_back_to_the_global_value(
    scopes: Scopes,
) -> None:
    """A number has no empty value, so the project stores nothing and inherits again."""
    scopes[None] = {"command_checker": {"request_limit": 7}}
    scopes["demo"] = {"command_checker": {"request_limit": 9}}
    assert await save(DB, "demo", {"command_checker.request_limit": ""}) == Saved(count=1)
    field = shown(scopes, "command_checker.request_limit", "demo")
    assert (field.value, field.is_set, field.inherits) == (7, False, "global")


@pytest.mark.parametrize(
    ("section", "name", "value", "empty"),
    [
        ("command_checker", "model", "mistral:x", ""),  # blank: calu's default model
        ("web", "git_url_template", "http://localhost/{commit}", ""),
        ("claude", "model", "sonnet", None),  # None: Claude Code's default model
        ("claude", "max_concurrent_subagents", 4, None),
        ("claude", "effort", "high", None),
    ],
)
async def test_a_project_can_empty_what_the_global_scope_sets_and_the_page_shows_it(
    scopes: Scopes, section: str, name: str, value: object, empty: object
) -> None:
    """The project stores the setting's empty value. The page then shows the empty field as the
    project's own, a further save without a change writes nothing, and "Reset" removes it."""
    key = f"{section}.{name}"
    scopes[None] = {section: {name: value}}
    assert await save(DB, "demo", {key: ""}) == Saved(count=1)
    assert scopes["demo"] == {section: {name: empty}}
    field = shown(scopes, key, "demo")
    assert (field.text, field.is_set, field.base) == ("", True, value)

    assert await save(DB, "demo", {key: ""}) == Saved(count=0)
    assert scopes["demo"] == {section: {name: empty}}

    assert await save(DB, "demo", {key: str(value)}, resets=[key]) == Saved(count=1)
    assert name not in scopes["demo"].get(section, {})


async def test_a_null_of_the_global_scope_is_what_a_project_inherits(scopes: Scopes) -> None:
    """`calu config set claude.model null` applies to a project too, not the default "opus"."""
    scopes[None] = {"claude": {"model": None}}
    field = shown(scopes, "claude.model", "demo")
    assert (field.text, field.is_set, field.base, field.inherits) == ("", False, None, "global")
    assert await save(DB, "demo", {"claude.model": ""}) == Saved(count=0)
    assert await save(DB, "demo", {"claude.model": "opus"}) == Saved(count=1)
    assert scopes["demo"] == {"claude": {"model": "opus"}}


async def test_a_stored_null_of_a_markdown_setting_shows_the_shipped_text(scopes: Scopes) -> None:
    """A null means the shipped text there. It hides the global text, and "Reset" removes it."""
    shipped = shown(scopes, "honesty.rules").value
    scopes[None] = {"honesty": {"rules": "# Ours\n"}}
    scopes["demo"] = {"honesty": {"rules": None}}
    field = shown(scopes, "honesty.rules", "demo")
    assert (field.value, field.is_set, field.base) == (shipped, True, "# Ours\n")
    assert await save(DB, "demo", {"honesty.rules": ""}) == Saved(count=1)
    assert shown(scopes, "honesty.rules", "demo").value == "# Ours\n"
