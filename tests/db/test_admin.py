"""Changing projects, configuration, checker definitions and rules in the database."""

import re
from collections.abc import AsyncGenerator
from dataclasses import replace
from pathlib import Path
from typing import Any

import psycopg
import pytest

from calu import admin
from calu.config import CheckerConfig, changeset_limits
from calu.db import Db, connect
from calu.defaults.instructions import (
    compose_instructions,
    default_instructions,
    honesty_rules,
    legacy_instructions,
    superseded_instructions,
)
from calu.setup import seed_defaults, setup
from calu.store import ConfigStore

pytestmark = [pytest.mark.db, pytest.mark.anyio]


async def prepared(db_url: str) -> tuple[Db, psycopg.AsyncConnection]:
    """Set up a database with the defaults and return its wrapped and its raw owner connection.

    Args:
        db_url: The test database.

    Returns:
        The `Db` and the psycopg connection under it.
    """
    conn = await connect(db_url)
    await setup(conn, db_url, "test:model")
    return Db(conn), conn


DENY = "claude.sandbox.deny_read"


@pytest.fixture
async def demo(db_url: str) -> AsyncGenerator[Db]:
    """Give a database with the project "demo", no rules and no settings of its own."""
    db, conn = await prepared(db_url)
    await admin.add_project(db, "demo", None, "none")
    await conn.execute("DELETE FROM rules")
    await conn.execute("DELETE FROM config")
    yield db
    await conn.close()


def deny_list(stored: dict[str, Any]) -> list[str]:
    """Return the stored list of `DENY`."""
    return stored["claude"]["sandbox"]["deny_read"]


async def store_rule(db: Db, rule_list: str, pattern: str) -> int:
    """Store a global rule as an earlier version did, without the checks of `add_rule`.

    Args:
        db: The database.
        rule_list: The list.
        pattern: The pattern.

    Returns:
        The rule's id.
    """
    row = await db.one(
        "INSERT INTO rules (list, pattern, position) VALUES (%s, %s, 0) RETURNING id",
        (rule_list, pattern),
    )
    assert row is not None
    return int(row[0])


async def test_projects_are_registered_and_listed(db_url: str) -> None:
    db, conn = await prepared(db_url)
    try:
        row = await admin.add_project(db, "demo", "git@example.com:demo.git")
        # A new project gets the careful policy and a starter allow list (D45).
        assert row.name == "demo" and row.network_policy == "proxy"
        seeded = (await admin.settings(db, "demo"))["claude"]["sandbox"]["allowed_domains"]
        assert "pypi.org" in seeded and "github.com" in seeded
        assert "*" not in seeded, "a new project must not reach every domain"
        # The old behaviour is one flag away, and then nothing is seeded.
        wide = await admin.add_project(db, "wide", None, "full")
        assert wide.network_policy == "full"
        assert "allowed_domains" not in (await admin.settings(db, "wide")).get("claude", {}).get(
            "sandbox", {}
        )
        assert "demo" in row.line() and "example.com" in row.line()
        with pytest.raises(admin.AdminError, match="exists already"):
            await admin.add_project(db, "demo")
        with pytest.raises(admin.AdminError, match="network policy"):
            await admin.add_project(db, "other", network_policy="sometimes")
        with pytest.raises(admin.AdminError, match="needs a name"):
            await admin.add_project(db, "  ")
        assert [p.name for p in await admin.projects(db)] == ["demo", "wide"]
        with pytest.raises(admin.AdminError, match="no project named"):
            await admin.project_id(db, "nope")
    finally:
        await conn.close()


async def test_configuration_values_are_merged_validated_and_reloaded(db_url: str, tmp_path):
    db, conn = await prepared(db_url)
    try:
        await admin.add_project(db, "demo")
        await admin.set_setting(db, "claude.model", "sonnet")
        await admin.set_setting(db, "context.narrate", False)
        stored = await admin.set_setting(db, "claude.effort", "low")
        assert stored == {
            "claude": {"model": "sonnet", "effort": "low"},
            "context": {"narrate": False},
        }
        await admin.set_setting(db, "claude.model", "haiku", project="demo")

        # A session sees the merged result.
        settings = await ConfigStore(db, tmp_path, "demo").load()
        assert settings.config.claude.model == "haiku"
        assert settings.config.claude.effort == "low"
        assert settings.config.context.narrate is False

        with pytest.raises(admin.AdminError, match="would be invalid"):
            await admin.set_setting(db, "context.fold_every", 0)
        with pytest.raises(admin.AdminError, match="not a configuration key"):
            await admin.set_setting(db, "claude..model", "x")
        with pytest.raises(admin.AdminError, match="no project named"):
            await admin.set_setting(db, "claude.model", "x", project="nope")

        left = await admin.unset_setting(db, "claude.effort")
        assert left == {"claude": {"model": "sonnet"}, "context": {"narrate": False}}
        assert await admin.unset_setting(db, "claude.effort") == left, "it was not set"
        # A misspelled key looked like a removed value. One that an earlier calu stored can go.
        with pytest.raises(admin.AdminError, match="the configuration has no nothing"):
            await admin.unset_setting(db, "nothing.here")
        await db.execute("""UPDATE config SET value = value || '{"nothing": {"here": 1}}'""")
        assert "nothing" not in await admin.unset_setting(db, "nothing")
    finally:
        await conn.close()


