"""The Antigravity runner against `agy acp` played from a script, with calu's real hook command.

`test-scenarios/harness/antigravity/fake_acp_server.py` says what the played program does and
how that was measured. The tests start it and the hook as processes and write below `tmp_path`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu import asuser
from calu.checkers.model import Step
from calu.config import Config
from calu.harness import registry as harness_registry
from calu.harness.adapters.antigravity import acp_runner
from calu.harness.adapters.antigravity.acp_runner import AntigravityRunner
from calu.harness.adapters.antigravity.config import AntigravityConfig
from calu.harness.adapters.antigravity.gemini_dir import (
    TOKEN_FILES,
    delete_conversation,
    prepare_gemini_dir,
)
from calu.harness.adapters.antigravity.harness import ANTIGRAVITY_HARNESS as HARNESS
from calu.harness.adapters.antigravity.install import agy_cli_path
from calu.harness.api import (
    NOT_FROM_USER,
    Fork,
    ForkRefused,
    HumanAnswer,
    ModelChangeFailed,
    PermissionModeChangeFailed,
    SideQuestionFailed,
    StartRefused,
)
from calu.harness.api.runner import SIDE_QUESTION
from calu.launch import RunAs
from calu.protocol.messages import (
    AgentsUpdate,
    AssistantText,
    Event,
    Log,
    ToolResult,
    ToolUse,
    TurnResult,
    UserInput,
)
from tests.unit.harness_running import Gate, Running, started

pytestmark = pytest.mark.anyio

SERVER = (
    Path(__file__).resolve().parents[2] / "test-scenarios/harness/antigravity/fake_acp_server.py"
)


def play(project: Path, *turns: list[dict[str, Any]], **script: Any) -> AntigravityRunner:
    """Make a runner whose `agy` plays a script.

    Args:
        project: The project directory; the script is written into it.
        *turns: The actions of each turn.
        **script: Other fields of the script. `config` is not written there: it is the
            runner's configuration.

    Returns:
        The runner.
    """
    config = script.pop("config", AntigravityConfig())
    path = project / "script.json"
    path.write_text(json.dumps({"turns": turns, **script}), encoding="utf-8")
    return AntigravityRunner(project, config, command=[sys.executable, str(SERVER), str(path)])


def shell(command: str = "true", **more: Any) -> dict[str, Any]:
    """Script a shell command.

    Args:
        command: The command line.
        **more: Other fields of the action.

    Returns:
        The action.
    """
    return {"tool": "run_command", "input": {"CommandLine": command}, **more}


def said(session: Running[AntigravityRunner]) -> list[str]:
    """Return what the agent wrote, one entry per finished text.

    Args:
        session: The session.

    Returns:
        The texts, in order.
    """
    return [event.text for event in session.of(AssistantText)]


async def test_a_turn_is_reported_in_order_however_slow_the_session_is(tmp_path: Path) -> None:
    """The session takes 50 ms for every event, longer than the program between two of them.
    Text, call, result and text still arrive in the order they happened, and the turn's result
    is the last text (R8, R35)."""
    runner = play(
        tmp_path,
        [{"text": "Looking"}, {"text": " now."}, shell(result="a.py"), {"text": "One file."}],
    )

    async def slowly(_event: Event, _runner: AntigravityRunner) -> None:
        """Take as long as a database write on a busy machine."""
        await anyio.sleep(0.05)

    async with started(runner, on_event=slowly) as session:
        await runner.send("go", "later")
        await session.turns(1)
    kinds = [
        type(event).__name__
        for event in session.events
        if isinstance(event, UserInput | AssistantText | ToolUse | ToolResult | TurnResult)
    ]
    assert kinds == [
        *("UserInput", "AssistantText", "ToolUse", "ToolResult", "AssistantText", "TurnResult")
    ]
    assert said(session) == ["Looking now.", "One file."]
    assert session.of(TurnResult)[0].result == "One file."


async def test_a_command_is_reviewed_and_an_edit_reported_before_the_result(
    tmp_path: Path,
) -> None:
    """The session measures what a call wrote, and gives its locks back, when it hears of the
    result, so the gate has to come first. The remark on the command reaches the model with
    its next call."""
    edit = {"Path": "a.py", "Target": "a", "Replacement": "b"}
    runner = play(tmp_path, [shell(), {"tool": "edit_file", "input": edit}, {"text": "$NOTES"}])
    gate = Gate(write_set_note="about the files")

    async def note_result(event: Event, _runner: AntigravityRunner) -> None:
        """Record in the gate's list when the session hears of a result."""
        if isinstance(event, ToolResult):
            gate.seen.append("result")

    async with started(runner, gate, on_event=note_result) as session:
        await runner.send("go", "later")
        await session.turns(1)
    assert gate.seen == [
        *("pre:run_command", "review:run_command", "result"),
        *("pre:edit_file", "succeeded:edit_file", "result"),
    ]
    assert said(session) == ["about the files"]
    assert [event.text for event in session.of(UserInput)] == ["go", "about the files"]


