"""Every text calu ships is known by its hash, also its earlier versions (PLAN.md D248)."""

import asyncio
import json
import pwd
import socket
from collections.abc import Callable
from importlib import resources
from pathlib import Path
from typing import Any, cast

import pytest

from calu import admin, cli
from calu.defaults import library
from calu.defaults.instructions import (
    SHIPPED_TEXTS,
    appeal_instructions,
    compose_instructions,
    default_instructions,
    honesty_rules,
    large_file_instructions,
    review_instructions,
    shipped_status,
    superseded_instructions,
    text_hash,
    unit_check_instructions,
    without_test_triggers,
)
from calu.homes import tilde_path

WITH_TRIGGERS = Path(__file__).parents[2] / "test-scenarios" / "setup" / "shipped_with_triggers"
"""Texts calu shipped until 2026-12-24, which ended with the test triggers."""

KINDS_WITHOUT = {"command": "outdated", "changeset": "outdated"}
"""What such a text is once its triggers are cut off."""


def shipped_table() -> dict[str, list[list[str]]]:
    return json.loads(
        resources.files("calu.defaults").joinpath("checkers/shipped.json").read_text("utf-8")
    )


@pytest.mark.parametrize(
    "build",
    [
        review_instructions,
        unit_check_instructions,
        large_file_instructions,
        appeal_instructions,
        lambda rules: compose_instructions("edit", "Ours.", rules, name="honesty"),
    ],
)
def test_blank_honesty_rules_mean_the_shipped_ones(build: Callable[[str | None], str]) -> None:
    """An emptied file in the editor leaves a line break; no judge may lose its rules by it."""
    assert build("\n") == build(" \n\t") == build("") == build(None)
    assert honesty_rules().strip() in build("\n")
    assert honesty_rules().strip() not in build("\n# Our rules\n")
    assert "# Our rules" in build("\n# Our rules\n")


@pytest.mark.wording
@pytest.mark.parametrize("name", SHIPPED_TEXTS)
def test_the_present_text_is_in_the_list_of_shipped_versions(name: str) -> None:
    """A changed default fails here until `scripts/shipped_instructions.py` ran again."""
    hashes = [row[0] for row in shipped_table()[name]]
    assert text_hash(default_instructions(name)) in hashes, (
        f"{name}.md changed: run `uv run python scripts/shipped_instructions.py`"
    )
    for earlier in superseded_instructions(name):
        assert text_hash(earlier) in hashes


def test_a_stored_text_is_current_outdated_or_edited() -> None:
    present = default_instructions("command")
    assert shipped_status("command", present).kind == "current"
    assert shipped_status("command", present.rstrip() + "\r\n\n").kind == "current"
    old = superseded_instructions("command")[-1]
    status = shipped_status("command", old)
    assert status.kind == "outdated" and status.present == present
    assert "older version calu shipped" in status.sentence("x", "`update`")
    assert status.diff(old).startswith("--- shipped/command.md")
    edited = shipped_status("command", present + "\nAlso: never touch prod.\n")
    assert edited.kind == "edited"
    assert "+Also: never touch prod." in edited.diff(present + "\nAlso: never touch prod.\n")
    assert "stays as it is" in edited.sentence("x", "`update`")


def test_the_text_with_test_triggers_of_an_earlier_calu_is_outdated() -> None:
    """An installation from before 2026-12-24 is offered the text without the triggers.

    Both texts changed since, so without its triggers such a text is still an older one. With
    the template added on purpose a text is the user's own, and no update removes the triggers.
    """
    old = {name: (WITH_TRIGGERS / f"{name}.md").read_text("utf-8") for name in KINDS_WITHOUT}
    for name, kind in KINDS_WITHOUT.items():
        status = shipped_status(name, old[name])
        assert status.kind == "outdated" and "calu:test-" not in status.present
        assert shipped_status(name, without_test_triggers(old[name])).kind == kind
    added = default_instructions("command") + "\n" + library.template("test-triggers").text
    assert shipped_status("command", added).kind == "edited"


@pytest.mark.parametrize("name", KINDS_WITHOUT)
def test_the_appended_triggers_replace_the_section_of_an_older_calu(name: str) -> None:
    """Such a checker had two sections "# Test triggers" with different wordings."""
    template = library.template("test-triggers")
    old = (WITH_TRIGGERS / f"{name}.md").read_text("utf-8")
    text, replaced = library.appended(old, template)
    assert replaced
    assert text == without_test_triggers(old) + "\n" + template.text
    assert text.count("# Test triggers") == 1
    # The user's own section behind the old one stays, in front of the template.
    text, replaced = library.appended(old + "\n# Our rules\n\nShort lines.\n", template)
    assert replaced and text.count("# Test triggers") == 1
    assert text.endswith("# Our rules\n\nShort lines.\n\n" + template.text)