def test_values_are_parsed_as_json_with_a_text_fallback() -> None:
    assert admin.parse_value("3") == 3
    assert admin.parse_value("true") is True
    assert admin.parse_value("null") is None
    assert admin.parse_value('["a", "b"]') == ["a", "b"]
    assert admin.parse_value("opus") == "opus"
    assert admin.parse_value("mistral:mistral-small-2603") == "mistral:mistral-small-2603"


async def test_checker_definitions_are_changed_and_versioned(db_url: str) -> None:
    db, conn = await prepared(db_url)
    try:
        names = [c.name for c in await admin.checkers(db)]
        # `honesty` is seeded disabled (D85) and is listed like any other definition, so that
        # `calu checker list` shows what there is to switch on.
        assert names == [
            "changeset",
            "command",
            "edit",
            "honesty",
            "narrator",
            "subagent-result",
        ]
        assert (await admin.instructions(db, "command")).startswith("#")
        with pytest.raises(admin.AdminError, match="no checker named"):
            await admin.instructions(db, "nope")

        row = await admin.set_checker(db, "edit", instructions_text="# My rules\n", max_tokens=99)
        assert row.version == 2 and row.max_tokens == 99
        assert await admin.instructions(db, "edit") == "# My rules\n"
        disabled = await admin.set_checker(db, "edit", enabled=False)
        assert not disabled.enabled and disabled.version == 3
        assert "(disabled)" in disabled.line()

        with pytest.raises(admin.AdminError, match="must not be empty"):
            await admin.set_checker(db, "edit", instructions_text="  ")
        with pytest.raises(admin.AdminError, match="route must be one of"):
            await admin.set_checker(db, "edit", route="sideways")
        with pytest.raises(admin.AdminError, match="does not exist"):
            await admin.set_checker(db, "extra", model="test:model")

        new = await admin.set_checker(
            db, "extra", instructions_text="# Extra\n", route="command", model="test:other"
        )
        assert new.name == "extra" and new.route == "command" and new.model == "test:other"
        assert new.version == 1
    finally:
        await conn.close()


async def test_rules_are_added_validated_and_removed(db_url: str, tmp_path) -> None:
    db, conn = await prepared(db_url)
    try:
        await admin.add_project(db, "demo")
        rule = await admin.add_rule(
            db, "command-deny", "^ship-it( |$)", comment="never", project="demo"
        )
        assert rule.scope == "demo" and rule.position == 0
        assert "command-deny" in rule.line() and "# never" in rule.line()
        second = await admin.add_rule(db, "command-deny", "^ship-it-2$", project="demo")
        assert second.position == 1

        with pytest.raises(admin.AdminError, match="rule list must be one of"):
            await admin.add_rule(db, "command-maybe", "^x$")
        with pytest.raises(admin.AdminError, match="not a valid regular expression"):
            await admin.add_rule(db, "command-deny", "^(")
        with pytest.raises(admin.AdminError, match="needs a pattern"):
            await admin.add_rule(db, "command-deny", "  ")

        # The project's rules are in force for that project only.
        settings = await ConfigStore(db, tmp_path, "demo").load()
        patterns = [r.pattern.pattern for r in settings.rules.lists("command-deny")[0]]
        assert "^ship-it( |$)" in patterns
        global_only = await ConfigStore(db, tmp_path).load()
        assert "^ship-it( |$)" not in [
            r.pattern.pattern for r in global_only.rules.lists("command-deny")[0]
        ]

        listed = await admin.rules(db, "demo", "command-deny")
        assert [r.id for r in listed][-2:] == [rule.id, second.id]
        assert all(r.list == "command-deny" for r in listed)
        with pytest.raises(admin.AdminError, match="rule list must be one of"):
            await admin.rules(db, rule_list="nonsense")

        assert await admin.set_rule(db, rule.id, False) is True
        assert not next(r for r in await admin.rules(db, "demo") if r.id == rule.id).enabled
        assert await admin.set_rule(db, 999_999, False) is False
        assert await admin.remove_rule(db, rule.id) is True
        assert await admin.remove_rule(db, rule.id) is False
    finally:
        await conn.close()


