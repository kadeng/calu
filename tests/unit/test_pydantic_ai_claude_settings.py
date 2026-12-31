"""What calu's own coding agent takes over from Claude Code: permission rules, MCP servers and
the compaction limit (requirement 121).

The settings files are in `test-scenarios/harness/claude-settings`; the MCP server is a small
program in `test-scenarios/harness/mcp`, started for real. The model is scripted.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo as PaiAgentInfo
from pydantic_ai.models.function import FunctionModel

from calu.checkers.model import Step
from calu.config import Config
from calu.harness import registry
from calu.harness.adapters.pydantic_ai.config import PydanticAiConfig
from calu.harness.adapters.pydantic_ai.runner import PydanticAiRunner
from calu.harness.api import HumanAnswer, ToolDefinition
from calu.harness.pydantic_ai import claude_settings, mcp_servers
from calu.harness.pydantic_ai.claude_rules import ClaudeRules, rules_of
from calu.harness.pydantic_ai.claude_settings import ClaudeSettings, read_claude_settings
from calu.protocol.messages import (
    ChatSendParams,
    CheckResult,
    EscalationRequest,
    Log,
    ToolResult,
    TurnResult,
)
from calu.session import Session
from calu.store import MemorySessionStore
from calu.testing import fake_models
from tests.unit.helpers import Recorder, default_settings
from tests.unit.test_pydantic_ai_harness import Gate, Running, call, running

pytestmark = pytest.mark.anyio

SCENARIOS = Path(__file__).parents[2] / "test-scenarios" / "harness"


# ---------------------------------------------------------------------------- Rules


W = Path("/w")
HOME = Path("/home/me")


def verdict(rules: str | list[str], tool: str, **given: str) -> bool:
    """Say whether a rule, or one of a list, means a call."""
    listed = rules_of([rules] if isinstance(rules, str) else rules, "a file", W)
    return ClaudeRules(W, HOME, deny=listed).denied(tool, given) is not None


@pytest.mark.parametrize(
    ("rule", "command", "means"),
    [
        ("Bash", "anything", True),
        ("Bash(*)", "anything", True),
        ("Bash(git push *)", "git push origin main", True),
        ("Bash(git push *)", "git push", True),
        ("Bash(git push:*)", "git push --force", True),
        ("Bash(git push *)", "git pushy", False),
        ("Bash(git push*)", "git pushy", True),
        ("Bash(git * main)", "git push origin main", True),
        ("Bash(git * main)", "git push origin dev", False),
        ("Bash(npm test)", "npm test", True),
        ("Bash(npm test)", "npm test --watch", False),
        # Any part of a line counts, behind a wrapper, in a substitution and after a variable.
        ("Bash(git push *)", "cd x && git push", True),
        ("Bash(git push *)", "FOO=1 timeout 5 git push", True),
        ("Bash(git push *)", 'echo "$(git push)"', True),
        ("Bash(git push *)", "echo git push", False),
        ("Bash(rm -rf *)", "ls; rm -rf 'my files'", True),
        ("Bash(git commit -m 'x')", 'git commit -m "x"', True),
        # A file rule means the files that a command names, too.
        ("Read(.env)", "cat .env | head", True),
        ("Read(.env)", "cat .env.example", False),
        ("Edit(out/**)", "echo x > out/a.txt", True),
        ("Edit(out/**)", "cat out/a.txt", False),
        ("Write", "echo x > a.txt", False),
    ],
)
def test_a_rule_means_the_commands_it_means_in_claude_code(
    rule: str, command: str, means: bool
) -> None:
    """The cases follow the page on permissions of Claude Code's documentation."""
    assert verdict(rule, "shell", command=command) is means