@pytest.mark.parametrize("skip_hook", [False, True])
@pytest.mark.parametrize("by", ["checker", "person"])
async def test_a_refused_call_does_not_run(tmp_path: Path, by: str, skip_hook: bool) -> None:
    """Refused by the checkers or by a person, in the hook or, when the hook did not run, over
    ACP. Either way the file is not written, the gate was asked once, and the model reads why."""
    runner = play(
        tmp_path,
        [shell(writes={"ran.txt": "x"}, skip_hook=skip_hook), {"text": "$NOTES"}],
    )
    gate = Gate(
        denied={"run_command"} if by == "checker" else set(),
        asked={"run_command"},
        answer=HumanAnswer(allow=False, message="please not"),
    )
    reason = "not this one" if by == "checker" else "please not"
    async with started(runner, gate) as session:
        await runner.send("go", "later")
        await session.turns(1)
    assert len(gate.steps) == 1 and gate.steps[0].harness == "antigravity"
    assert not (tmp_path / "ran.txt").exists()
    (result,) = session.of(ToolResult)
    assert result.is_error
    told = said(session)[0] if skip_hook else result.content
    assert reason in told


@pytest.mark.parametrize("skip_hook", [False, True])
async def test_a_call_of_an_mcp_tool_goes_by_the_tools_own_name(
    tmp_path: Path, skip_hook: bool
) -> None:
    """The gate and the clients get the name and the input that Claude Code would give, and the
    gate the definition, whether the hook asks or ACP does. The next call is no MCP tool."""
    given = {"ServerName": "notes", "ToolName": "add_note", "Arguments": {"text": "x"}}
    runner = play(
        tmp_path,
        [
            {"tool": "call_mcp_tool", "input": given, "skip_hook": skip_hook},
            {"tool": "mcp_notes_add_note", "input": {"text": "y"}, "skip_hook": skip_hook},
            shell(skip_hook=skip_hook),
        ],
    )
    runner._directory = SERVER.parent / "gemini"
    gate = Gate()
    async with started(runner, gate) as session:
        await runner.send("go", "later")
        await session.turns(1)
    called = [
        ("mcp__notes__add_note", {"text": "x"}),
        ("mcp__notes__add_note", {"text": "y"}),
        ("run_command", {"CommandLine": "true"}),
    ]
    assert [(step.tool_name, step.tool_input) for step in gate.steps] == called
    assert [(use.name, use.input) for use in session.of(ToolUse)] == called
    assert [step.definition is not None for step in gate.steps] == [True, True, False]
    assert "succeeded:mcp__notes__add_note" in gate.seen