async def test_a_change_announces_itself_to_running_sessions(db_url: str, tmp_path) -> None:
    db, conn = await prepared(db_url)
    listener = await connect(db_url)
    try:
        from calu.db import CONFIG_CHANGED, listen

        await listen(listener, [CONFIG_CHANGED])
        await admin.set_setting(db, "claude.model", "sonnet")
        import asyncio

        notify = await asyncio.wait_for(anext(listener.notifies()), timeout=5)
        assert notify.channel == CONFIG_CHANGED
    finally:
        await conn.close()
        await listener.close()


async def test_a_whole_rule_list_is_replaced_from_its_file_form(db_url: str, tmp_path) -> None:
    db, conn = await prepared(db_url)
    try:
        await admin.add_project(db, "demo")
        first = await admin.add_rule(db, "command-deny", "^old-one$", "keep me", "demo")
        disabled = await admin.add_rule(db, "command-deny", "^switched-off$", project="demo")
        await admin.set_rule(db, disabled.id, False)

        rows = [r for r in await admin.rules(db, "demo", "command-deny") if r.scope == "demo"]
        text = admin.render_rule_list([r for r in rows if r.enabled], "command-deny", "demo")
        assert "^old-one$" in text and "^switched-off$" not in text

        edited = text.replace("^old-one$", "^new-one$") + "\n# also this\n^second$\n"
        removed, stored = await admin.replace_rule_list(db, "command-deny", edited, "demo")
        assert (removed, stored) == (1, 2)

        after = [r for r in await admin.rules(db, "demo", "command-deny") if r.scope == "demo"]
        assert [(r.pattern, r.comment) for r in after if r.enabled] == [
            ("^new-one$", "keep me"),
            ("^second$", "also this"),
        ]
        # A disabled rule is left untouched (its position may now interleave; it is inactive).
        assert [r.pattern for r in after if not r.enabled] == ["^switched-off$"]
        assert first.id not in [r.id for r in after]

        # A bad pattern changes nothing.
        with pytest.raises(admin.AdminError, match="not a valid regular expression"):
            await admin.replace_rule_list(db, "command-deny", "^(\n", "demo")
        assert len([r for r in await admin.rules(db, "demo", "command-deny") if r.enabled]) >= 2
        with pytest.raises(admin.AdminError, match="rule list must be one of"):
            await admin.replace_rule_list(db, "command-perhaps", "^x$")
        with pytest.raises(admin.AdminError, match="no project named"):
            await admin.replace_rule_list(db, "command-deny", "^x$", "nope")

        # An empty file removes the enabled rules of that scope and leaves the global ones.
        removed, stored = await admin.replace_rule_list(db, "command-deny", "", "demo")
        assert (removed, stored) == (2, 0)
        left = await admin.rules(db, "demo", "command-deny")
        assert [r.scope for r in left if r.enabled] == ["global"] * len(
            [r for r in left if r.enabled]
        )

        # The session sees the replacement.
        settings = await ConfigStore(db, tmp_path, "demo").load()
        patterns = [r.pattern.pattern for r in settings.rules.lists("command-deny")[0]]
        assert "^new-one$" not in patterns and "^old-one$" not in patterns
    finally:
        await conn.close()


async def test_a_projects_network_policy_shapes_the_sandbox(db_url: str) -> None:
    """D39: until now the column had no effect. A session must actually get the policy."""
    conn = await connect(db_url)
    try:
        await setup(conn, db_url, "test:model")
        db = Db(conn)
        await admin.add_project(db, "narrow", network_policy="proxy")
        await admin.set_setting(
            db, "claude.sandbox.allowed_domains", ["pypi.org"], project="narrow"
        )

        narrow = await ConfigStore(db, Path("/w"), "narrow").load()
        assert narrow.config.claude.sandbox.allowed_domains == ["pypi.org"]

        # "none" clears the allow list, whatever the settings say, so nothing is reachable.
        await admin.set_network_policy(db, "narrow", "none")
        closed = await ConfigStore(db, Path("/w"), "narrow").load()
        assert closed.config.claude.sandbox.allowed_domains == []
        network = closed.config.claude.sandbox.settings()["sandbox"]["network"]
        assert network["allowedDomains"] == []

        # "full" is the wildcard the spike verified against the real CLI.
        await admin.set_network_policy(db, "narrow", "full")
        open_network = await ConfigStore(db, Path("/w"), "narrow").load()
        assert open_network.config.claude.sandbox.allowed_domains == ["*"]

        # A session without a project keeps the configured settings untouched.
        await admin.set_setting(db, "claude.sandbox.allowed_domains", ["global.example"])
        plain = await ConfigStore(db, Path("/w"), None).load()
        assert plain.config.claude.sandbox.allowed_domains == ["global.example"]

        with pytest.raises(admin.AdminError):
            await admin.set_network_policy(db, "narrow", "wide-open")
        with pytest.raises(admin.AdminError):
            await admin.set_network_policy(db, "no-such-project", "none")
    finally:
        await conn.close()