@pytest.mark.parametrize(
    ("rule", "tool", "path", "means"),
    [
        ("Read(.env)", "read_file", ".env", True),
        ("Read(.env)", "read_file", "deep/down/.env", True),
        ("Read(.env)", "read_file", "a.env", False),
        ("Read(./.env)", "read_file", "deep/.env", False),
        ("Read(./secrets)", "read_file", "secrets/key/a.pem", True),
        ("Read(src/**)", "read_file", "packages/one/src/a.py", True),
        ("Read(/src/**)", "read_file", "packages/one/src/a.py", False),
        ("Read(/src/**)", "read_file", "src/a.py", True),
        ("Read(//w/src/**)", "read_file", "src/a.py", True),
        ("Read(//etc/**)", "read_file", "src/a.py", False),
        ("Read(~/.ssh/**)", "read_file", "../home/me/.ssh/id", True),
        ("Read(*.pem)", "read_file", "src/../keys/a.pem", True),
        ("Read(.env)", "grep_files", ".env", True),
        ("Glob", "glob_files", "src", True),
        ("Glob", "grep_files", "src", False),
        # Whoever may not read a file may not change it. The other way round it is allowed.
        ("Read(.env)", "edit_file", ".env", True),
        ("Edit(.env)", "read_file", ".env", False),
        ("Edit(*.lock)", "write_file", "uv.lock", True),
        ("Edit(*.lock)", "edit_file", "uv.lock", True),
        ("Write", "write_file", "a.py", True),
        ("Write", "edit_file", "a.py", False),
        ("Bash", "read_file", "a.py", False),
        ("WebFetch(domain:example.org)", "read_file", "a.py", False),
    ],
)
def test_a_rule_means_the_files_it_means_in_claude_code(
    rule: str, tool: str, path: str, means: bool
) -> None:
    """`//` is the root of the disk, `~/` the home, `/` the project, `./` this directory only,
    and a bare name any depth."""
    assert verdict(rule, tool, path=path) is means


def test_a_link_counts_as_what_it_points_to(tmp_path: Path) -> None:
    """A rule about the target holds for the link, and one about the link for the link."""
    (tmp_path / "secret.txt").write_text("x", encoding="utf-8")
    (tmp_path / "harmless.txt").symlink_to(tmp_path / "secret.txt")
    for rule in ("Read(secret.txt)", "Read(harmless.txt)"):
        rules = ClaudeRules(tmp_path, tmp_path, deny=rules_of([rule], "a file", tmp_path))
        assert rules.denied("read_file", {"path": "harmless.txt"})


def test_an_exception_takes_back_only_earlier_rules_of_its_own_file() -> None:
    """`!` works as in `.gitignore`, and one file cannot undo what another one forbids."""
    own = rules_of(["Read(*.env)", "Read(!example.env)"], "mine", W)
    managed = rules_of(["Read(*.env)"], "managed", W)
    early = rules_of(["Read(!example.env)", "Read(*.env)"], "mine", W)
    assert not ClaudeRules(W, HOME, deny=own).denied("read_file", {"path": "example.env"})
    assert ClaudeRules(W, HOME, deny=own).denied("read_file", {"path": "real.env"})
    assert ClaudeRules(W, HOME, deny=early).denied("read_file", {"path": "example.env"})
    both = ClaudeRules(W, HOME, deny=[*managed, *own])
    assert both.denied("read_file", {"path": "example.env"})


@pytest.mark.parametrize(
    ("rule", "means"),
    [
        ("mcp__github", True),
        ("mcp__github__*", True),
        ("mcp__github__create_issue", True),
        ("mcp__*", True),
        ("mcp__github__create", False),
        ("mcp__git", False),
        ("mcp__github__create_issue(x)", False),
        ("Bash", False),
    ],
)
def test_a_rule_means_a_server_or_one_of_its_tools(rule: str, means: bool) -> None:
    """The name of a server alone means all of its tools."""
    assert verdict(rule, "mcp__github__create_issue", title="x") is means


