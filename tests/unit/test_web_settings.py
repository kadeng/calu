"""The settings page (`calu.web.settings`): emptied fields and the routes of tools in use.

Other tests cover how `calu web` answers bad requests, database errors and unknown pages.

The tests of a save keep the configuration of both scopes in a dict in place of the database.
`calu.admin` does the rest as in production, its validation against `Config` included.
"""

from datetime import UTC, datetime
from typing import Any, cast

import httpx
import psycopg
import pytest
from psycopg.types.string import StrDumper

pytest.importorskip("starlette", reason="the web interface's packages are missing: uv sync")

import calu.web.arc as web_arc
import calu.web.settings as web_settings
from calu import admin, herd, temp_rules
from calu.db import Db
from calu.web.app import create_app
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
    monkeypatch.setattr(herd, "tools_used", nothing)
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


async def test_an_untouched_empty_object_is_left_alone(scopes: Scopes) -> None:
    """A page that showed `{}` neither reports nor undoes what is stored for it by now.

    An object the user emptied is still removed, and refused if somebody else changed it.
    """
    empty = {"tool_routes": "{}", "version:tool_routes": shown(scopes, "tool_routes").seen}
    for stored in ({"X": "deny"}, {}):
        scopes[None] = {"tool_routes": stored}
        assert await save(DB, None, empty) == Saved(count=0)
        assert scopes[None] == {"tool_routes": stored}

    scopes[None] = {"tool_routes": {"X": "deny"}}
    emptied = {"tool_routes": "{}", "version:tool_routes": shown(scopes, "tool_routes").seen}
    scopes[None] = {"tool_routes": {"X": "allow"}}
    refused = await save(DB, None, emptied)
    assert refused.count == 0 and "changed by someone else" in refused.errors["tool_routes"]
    scopes[None] = {"tool_routes": {"X": "deny"}}
    assert await save(DB, None, emptied) == Saved(count=1)
    assert scopes[None] == {}


@pytest.mark.parametrize("path", ["/settings?project=%00", "/api/arc?channel=a%00b"])
async def test_a_null_character_in_a_request_is_a_bad_request(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """PostgreSQL has no text with a null character: such an address ended in a 500."""

    async def query(_db: object, value: str | None, *_: object, **__: object) -> None:
        """Fail as psycopg does when it writes the value into a statement."""
        StrDumper(str).dump(value or "")
        raise AssertionError("the value can be stored")

    monkeypatch.setattr(web_settings, "load", query)
    monkeypatch.setattr(web_arc, "_client", query)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(DB)), base_url="http://127.0.0.1"
    ) as client:
        answer = await client.get(path)
    assert answer.status_code == 400
    if path.startswith("/api/"):
        assert answer.json()["ok"] is False and "NUL" in answer.json()["message"]
    else:
        assert "Bad request" in answer.text and "NUL" in answer.text