async def test_one_entry_of_a_list_setting_is_added_and_removed(db_url: str, tmp_path) -> None:
    """`config add` and `config remove` keep the other entries, defaults included."""
    db, conn = await prepared(db_url)
    try:
        key = "claude.sandbox.deny_read"
        defaults = admin.effective_value(await admin.settings(db), key)
        assert len(defaults) > 5, "the default deny list should not be nearly empty"

        # Adding one path keeps every default path.
        merged, added = await admin.add_to_setting(db, key, "~/secrets")
        assert added is True
        stored = merged["claude"]["sandbox"]["deny_read"]
        assert stored == [*defaults, "~/secrets"]

        # Adding it twice changes nothing and says so.
        merged, added = await admin.add_to_setting(db, key, "~/secrets")
        assert added is False
        assert merged["claude"]["sandbox"]["deny_read"] == stored

        # Removing an entry that is only in the defaults is allowed.
        merged = await admin.remove_from_setting(db, key, defaults[0])
        after = merged["claude"]["sandbox"]["deny_read"]
        assert defaults[0] not in after
        assert "~/secrets" in after and len(after) == len(defaults)

        # A session really uses the result.
        settings = await ConfigStore(db, tmp_path).load()
        assert settings.config.claude.sandbox.deny_read == after

        # What cannot work is refused, and nothing is written.
        with pytest.raises(admin.AdminError, match="is not in"):
            await admin.remove_from_setting(db, key, "never-there")
        with pytest.raises(admin.AdminError, match="not a list but a str"):
            await admin.add_to_setting(db, "claude.model", "opus")
        with pytest.raises(admin.AdminError, match="has no"):
            await admin.add_to_setting(db, "claude.nonsense", "x")
        assert (await admin.settings(db))["claude"]["sandbox"]["deny_read"] == after
    finally:
        await conn.close()


async def test_a_list_entry_can_be_added_for_one_project_only(db_url: str) -> None:
    """A project scope starts from the list a session there would use."""
    db, conn = await prepared(db_url)
    try:
        # "none" seeds nothing, so this starts from an empty list.
        await admin.add_project(db, "demo", "git@example.com:demo.git", "none")
        key = "claude.sandbox.allowed_domains"
        merged, added = await admin.add_to_setting(db, key, "docs.example.com", project="demo")
        assert added is True
        assert merged["claude"]["sandbox"]["allowed_domains"] == ["docs.example.com"]
        # The global scope is untouched.
        assert "allowed_domains" not in (await admin.settings(db)).get("claude", {}).get(
            "sandbox", {}
        )
        # A domain the starter list of a "proxy" project already has is not added twice.
        await admin.add_project(db, "narrow", None, "proxy")
        _, again = await admin.add_to_setting(db, key, "pypi.org", project="narrow")
        assert again is False
    finally:
        await conn.close()


async def test_the_honesty_checker_is_seeded_off_and_switched_on_in_two_steps(db_url: str) -> None:
    """D85: enforcement is deliberate, so the feature needs a definition and a mode.

    The checker is seeded with the instructions calu ships but disabled, so a session does not
    load it until somebody enables it, and it does nothing until `honesty.mode` leaves "off".
    """
    db, conn = await prepared(db_url)
    try:
        definition = next(c for c in await admin.checkers(db) if c.name == "honesty")
        assert definition.enabled is False
        assert definition.route == "edit", "it judges edits, beside the edit checker (D81)"
        # Its own text is the project's standard; the form of its answer (HONEST or DISHONEST
        # per file) is calu's fixed part, and it alone reads the honesty rules (D217, D224).
        own = await admin.instructions(db, "honesty")
        prompt = compose_instructions("edit", own, name="honesty")
        assert "`verdict`" in prompt and "# Honesty rules" in prompt
        assert "# Honesty rules" not in compose_instructions("edit", own, honesty_state=True)

        # What a session loads: nothing while the checker is off.
        settings = await ConfigStore(db, Path("/w")).load()
        assert "honesty" not in settings.checkers
        assert settings.config.honesty.mode == "off"

        await admin.set_checker(db, "honesty", enabled=True)
        await admin.set_setting(db, "honesty.mode", "track")
        settings = await ConfigStore(db, Path("/w")).load()
        assert "honesty" in settings.checkers, "now a session runs it on every edit"
        assert settings.config.honesty.mode == "track"

        # A mode calu does not know is refused rather than silently ignored.
        with pytest.raises(admin.AdminError):
            await admin.set_setting(db, "honesty.mode", "nonsense")
    finally:
        await conn.close()