async def test_an_approval_lets_a_call_run_once(tmp_path: Path) -> None:
    """Two calls with the same id, the second without its hook: the first approval is used
    up, so the gate judges the second call too, and refuses it."""
    runner = play(
        tmp_path,
        [
            shell("one", call_id="c", writes={"one.txt": "x"}),
            shell("two", call_id="c", writes={"two.txt": "x"}, skip_hook=True),
        ],
    )
    gate = Gate()

    async def refuse_the_second(step: Step) -> None:
        """Deny every call after the first."""
        if len(gate.steps) > 1:
            gate.denied = {step.tool_name}

    gate.during = refuse_the_second
    async with started(runner, gate) as session:
        await runner.send("go", "later")
        await session.turns(1)
    assert [step.tool_input["CommandLine"] for step in gate.steps] == ["one", "two"]
    assert (tmp_path / "one.txt").exists() and not (tmp_path / "two.txt").exists()


async def test_a_persons_note_and_a_checkers_remark_reach_the_agent(tmp_path: Path) -> None:
    """A remark on an approved call, the note of the person who approved one, and a note for
    the main agent all come with the next model call. Only the last is a message of its own."""
    runner = play(tmp_path, [shell(), {"tool": "write_file", "input": {}}, {"text": "$NOTES"}])
    gate = Gate(
        context="a remark",
        main_note="for the main agent",
        asked={"write_file"},
        answer=HumanAnswer(allow=True, note="only this once"),
    )
    async with started(runner, gate) as session:
        await runner.send("go", "later")
        await session.turns(1)
    assert said(session) == ["for the main agent|a remark|only this once"]
    sources = [(event.text, event.source) for event in session.of(UserInput)]
    assert sources == [("go", "user"), ("for the main agent", NOT_FROM_USER)]


async def test_a_failed_prompt_is_an_error_and_the_next_one_is_not(tmp_path: Path) -> None:
    """`agy` answers a prompt with an error, as for a used-up quota. The user reads it, and
    the session goes on."""
    runner = play(tmp_path, [{"text": "Hm."}, {"fail": "quota used up"}], [{"text": "Fine."}])
    async with started(runner) as session:
        await runner.send("work", "later")
        await session.turns(1)
        await runner.send("again", "later")
        await session.turns(2)
    first, second = session.of(TurnResult)
    assert first.is_error and "quota used up" in (first.result or "")
    assert (second.is_error, second.result) == (False, "Fine.")


async def test_a_message_sent_now_steers_the_turn_without_ending_it(tmp_path: Path) -> None:
    """`agy` answers the first prompt at once when a second one comes. The turn goes on, so
    the session must not hear that it ended before the work is done. A note sent meanwhile
    comes with the next model call, a message for later has a turn of its own."""
    runner = play(
        tmp_path,
        [{"until": "sent"}, shell(), {"text": "$PROMPTS / $NOTES"}, {"text": "$NOTES"}],
        [{"text": "second turn"}],
    )
    async with started(runner) as session:
        await runner.send("work", "later")
        await runner.send("queued", "later")
        while not session.of(UserInput):
            await anyio.sleep(0.005)
        await runner.send("also this", "next")
        await runner.send_note("a note")
        (tmp_path / "sent").touch()
        await session.turns(2)
    shown = [
        "-- end --" if isinstance(event, TurnResult) else event.text
        for event in session.events
        if isinstance(event, UserInput | AssistantText | TurnResult)
    ]
    assert shown == [
        *("work", "also this", "a note", "$PROMPTS / $NOTESa note", "-- end --"),
        *("queued", "second turn", "-- end --"),
    ]


async def test_a_note_after_the_last_model_call_starts_a_turn(tmp_path: Path) -> None:
    """A review can finish when the model has already answered. Its note is not left lying
    until the user writes again (R9)."""
    runner = play(tmp_path, [{"text": "done"}, {"until": "sent"}], [{"text": "I see."}])
    async with started(runner) as session:
        await runner.send("work", "later")
        while not session.of(UserInput):
            await anyio.sleep(0.005)
        await anyio.sleep(0.3)  # past the model call's hook
        await runner.send_note("a late note")
        (tmp_path / "sent").touch()
        await session.turns(2)
    assert [event.text for event in session.of(UserInput)] == ["work", "a late note"]
    assert session.of(UserInput)[1].source == NOT_FROM_USER


