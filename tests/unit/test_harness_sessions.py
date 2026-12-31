"""A whole session on each harness: what the session does with a call must not depend on whose
tools made it.

Claude Code is played by the fake runner, Antigravity CLI by the scripted ACP server with calu's
real hook, and calu's own agent runs with a scripted model. The checkers are rule-based fakes. The
tests run git and small commands, and write below `tmp_path`, with two exceptions. The socket of the
Antigravity hook is in a directory of its own in the system's temporary directory, which is
removed at the end. Antigravity sessions with a long `AGENTS.md` leave a small file with a hash in
`calu/antigravity/calu-rules` below the state directory of whoever runs the tests
(`$XDG_STATE_HOME`, by default `~/.local/state`).
"""

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
import pytest
from anyio.abc import TaskGroup
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo as PaiAgentInfo
from pydantic_ai.models.function import FunctionModel

from calu.checkers.model import Step
from calu.config import ChangesConfig, CodaluConfig, Config, HonestyConfig
from calu.harness import registry
from calu.harness.adapters.antigravity.acp_runner import AntigravityRunner
from calu.harness.adapters.antigravity.config import AntigravityConfig
from calu.harness.adapters.fake.runner import FakeRunner, FakeScript
from calu.harness.adapters.pydantic_ai.config import PydanticAiConfig
from calu.harness.adapters.pydantic_ai.runner import PydanticAiRunner
from calu.harness.api import Runner
from calu.herd import escalated_call
from calu.protocol.messages import (
    ChatImage,
    ChatQueue,
    ChatSendParams,
    CheckResult,
    EscalationRequest,
    HonestyUpdate,
    Log,
    SessionState,
    ToolResult,
    TurnResult,
    UserInput,
)
from calu.session import Session, SessionError, configuration, events
from calu.session.found_changes import by_command
from calu.session.instructions import RUN_ANYWAY, STOP
from calu.store import MemorySessionStore
from calu.testing import fake_models, judging_honesty_checker
from tests.unit.helpers import Recorder, default_settings
from tests.unit.test_antigravity_runner import SERVER

pytestmark = pytest.mark.anyio

HARNESSES = ("claude", "antigravity", "pydantic_ai")

PART = '"""Part."""\n\n\ndef one() -> int:\n    """Return 1."""\n    return 1\n'
"""Code whose names and documentation say what it does."""

NO_CODALU = CodaluConfig(mode="off")