async def test_the_publishing_set_is_added_once_and_respects_a_disabled_rule(
    db_url: str, tmp_path
) -> None:
    """D143 (Q16 (b) as an option): one command puts pushes and deploys on the deny list.

    A second run adds nothing, and a rule a person disabled is not added again beside it.
    """
    db, conn = await prepared(db_url)
    try:
        await admin.add_project(db, "demo")
        rule_list, patterns, _comments = admin.rule_set("publishing")
        assert rule_list == "command-deny" and len(patterns) > 5
        # Somebody already added and then disabled the plain-push rule for this project.
        push = await admin.add_rule(db, "command-deny", patterns[0], project="demo")
        await admin.set_rule(db, push.id, False)

        added, skipped = await admin.add_rule_set(db, "publishing", "demo")
        assert skipped == [patterns[0]], "a disabled rule counts as present"
        assert [row.pattern for row in added] == patterns[1:]
        # The comment above a group of patterns goes with its first pattern (the file format).
        assert any("Kubernetes" in row.comment for row in added)

        again, skipped_again = await admin.add_rule_set(db, "publishing", "demo")
        assert again == [] and len(skipped_again) == len(patterns)

        # In force for the project: a deploy now waits for a person, whatever a checker says.
        settings = await ConfigStore(db, tmp_path, "demo").load()
        deny = settings.rules.lists("command-deny")[0]
        assert any(r.pattern.search("kubectl apply -f k8s/production.yaml") for r in deny)
        global_only = await ConfigStore(db, tmp_path).load()
        assert not any(
            r.pattern.search("kubectl apply -f k8s/production.yaml")
            for r in global_only.rules.lists("command-deny")[0]
        ), "the set goes where it was asked for, not into the global list"

        with pytest.raises(admin.AdminError, match="no rule set"):
            admin.rule_set("everything")
    finally:
        await conn.close()


async def test_setup_replaces_an_unedited_old_default_but_keeps_an_edited_text(db_url: str) -> None:
    """D181: an old shipped text is upgraded to the compact one; a written one is not touched."""
    db, conn = await prepared(db_url)
    try:
        old = legacy_instructions("edit")
        assert old is not None
        # Both earlier shipped texts: from before the split, and the compact one that the
        # short instructions of requirement 38 replaced.
        compact = superseded_instructions("changeset")[-1]
        await admin.set_checker(db, "edit", instructions_text=old)
        await admin.set_checker(db, "changeset", instructions_text=compact)
        await admin.set_checker(db, "command", instructions_text="Our own command rules.")
        await seed_defaults(conn, "test:model")
        assert await admin.instructions(db, "edit") == default_instructions("edit")
        assert await admin.instructions(db, "changeset") == default_instructions("changeset")
        assert await admin.instructions(db, "command") == "Our own command rules."
    finally:
        await conn.close()


async def test_an_older_shipped_text_is_offered_an_update_and_an_edited_one_never(
    db_url: str,
) -> None:
    """D248: every shipped version is known; only an unchanged one is replaced."""
    db, conn = await prepared(db_url)
    try:
        old = superseded_instructions("edit")[-1]
        await admin.set_checker(db, "edit", instructions_text=old)
        await admin.set_checker(db, "command", instructions_text="Our own command rules.\n")
        await admin.set_checker(
            db,
            "changeset",
            instructions_text=default_instructions("changeset"),
        )
        await admin.set_setting(
            db,
            "honesty.rules",
            superseded_instructions("honesty-rules")[-1]
            if superseded_instructions("honesty-rules")
            else "Own rules.",
        )
        states = {s.checker or s.key: s for s in await admin.instruction_states(db)}
        assert states["edit"].status.kind == "outdated"
        assert "`calu checker update edit`" in states["edit"].sentence()
        assert states["command"].status.kind == "edited"
        assert "`calu checker diff command`" in states["command"].sentence()
        assert states["changeset"].status.kind == "current"
        assert states["subagent-result"].status.kind == "current"
        assert "honesty.rules" in states
        assert "calu honesty reset" in states["honesty.rules"].update_command
        with pytest.raises(admin.AdminError, match="your own text"):
            await admin.update_instructions(db, "command")
        with pytest.raises(admin.AdminError, match="present shipped text already"):
            await admin.update_instructions(db, "changeset")
        row = await admin.update_instructions(db, "edit")
        assert await admin.instructions(db, "edit") == default_instructions("edit")
        assert row.version > 1
        assert await admin.instructions(db, "command") == "Our own command rules.\n"
        # `calu setup` without the offer leaves an outdated text alone.
        await admin.set_checker(db, "edit", instructions_text=old)
        await seed_defaults(conn, "test:model", update_outdated=False)
        assert await admin.instructions(db, "edit") == old
    finally:
        await conn.close()