async def test_an_interrupt_ends_the_wait_for_a_person(tmp_path: Path) -> None:
    """The user interrupts while a call waits for a decision. The question is dropped, the
    call does not run, and the next message starts a turn."""
    runner = play(tmp_path, [shell(writes={"ran.txt": "x"})], [{"text": "after"}])
    waiting, dropped = anyio.Event(), anyio.Event()

    async def wait_for_ever(_step: Step) -> None:
        """Play a person who does not answer."""
        waiting.set()
        try:
            await anyio.sleep_forever()
        finally:
            dropped.set()

    async with started(runner, Gate(during=wait_for_ever)) as session:
        await runner.send("work", "later")
        with anyio.fail_after(10):
            await waiting.wait()
            await runner.interrupt()
            await dropped.wait()
        await session.turns(1)
        assert session.of(TurnResult)[0].subtype == "interrupted"
        await runner.send("go on", "later")
        await session.turns(2)
    assert not (tmp_path / "ran.txt").exists()
    assert said(session) == ["after"]


async def test_a_subagent_is_listed_with_its_task_and_its_calls(tmp_path: Path) -> None:
    """The subagent is known by the id of the call that started it, as with Claude Code, and
    its calls carry that id. It is running until its Stop hook, and the gate judges each of
    its calls once (R10)."""
    task = {"Role": "Reader", "TypeName": "research", "Prompt": "Read a.py"}
    runner = play(
        tmp_path,
        [
            {
                "tool": "invoke_subagent",
                "input": task,
                "call_id": "start",
                "result": 'started: {"conversationId": "child"}',
            },
            {
                "tool": "read_file",
                "input": {"Path": "a.py"},
                "agent": "child",
                "call_id": "read",
            },
            {
                "tool": "send_message",
                "input": {"Recipient": "root", "Message": "Nothing odd."},
                "agent": "child",
                "call_id": "report",
            },
            {"stop": "child"},
        ],
        session_id="root",
    )
    gate = Gate()
    async with started(runner, gate) as session:
        await runner.send("look", "later")
        await session.turns(1)
    assert [(step.tool_name, step.agent_id) for step in gate.steps] == [
        ("invoke_subagent", None),
        ("read_file", "start"),
        ("send_message", "start"),
    ]
    assert {event.name: event.agent_id for event in session.of(ToolUse)} == {
        "invoke_subagent": None,
        "read_file": "start",
        "send_message": "start",
    }
    updates = [event.agents[0] for event in session.of(AgentsUpdate)]
    assert [agent.status for agent in updates] == ["running", "completed"]
    assert (updates[0].agent_id, updates[0].description) == ("start", "Reader")
    assert updates[0].task == "Read a.py"
    assert session.of(TurnResult)[0].background_tasks == 0


async def test_a_resume_shows_no_old_text_as_new(tmp_path: Path) -> None:
    """`session/load` would send the old conversation again, and the session would record it
    as happening now (R6). A fork gets an id of its own; one before a turn is refused."""
    runner = play(tmp_path, [{"text": "new text"}])
    async with started(runner, resume_id="earlier") as session:
        assert runner.session_id == "earlier"
        await runner.send("go on", "later")
        await session.turns(1)
    assert said(session) == ["new text"]

    copy = play(tmp_path, [{"text": "copy"}])
    async with started(copy, resume_id="earlier", fork=Fork()):
        assert copy.session_id == "earlier-fork"
    with pytest.raises(ForkRefused):
        await play(tmp_path).run(Gate(), _ignore, "earlier", Fork(before_turn=2))