async def test_an_id_too_large_for_the_database_is_a_bad_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A person's typo in an address is no defect of a statement of calu's."""

    async def resolve(*_: object, **__: object) -> bool:
        """Fail as the server does for a number that does not fit its column."""
        raise psycopg.errors.NumericValueOutOfRange("bigint out of range")

    monkeypatch.setattr(herd, "resolve", resolve)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(DB)), base_url="http://127.0.0.1"
    ) as client:
        answer = await client.post(f"/api/escalations/{10**20}/resolve", json={"decision": "allow"})
    assert answer.status_code == 400 and answer.json()["ok"] is False


async def test_a_value_the_database_itself_refuses_stays_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A statement of calu's that the server refuses is a defect of calu, not of the request."""

    async def query(*_: object, **__: object) -> None:
        """Fail as a statement with a wrong cast does."""
        raise psycopg.errors.InvalidTextRepresentation("invalid input syntax for type uuid")

    monkeypatch.setattr(web_settings, "load", query)
    transport = httpx.ASGITransport(app=create_app(DB), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        assert (await client.get("/settings")).status_code == 500


@pytest.mark.parametrize(
    ("values", "inherited", "value", "base", "inherits"),
    [
        ({}, {}, "command", "command", "default"),
        ({"call_mcp_tool": "deny"}, {}, "deny", "deny", "call_mcp_tool"),
        ({}, {"call_mcp_tool": "deny"}, "deny", "deny", "global call_mcp_tool"),
        (
            {"mcp__t__close": "allow"},
            {"call_mcp_tool": "deny"},
            "allow",
            "deny",
            "global call_mcp_tool",
        ),
        (
            {"call_mcp_tool": "deny"},
            {"mcp__t__close": "escalate"},
            "escalate",
            "escalate",
            "global",
        ),
        ({"run_command": "deny"}, {}, "command", "command", "default"),
    ],
)
def test_an_mcp_tool_of_antigravity_shows_the_route_it_gets(
    values: dict[str, str], inherited: dict[str, str], value: str, base: str, inherits: str
) -> None:
    """A route for `call_mcp_tool` holds for the tool until it has one of its own."""
    use = herd.ToolUse("mcp__t__close", "antigravity", 1, datetime(2026, 12, 27, tzinfo=UTC))
    routes, above = {"tool_routes": values}, {"tool_routes": inherited}
    src = Sources("demo", routes, above, [], {}, [], tools=[use])
    (field,) = [
        f for pane in panes(src) for g in pane.groups if g.title == "Tools in use" for f in g.fields
    ]
    assert (field.value, field.base, field.inherits) == (value, base, inherits)


def tool_field(routes: dict[str, str], *uses: herd.ToolUse) -> Field:
    """Build the one field of "Tools in use" for some uses of one tool.

    Args:
        routes: The stored `tool_routes`.
        uses: The uses.

    Returns:
        The field.
    """
    src = Sources(None, {"tool_routes": routes}, {}, [], {}, [], tools=list(uses))
    (field,) = [
        f for pane in panes(src) for g in pane.groups if g.title == "Tools in use" for f in g.fields
    ]
    return field


def test_a_tool_of_two_agents_shows_no_route_that_only_one_of_them_has() -> None:
    """A route for `call_mcp_tool` is Antigravity's only: the row names the route of each agent."""
    at = datetime(2026, 12, 27, tzinfo=UTC)
    uses = (
        herd.ToolUse("mcp__t__close", "claude", 5, at, "Closes a ticket."),
        herd.ToolUse("mcp__t__close", "antigravity", 2, at),
    )
    field = tool_field({"call_mcp_tool": "allow"}, *uses)
    assert (field.value, field.required, field.is_set) == (None, False, False)
    assert "command for Claude Code, allow for Antigravity CLI" in field.help
    assert "Closes a ticket." in field.help
    assert "7 calls" in field.meta

    # The same route for both, and a route of the tool's own, are shown as the value.
    assert tool_field({}, *uses).value == "command"
    own = tool_field({"call_mcp_tool": "allow", "mcp__t__close": "deny"}, *uses)
    assert (own.value, own.is_set) == ("deny", True)


async def test_an_unknown_page_is_an_error_page_with_the_ways_on() -> None:
    """An address without a page, and the same for a script."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(DB)), base_url="http://127.0.0.1"
    ) as client:
        page = await client.get("/nosuch")
        script = await client.get("/api/nosuch")
    assert page.status_code == script.status_code == 404
    assert "calu web has no page at this address" in page.text and "<nav" in page.text
    assert script.text == "Not Found"


async def test_a_decision_that_is_no_json_object_is_refused() -> None:
    """The triage page's address answers a malformed body with a reason, not with an error 500."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(DB)), base_url="http://127.0.0.1"
    ) as client:
        for body in (b"[1]", b"nonsense", b""):
            answer = await client.post("/api/escalations/1/resolve", content=body)
            assert (answer.status_code, answer.json()["ok"]) == (400, False)