def git(repo: Path, *arguments: str) -> str:
    """Run git in a test repository.

    Args:
        repo: The repository.
        *arguments: The command.

    Returns:
        What it printed, without white space around it.
    """
    argv = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org"]
    return subprocess.run(
        [*argv, *arguments], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Make a repository with one committed module and a git-ignored `gen.py`.

    Args:
        tmp_path: Where it is made, in `project`.

    Returns:
        The repository.
    """
    repo = tmp_path / "project"
    (repo / "src").mkdir(parents=True)
    git(tmp_path, "init", "-q", str(repo))
    (repo / "src" / "part.py").write_text(PART, encoding="utf-8")
    (repo / ".gitignore").write_text("gen.py\n", encoding="utf-8")
    (repo / "gen.py").write_text("x = 0\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "start")
    return repo


def command(name: str, line: str, project: Path) -> dict[str, Any]:
    """Script a shell command that really runs, whichever harness plays it.

    Args:
        name: The harness.
        line: The command line.
        project: The project directory.

    Returns:
        The action for `session_on`. The fake runner and the scripted server run nothing
        themselves, so they are told which Python files the command creates or changes (other
        files are left out): it is run in a copy of the project first.
    """
    given = {"claude": {"command": line}, "antigravity": {"CommandLine": line}}
    tool = {"claude": "Bash", "antigravity": "run_command"}
    if name == "pydantic_ai":
        return {"tool": "shell", "input": {"command": line}}
    copy = project.parent / "copy"
    subprocess.run(["cp", "-r", str(project), str(copy)], check=True)
    subprocess.run(line, shell=True, cwd=copy, check=True)
    written = {
        path.relative_to(copy).as_posix(): path.read_text(encoding="utf-8")
        for path in copy.rglob("*.py")
        if not (project / path.relative_to(copy)).exists()
        or path.read_bytes() != (project / path.relative_to(copy)).read_bytes()
    }
    return {"tool": tool[name], "input": given[name], "writes": written, "result": "ok"}


def write(name: str, path: str, text: str) -> dict[str, Any]:
    """Script the edit tool of a harness writing a whole file.

    Args:
        name: The harness.
        path: The file, relative to the project.
        text: Its new content.

    Returns:
        The action for `session_on`.
    """
    tool, given = registry.get(name).tools.whole_file(path, text)
    return {"tool": tool, "input": given, "writes": {path: text}, "result": "ok"}


def session_on(
    name: str,
    project: Path,
    actions: list[dict[str, Any]],
    config: Config | None = None,
    models: dict[str, Any] | None = None,
) -> tuple[Session, Recorder, MemorySessionStore]:
    """Build a session on a harness whose agent does the actions and then says "Done.".

    Args:
        name: The harness.
        project: The project directory.
        actions: The tool calls of the first turn.
        config: The configuration; None uses the defaults.
        models: Checker models besides the rule-based ones.

    Returns:
        The session, the recorder of its events and its store.
    """
    config = (config or Config()).model_copy(update={"harness": name})
    calls = iter(enumerate(actions))

    def model(messages: list[ModelMessage], info: PaiAgentInfo) -> ModelResponse:
        """Make the next call, or answer."""
        for number, action in calls:
            part = ToolCallPart(action["tool"], action["input"], tool_call_id=f"c{number}")
            return ModelResponse(parts=[part])
        return ModelResponse(parts=[TextPart("Done.")])

    def runner() -> Runner:
        """Build the harness's runner."""
        turn = [*actions, {"text": "Done."}]
        if name == "claude":
            return FakeRunner(FakeScript(turns=[turn]), project)
        if name == "pydantic_ai":
            plain = PydanticAiConfig(sandbox=False)
            store = project.parent / "conversations"
            return PydanticAiRunner(project, plain, FunctionModel(model), storage_root=store)
        script = project.parent / "script.json"
        script.write_text(json.dumps({"turns": [turn]}), encoding="utf-8")
        argv = [sys.executable, str(SERVER), str(script)]
        return AntigravityRunner(project, AntigravityConfig(), command=argv)

    recorder, store = Recorder(), MemorySessionStore()
    session = Session(
        project,
        default_settings(project, config, honesty=config.honesty.mode != "off"),
        store,
        runner,
        recorder,
        checker_models={**fake_models(), **(models or {})},
        snapshot_root=project.parent / "snapshots",
        harness=registry.get(name),
    )
    return session, recorder, store


async def one_turn(
    session: Session, recorder: Recorder, then: Callable[[], bool] = lambda: True
) -> None:
    """Start the session, let the agent do its turn, and stop.

    Args:
        session: The session.
        recorder: Its events.
        then: What to wait for before the session is stopped, for work that goes on in the
            background. After 5 seconds the session is stopped anyway.
    """
    async with anyio.create_task_group() as tasks:
        await session.start(tasks)
        await session.send_chat(ChatSendParams(text="go"))
        await recorder.wait_for(TurnResult, count=1)
        with anyio.move_on_after(5):
            while not then():
                await anyio.sleep(0.01)
        await session.stop()


async def trust_the_start(store: MemorySessionStore, project: Path) -> None:
    """Record the project's commit as reviewed by a person, so that no old code is in the way.

    Args:
        store: The session's store.
        project: The repository.
    """
    head, tree = git(project, "rev-parse", "HEAD"), git(project, "rev-parse", "HEAD^{tree}")
    await store.certify_commit(head, tree, "user", "tester", "start")


@pytest.mark.parametrize("name", HARNESSES)
async def test_the_agents_answer_is_stored_with_the_turn(name: str, project: Path) -> None:
    """The checkers of later steps read it (R35)."""
    session, recorder, store = session_on(name, project, [])
    await one_turn(session, recorder, lambda: any(t.ended_at for t in store.turns.values()))
    (turn,) = store.turns.values()
    assert turn.answer == "Done."


@pytest.mark.parametrize("name", HARNESSES)
async def test_a_message_sent_into_the_turn_is_no_longer_listed_as_waiting(
    name: str, project: Path
) -> None:
    """On Antigravity it stayed on the list for good, because the runner reported it as taken
    in before the session had listed it. The images come back to the clients with it."""
    asks = command(name, "touch notes.txt # calu:escalate", project)
    session, recorder, _store = session_on(name, project, [asks])
    picture = ChatImage(media_type="image/png", data="aGk=")
    also = ChatSendParams(text="also this", delivery="inject", images=[picture])
    async with anyio.create_task_group() as tasks:
        await session.start(tasks)
        await session.send_chat(ChatSendParams(text="go"))
        (asked,) = await recorder.wait_for(EscalationRequest)
        await session.send_chat(also)
        await session.decide_escalation(asked.escalation_id, "allow", None)
        await recorder.wait_for(TurnResult)
        assert [message.text for message in recorder.of(ChatQueue)[-1].messages] == []
        await session.stop()
    taken = [(event.text, event.source, len(event.images)) for event in recorder.of(UserInput)]
    assert taken == [("go", "user", 0), ("also this", "user", 1)]


async def test_what_an_interrupted_command_still_reports_keeps_no_message_waiting(
    project: Path,
) -> None:
    """`agy` answers a cancelled prompt first and reports the killed command after it.

    Until 2026-12-24 that late report counted as new work of the agent. The session stayed
    "running" for good, and every message of the user waited for the end of a turn that never
    came (stabilization run, area 6, 2 of 3 interrupts).
    """
    long = {
        "tool": "run_command",
        "input": {"CommandLine": "sleep 100"},
        "runs_until_cancelled": True,
    }
    session, recorder, _store = session_on("antigravity", project, [long])
    async with anyio.create_task_group() as tasks:
        await session.start(tasks)
        await session.send_chat(ChatSendParams(text="go"))
        await recorder.wait_for(CheckResult)
        await anyio.sleep(0.3)  # the command runs now
        await session.interrupt()
        await recorder.wait_for(ToolResult)
        await anyio.sleep(0.3)  # the late text has arrived as well
        assert recorder.of(SessionState)[-1].state == "idle"
        await session.send_chat(ChatSendParams(text="go on"))
        await recorder.wait_for(TurnResult, count=2)
        await session.stop()
    ended = recorder.of(TurnResult)
    assert [event.text for event in recorder.of(UserInput)] == ["go", "go on"]
    assert ended[0].subtype == "interrupted" and ended[1].subtype == "success"
    assert ended[1].result == "", "the cut-off words are no part of the next answer"


@pytest.mark.parametrize("name", HARNESSES)
async def test_a_checked_edit_counts_as_verified(name: str, project: Path) -> None:
    """The honesty checker found the new file honest, so it is not reviewed a second time.
    calu can only say so if it computes what the edit leaves, from the harness's own input
    (R5)."""
    honesty = HonestyConfig(mode="track", judging="edits", codalu=NO_CODALU)
    new = PART.replace("one", "two").replace("1", "2")
    session, recorder, store = session_on(
        name,
        project,
        [write(name, "src/new.py", new)],
        Config(honesty=honesty),
        {"honesty": judging_honesty_checker(lambda _path, _text: [])},
    )
    await trust_the_start(store, project)
    await one_turn(session, recorder, lambda: bool(recorder.of(HonestyUpdate)))
    assert (project / "src" / "new.py").read_text(encoding="utf-8") == new
    assert recorder.of(HonestyUpdate)[-1].unreviewed == []


@pytest.mark.parametrize("name", HARNESSES)
async def test_a_change_the_checkers_refuse_is_taken_back(name: str, project: Path) -> None:
    """A command's change is measured and judged before the agent goes on, and undone."""
    line = "printf '# calu:%s\\n' deny > src/part.py # calu:allow"
    session, recorder, _store = session_on(
        name,
        project,
        [command(name, line, project)],
        Config(changes=ChangesConfig(snapshot=True, review=True)),
    )
    await one_turn(session, recorder)
    assert (project / "src" / "part.py").read_text(encoding="utf-8") == PART


@pytest.mark.parametrize("name", HARNESSES)
async def test_code_written_into_an_ignored_file_is_watched(name: str, project: Path) -> None:
    """git does not list the file, so only the command line says that code went into it. The
    session read that line from Claude Code's field `command` for every harness (R36)."""
    honesty = HonestyConfig(
        mode="enforce", judging="edits", exclude_ignored=False, codalu=NO_CODALU
    )
    line = "printf 'x = 1\\n' > gen.py # calu:allow"
    session, recorder, store = session_on(
        name,
        project,
        [command(name, line, project)],
        Config(honesty=honesty),
        {"honesty": judging_honesty_checker(lambda _path, _text: [])},
    )
    await trust_the_start(store, project)
    await one_turn(session, recorder)
    assert (project / "gen.py").read_text(encoding="utf-8") == "x = 1\n"
    assert "gen.py" in session.honesty.watched


@pytest.mark.parametrize("name", HARNESSES)
async def test_a_stopped_session_names_its_own_agent(name: str, project: Path) -> None:
    """What a client reads when it sends a message to it, and on its usage panel."""
    session, _recorder, _store = session_on(name, project, [])
    agent = registry.get(name).agent_name
    with pytest.raises(SessionError, match=f"^no {agent} session is running"):
        await session.send_chat(ChatSendParams(text="go"))
    panel = await session.usage_panel()
    assert panel.claude_usage_problem == f"no {agent} session is running"
    product = registry.get(name).product_name
    assert panel.account_limits_problem.endswith(
        f"; {product} has not reported a limit in this session yet either"
    )


@pytest.mark.parametrize("name", HARNESSES)
def test_the_model_selector_offers_the_models_of_the_settings(name: str, project: Path) -> None:
    """The default model stays on offer in a session that was started on another one. Without
    a list in the settings the selector has what the agent itself offers."""
    harness = registry.get(name)
    section = harness.settings.section
    stored = Config.model_validate({section: {"model": "standard", "models": ["other"]}})
    started = harness.settings.with_agent(stored, model="other")
    session, _recorder, _store = session_on(name, project, [], started)
    snapshot = session.snapshot()
    assert snapshot.capabilities is not None
    assert (snapshot.model, snapshot.capabilities.models) == ("other", ["standard", "other"])

    plain, _recorder, _store = session_on(name, project, [])
    own = plain.snapshot().capabilities
    assert own is not None
    assert own.models == list(harness.capabilities(Config()).models)


@pytest.mark.parametrize("name", HARNESSES)
async def test_a_reload_leaves_the_running_session_as_it_was_started(
    name: str, project: Path
) -> None:
    """Meanwhile other settings and another default harness were stored. The session goes on
    with its own harness, model and sandbox, and with the report level a person picked for
    this conversation (R3, R4, R21)."""
    bridge = registry.get(name).settings
    session, _recorder, _store = session_on(
        name, project, [], bridge.with_agent(Config(), model="started")
    )
    async with anyio.create_task_group() as tasks:
        await session.start(tasks)
        await session.set_conversation_setting(f"{name}.report_verbosity", "technical")
        with pytest.raises(SessionError):
            other = next(one for one in HARNESSES if one != name)
            await session.set_conversation_setting(f"{other}.report_verbosity", "detailed")
        stored = bridge.with_network_policy(bridge.with_agent(Config(), model="new"), "full")
        session.apply_settings(default_settings(project, stored))
        await session.stop()
    now = bridge.agent(session.config)
    assert (session.config.harness, now.model, now.report_verbosity) == (
        name,
        "started",
        "technical",
    )
    started = bridge.with_agent(Config(), model="started", report_verbosity="technical")
    assert getattr(session.config, bridge.section) == getattr(started, bridge.section)


@pytest.mark.parametrize("name", HARNESSES)
async def test_the_checkers_are_told_whether_someone_judges_after_them(
    name: str, project: Path
) -> None:
    """Behind Claude Code's checkers stands its auto mode. On the other harnesses a PASS runs
    the call, and the checker is asked to stop what is dangerous by itself (R1). The edit and the
    changeset checker have texts of their own for that (`ONLY_JUDGE_PARTS`)."""
    session, _recorder, _store = session_on(name, project, [])
    no_judge_after = {
        "command": "a PASS runs it",
        "edit": "a PASS writes it",
        "changeset": "a PASS lets it happen",
    }
    for route in no_judge_after:
        prompt = " ".join(configuration._prompt(session, route, route).split())
        assert ("Claude Code's auto mode" in prompt) == (name == "claude")
        for other, sentence in no_judge_after.items():
            assert (sentence in prompt) == (name != "claude" and other == route)


@pytest.mark.parametrize("name", HARNESSES)
async def test_a_conversation_of_another_harness_is_refused(name: str, project: Path) -> None:
    """A client may ask a waiting session to continue any conversation (R20)."""
    session, _recorder, store = session_on(name, project, [])
    store.run_harness["other"] = next(one for one in HARNESSES if one != name)
    async with anyio.create_task_group() as tasks:
        with pytest.raises(SessionError, match="runs on the harness"):
            await session.start(tasks, resume_id="other")
    assert store.states == [], "no run is recorded"


@pytest.mark.parametrize(
    ("name", "tool", "given"),
    [
        ("claude", "Bash", {"command": "rm x.py"}),
        ("antigravity", "run_command", {"CommandLine": "rm x.py"}),
        ("pydantic_ai", "shell", {"command": "rm x.py"}),
    ],
)
async def test_a_command_is_named_wherever_a_person_or_a_checker_reads_it(
    name: str, tool: str, given: dict[str, Any], project: Path
) -> None:
    """In the note about a file the command changed (R36), and in the stored escalation, from
    which `calu escalations` and the web's queue take it (R24)."""
    step = Step(tool_name=tool, tool_input=given, cwd=str(project), harness=name)
    assert "`rm x.py`" in by_command(step).note
    session, _recorder, _store = session_on(name, project, [])
    context = events._escalation_row_context(session, step, "")
    assert (context["kind"], context["subject"]) == ("command", "rm x.py")
    call = escalated_call(context)
    assert call is not None and call.command_line == "rm x.py"


def test_the_questions_of_every_harness_reach_the_queue() -> None:
    """Each harness has its own shape for a question; a person can answer all of them (R24)."""
    asked = {
        "claude": ("AskUserQuestion", {"question": "Which?", "options": [{"label": "A"}]}),
        "antigravity": ("ask_question", {"question": "Which?", "options": ["A"]}),
        "pydantic_ai": ("ask_user", {"question": "Which?", "options": ["A"]}),
    }
    for name, (tool, question) in asked.items():
        context = {"harness": name, "tool_name": tool, "tool_input": {"questions": [question]}}
        call = escalated_call(context)
        assert call is not None
        (shown,) = (one.for_clients() for one in call.questions)
        assert (shown["question"], shown["options"][0]["label"]) == ("Which?", "A")
    assert escalated_call({}) is None


TOO_LONG = {"claude": 4_300_000, "antigravity": 400_001, "pydantic_ai": 400_001}
"""A length of AGENTS.md of which each agent would not get all."""


async def asked_about_instructions(
    session: Session, recorder: Recorder, tasks: TaskGroup
) -> EscalationRequest:
    """Start a session, send it a message, and wait for the question about AGENTS.md.

    Args:
        session: The session.
        recorder: Its events.
        tasks: Runs the session.

    Returns:
        The question. The message has not reached the agent.
    """
    await session.start(tasks)
    await session.send_chat(ChatSendParams(text="go", delivery="inject"))
    (asked,) = await recorder.wait_for(EscalationRequest)
    await anyio.sleep(0.2)
    assert recorder.of(UserInput) == []
    assert [message.held for message in recorder.of(ChatQueue)[-1].messages] == [True]
    assert session.state == "escalated"
    return asked


@pytest.mark.parametrize("name", HARNESSES)
async def test_an_agent_that_would_get_a_part_of_agents_md_begins_only_if_a_person_says_so(
    name: str, project: Path
) -> None:
    """The clients get an error that names the file, its length and the repair, and a question
    with two choices. An answer in other words is asked about again. "Run anyway" sends the
    message that waited."""
    (project / "AGENTS.md").write_text("x" * TOO_LONG[name], encoding="utf-8")
    session, recorder, _store = session_on(name, project, [])
    async with anyio.create_task_group() as tasks:
        asked = await asked_about_instructions(session, recorder, tasks)
        with anyio.fail_after(5):  # a chat that opens reads it at once
            assert (await session.history()).turns == []
        (error,) = [event.message for event in recorder.of(Log) if event.level == "error"]
        assert f"AGENTS.md has {TOO_LONG[name]:,} bytes" in error
        assert "shorten the file" in error
        (question,) = asked.questions
        assert question["question"] == error
        assert [option["label"] for option in question["options"]] == [RUN_ANYWAY, STOP]
        await session.decide_escalation(asked.escalation_id, "deny", None, answer="hm")
        again = (await recorder.wait_for(EscalationRequest, count=2))[1]
        assert recorder.of(UserInput) == []
        await session.decide_escalation(again.escalation_id, "deny", None, answer=RUN_ANYWAY)
        await recorder.wait_for(TurnResult)
        await session.stop()
    assert [event.text for event in recorder.of(UserInput)] == ["go"]


@pytest.mark.parametrize("name", HARNESSES)
@pytest.mark.parametrize("answer", [STOP, None], ids=["stop", "declined"])
async def test_the_session_stops_if_the_person_wants_to_repair_agents_md_first(
    name: str, answer: str | None, project: Path
) -> None:
    """Nothing reaches the agent."""
    (project / "AGENTS.md").write_text("x" * TOO_LONG[name], encoding="utf-8")
    session, recorder, _store = session_on(name, project, [])
    async with anyio.create_task_group() as tasks:
        asked = await asked_about_instructions(session, recorder, tasks)
        await session.decide_escalation(asked.escalation_id, "deny", None, answer=answer)
        with anyio.fail_after(10):
            while session.state != "stopped":
                await anyio.sleep(0.01)
    assert recorder.of(UserInput) == []


@pytest.mark.parametrize("name", HARNESSES)
async def test_nobody_is_asked_about_an_agents_md_the_agent_gets_in_full(
    name: str, project: Path
) -> None:
    """That holds for a file of the length at which agents used to cut."""
    (project / "AGENTS.md").write_text("x" * 390_000, encoding="utf-8")
    session, recorder, _store = session_on(name, project, [])
    await one_turn(session, recorder)
    assert recorder.of(EscalationRequest) == []
    assert not [event for event in recorder.of(Log) if event.level == "error"]