async def test_the_settings_reach_the_program(tmp_path: Path) -> None:
    """The model and the thinking level are set. One that `agy` refuses is a warning and not
    the end of the session. What the model offers is what the clients can choose from."""
    config = AntigravityConfig(model="neon", effort="max")
    runner = play(
        tmp_path, [{"text": "ok"}], config=config, models=["low", "neon"], levels=["low", "high"]
    )
    async with started(runner) as session:
        assert runner.capabilities.models == ("low", "neon")
        assert runner.capabilities.efforts == ("low", "high")
        (warning,) = session.of(Log)
        assert "refused effort 'max'" in warning.message
        await runner.set_model("low")
        with pytest.raises(ModelChangeFailed, match="unknown model"):
            await runner.set_model("other")
        with pytest.raises(PermissionModeChangeFailed):
            await runner.set_mode("auto")


async def test_a_side_question_is_answered_beside_the_turn(tmp_path: Path) -> None:
    """A question comes while the agent works. The answer is there before the turn ends, and the
    session hears nothing of it: no message, no text, no result, and the agent's own prompts and
    notes are the same. Earlier questions go along, and the fork is closed."""
    runner = play(
        tmp_path,
        [{"until": "answered"}, {"text": "$PROMPTS / $NOTES"}, {"text": "$PROMPTS"}],
        side=[[{"text": "Reading "}, {"text": "a.py."}], [{"text": "$ASKED"}]],
    )
    async with started(runner) as session:
        await runner.send("work", "later")
        await runner.send_note("a note")
        while not session.of(UserInput):
            await anyio.sleep(0.005)
        assert await runner.side_question("What now?") == "Reading a.py."
        asked = await runner.side_question("And then?", [("What now?", "Reading a.py.")])
        assert not session.of(TurnResult)
        (tmp_path / "answered").touch()
        await session.turns(1)
    assert asked.startswith(SIDE_QUESTION)
    assert asked.endswith("Asked before: What now?\nYour answer: Reading a.py.\n\nAnd then?")
    assert said(session)[0].endswith("work")
    assert "What now?" not in str(session.events)
    assert (tmp_path / "closed.txt").read_text().split() == ["side-1", "side-2"]


@pytest.mark.parametrize("skip_hook", [False, True])
async def test_a_side_question_gets_no_tool(tmp_path: Path, skip_hook: bool) -> None:
    """The model calls a tool in the fork. The hook refuses it, and if the hook failed, the
    permission request is refused. The session's gate is asked nothing and sees no subagent."""
    call = {"tool": "run_command", "skip_hook": skip_hook}
    runner = play(tmp_path, side=[[call, {"text": "No idea."}], [call]])
    gate = Gate()
    async with started(runner, gate) as session:
        answer = await runner.side_question("What does a.py say?")
        assert answer == ("" if skip_hook else f"[{acp_runner.NO_SIDE_TOOLS}]") + "No idea."
        if skip_hook:
            with pytest.raises(SideQuestionFailed, match="wanted to use a tool"):
                await runner.side_question("And b.py?")
    assert gate.steps == [] and session.of(AgentsUpdate) == []
    assert not (tmp_path / "side-ran").exists()


