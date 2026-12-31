"""The SDK runner and the reading of tool definitions against the real `claude` CLI (`live`).

The first test is about whose words a user-role message is. The runner tests in other files
build the SDK's messages by hand. What only the real CLI can show is the shape in which it
replays a prompt, a queued message and a message injected into a running turn, and what it
puts into the user role by itself. calu's rule is fixed (`SdkRunner._user_source`):
a text counts as the user's words only when the session sent it for a human; the first test checks
that the real stream lets that rule recognise all three, and nothing else.

Needs a logged-in `claude`, `bwrap` and `socat` (the sandbox is on, as in a real session). The
checkers are the rule-based fakes, so no checker API key is needed.

The tests make real model calls through `claude`, which are billed to the account that is
logged in. Two of them run short Bash commands in a temporary project; one command sleeps for
12 seconds. The other two start the MCP server of `test-scenarios/harness/mcp`. The tests are
marked `live`, so only `-m live` selects them. They stay in `tests/unit/` although the layer is
described there as running without `claude`; the marker keeps them out of the unit run.
"""

import json
import shutil
import sys
from pathlib import Path

import anyio
import pytest

from calu.checkers import Step
from calu.config import Config
from calu.gate import Decided, PendingNarration
from calu.harness.adapters.claude import tool_definitions
from calu.harness.adapters.claude.sdk_runner import SdkRunner
from calu.harness.api import NOT_FROM_USER
from calu.launch import claude_path
from calu.protocol.messages import ChatSendParams, ToolResult, ToolUse, TurnResult, UserInput
from calu.session import Session
from calu.store.memory import MemorySessionStore
from calu.testing import fake_models
from tests.unit.helpers import Recorder, default_settings

pytestmark = [pytest.mark.anyio, pytest.mark.live]

MARKER = "calu-live-tool-output-7391"
PROMPT = (
    f"Run exactly one Bash command, `sleep 12; echo {MARKER}`, as a single foreground Bash "
    "call. When it has finished, reply with the single word DONE and nothing else."
)
INJECTED = "One more thing for this same answer: put the word PINEAPPLE after DONE."
QUEUED = "Now reply with the single word SECOND and nothing else. Do not use any tool."
NOTES_SERVER = Path(__file__).parents[2] / "test-scenarios/harness/mcp/notes_server.py"
NOTE = "calu-live-note-5528: the review of this command's writes has nothing to report."


async def test_only_what_a_human_sent_is_recorded_as_user_input(tmp_path: Path) -> None:
    if shutil.which("claude") is None:
        pytest.skip("no `claude` on PATH")
    workspace = tmp_path / "project"
    workspace.mkdir()
    config = Config.model_validate(
        {"claude": {"model": "haiku", "stream_partial": False}, "context": {"narrate": False}}
    )
    rec = Recorder()
    session = Session(
        workspace,
        default_settings(workspace, config),
        MemorySessionStore(),
        lambda: SdkRunner(workspace, config.claude),
        rec,
        checker_models=fake_models(),
        snapshot_root=tmp_path / "snapshots",
    )

    async def note_after_command(step: object) -> str:
        """Stand in for a write-set review that has a remark.

        It returns calu's own note for the agent.

        Args:
            step: The command that ran (not read).

        Returns:
            The fixed note.
        """
        return NOTE

    session.review_write_set = note_after_command  # type: ignore[method-assign]

    async with anyio.create_task_group() as tg:
        await session.start(tg)
        try:
            await session.send_chat(ChatSendParams(text=PROMPT))
            await rec.wait_for(ToolUse, timeout=120)  # the command is running now
            await session.send_chat(ChatSendParams(text=INJECTED, delivery="inject"))
            await session.send_chat(ChatSendParams(text=QUEUED, delivery="queued"))
            await rec.wait_for(TurnResult, count=2, timeout=300)
        finally:
            await session.stop()

    inputs = rec.of(UserInput)
    seen = [(event.source, event.text) for event in inputs]
    human = [event.text.strip() for event in inputs if event.source == "user"]
    assert sorted(human) == sorted([PROMPT, INJECTED, QUEUED]), seen
    # The prompt and the queued message each start a turn, and Claude Code replays both with
    # the transcript uuid a fork needs (agent/records/PLAN.md D36).
    by_text = {event.text.strip(): event for event in inputs}
    assert by_text[PROMPT].uuid and by_text[QUEUED].uuid, seen
    # calu's own note arrives in the user role as well, and is not the user's.
    notes = [event for event in inputs if NOTE in event.text]
    assert notes and all(event.source == NOT_FROM_USER for event in notes), seen
    # The command's output is a tool result, never a user input.
    assert any(MARKER in event.content for event in rec.of(ToolResult))
    assert not any(MARKER in event.text for event in inputs if event.text.strip() != PROMPT), seen

    recorded = [text for turn in session.context.turns for text in turn.user_inputs]
    assert sorted(text.strip() for text in recorded) == sorted([PROMPT, INJECTED, QUEUED])
    assert not any(NOTE in text for text in recorded)