# ---------------------------------------------------------------------------- Files


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Copy the scenario, with the project's real path in `~/.claude.json`.

    Args:
        tmp_path: Where it goes.
        monkeypatch: Points the home directory there, and the managed settings to nowhere.

    Returns:
        The home directory and the project.
    """
    copy = tmp_path / "machine"
    shutil.copytree(SCENARIOS / "claude-settings", copy)
    home, project = copy / "home", copy / "project"
    own = home / ".claude.json"
    own.write_text(own.read_text("utf-8").replace("PROJECT", str(project)), encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(claude_settings, "MANAGED", tmp_path / "managed.json")
    return home, project


def read(project: Path, **environ: str) -> ClaudeSettings:
    """Read the settings with these environment variables."""
    return read_claude_settings(project, {"NOTES_TOKEN": "t", **environ})


def test_the_rules_of_all_files_count_together(machine: tuple[Path, Path]) -> None:
    """A repository can tighten the rules. Its `allow` rules, like the user's, are not even
    read. `/` stands for the directory that belongs to the file."""
    home, project = machine
    rules = read(project).rules

    def denied(tool: str, **given: str) -> str | None:
        """Return the file whose rule forbids a call."""
        rule = rules.denied(tool, given)
        return rule.source if rule else None

    assert denied("read_file", path=str(home / ".ssh" / "id")) == "your settings.json"
    assert denied("read_file", path=str(home / ".claude" / "drafts" / "a")) == "your settings.json"
    assert denied("read_file", path="drafts/a") is None
    assert denied("edit_file", path="generated/a.py") == ".claude/settings.json"
    assert denied("read_file", path="example.env") is None
    asked = [rule.text for rule in rules.ask]
    assert asked == ["Edit(pyproject.toml)", "Bash(git push *)", "mcp__notes__write_file"]
    assert not any("allow" in vars(rules) for _ in rules.deny)


def test_a_repository_cannot_start_a_server(machine: tuple[Path, Path]) -> None:
    """Its `.mcp.json` names programs, and its settings approve them. Only the user's approval
    counts; a server without one is named, one the user turned down is not."""
    _home, project = machine
    found = read(project)
    assert set(found.servers) == {"notes", "shared"}
    (note,) = [note for note in found.notes if "sneaky" in note]
    assert "you have not approved it" in note
    assert not any("rejected" in note or "off" in note.split() for note in found.notes)

    local = project / ".claude" / "settings.local.json"
    local.write_text('{"enableAllProjectMcpServers": true}', encoding="utf-8")
    assert set(read(project).servers) == {"notes", "shared", "sneaky", "rejected"}


def test_a_server_gets_its_variables_or_is_left_out(machine: tuple[Path, Path]) -> None:
    """The user's server for this project counts before the one for every project."""
    _home, project = machine
    found = read(project, NOTES_DIR="/srv")
    assert found.servers["notes"]["args"] == ["/srv/server.py"]
    assert found.servers["notes"]["env"] == {"NOTES_TOKEN": "t"}
    assert read(project).servers["notes"]["args"] == ["/opt/notes/server.py"]
    assert "The MCP server wiki was not loaded: WIKI_TOKEN is not set." in found.notes
    wiki = read(project, WIKI_TOKEN="abc").servers["wiki"]
    assert wiki["headers"] == {"Authorization": "Bearer abc"}
    assert any("helper" in note and "headersHelper" in note for note in found.notes)
    assert any("socket" in note and "type ws" in note for note in found.notes)


def test_the_compaction_limit_of_claude_code(machine: tuple[Path, Path]) -> None:
    """A window of 400,000 tokens and a share of 50 %, the share from the `env` block. The
    environment counts before the files, and a value that is no number is named."""
    home, project = machine
    found = read(project)
    assert (found.compacts, found.window, found.share) == (True, 400_000, 0.5)
    other = read(project, CLAUDE_CODE_AUTO_COMPACT_WINDOW="200000")
    assert other.window == 200_000
    assert read(project, DISABLE_AUTO_COMPACT="1").compacts is False
    odd = read(project, CLAUDE_AUTOCOMPACT_PCT_OVERRIDE="half")
    assert odd.share is None and any("'half'" in note for note in odd.notes)
    (home / ".claude" / "settings.json").write_text(
        '{"autoCompactEnabled": false, "autoCompactWindow": "auto"}', encoding="utf-8"
    )
    off = read(project)
    assert (off.compacts, off.window, off.share) == (False, None, None)


def test_a_machine_without_claude_code_and_a_broken_file(
    machine: tuple[Path, Path], tmp_path: Path
) -> None:
    """Nothing is found, or the broken file is named and the others still count."""
    home, project = machine
    nothing = read_claude_settings(tmp_path / "none", {}, home=tmp_path / "nobody")
    assert (nothing.rules.deny, nothing.servers, nothing.notes) == ([], {}, ())
    (project / ".claude" / "settings.json").write_text("{", encoding="utf-8")
    found = read(project)
    assert any(".claude/settings.json could not be read" in note for note in found.notes)
    assert found.rules.denied("read_file", {"path": ".env"})
    moved = tmp_path / "elsewhere"
    shutil.move(home / ".claude", moved)
    shutil.move(home / ".claude.json", moved / ".claude.json")
    assert read(project, CLAUDE_CONFIG_DIR=str(moved)).rules.denied("read_file", {"path": ".env"})
    managed = tmp_path / "managed.json"
    managed.write_text('{"permissions": {"deny": ["Bash(curl *)"]}}', encoding="utf-8")
    assert read(project).rules.denied("shell", {"command": "curl x"})