async def test_a_side_question_that_fails_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error of `agy`, a fork that never answers, and a session that is not open. The fork is
    closed in the first two cases, and the session goes on."""
    monkeypatch.setattr(acp_runner, "SIDE_QUESTION_TIMEOUT_S", 0.5)
    runner = play(
        tmp_path, [{"text": "fine"}], side=[[{"fail": "quota used up"}], [{"until": "never"}]]
    )
    with pytest.raises(SideQuestionFailed, match="No Antigravity session"):
        await runner.side_question("Anybody there?")
    async with started(runner) as session:
        with pytest.raises(SideQuestionFailed, match="quota used up"):
            await runner.side_question("First?")
        with pytest.raises(SideQuestionFailed, match="in time"):
            await runner.side_question("Second?")
        await runner.send("work", "later")
        await session.turns(1)
    assert said(session) == ["fine"]
    assert (tmp_path / "closed.txt").read_text().split() == ["side-1", "side-2"]


def test_a_deleted_conversation_leaves_the_others(tmp_path: Path) -> None:
    """The files of one conversation go. The other one stays, and an id that is no id reaches
    nothing outside."""
    mine, other = "bae4f59b-7735-4e85-8427-4313b438ea00", "29b6fadc-ef48-4563-a103-a0d89c673df4"
    cli_dir = tmp_path / "antigravity-cli"
    for name in (mine, other):
        for path in (f"conversations/{name}.db", f"conversations/{name}.db-wal"):
            (cli_dir / path).parent.mkdir(parents=True, exist_ok=True)
            (cli_dir / path).touch()
        (cli_dir / "brain" / name / "scratch").mkdir(parents=True)
    delete_conversation(tmp_path, "../..")
    delete_conversation(tmp_path, mine)
    left = {path.relative_to(cli_dir).as_posix() for path in cli_dir.rglob("*")}
    assert left == {
        *("brain", f"brain/{other}", f"brain/{other}/scratch"),
        *("conversations", f"conversations/{other}.db", f"conversations/{other}.db-wal"),
    }


async def test_a_blank_line_on_stderr_does_not_stop_the_reading(tmp_path: Path) -> None:
    """After a blank line calu read no more, and the program stood still once the pipe was
    full (R7)."""
    noise = "\n" + "x" * 99 + "\n"
    runner = play(tmp_path, [{"stderr": noise * 3000}, {"text": "still here"}])
    async with started(runner) as session:
        await runner.send("go", "later")
        await session.turns(1)
    assert said(session) == ["still here"]


async def test_a_program_that_ends_by_itself_says_why(tmp_path: Path) -> None:
    """The error names the last lines it wrote."""
    runner = play(tmp_path, exit_after_open=True)
    with pytest.raises(RuntimeError, match=r"ended by itself.*said:\nlicence expired"):
        await runner.run(Gate(), _ignore)


async def test_an_untested_version_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hooks of `agy` change between releases, so another version could run unchecked."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    script = tmp_path / "script.json"
    script.write_text(json.dumps({"version": "9.9.0"}), encoding="utf-8")
    program = tmp_path / "agy"
    program.write_text(f"#!/bin/sh\nexec {sys.executable} {SERVER} {script}\n", encoding="utf-8")
    program.chmod(0o755)
    runner = AntigravityRunner(tmp_path, AntigravityConfig(cli_path=str(program)))
    with pytest.raises(StartRefused, match=r"9\.9\.0"):
        await runner.run(Gate(), _ignore)
    gone = AntigravityRunner(tmp_path, AntigravityConfig(cli_path=str(tmp_path / "none")))
    with pytest.raises(StartRefused, match="could not start"):
        await gone.run(Gate(), _ignore)


async def _ignore(_event: Event) -> None:
    """Take an event and do nothing with it."""


async def test_the_environment_and_the_prompt_the_program_gets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checkers' key and the hidden names are blank; the briefing goes into the prompt of
    a new conversation.

    The program writes its whole environment to `env.json` in `tmp_path`. Apart from the blank
    names, that includes the variables of the test run.
    """
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    monkeypatch.setenv("MY_SECRET", "secret")
    seen: dict[str, Any] = {}
    real = acp_runner.Peer.request

    async def record(self: Any, method: str, params: dict[str, Any]) -> Any:
        """Remember a request's parameters."""
        seen[method] = params
        return await real(self, method, params)

    monkeypatch.setattr(acp_runner.Peer, "request", record)
    log = tmp_path / "env.json"
    program = f"import json, os; json.dump(dict(os.environ), open({str(log)!r}, 'w'))"
    runner = AntigravityRunner(
        tmp_path,
        AntigravityConfig(),
        system_append="the briefing",
        hidden_env=frozenset({"MY_SECRET"}),
        command=[
            sys.executable,
            "-c",
            f"{program}; exec(open({str(SERVER)!r}).read())",
            "/dev/null",
        ],
    )
    (tmp_path / "script.json").write_text("{}", encoding="utf-8")
    runner._command = [*(runner._command or [])[:-1], str(tmp_path / "script.json")]
    async with started(runner):
        pass
    env = json.loads(log.read_text(encoding="utf-8"))
    assert (env["ANTHROPIC_API_KEY"], env["MY_SECRET"]) == ("", "")
    append = {"systemPrompt": {"append": "the briefing"}}
    assert seen["session/new"]["_meta"] == {"antigravity": append}