def test_only_the_template_of_the_triggers_takes_a_section_out() -> None:
    """Another template goes behind the whole text, also behind test triggers."""
    old = (WITH_TRIGGERS / "command.md").read_text("utf-8")
    other = library.template("command-project-rules")
    assert library.appended(old, other) == (old.rstrip("\n") + "\n\n" + other.text, False)
    triggers = library.template("test-triggers")
    assert library.appended("Own.\n", triggers) == ("Own.\n\n" + triggers.text, False)
    assert library.appended("", triggers) == (triggers.text, False)
    assert library.appended("# Test triggers\n\n- old\n", triggers) == (triggers.text, True)


def test_a_home_directory_is_written_as_a_tilde() -> None:
    me = pwd.getpwuid(__import__("os").getuid())
    host = socket.gethostname()
    assert tilde_path(me.pw_dir + "/work/shop", me.pw_name, host) == "~/work/shop"
    assert tilde_path(me.pw_dir, me.pw_name, None) == "~"
    assert tilde_path("/srv/shop", me.pw_name, host) == "/srv/shop"
    # Another host: its user database is not readable, the usual place is assumed.
    assert tilde_path("/home/dev/p", "dev", "elsewhere.example") == "~/p"
    assert tilde_path("/root/p", "root", "elsewhere.example") == "~/p"
    assert tilde_path("/home/ann/p", "dev", "elsewhere.example") == "/home/ann/p"
    root = pwd.getpwnam("root").pw_dir
    if root not in ("/", "") and me.pw_name != "root":
        assert tilde_path(root + "/x", me.pw_name, host) == "~root/x"
    assert tilde_path("/home/devil/p", "dev", "elsewhere.example") == "/home/devil/p"


class CheckerTable:
    """The part of `calu.db.Db` that `admin.use_template` uses, on a dict."""

    def __init__(self, texts: dict[str, str]) -> None:
        """Keep the instructions by checker name; a checker's route is its name."""
        self.texts = texts

    async def one(self, statement: str, params: Any = ()) -> tuple[Any, ...] | None:
        """Answer the statements on one checker: its instructions, its route, the update."""
        if statement.startswith("UPDATE checker_types SET instructions"):
            text, name, _version = params
            self.texts[name] = text
            return (2,)
        name = params[0]
        if name not in self.texts:
            return None
        if statement.startswith("SELECT route"):
            return (name,)
        return (self.texts[name], 1, name)

    async def all(self, _statement: str, _params: Any = ()) -> list[tuple[Any, ...]]:
        """Return the rows of `admin.checkers`."""
        return [(name, name, "m", 1, 1, 1, True, 2) for name in sorted(self.texts)]


def use_triggers(monkeypatch: pytest.MonkeyPatch, table: CheckerTable) -> None:
    """Run `calu checker template use test-triggers --checker command --append` on `table`."""

    def run(_store: Any, work: Any, _args: Any) -> None:
        """Run the command's work on the table, as `_admin_command` does on the database."""
        print(asyncio.run(work(table)))

    monkeypatch.setattr(cli, "_admin_command", run)
    cli.main(
        ["checker", "template", "use", "test-triggers", "--checker", "command", "--append"],
        store_factory=lambda: cast(Any, None),
    )


@pytest.mark.parametrize("held", [True, False])
def test_the_command_says_that_it_replaced_the_older_section(
    held: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The report names the replaced section only if there was one."""
    old = (WITH_TRIGGERS / "command.md").read_text("utf-8")
    table = CheckerTable({"command": old if held else without_test_triggers(old)})
    use_triggers(monkeypatch, table)
    said = capsys.readouterr().out
    assert "template test-triggers added to the command checker" in said
    assert ('took the place of the older section "# Test triggers"' in said) is held
    assert table.texts["command"].count("# Test triggers") == 1


@pytest.mark.parametrize("template_first", [False, True])
def test_two_sections_of_an_earlier_append_become_one(
    template_first: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A calu that appended the template behind the older section left two, and the next run
    refused the text because it holds the template."""
    old = (WITH_TRIGGERS / "command.md").read_text("utf-8")
    rules = without_test_triggers(old)
    section = old[old.index("# Test triggers") :].rstrip() + "\n"
    template = library.template("test-triggers").text
    own = "# Our rules\n\nShort lines.\n"
    parts = [template, own, section] if template_first else [section, template, own]
    table = CheckerTable({"command": "\n".join([rules, *parts])})
    use_triggers(monkeypatch, table)
    assert "took the place of the older section" in capsys.readouterr().out
    fixed = "\n".join([rules, own, template])
    assert table.texts["command"] == fixed
    # One section, the template's: there is nothing left to repair, and the command says so.
    with pytest.raises(admin.AdminError, match="contain template 'test-triggers'"):
        asyncio.run(
            admin.use_template(
                cast(Any, table), "command", library.template("test-triggers"), append=True
            )
        )
    assert table.texts["command"] == fixed