async def test_a_reset_replaces_every_changed_text_and_nothing_else(db_url: str) -> None:
    """D407: own, outdated and copied texts go, in every scope; other values stay."""
    db, conn = await prepared(db_url)
    try:
        await admin.add_project(db, "demo", None, "none")
        await admin.set_checker(
            db, "command", instructions_text="Our own rules.", model="test:other", enabled=False
        )
        await admin.set_checker(
            db, "edit", instructions_text=superseded_instructions("edit")[-1], request_limit=7
        )
        await admin.set_checker(db, "narrator", instructions_text="Our own retelling.")
        await admin.set_checker(db, "extra", instructions_text="Extra rules.", route="command")
        await admin.set_setting(db, "traces.redactor_instructions", "Own global redaction.")
        await admin.set_setting(db, "honesty.rules", "Own honesty rules.")
        await admin.set_setting(db, "honesty.rules", honesty_rules(), project="demo")
        await admin.set_setting(db, "honesty.max_open_marks", 9, project="demo")
        await admin.set_setting(db, "traces.redactor_instructions", "Own redaction.", "demo")
        before = {row.name: row for row in await admin.checkers(db)}

        shown = await admin.instruction_states(db)
        assert [(s.checker or s.key, s.project, s.status.kind) for s in admin.to_reset(shown)] == [
            ("command", None, "edited"),
            ("edit", None, "outdated"),
            ("narrator", None, "edited"),
            ("honesty.rules", None, "edited"),
            ("traces.redactor_instructions", None, "edited"),
            ("honesty.rules", "demo", "current"),
            ("traces.redactor_instructions", "demo", "edited"),
        ]
        await admin.reset_instructions(db, shown)

        assert await admin.instructions(db, "command") == default_instructions("command")
        assert await admin.instructions(db, "edit") == default_instructions("edit")
        assert await admin.instructions(db, "narrator") == default_instructions("narrator")
        assert await admin.instructions(db, "extra") == "Extra rules."
        changed = ("command", "edit", "narrator")
        assert {row.name: row for row in await admin.checkers(db)} == {
            name: replace(row, version=row.version + 1) if name in changed else row
            for name, row in before.items()
        }
        stored = await admin.settings(db)
        assert "rules" not in stored.get("honesty", {})
        assert "redactor_instructions" not in stored.get("traces", {})
        assert (await admin.settings(db, "demo"))["honesty"] == {"max_open_marks": 9}
        assert admin.to_reset(await admin.instruction_states(db)) == []
    finally:
        await conn.close()


async def test_a_reset_changes_nothing_when_a_text_changed_after_it_was_shown(
    db_url: str,
) -> None:
    """D407: the user agreed to replace the texts of the list, not a newer one."""
    db, conn = await prepared(db_url)
    try:
        await admin.set_checker(db, "command", instructions_text="Our own rules.")
        shown = await admin.instruction_states(db)
        await admin.set_setting(db, "honesty.rules", "Written meanwhile.")
        with pytest.raises(admin.AdminError, match="nothing was reset"):
            await admin.reset_instructions(db, shown)
        assert await admin.instructions(db, "command") == "Our own rules."
        assert (await admin.settings(db))["honesty"]["rules"] == "Written meanwhile."
    finally:
        await conn.close()


async def test_a_reset_that_fails_halfway_changes_nothing(db_url: str) -> None:
    """D407: the checkers come first, so without the transaction the first would be replaced."""
    db, conn = await prepared(db_url)
    try:
        await admin.add_project(db, "demo", None, "none")
        await admin.set_checker(db, "command", instructions_text="Our own rules.")
        await admin.set_setting(db, "honesty.max_open_marks", 9, project="demo")
        await admin.set_setting(db, "honesty.rules", "Own honesty rules.", project="demo")
        await conn.execute(
            "UPDATE config SET value = jsonb_set(value, '{honesty,max_open_marks}', '-1')"
            " WHERE scope = 'project'"
        )
        with pytest.raises(admin.AdminError, match="max_open_marks"):
            await admin.reset_instructions(db, await admin.instruction_states(db))
        assert await admin.instructions(db, "command") == "Our own rules."
        assert (await admin.settings(db, "demo"))["honesty"]["rules"] == "Own honesty rules."
    finally:
        await conn.close()