async def test_a_hidden_variable_in_pass_env_refuses_the_start(tmp_path: Path) -> None:
    """The same as for Claude Code: calu says so instead of leaving the variable out."""
    config = AntigravityConfig(pass_env=["CALU_TEST_DSN", "XAI_API_KEY"])
    runner = AntigravityRunner(tmp_path, config, hidden_env=frozenset({"XAI_API_KEY"}))
    with pytest.raises(StartRefused, match=r"config remove antigravity\.pass_env XAI_API_KEY"):
        await runner.run(Gate(), _ignore)


def test_as_root_agy_and_its_login_are_those_of_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sudo's PATH has no `~/.local/bin`, and `Path.home()` is root's home."""
    root, ada = tmp_path / "root", tmp_path / "ada"
    for home in (root, ada):
        login = home / ".gemini" / "antigravity-cli" / TOKEN_FILES[0]
        login.parent.mkdir(parents=True)
        login.write_text(home.name)
    program = ada / ".local" / "bin" / "agy"
    program.parent.mkdir(parents=True)
    program.touch()
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert agy_cli_path() == "agy"
    assert "Run `agy login`" in HARNESS.login_hint("You are not logged in", Config())
    monkeypatch.setattr(asuser, "_active", RunAs(uid=1000, gid=1000, home=str(ada)))
    assert agy_cli_path() == str(program)
    assert agy_cli_path("~/other/agy") == str(ada / "other" / "agy")
    elsewhere = tmp_path / "nvm" / "agy"
    elsewhere.parent.mkdir()
    elsewhere.touch(0o755)
    monkeypatch.setattr(asuser, "login_path", lambda: str(elsewhere.parent))
    assert agy_cli_path() == str(elsewhere), "the PATH that the agent gets counts"
    monkeypatch.setattr(asuser, "login_path", lambda: "")
    directory = prepare_gemini_dir(tmp_path / "own")
    assert (directory / "antigravity-cli" / TOKEN_FILES[1]).read_text() == "ada"
    advice = HARNESS.login_hint("You are not logged in", Config())
    assert f"sudo -u '#1000' env HOME={ada} {program} login" in advice


def test_the_harness_is_registered(tmp_path: Path) -> None:
    """Its names, its section of the settings, and the default report level there."""
    harness = harness_registry.get("antigravity")
    assert (harness.name, harness.product_name) == ("antigravity", "Antigravity CLI")
    config = harness.settings.with_agent(Config(), model="neon", effort="low")
    assert (config.antigravity.model, config.antigravity.effort) == ("neon", "low")
    assert harness.settings.agent(config).report_verbosity == "default"


@pytest.mark.parametrize(
    ("held", "answers_at_end"),
    [("session/new", False), ("initialize", False), ("initialize", True)],
)
async def test_a_stop_during_the_start_is_not_a_failure_of_agy(
    tmp_path: Path, held: str, answers_at_end: bool
) -> None:
    """calu ends the program while it still owes an answer: `run` returns without an error, also
    if the answer still comes and the next request finds stdin closed."""
    runner = play(tmp_path, holds=held, answers_at_end=answers_at_end)
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(runner.run, Gate(), _ignore)
        with anyio.fail_after(10):
            while not (tmp_path / "held").exists():
                await anyio.sleep(0.005)
            await runner.stop()
    assert runner.session_id is None


@pytest.mark.parametrize(
    "program",
    [
        "input()",
        # It answers `initialize`, but cannot take the request that follows.
        'import os; input(); os.close(0); print(\'{"id": 1, "result": {}}\')',
    ],
)
async def test_an_end_of_agy_during_the_start_is_still_a_failure(
    tmp_path: Path, program: str
) -> None:
    """Nobody stopped the session, so the error names the program."""
    runner = AntigravityRunner(
        tmp_path, AntigravityConfig(), command=[sys.executable, "-c", program]
    )
    with anyio.fail_after(10), pytest.raises(RuntimeError, match="ended by itself"):
        await runner.run(Gate(), _ignore)


async def test_the_usage_command_gets_no_hidden_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`agy usage` is started without the names that the session hides from `agy`; the other
    variables reach it."""
    program = tmp_path / "agy"
    names = ["ANTHROPIC_API_KEY", "XAI_API_KEY", "CALU_TEST_SEEN"]
    program.write_text(
        f"#!{sys.executable}\nimport json, os\n"
        f"print(json.dumps({{'response': '|'.join(os.environ.get(n, '') for n in {names})}}))\n",
        encoding="utf-8",
    )
    program.chmod(0o755)
    for name in names:
        monkeypatch.setenv(name, f"value of {name}")
    config = AntigravityConfig(cli_path=str(program))
    runner = AntigravityRunner(
        tmp_path, config, hidden_env=frozenset({"ANTHROPIC_API_KEY", "XAI_API_KEY"})
    )
    report = await runner.usage_report()
    assert (report.text, report.problem) == ("||value of CALU_TEST_SEEN", "")


