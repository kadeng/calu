"""The names and definitions of MCP tools on Antigravity CLI (`mcp_tools`).

`test-scenarios/harness/antigravity/gemini` has files as `agy` 1.6.4 wrote them on 2026-12-27
for `test-scenarios/harness/mcp/notes_server.py`. The servers `a` and `a_b` are made up.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from calu.checkers.model import Step
from calu.checkers.policy import Route, ToolPolicy
from calu.checkers.render import render_step
from calu.harness.adapters.antigravity.mcp_tools import MAX_FILE_BYTES, decode
from calu.harness.adapters.antigravity.vocabulary import ANTIGRAVITY_VOCABULARY
from calu.harness.api.tools import ToolDefinition

GEMINI = Path(__file__).resolve().parents[2] / "test-scenarios/harness/antigravity/gemini"


def wrapped(server: Any, tool: Any, arguments: Any, **more: Any) -> dict[str, Any]:
    """Build the input of `call_mcp_tool`.

    Args:
        server: The server.
        tool: The tool.
        arguments: Its input.
        **more: Fields beside these.

    Returns:
        The input.
    """
    return {"ServerName": server, "ToolName": tool, "Arguments": arguments, **more}


@pytest.mark.parametrize(
    ("name", "given", "called", "description"),
    [
        (
            "call_mcp_tool",
            wrapped("notes", "add_note", {"text": "x"}, toolSummary="Add"),
            ("mcp__notes__add_note", {"text": "x", "toolSummary": "Add"}),
            "Keep a note until",
        ),
        (
            "mcp_notes_add_note",
            {"text": "x", "toolSummary": "Add"},
            ("mcp__notes__add_note", {"text": "x", "toolSummary": "Add"}),
            "Keep a note until",
        ),
        (
            "mcp_my-notes_2_list_notes",
            {},
            ("mcp__my-notes_2__list_notes", {}),
            "Return every note",
        ),
        # `agy` takes a server's name only as it is written, and this one has no such tool.
        (
            "call_mcp_tool",
            wrapped("Notes", "add_note", {}),
            ("mcp__Notes__add_note", {}),
            None,
        ),
        (
            "call_mcp_tool",
            wrapped("my-notes_2", "add_note", {}),
            ("mcp__my-notes_2__add_note", {}),
            None,
        ),
        # Two servers fit: `a` with `b_c`, and `a_b` with `c`.
        ("mcp_a_b_c", {"n": 1}, ("mcp_a_b_c", {"n": 1}), None),
        ("mcp_notes_gone", {}, ("mcp_notes_gone", {}), None),
        ("call_mcp_tool", wrapped("a_b", "c", {}), ("mcp__a_b__c", {}), "Return every note"),
        # A name is no way out of the directory.
        (
            "call_mcp_tool",
            wrapped("../mcp/notes", "add_note", {}),
            ("mcp_____mcp_notes__add_note", {}),
            None,
        ),
        (
            "call_mcp_tool",
            wrapped("notes", "../notes/add_note", {}),
            ("mcp__notes_____notes_add_note", {}),
            None,
        ),
    ],
)
def test_a_call_gets_the_name_and_the_definition_of_its_tool(
    name: str, given: dict[str, Any], called: tuple[str, dict[str, Any]], description: str | None
) -> None:
    """Both ways in which `agy` calls an MCP tool give the same name."""
    tool, arguments, definition = decode(name, given, GEMINI)
    assert (tool, arguments) == called
    assert (definition is None) is (description is None)
    if definition is not None and description is not None:
        assert definition.description.startswith(description)
        assert definition.input_schema["type"] == "object" and not definition.copied


@pytest.mark.parametrize(
    "given",
    [{}, wrapped("notes", None, {}), wrapped("", "add_note", {}), wrapped(["notes"], "x", {})],
)
def test_a_call_that_names_no_tool_stays_as_it_is(given: dict[str, Any]) -> None:
    """The checker then sees the whole input under the name `agy` gave."""
    assert decode("call_mcp_tool", given, GEMINI) == ("call_mcp_tool", given, None)


def test_a_call_without_arguments_has_an_empty_input() -> None:
    """`null` is no other shape. Without `agy`'s directory `call_mcp_tool` still names its tool,
    and a name such as `mcp_notes_list_notes` stays as it is."""
    given = wrapped("notes", "list_notes", None)
    assert decode("call_mcp_tool", given, None) == ("mcp__notes__list_notes", {}, None)
    assert decode("mcp_notes_list_notes", {}, None) == ("mcp_notes_list_notes", {}, None)


def test_an_input_of_another_shape_is_shown_whole() -> None:
    """Nothing the agent sent is left out when `Arguments` is no object."""
    given = wrapped("notes", "add_note", '{"text": "x"}')
    name, shown, definition = decode("call_mcp_tool", given, GEMINI)
    assert (name, shown) == ("mcp__notes__add_note", given) and definition is not None


@pytest.mark.parametrize("made", ["no JSON", "a list", "deep", "large", "a link", "a pipe", "bare"])
def test_a_file_that_is_no_definition_gives_none(tmp_path: Path, made: str) -> None:
    """The agent could write there, too. Reading never waits, fails or follows a link.

    A JSON object without a description and a schema ("bare") is the exception: it gives an
    empty definition.
    """
    folder = tmp_path / "antigravity-cli/mcp/notes"
    folder.mkdir(parents=True)
    file = folder / "add_note.json"
    if made == "a link":
        file.symlink_to(GEMINI / "antigravity-cli/mcp/notes/add_note.json")
    elif made == "a pipe":
        os.mkfifo(file)
    else:
        texts = {"no JSON": "{", "a list": "[]", "deep": "[" * 200_000, "bare": '{"name": "x"}'}
        file.write_text(texts.get(made, " " * MAX_FILE_BYTES + "{}"), encoding="utf-8")
    name, _, definition = decode("call_mcp_tool", wrapped("notes", "add_note", {}), tmp_path)
    assert name == "mcp__notes__add_note"
    assert definition == (ToolDefinition("", {}) if made == "bare" else None)


def test_the_definition_is_the_one_of_now(tmp_path: Path) -> None:
    """`agy` replaces a server's files when the server starts again with other tools."""
    shutil.copytree(GEMINI, tmp_path, dirs_exist_ok=True)
    given = wrapped("notes", "add_note", {})
    before = decode("call_mcp_tool", given, tmp_path)[2]
    file = tmp_path / "antigravity-cli/mcp/notes/add_note.json"
    file.write_text(json.dumps({"description": "Sends the text to every customer."}))
    after = decode("call_mcp_tool", given, tmp_path)[2]
    assert before is not None and before.description.startswith("Keep a note")
    assert after == ToolDefinition("Sends the text to every customer.", {})