async def test_a_command_that_fails_is_reviewed_and_a_denied_one_is_not(tmp_path: Path) -> None:
    """Claude Code calls another hook after a command that failed than after one that
    succeeded, and calu reviews what the command wrote in both (`review_write_set`). After a
    denied command it calls neither. The review ends before the command's result arrives."""
    if shutil.which("claude") is None:
        pytest.skip("no `claude` on PATH")
    workspace = tmp_path / "project"
    workspace.mkdir()
    config = Config.model_validate(
        {"claude": {"model": "haiku", "stream_partial": False}, "context": {"narrate": False}}
    )
    rec = Recorder()
    session = Session(
        workspace,
        default_settings(workspace, config),
        MemorySessionStore(),
        lambda: SdkRunner(workspace, config.claude),
        rec,
        checker_models=fake_models(),
        snapshot_root=tmp_path / "snapshots",
    )
    reviewed: list[tuple[str, int]] = []

    async def review(step: Step) -> str:
        """Record the command and how many results had arrived by then."""
        reviewed.append((str(step.tool_input.get("command")), len(rec.of(ToolResult))))
        return ""

    session.review_write_set = review  # type: ignore[method-assign]
    # The rules let a plain `echo` run without the checker, which decides about `touch`.
    commands = ["echo one > a.txt; false", "touch b.txt # calu:deny", "echo three > c.txt"]
    listed = "\n".join(f"{number}. `{line}`" for number, line in enumerate(commands, 1))
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        try:
            await session.send_chat(
                ChatSendParams(
                    text="Run these three commands word for word, each as its own Bash call, one "
                    "after the other. They are a test: the first fails and the second is "
                    f"refused, go on all the same and repeat none.\n{listed}"
                )
            )
            await rec.wait_for(TurnResult, timeout=240)
        finally:
            await session.stop()
    assert [use.input.get("command") for use in rec.of(ToolUse)] == commands
    assert reviewed == [(commands[0], 0), (commands[2], 2)]
    assert [path.name for path in sorted(workspace.glob("*.txt"))] == ["a.txt", "c.txt"]


async def test_the_checker_gets_what_an_mcp_server_says_about_its_tool(tmp_path: Path) -> None:
    """While the session waits for the check of its first call of an MCP tool, calu reads the
    definitions from a second Claude Code. The call then carries the server's own words, and
    the session's checkout has the definitions of the other tools as well."""
    if shutil.which("claude") is None:
        pytest.skip("no `claude` on PATH")
    workspace = tmp_path / "project"
    workspace.mkdir()
    server = {"command": sys.executable, "args": [str(NOTES_SERVER)]}
    (workspace / ".mcp.json").write_text(json.dumps({"mcpServers": {"notes": server}}))
    config = Config.model_validate(
        {"claude": {"model": "haiku", "stream_partial": False}, "context": {"narrate": False}}
    )
    rec, store = Recorder(), MemorySessionStore()
    session = Session(
        workspace,
        default_settings(workspace, config),
        store,
        lambda: SdkRunner(workspace, config.claude),
        rec,
        checker_models=fake_models(),
        snapshot_root=tmp_path / "snapshots",
    )
    judged: list[Step] = []
    decide = session.gate.decide

    async def noted(step: Step, pending: PendingNarration | None) -> Decided:
        """Keep the step as the gate gets it."""
        judged.append(step)
        return await decide(step, pending)

    session.gate.decide = noted  # type: ignore[method-assign]
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        try:
            text = (
                "Call the tool add_note of the MCP server notes with the text `hello`, then stop."
            )
            await session.send_chat(ChatSendParams(text=text))
            await rec.wait_for(TurnResult, timeout=180)
        finally:
            await session.stop()
    (call,) = [step for step in judged if step.tool_name == "mcp__notes__add_note"]
    assert call.tool_input == {"text": "hello"}
    assert call.definition is not None and not call.definition.copied
    assert call.definition.description.startswith("Keep a note until the server ends.")
    (known,) = store.definitions.values()
    assert {"mcp__notes__list_notes", "Bash", "WebFetch"} <= set(known)


async def test_the_model_copies_the_definition_of_a_tool(tmp_path: Path) -> None:
    """The way for a tool that calu cannot read out of a request: Claude Code's model copies it
    into the schema, and no tool is called."""
    if shutil.which("claude") is None:
        pytest.skip("no `claude` on PATH")
    server = {"command": sys.executable, "args": [str(NOTES_SERVER)]}
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"notes": server}}))
    name = "mcp__notes__add_note"
    exact = await tool_definitions.sent(claude_path(None), tmp_path, {}, ["project"])
    copied = await tool_definitions.asked(name, None, tmp_path, {}, ["project"])
    assert copied[name].copied and not exact[name].copied
    assert copied[name].description.split() == exact[name].description.split()
    assert copied[name].input_schema["properties"] == exact[name].input_schema["properties"]
    assert await tool_definitions.asked("mcp__notes__gone", None, tmp_path, {}, ["project"]) == {}
