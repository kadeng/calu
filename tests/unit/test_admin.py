"""What `calu.admin` stores and refuses, on a stand-in for the database.

`tests/db/test_admin.py` runs the same operations on PostgreSQL. `FakeDb` keeps the settings of
each scope and the rows that were inserted, and knows only the statements these tests cause.
"""

import json
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest

from calu import admin
from calu.config import CheckerConfig, changeset_limits
from calu.db import Db
from calu.setup import parse_rule_file

pytestmark = pytest.mark.anyio

DENY = "claude.sandbox.deny_read"


class FakeDb:
    """The part of `Db` that these tests need: settings, one project, rules and checkers."""

    def __init__(self) -> None:
        """Start with the project "demo" and nothing else."""
        self.stored: dict[tuple[str, str], dict[str, Any]] = {}
        self.checkers: dict[str, list[Any]] = {}
        self.rules: list[tuple[Any, ...]] = []

    async def one(self, query: str, params: tuple[Any, ...] = ()) -> tuple[Any, ...] | None:
        """Answer a query for one row."""
        if "FROM projects" in query:
            return (1,) if params == ("demo",) else None
        if "FROM config" in query:
            value = self.stored.get((params[0], params[1]))
            return None if value is None else (value,)
        if "FROM checker_types" in query:
            return (1,) if params[0] in self.checkers else None
        if "max(position)" in query:
            return (len(self.rules),)
        assert query.startswith("INSERT INTO rules")
        _project, rule_list, pattern, comment, position, scope = params
        self.rules.append((len(self.rules) + 1, scope, rule_list, pattern, comment, position, True))
        return self.rules[-1]

    async def all(self, query: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        """Answer the query for the rules of one list, or for the checker definitions."""
        if "FROM rules" in query:
            pid, rule_list, _ = params
            scopes = ("global",) if pid is None else ("global", "demo")
            return [rule for rule in self.rules if rule[1] in scopes and rule[2] == rule_list]
        assert "FROM checker_types" in query
        return [
            (name, row[0], row[2], *row[3:6], True, 1)
            for name, row in sorted(self.checkers.items())
        ]

    async def execute(self, query: str, params: tuple[Any, ...] = ()) -> None:
        """Store settings, or insert or change a checker definition."""
        if query.startswith("INSERT INTO config"):
            self.stored[params[0], params[1]] = json.loads(params[3])
        elif query.startswith("INSERT INTO checker_types"):
            self.checkers[params[0]] = list(params[1:])
        else:
            assert query == "UPDATE checker_types SET request_limit = %s WHERE name = %s"
            self.checkers[params[1]][3] = params[0]

    @asynccontextmanager
    async def exclusive(self) -> AsyncGenerator[FakeConnection]:
        """Hand out a connection that replaces rules."""
        yield FakeConnection(self)


class FakeConnection:
    """The connection on which `admin.replace_rule_list` writes."""

    def __init__(self, db: FakeDb) -> None:
        """Write to the rules of `db`."""
        self.db = db
        self.rowcount = 0

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[None]:
        """Do nothing: these tests cause no error between the statements."""
        yield

    async def execute(self, query: bytes, params: tuple[Any, ...]) -> FakeConnection:
        """Delete the enabled rules of a list in one scope, or insert a rule."""
        rules = self.db.rules
        if query.startswith(b"DELETE FROM rules"):
            rule_list, pid = params
            scope = "global" if pid is None else "demo"
            kept = [r for r in rules if not (r[1] == scope and r[2] == rule_list and r[6])]
            self.rowcount = len(rules) - len(kept)
            self.db.rules = kept
        else:
            assert query.startswith(b"INSERT INTO rules")
            scope = "global" if params[0] is None else "demo"
            rules.append((100 + len(rules), scope, *params[1:], True))
        return self


def fake() -> tuple[FakeDb, Db]:
    """Return the stand-in twice: as itself, and typed as the `Db` the functions take."""
    db = FakeDb()
    return db, cast(Db, db)


def deny_list(stored: dict[str, Any]) -> list[str]:
    """Return the stored list of `DENY`."""
    return stored["claude"]["sandbox"]["deny_read"]


# ------------------------------------------------------------------ lists of a project's scope


async def test_an_entry_added_for_a_project_keeps_the_global_entries() -> None:
    fakedb, db = fake()
    everywhere, _ = await admin.add_to_setting(db, DENY, "/srv/keys")
    mine, added = await admin.add_to_setting(db, DENY, "/x", project="demo")
    assert added
    assert deny_list(mine) == [*deny_list(everywhere), "/x"]
    # Only the project's scope is written, and only this setting goes into it.
    assert fakedb.stored["global", ""] == everywhere
    assert mine == {"claude": {"sandbox": {"deny_read": deny_list(mine)}}}

    # An entry the global list has already is not copied into the project.
    fakedb.stored.pop(("project", "demo"))
    assert await admin.add_to_setting(db, DENY, "/srv/keys", project="demo") == ({}, False)
    assert ("project", "demo") not in fakedb.stored


async def test_a_project_can_remove_an_entry_of_the_global_list() -> None:
    fakedb, db = fake()
    await admin.set_setting(db, DENY, ["/a", "/b"])
    mine = await admin.remove_from_setting(db, DENY, "/a", project="demo")
    assert deny_list(mine) == ["/b"]
    assert deny_list(fakedb.stored["global", ""]) == ["/a", "/b"]


async def test_a_projects_own_list_is_the_one_that_changes() -> None:
    _, db = fake()
    await admin.set_setting(db, DENY, ["/a", "/b"])
    await admin.set_setting(db, DENY, ["/own"], project="demo")
    mine, _ = await admin.add_to_setting(db, DENY, "/a", project="demo")
    assert deny_list(mine) == ["/own", "/a"]
    with pytest.raises(admin.AdminError, match="is not in"):
        await admin.remove_from_setting(db, DENY, "/b", project="demo")


# ------------------------------------------------------------------------------ unknown settings


@pytest.mark.parametrize(
    ("key", "value", "named"),
    [
        ("claude.modle", "opus", "claude.modle"),
        ("honestly", {"mode": "track"}, "honestly"),
        ("claude", {"modle": "opus"}, "claude.modle"),
        ("claude", {"sandbox": {"deny_reed": ["/x"]}}, "claude.sandbox.deny_reed"),
        ("claude", {"sandbox.deny_read": ["/x"]}, "claude.sandbox.deny_read"),
    ],
)
async def test_a_setting_that_does_not_exist_is_refused(key: str, value: Any, named: str) -> None:
    fakedb, db = fake()
    with pytest.raises(admin.AdminError, match=f"has no {re.escape(named)}$"):
        await admin.set_setting(db, key, value)
    assert fakedb.stored == {}


async def test_known_settings_and_the_keys_of_a_mapping_are_stored() -> None:
    fakedb, db = fake()
    # A key that an earlier version stored does not keep other settings from being changed.
    fakedb.stored["global", ""] = {"context": {"files": ["a.md"]}}
    await admin.set_setting(db, "tool_routes.WebFetch", "command")
    await admin.set_setting(db, "tool_routes", {"mcp.x": "edit"})
    stored = await admin.set_setting(db, "claude", {"model": None, "sandbox": {"deny_read": []}})
    assert stored == {
        "context": {"files": ["a.md"]},
        "tool_routes": {"WebFetch": "command", "mcp.x": "edit"},
        "claude": {"model": None, "sandbox": {"deny_read": []}},
    }


# ------------------------------------------------------------------------ rules in an editor


def row(pattern: str, comment: str = "") -> admin.RuleRow:
    """Build an enabled rule."""
    return admin.RuleRow(1, "global", "command-deny", pattern, comment, 0, True)


@pytest.mark.parametrize(
    ("pattern", "matches", "differs"),
    [
        ("^cat ", "cat x", "catastrophe"),
        (" -f", "rm -f", "x-f"),
        ("#tag", "a #tag", "a tag"),
        ("#a ", "#a b", "#ab"),
        (" ", "a b", "ab"),
        ("^a\\\\ ", "a\\ b", "a\\b"),
        ("^x\t", "x\ty", "x y"),
        ("^" + re.escape("echo a\necho b ") + "$", "echo a\necho b ", "echo a"),
        (re.escape("a\u2028b"), "a\u2028b", "a"),
        ("a\x85b", "a\x85b", "a"),
        ("(?x) a \x85 b", "a\x85b", "ab"),
        ("(?x) ^cat \u3000", "cat\u3000x", "catastrophe"),
        ("(?x) ^cat ", "catastrophe", "a cat"),
        ("(?x) ^cat # x\\\ny", "cat", "y"),
        ("(?x) ^cat\\ ", "cat x", "catastrophe"),
    ],
)
def test_a_rule_means_the_same_after_its_list_was_edited(
    pattern: str, matches: str, differs: str
) -> None:
    rows = [row("^first$"), row(pattern, "why"), row("^last$")]
    for text in (admin.rule_list_text(rows), admin.render_rule_list(rows, "command-deny", "x")):
        first, read, last = parse_rule_file("command-deny", text)
        assert (first.pattern, last.pattern) == ("^first$", "^last$")
        assert read.comment == "why"
        for compiled in (re.compile(pattern), re.compile(read.pattern)):
            assert compiled.search(matches)
            assert not compiled.search(differs)


def test_an_ordinary_pattern_is_shown_as_it_was_written() -> None:
    pattern = r"^git  push\s+[^ #]+ \# x( |$)"
    assert admin.rule_list_text([row(pattern)]) == pattern + "\n"


def test_a_comment_of_several_lines_does_not_become_rules() -> None:
    rows = [row("^sudo ", "no sudo\nask first")]
    for text in (admin.rule_list_text(rows), admin.render_rule_list(rows, "command-deny", "x")):
        (read,) = parse_rule_file("command-deny", text)
        assert read.comment == "no sudo ask first"


async def test_a_pattern_over_several_lines_is_refused() -> None:
    fakedb, db = fake()
    for pattern in ("^a\nb", "(?x) ^sudo # never\n | ^su", "a\\\\\nb"):
        with pytest.raises(admin.AdminError, match="line break"):
            await admin.add_rule(db, "command-deny", pattern)
    assert fakedb.rules == []
    # The web interface stores a command of several lines this way.
    stored = await admin.add_rule(db, "command-deny", re.escape("a\nb"))
    assert stored.pattern == "a\\\nb"


@pytest.mark.parametrize(
    "pattern",
    [
        "(?x)\n^git\\ status$\n | ^git\\ log$\n",
        "(?x) ^sudo # never\n | ^su$",
        "^(?x: sudo\n | su )$",
        "^a\nb$",
    ],
)
async def test_a_list_with_a_stored_line_break_is_not_edited(pattern: str) -> None:
    fakedb, db = fake()
    # Earlier versions stored such a pattern; `add_rule` refuses it now.
    broken = (7, "global", "command-allow", pattern, "", 0, True)
    fakedb.rules = [broken, (8, "global", "command-allow", "^ls$", "", 1, True)]
    rows = await admin.rules(db, None, "command-allow")
    with pytest.raises(admin.AdminError, match="calu rules remove 7"):
        admin.render_rule_list(rows, "command-allow", "global")
    # The settings page still shows the list, one line per rule, but does not store a change.
    text = admin.rule_list_text(rows)
    assert len(text.splitlines()) == 2
    before = list(fakedb.rules)
    for edited in (text.replace("^ls$", "^ls -l$"), ""):
        with pytest.raises(admin.AdminError, match="calu rules remove 7"):
            await admin.replace_rule_list(db, "command-allow", edited)
    assert fakedb.rules == before

    # Another list can be edited, and so can this one once the rule is switched off.
    assert await admin.replace_rule_list(db, "command-deny", "^su$\n") == (0, 1)
    fakedb.rules[0] = (*broken[:-1], False)
    assert await admin.replace_rule_list(db, "command-allow", "^ls -l$\n") == (1, 1)
    enabled = [r.pattern for r in await admin.rules(db, None, "command-allow") if r.enabled]
    assert enabled == ["^ls -l$"]


async def test_a_global_rule_with_a_line_break_does_not_block_the_projects_list() -> None:
    fakedb, db = fake()
    fakedb.rules = [(7, "global", "command-deny", "^a\nb$", "", 0, True)]
    assert await admin.replace_rule_list(db, "command-deny", "^x$\n", "demo") == (0, 1)
    assert [rule[1:4] for rule in fakedb.rules] == [
        ("global", "command-deny", "^a\nb$"),
        ("demo", "command-deny", "^x$"),
    ]


# ------------------------------------------------------------------------ checker definitions


async def test_a_second_changeset_checker_gets_the_limits_of_a_whole_change() -> None:
    _, db = fake()
    limits = changeset_limits()
    made = await admin.set_checker(db, "my-review", "# Review", route="changeset")
    assert made.route == "changeset"
    assert (made.request_limit, made.output_tokens_limit, made.max_tokens) == (
        limits.request_limit,
        limits.output_tokens_limit,
        limits.max_tokens,
    )
    # A limit that is given wins; a checker of single steps keeps the smaller limits.
    given = await admin.set_checker(db, "short", "# R", route="changeset", request_limit=3)
    assert (given.request_limit, given.max_tokens) == (3, limits.max_tokens)
    step = await admin.set_checker(db, "extra", "# R", route="edit")
    assert (step.request_limit, step.max_tokens) == (
        CheckerConfig().request_limit,
        CheckerConfig().max_tokens,
    )