async def test_a_template_is_loaded_into_a_checker_without_losing_own_text(db_url: str) -> None:
    """D250: a template replaces the shipped text of a checker. The user's own text is kept
    unless `--append` or `--replace` says otherwise. The route must match."""
    from calu.defaults import library

    db, conn = await prepared(db_url)
    review = library.template("review-findings")
    edit_rules = library.template("edit-project-rules")
    try:
        row, replaced_section = await admin.use_template(db, "subagent-result", review)
        assert not replaced_section
        assert await admin.instructions(db, "subagent-result") == review.text
        assert row.version > 1
        with pytest.raises(admin.AdminError, match="contain template"):
            await admin.use_template(db, "subagent-result", review, append=True)
        with pytest.raises(admin.AdminError, match="another type of step"):
            await admin.use_template(db, "command", review)
        with pytest.raises(admin.AdminError, match="not both"):
            await admin.use_template(db, "edit", edit_rules, append=True, replace=True)

        await admin.set_checker(db, "edit", instructions_text="# Ours\n\n- Keep it short.\n")
        with pytest.raises(admin.AdminError, match="your own text"):
            await admin.use_template(db, "edit", edit_rules)
        await admin.use_template(db, "edit", edit_rules, append=True)
        assert await admin.instructions(db, "edit") == (
            "# Ours\n\n- Keep it short.\n\n" + edit_rules.text
        )
        await admin.use_template(db, "edit", library.template("edit-project-rules"), replace=True)
        assert await admin.instructions(db, "edit") == edit_rules.text
    finally:
        await conn.close()


async def test_a_template_is_not_stored_over_a_change_made_meanwhile(db_url: str) -> None:
    from calu.defaults import library

    db, conn = await prepared(db_url)
    other = await connect(db_url)

    class Racing(Db):
        """Lets another login change the instructions just before the write."""

        async def one(self, statement, params=()):  # type: ignore[no-untyped-def]
            if statement.startswith("UPDATE checker_types"):
                await other.execute(
                    "UPDATE checker_types SET instructions = 'Changed elsewhere.'"
                    " WHERE name = 'command'"
                )
            return await super().one(statement, params)

    try:
        racing = Racing(conn)
        with pytest.raises(admin.AdminError, match="changed by someone else"):
            await admin.use_template(racing, "command", library.template("command-project-rules"))
        assert await admin.instructions(db, "command") == "Changed elsewhere."
    finally:
        await other.close()
        await conn.close()


async def test_switching_human_diffs_on_offers_the_traces_only_while_they_are_off(
    db_url: str,
) -> None:
    """D253: the related switch is offered, never set; an inherited `on` needs no offer."""
    db, conn = await prepared(db_url)
    try:
        await admin.add_project(db, "demo")
        await admin.set_setting(db, "human_diffs.enabled", True)
        offer = await admin.enable_offer(db, "human_diffs.enabled", True)
        assert offer is not None and offer["key"] == "traces.enabled"
        assert "traces" not in await admin.settings(db), "nothing is switched by the offer"
        assert await admin.enable_offer(db, "human_diffs.enabled", False) is None
        assert await admin.enable_offer(db, "claude.model", True) is None
        await admin.set_setting(db, "traces.enabled", True)
        assert await admin.enable_offer(db, "human_diffs.enabled", True) is None
        assert await admin.enable_offer(db, "human_diffs.enabled", True, "demo") is None
        await admin.set_setting(db, "traces.enabled", False, project="demo")
        assert await admin.enable_offer(db, "human_diffs.enabled", True, "demo") is not None
    finally:
        await conn.close()


async def test_an_entry_added_for_a_project_keeps_the_global_entries(demo: Db) -> None:
    everywhere, _ = await admin.add_to_setting(demo, DENY, "/srv/keys")
    # An entry the global list has already is not copied into the project.
    assert await admin.add_to_setting(demo, DENY, "/srv/keys", project="demo") == ({}, False)
    mine, added = await admin.add_to_setting(demo, DENY, "/x", project="demo")
    assert added
    assert deny_list(mine) == [*deny_list(everywhere), "/x"]
    # Only the project's scope is written, and only this setting goes into it.
    assert await admin.settings(demo) == everywhere
    assert mine == {"claude": {"sandbox": {"deny_read": deny_list(mine)}}}