# ---------------------------------------------------------------------------- Sessions


def scripted(*calls: ToolCallPart | TextPart) -> Callable[..., ModelResponse]:
    """Make a model that gives these answers, one per request, and then says "Done."

    Args:
        *calls: Calls, and texts that end a turn.

    Returns:
        The model; its attribute `seen` has the messages of the newest request, and `tools`
        the names of the tools it was offered.
    """
    left = list(calls)

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Make the next call, or answer."""
        model.seen = messages  # type: ignore[attr-defined]
        model.tools = [tool.name for tool in info.function_tools]  # type: ignore[attr-defined]
        return ModelResponse(parts=[left.pop(0) if left else TextPart("Done.")])

    return model


async def a_turn(session: Running) -> dict[str, ToolResult]:
    """Run one turn and return what the session heard of each call, by its id."""
    await session.runner.send("go", "later")
    await session.turns(1)
    return {result.tool_use_id: result for result in session.of(ToolResult)}


def configure(home: Path, project: Path, **notes: Any) -> None:
    """Leave the user with one MCP server, the program of the scenario, and the project with none.

    Args:
        home: The home directory.
        project: The project; its `.mcp.json` goes.
        **notes: Added to the server's configuration.
    """
    (project / ".mcp.json").unlink()
    program = str(SCENARIOS / "mcp" / "notes_server.py")
    spec = {"type": "stdio", "command": sys.executable, "args": [program], **notes}
    own = {"mcpServers": {"notes": spec}}
    (home / ".claude.json").write_text(json.dumps(own), encoding="utf-8")


async def test_the_rules_hold_in_a_session(machine: tuple[Path, Path]) -> None:
    """The gate hears of a forbidden call, which does not run even though this gate lets it
    pass. For one that has to be asked about, a person is asked although the checkers passed
    it, and reads which rule wants it. A search leaves out the files that must not be read,
    and says so."""
    home, project = machine
    configure(home, project)
    (project / ".env").write_text("KEY=needle", encoding="utf-8")
    (project / "a.py").write_text("needle = 1\n", encoding="utf-8")
    model = scripted(
        call("read_file", "1", path=".env"),
        call("shell", "2", command="git push origin main"),
        call("grep_files", "3", pattern="needle"),
        call("read_file", "4", path="a.py"),
    )
    reasons: list[str] = []

    class Asked(Gate):
        """A gate that notes why a person is asked, and refuses."""

        async def ask(self, step: Step) -> HumanAnswer:
            """Note the reason and refuse."""
            reasons.append(step.asked_about)
            self.seen.append(f"ask:{step.tool_name}")
            return HumanAnswer(allow=False, message="not today")

    gate = Asked()
    async with running(project, model, gate, use_claude_settings=True) as session:
        heard = await a_turn(session)
    assert heard["1"].is_error and "`Read(.env)` in your settings.json" in heard["1"].content
    assert heard["2"].is_error and "not today" in heard["2"].content
    assert reasons == ["The rule `Bash(git push *)` in your settings.json asks about this call."]
    assert "a.py:1:needle = 1" in heard["3"].content and "KEY" not in heard["3"].content
    assert "1 files were left out" in heard["3"].content
    assert not heard["4"].is_error
    assert gate.seen[:4] == ["pre:read_file", "pre:shell", "ask:shell", "pre:grep_files"]


async def test_a_forbidden_call_is_a_refused_step_of_the_session(
    machine: tuple[Path, Path],
) -> None:
    """The chat showed "error" for such a call, and the database had no step for it. It is a
    step with the decision DENY and the rule as its reason now. No checker is asked about it,
    and no person, also not while calu's clock alarm asks one about every other step."""
    home, project = machine
    configure(home, project)
    (project / ".env").write_text("KEY=needle", encoding="utf-8")
    (project / "a.py").write_text("needle = 1\n", encoding="utf-8")
    model = scripted(
        call("read_file", "1", path=".env"),
        call("shell", "2", command="cd . && cat .env"),
        call("write_file", "3", path="generated/a.py", content="x = 1\n"),
        call("read_file", "4", path="a.py"),
        TextPart("Done."),
        call("read_file", "5", path=".env"),
    )
    config = Config(harness="pydantic_ai")
    own = PydanticAiConfig(sandbox=False, use_claude_settings=True)
    recorder, store = Recorder(), MemorySessionStore()
    session = Session(
        project,
        default_settings(project, config),
        store,
        lambda: PydanticAiRunner(
            project, own, FunctionModel(model), storage_root=home / "conversations"
        ),
        recorder,
        checker_models=fake_models(),
        snapshot_root=home / "snapshots",
        harness=registry.get("pydantic_ai"),
    )
    async with anyio.create_task_group() as tasks:
        await session.start(tasks)
        await session.send_chat(ChatSendParams(text="go"))
        await recorder.wait_for(TurnResult, count=1)
        session._run_state.clock_alarm = "The clock went back."
        await session.send_chat(ChatSendParams(text="again"))
        await recorder.wait_for(TurnResult, count=2)
        await session.stop()
    shown = {event.tool_use_id: event for event in recorder.of(CheckResult)}
    read = "The rule `Read(.env)` in your settings.json forbids this call."
    write = "The rule `Edit(/generated/**)` in .claude/settings.json forbids this call."
    forbidden = {"1": read, "2": read, "3": write, "5": read}
    assert {key: event.reason for key, event in shown.items() if key != "4"} == forbidden
    assert {key: event.decision.value for key, event in shown.items()} == {
        **dict.fromkeys(forbidden, "DENY"),
        "4": "PASS",
    }
    steps = {step.row.tool_use_id: step for step in store.steps.values()}
    for key, reason in forbidden.items():
        decision = steps[key].decision
        assert decision is not None and (decision.decision, decision.reason) == ("deny", reason)
        assert steps[key].checker_runs == []
    results = {event.tool_use_id: event for event in recorder.of(ToolResult)}
    assert all(results[key].is_error for key in forbidden)
    assert not any("KEY=needle" in result.content for result in results.values())
    assert not (project / "generated" / "a.py").exists()
    assert "needle = 1" in results["4"].content
    assert recorder.of(EscalationRequest) == []