async def test_side_question_cleans_up_side_map_and_call_decisions_stay_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`side_question` removes its fork id from `_side` on both success and failure,
    `_remember_call_decision` caps `_approved` at `MAX_TRACKED_CALLS`, and
    `gemini_dir` with `~` expands via `asuser.expanduser` rather than creating `./~`."""
    from calu import asuser
    from calu.harness.adapters.antigravity.acp_runner import MAX_TRACKED_CALLS
    from calu.launch import RunAs

    runner = play(tmp_path, side=[[{"text": "Answer."}]])
    async with started(runner):
        answer = await runner.side_question("what is here?")
        assert answer == "Answer."
        assert runner._side == {}
        # Failure path also cleans up `_side`.
        original_request = runner._peer.request

        async def fail_prompt(method: str, params: dict[str, object]) -> dict[str, object]:
            """Fail `session/prompt` after `session/fork` succeeds."""
            if method == "session/prompt":
                raise RuntimeError("prompt failed")
            return await original_request(method, params)

        monkeypatch.setattr(runner._peer, "request", fail_prompt)
        with pytest.raises(SideQuestionFailed):
            await runner.side_question("fails")
        assert runner._side == {}
        monkeypatch.setattr(runner._peer, "request", original_request)

    # `_approved` is bounded: the oldest entries are dropped.
    for i in range(MAX_TRACKED_CALLS + 10):
        runner._remember_call_decision(f"call-{i}", refused=False)
    assert len(runner._approved) == MAX_TRACKED_CALLS
    assert "call-0" not in runner._approved
    assert f"call-{MAX_TRACKED_CALLS + 9}" in runner._approved

    # Configured `gemini_dir` starting with `~` expands via `asuser.expanduser`, not `./~`.
    root_home = tmp_path / "root-home"
    user_home = tmp_path / "user-home"
    root_home.mkdir()
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(root_home))
    monkeypatch.setattr(asuser, "_active", RunAs(uid=1000, gid=1000, home=str(user_home)))
    from calu.harness.adapters.antigravity import acp_runner

    monkeypatch.setattr(acp_runner, "agy_start", lambda env, _passed: {"env": env})
    workspace = tmp_path / "ws"
    workspace.mkdir()
    # Above agy's 24,000-byte cutoff so `rules.whole_rules` writes `calu-rules`.
    (workspace / "AGENTS.md").write_text("rules line\n" * 3000, encoding="utf-8")
    tilde_runner = play(workspace, config=AntigravityConfig(gemini_dir="~/custom-agy"))
    async with started(tilde_runner):
        pass
    assert (user_home / "custom-agy" / "calu-rules").is_dir()
    assert not (root_home / "custom-agy").exists()
    assert not (workspace / "~").exists()
