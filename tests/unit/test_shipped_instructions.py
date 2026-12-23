"""Every text calu ships is known by its hash, also its earlier versions (PLAN.md D248)."""

import json
import pwd
import socket
from importlib import resources
from pathlib import Path

import pytest

from calu.defaults import library
from calu.defaults.instructions import (
    SHIPPED_TEXTS,
    default_instructions,
    shipped_status,
    superseded_instructions,
    text_hash,
    without_test_triggers,
)
from calu.homes import tilde_path

WITH_TRIGGERS = Path(__file__).parents[2] / "test-scenarios" / "setup" / "shipped_with_triggers"
"""Texts calu shipped until 2026-12-24, which ended with the test triggers."""

KINDS_WITHOUT = {"command": "current", "changeset": "outdated"}
"""What such a text is once its triggers are cut off."""


def shipped_table() -> dict[str, list[list[str]]]:
    return json.loads(
        resources.files("calu.defaults").joinpath("checkers/shipped.json").read_text("utf-8")
    )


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

    The command rules did not change otherwise, so without its triggers that old text is the
    present one. The commit rules did change. With the template added on purpose a text is the
    user's own, and no update removes the triggers.
    """
    old = {name: (WITH_TRIGGERS / f"{name}.md").read_text("utf-8") for name in KINDS_WITHOUT}
    for name, kind in KINDS_WITHOUT.items():
        status = shipped_status(name, old[name])
        assert status.kind == "outdated" and "calu:test-" not in status.present
        assert shipped_status(name, without_test_triggers(old[name])).kind == kind
    added = default_instructions("command") + "\n" + library.template("test-triggers").text
    assert shipped_status("command", added).kind == "edited"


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