async def test_a_project_removes_an_entry_of_the_global_list_for_itself(demo: Db) -> None:
    await admin.set_setting(demo, DENY, ["/a", "/b"])
    assert deny_list(await admin.remove_from_setting(demo, DENY, "/a", project="demo")) == ["/b"]
    assert deny_list(await admin.settings(demo)) == ["/a", "/b"]
    # Now the project has a list of its own, and that is the one that changes.
    mine, _ = await admin.add_to_setting(demo, DENY, "/own", project="demo")
    assert deny_list(mine) == ["/b", "/own"]
    with pytest.raises(admin.AdminError, match="is not in"):
        await admin.remove_from_setting(demo, DENY, "/a", project="demo")


async def test_a_setting_that_does_not_exist_is_refused(demo: Db) -> None:
    for key, value, named in (
        ("claude.modle", "opus", "claude.modle"),
        ("honestly", {"mode": "track"}, "honestly"),
        ("claude", {"sandbox": {"deny_reed": ["/x"]}}, "claude.sandbox.deny_reed"),
        ("claude", {"sandbox.deny_read": ["/x"]}, "claude.sandbox.deny_read"),
    ):
        with pytest.raises(admin.AdminError, match=f"has no {re.escape(named)}$"):
            await admin.set_setting(demo, key, value)
    assert await admin.settings(demo) == {}
    # The keys of a mapping are free.
    await admin.set_setting(demo, "tool_routes.WebFetch", "command")
    stored = await admin.set_setting(demo, "tool_routes", {"mcp.x": "edit"})
    assert stored == {"tool_routes": {"WebFetch": "command", "mcp.x": "edit"}}


async def test_a_pattern_over_several_lines_is_refused(demo: Db) -> None:
    for pattern in ("^a\nb", "(?x) ^sudo # never\n | ^su", "a\\\\\nb"):
        with pytest.raises(admin.AdminError, match="line break"):
            await admin.add_rule(demo, "command-deny", pattern)
    assert await admin.rules(demo) == []
    # The web interface stores a command of several lines this way.
    stored = await admin.add_rule(demo, "command-deny", re.escape("a\nb"))
    assert stored.pattern == "a\\\nb"


async def test_a_list_with_a_stored_line_break_is_not_edited(demo: Db) -> None:
    """Earlier versions stored such a pattern; `add_rule` refuses it now."""
    broken = await store_rule(demo, "command-allow", "(?x)\n^git\\ status$\n | ^git\\ log$\n")
    await store_rule(demo, "command-allow", "^ls$")
    before = await admin.rules(demo, None, "command-allow")
    with pytest.raises(admin.AdminError, match=f"calu rules remove {broken}"):
        admin.render_rule_list(before, "command-allow", "global")
    # The settings page still shows the list, one line per rule, but does not store a change.
    text = admin.rule_list_text(before)
    assert len(text.splitlines()) == 2
    for edited in (text.replace("^ls$", "^ls -l$"), ""):
        with pytest.raises(admin.AdminError, match=f"calu rules remove {broken}"):
            await admin.replace_rule_list(demo, "command-allow", edited)
    assert await admin.rules(demo, None, "command-allow") == before
    # Another list can be edited, a project's too, and this one once the rule is switched off.
    assert await admin.replace_rule_list(demo, "command-deny", "^su$\n") == (0, 1)
    assert await admin.replace_rule_list(demo, "command-allow", "^x$\n", "demo") == (0, 1)
    await demo.execute("UPDATE rules SET enabled = false WHERE id = %s", (broken,))
    assert await admin.replace_rule_list(demo, "command-allow", "^ls -l$\n") == (1, 1)


async def test_a_second_changeset_checker_gets_the_limits_of_a_whole_change(demo: Db) -> None:
    limits = changeset_limits()
    made = await admin.set_checker(demo, "my-review", "# Review", route="changeset")
    assert made.route == "changeset"
    assert (made.request_limit, made.output_tokens_limit, made.max_tokens) == (
        limits.request_limit,
        limits.output_tokens_limit,
        limits.max_tokens,
    )
    # A limit that is given wins; a checker of single steps keeps the smaller limits.
    given = await admin.set_checker(demo, "short", "# R", route="changeset", request_limit=3)
    assert (given.request_limit, given.max_tokens) == (3, limits.max_tokens)
    step = await admin.set_checker(demo, "extra", "# R", route="edit")
    assert (step.request_limit, step.max_tokens) == (
        CheckerConfig().request_limit,
        CheckerConfig().max_tokens,
    )