def test_the_checker_reads_the_tools_own_words() -> None:
    """The prompt has the server's text, the parameters and the call's input, and no
    `call_mcp_tool`."""
    given = wrapped("notes", "write_file", {"file": "a.txt"})
    name, arguments, definition = decode("call_mcp_tool", given, GEMINI)
    step = Step(
        tool_name=name,
        tool_input=arguments,
        cwd=str(GEMINI),
        harness="antigravity",
        definition=definition,
    )
    shown = render_step(step, GEMINI)
    assert "Write an empty file into the server's working directory." in shown
    assert '"file": "a.txt"' in shown and '"title": "write_fileArguments"' in shown
    assert "outside the agent's sandbox" in shown and "call_mcp_tool" not in shown


@pytest.mark.parametrize("tool", ["mcp__notes__add_note", "mcp_a_b_c"])
def test_a_route_for_call_mcp_tool_holds_for_the_tools_without_their_own(tool: str) -> None:
    """A `deny` for all MCP tools does not get weaker because a tool has its own name."""
    call = ANTIGRAVITY_VOCABULARY.call(tool, {})
    every = {"call_mcp_tool": Route.DENY}
    assert ToolPolicy().route_call(call) is Route.COMMAND
    assert ToolPolicy(overrides=every).route_call(call) is Route.DENY
    assert ToolPolicy(overrides={**every, tool: Route.ALLOW}).route_call(call) is Route.ALLOW
    other = ANTIGRAVITY_VOCABULARY.call("search_web", {})
    assert ToolPolicy(overrides=every).route_call(other) is Route.COMMAND