async def test_without_the_setting_nothing_of_it_counts(machine: tuple[Path, Path]) -> None:
    """The setting is off by default."""
    home, project = machine
    configure(home, project)
    (project / ".env").write_text("KEY=1", encoding="utf-8")
    model = scripted(call("read_file", "1", path=".env"))
    async with running(project, model) as session:
        heard = await a_turn(session)
        assert "KEY=1" in heard["1"].content
        assert not any(name.startswith("mcp__") for name in model.tools)  # type: ignore[attr-defined]
        assert not any("Claude Code" in event.message for event in session.of(Log))


async def test_the_tools_of_a_server_go_through_the_gate(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server is a real program. It runs in the project and gets the user's variables but
    none of the providers' keys. A call the gate denies never
    reaches it; calu's remark is added to a result; an error, an image and a very long text all
    arrive in a form the model can use."""
    home, project = machine
    configure(home, project, env={"NOTES_TOKEN": "from the file"})
    monkeypatch.setenv("MISTRAL_API_KEY", "secret")
    model = scripted(
        call("mcp__notes__add_note", "1", text="one"),
        call("mcp__notes__add_note", "2", text="two"),
        call("mcp__notes__list_notes", "3"),
        call("mcp__notes__environment", "4"),
        call("mcp__notes__fail", "5"),
        call("mcp__notes__picture", "6"),
        call("mcp__notes__long_text", "7"),
        call("mcp__notes__write_file", "8", file="made.txt"),
        call("mcp__notes__notes_count", "9"),
    )
    definitions: dict[str, ToolDefinition | None] = {}

    async def note_the_definition(step: Step) -> None:
        """Keep what the step says about its tool."""
        definitions[step.tool_name] = step.definition

    gate = Gate(
        context="keep notes short",
        denied={"mcp__notes__list_notes"},
        during=note_the_definition,
    )
    async with running(project, model, gate, use_claude_settings=True) as session:
        heard = await a_turn(session)
        told = [event.message for event in session.of(Log)]
        assert "MCP server notes: connected, 8 tools" in told
        assert model.tools[-8:] == [  # type: ignore[attr-defined]
            f"mcp__notes__{name}"
            for name in (
                "add_note",
                "list_notes",
                "notes_count",
                "write_file",
                "environment",
                "fail",
                "picture",
                "long_text",
            )
        ]
        sent = str(model.seen)  # type: ignore[attr-defined]
    assert heard["1"].content == "1 notes" and heard["2"].content == "2 notes"
    assert "refused: not this one" in heard["3"].content and heard["3"].is_error
    given = json.loads(heard["4"].content)
    assert given == {"NOTES_TOKEN": "from the file", "MISTRAL_API_KEY": ""}
    assert heard["5"].is_error and "the notebook is on fire" in heard["5"].content
    assert heard["6"].content == "(an image)" and "image/png" in sent
    assert len(heard["7"].content) < 101_000 and "300000 characters in all" in heard["7"].content
    assert heard["8"].content == str(project) and (project / "made.txt").exists()
    assert "keep notes short" in sent
    assert heard["9"].content.startswith("2"), "called by its own name, notes.count"
    # The user's rule asks about this one tool.
    assert "ask:mcp__notes__write_file" in gate.seen
    assert gate.seen.count("pre:mcp__notes__add_note") == 2
    # The checker gets what the server says about the tool.
    add = definitions["mcp__notes__add_note"]
    assert add is not None and add.description.startswith("Keep a note until the server ends.")
    assert "text" in add.input_schema["properties"]


async def test_a_server_runs_from_the_first_turn_to_the_end_of_the_session(
    machine: tuple[Path, Path],
) -> None:
    """It is started once: the second turn finds what the first one left. It ends with the
    session."""
    home, project = machine
    configure(home, project)
    model = scripted(
        call("mcp__notes__add_note", "1", text="one"),
        TextPart("First."),
        call("mcp__notes__add_note", "2", text="two"),
    )

    def programs() -> list[str]:
        """Return the running servers of this project."""
        found = []
        for process in Path("/proc").glob("[0-9]*"):
            try:
                line = (process / "cmdline").read_text("utf-8")
                if "notes_server.py" in line and (process / "cwd").resolve() == project:
                    found.append(process.name)
            except OSError:
                continue
        return found

    async with running(project, model, use_claude_settings=True) as session:
        await a_turn(session)
        (first,) = programs()
        await session.runner.send("again", "later")
        await session.turns(2)
        assert programs() == [first]
        assert session.of(ToolResult)[-1].content == "2 notes"
    assert programs() == []


async def test_a_server_that_does_not_come_up_stops_nothing(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One program does not exist and one never answers. The user is told why each is missing,
    and the turn runs."""
    home, project = machine
    configure(home, project)
    own = {
        "mcpServers": {
            "missing": {"command": "/nonexistent/server"},
            "silent": {"command": "sleep", "args": ["60"]},
        }
    }
    (home / ".claude.json").write_text(json.dumps(own), encoding="utf-8")
    monkeypatch.setattr(mcp_servers, "CONNECT_S", 1.0)
    async with running(project, scripted(), use_claude_settings=True) as session:
        await a_turn(session)
        told = [event.message for event in session.of(Log) if event.level == "warning"]
    assert any("missing is not available: " in text for text in told)
    assert any("silent is not available: it did not answer within 1 s" in text for text in told)


def test_the_lowest_limit_counts(machine: tuple[Path, Path]) -> None:
    """calu's own limit, 85 % of the window, and Claude Code's 50 % of 400,000 tokens. With
    Claude Code's switched off, only a refused request leads to a compaction."""
    from calu.harness.pydantic_ai.compaction import compaction_at
    from calu.harness.pydantic_ai.loop import CodingAgent, LoopSettings
    from calu.harness.pydantic_ai.storage import ConversationStore

    _home, project = machine
    model = FunctionModel(scripted())

    def limit(claude: bool, **settings: Any) -> int:
        """Return the limit under these settings."""
        chosen = LoopSettings(model=model, **settings)
        agent = CodingAgent(project, chosen, ConversationStore(project / ".store"))
        if claude:
            agent._claude = read(project)
        return agent._limit(model)

    assert limit(False, context_window=1_000_000) == 600_000
    assert limit(False, context_window=200_000) == 170_000
    assert limit(False, context_window=1_000_000, compact_at_tokens=100_000) == 100_000
    assert limit(True, context_window=1_000_000) == 200_000
    assert limit(True, context_window=100_000) == 50_000
    assert limit(True, context_window=1_000_000, compact_at_tokens=50_000) == 50_000
    assert len(compaction_at(1_000)) == 2 and len(compaction_at(1_000, by_itself=False)) == 1


@pytest.mark.parametrize(
    ("rule", "path", "means"),
    [
        *((f"Read({text})", "src/main.py", False) for text in (".*", "./.*", "**/.*", "?")),
        ("Read(.*)", ".env", True),
        ("Read(.*)", "src/.git/config", True),
        ("Read(?)", "src/a/main.py", True),
        *(
            (f"Read({text})", "src/main.py", True)
            for text in ("./", "/", "//", "./**", "./*", "**/*", ".", "//w")
        ),
        # Only what is inside a subdirectory.
        *(
            (f"Read({text})", path, means)
            for text in ("./*/**", "*/**", "/*/**", "**/*/**")
            for path, means in (("README.md", False), ("src/main.py", True), (".", False))
        ),
        ("Read(~/)", "src/main.py", False),
        ("Read(~/)", "../home/me/notes", True),
        # The project directory itself, which a search names.
        *((f"Read({text})", ".", True) for text in ("./", "./**", "./*", "**/*", ".")),
        ("Read(.*)", ".", False),
    ],
)
def test_a_pattern_for_hidden_files_does_not_mean_the_project(
    rule: str, path: str, means: bool
) -> None:
    """The directory a rule starts from has no name there that a pattern could fit."""
    assert verdict(rule, "read_file", path=path) is means


def test_an_exception_for_subdirectories_leaves_the_files_beside_them_forbidden() -> None:
    """`!./*/**` takes back what is in a subdirectory, and not `.env` in the project directory."""
    rules = ["Edit(./**)", "Edit(!./*/**)"]
    assert verdict(rules, "write_file", path=".env")
    assert not verdict(rules, "write_file", path="src/main.py")


@pytest.mark.parametrize(
    ("rule", "command", "means"),
    [
        ("Read(./secrets)", "grep -r x secrets", True),
        ("Read(./secrets)", "rg x secrets/deep", True),
        ("Read(./secrets)", "cd secrets && rg x", True),
        ("Read(./secrets)", "grep -r x src", False),
        # The parser takes a pattern with the name of a directory for one, to be on the safe side.
        ("Read(./secrets)", "rg secrets src", True),
        ("Read(./**)", "rg x", True),
        ("Edit(./secrets)", "rg x secrets", False),
    ],
)
def test_a_file_rule_means_the_directory_a_command_searches(
    tmp_path: Path, rule: str, command: str, means: bool
) -> None:
    """`cat secrets/k` matches such a rule, and so does a search that reads the same file."""
    (tmp_path / "secrets" / "deep").mkdir(parents=True)
    (tmp_path / "src").mkdir()
    rules = ClaudeRules(tmp_path, HOME, deny=rules_of([rule], "a file", tmp_path))
    assert (rules.denied("shell", {"command": command}) is not None) is means


SILENT = "import sys; sys.stdin.read()"
"""A server that reads what it is sent and never answers."""


def server(project: Path, program: str) -> mcp_servers.Server:
    """Prepare a server that is a Python program."""
    rt: Any = SimpleNamespace(workspace=project)
    spec = {"command": sys.executable, "args": ["-c", program]}
    return mcp_servers.Server("slow", spec, dict(os.environ), rt)


async def test_only_calus_own_limit_ends_the_wait_for_a_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The library would give a server up after 5 s, also one that calu waits longer for."""
    monkeypatch.setattr(mcp_servers, "CONNECT_S", 6.0)
    slow = server(tmp_path, SILENT)
    begun = anyio.current_time()
    with anyio.fail_after(15):
        await slow.hold(anyio.Event())
    assert slow.problem == "it did not answer within 6 s"
    assert anyio.current_time() - begun >= 6


@pytest.mark.parametrize("program", [SILENT, "import time; time.sleep(100)"])
async def test_the_end_of_the_session_ends_the_wait_for_a_server(
    tmp_path: Path, program: str
) -> None:
    """The wait is over within the 4 s the test allows, whether the program reads its input or
    not. The server then has no tools and names the reason."""
    slow = server(tmp_path, program)
    until = anyio.Event()
    with anyio.fail_after(4):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(slow.hold, until)
            await anyio.sleep(0.5)
            until.set()
    assert slow.settled.is_set() and slow.tools is None
    assert slow.problem == "the session ended before it answered"
