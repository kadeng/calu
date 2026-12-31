"""A session on the real Antigravity CLI that calls a tool of an MCP server (`live`).

Needs `agy` with a login. The checkers are the rule-based fakes. The test makes a few calls of
a small Gemini model on the account that is logged in, and starts a server of the test's own.
"""

import json
import sys
from pathlib import Path

import anyio
import pytest

from calu.checkers import Step
from calu.config import Config
from calu.gate import Decided, PendingNarration
from calu.harness import registry as harness_registry
from calu.harness.adapters.antigravity.acp_runner import AntigravityRunner
from calu.harness.adapters.antigravity.gemini_dir import user_login
from calu.protocol.messages import ChatSendParams, EscalationRequest, Log, ToolUse, TurnResult
from calu.session import Session
from calu.store.memory import MemorySessionStore
from calu.testing import fake_models
from tests.unit.helpers import Recorder, default_settings

pytestmark = [pytest.mark.anyio, pytest.mark.live]

NOTES_SERVER = Path(__file__).parents[2] / "test-scenarios/harness/mcp/notes_server.py"
ADD = "mcp__notes__add_note"


@pytest.mark.parametrize("always_loaded", [False, True])
async def test_the_checker_gets_what_an_mcp_server_says_about_its_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, always_loaded: bool
) -> None:
    """`agy` calls the tool through `call_mcp_tool`, or by a name of its own if the settings
    say that it is always loaded. Both reach the gate, the client and the store as the same
    tool, with the server's own words, and calu reports no failed search for them.

    The test prints the tool calls that reached the gate, with their inputs, and the session's
    log messages."""
    if user_login() is None:
        pytest.skip("no login of Antigravity CLI")
    workspace = tmp_path / "project"
    (workspace / ".agents").mkdir(parents=True)
    server = {
        "command": sys.executable,
        "args": [str(NOTES_SERVER)],
        "tools": {"add_note": {"eager": always_loaded}},
    }
    settings = json.dumps({"mcpServers": {"notes": server}})
    (workspace / ".agents/mcp_config.json").write_text(settings)
    # calu's directory for `agy` is in its usual place in there, where reads ask.
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    own = {"model": "gemini-4-hydrogen-low"}
    config = Config.model_validate(
        {"harness": "antigravity", "antigravity": own, "context": {"narrate": False}}
    )
    rec, store = Recorder(), MemorySessionStore()
    session = Session(
        workspace,
        default_settings(workspace, config),
        store,
        lambda: AntigravityRunner(workspace, config.antigravity),
        rec,
        checker_models=fake_models(),
        snapshot_root=tmp_path / "snapshots",
        harness=harness_registry.get("antigravity"),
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
            # `agy` starts the servers with the first prompt and its model knows their tools
            # from the second.
            for number, text in enumerate(
                (
                    "Answer with the word ready.",
                    "Call the tool add_note of the MCP server notes with the text `hello`, "
                    "then stop. Run no shell command.",
                ),
                1,
            ):
                await session.send_chat(ChatSendParams(text=text))
                with anyio.fail_after(180):
                    while len(rec.of(TurnResult)) < number:
                        await anyio.sleep(0.1)
        finally:
            await session.stop()
    print([(step.tool_name, step.tool_input) for step in judged])
    print([event.message for event in rec.of(Log)])
    (call,) = [step for step in judged if step.tool_name == ADD]
    assert call.tool_input["text"] == "hello"
    assert call.definition is not None and not call.definition.copied
    assert call.definition.description.startswith("Keep a note until the server ends.")
    assert ADD in [use.name for use in rec.of(ToolUse)]
    (((_, harness), known),) = store.definitions.items()
    assert harness == "antigravity" and ADD in known
    assert not rec.of(EscalationRequest), "reading the definition asks nobody"
    assert not [event for event in rec.of(Log) if "what the tool" in event.message]
