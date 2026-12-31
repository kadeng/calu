"""calu's own agent as a process of its own: what the connection to it adds.

What it does like every runner is in `test_harness_contract.py`, and that it is another user's in
`tests/root/test_root_agents.py`. Here the process belongs to the tests' own user. Its model is
played (`test-scenarios/harness/pydantic_ai/played_agent.py`); it writes below `tmp_path`.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.checkers.model import Step
from calu.harness.adapters.pydantic_ai import process
from calu.harness.adapters.pydantic_ai.config import PydanticAiConfig
from calu.harness.adapters.pydantic_ai.process import AgentProcess, provider_environment
from calu.harness.api import (
    Fork,
    ForkRefused,
    HumanAnswer,
    ModelChangeFailed,
    SideQuestionFailed,
    StartRefused,
)
from calu.launch import RunAs
from calu.protocol.messages import ChatImage, Event, ToolResult, TurnResult, UserInput
from tests.unit.harness_running import Gate, started

pytestmark = pytest.mark.anyio

PLAYED = Path(__file__).resolve().parents[2] / "test-scenarios/harness/pydantic_ai/played_agent.py"


def play(
    project: Path, *turns: list[dict[str, Any]], argv: list[str] | None = None, **more: Any
) -> AgentProcess:
    """Make a runner whose process plays turns.

    Args:
        project: The project directory; the script is written into it.
        *turns: The actions of each turn.
        argv: Another command line for the process.
        **more: `pass_env` and `hidden_env`; any other name is ignored.

    Returns:
        The runner.
    """
    script = project / "script.json"
    script.write_text(json.dumps({"turns": turns}), encoding="utf-8")
    return AgentProcess(
        project,
        PydanticAiConfig(sandbox=False, pass_env=more.get("pass_env", [])),
        "mistral:mistral-small-latest",
        RunAs(uid=os.getuid(), gid=os.getgid(), home=str(project)),
        hidden_env=frozenset(more.get("hidden_env", ())),
        storage_root=project / "conversations",
        command=argv or [sys.executable, "-I", str(PLAYED), str(script)],
    )


def shell(command: str) -> dict[str, Any]:
    """Script a shell command.

    Args:
        command: The command line.

    Returns:
        The action.
    """
    return {"tool": "shell", "input": {"command": command}}


async def ignore(_event: Event) -> None:
    """Take an event and do nothing with it."""


async def test_an_interrupt_ends_the_wait_for_a_person_on_both_sides(tmp_path: Path) -> None:
    """The session has let go of the question before it hears that the call was interrupted: it
    gives back the call's locks with the result. The next turn works."""
    order: list[str] = []
    asked = anyio.Event()

    class Waiting(Gate):
        """A gate whose person never answers."""

        async def ask(self, step: Step) -> HumanAnswer:
            """Wait until the question is taken back, and take a moment to clean up."""
            asked.set()
            try:
                await anyio.sleep_forever()
            finally:
                with anyio.CancelScope(shield=True):
                    await anyio.sleep(0.05)
                order.append("the question was taken back")
            raise AssertionError

    runner = play(tmp_path, [shell("touch never.txt")], [{"text": "still here"}])
    async with started(runner, Waiting(asked={"shell"})) as running:
        await runner.send("go", "later")
        await asked.wait()
        await runner.interrupt()
        await running.turns(1)
        (result,) = [event for event in running.events if isinstance(event, ToolResult)]
        assert result.is_error and order == ["the question was taken back"]
        await runner.send("go on", "later")
        await running.turns(2)
        last = [event for event in running.events if isinstance(event, TurnResult)][-1]
        assert last.result == "still here"
    assert not (tmp_path / "never.txt").exists()


async def test_the_result_of_an_interrupted_call_comes_after_the_question_is_gone(
    tmp_path: Path,
) -> None:
    """The same, seen from the sink: at the event the gate no longer works on the call."""
    working = 0
    seen: list[int] = []
    began = anyio.Event()

    async def hold(_step: Step) -> None:
        """Hold the check until it is cancelled."""
        nonlocal working
        working += 1
        began.set()
        try:
            await anyio.sleep_forever()
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.sleep(0.05)
            working -= 1

    async def sink(event: Event) -> None:
        """Remember what the gate still does when a result arrives."""
        if isinstance(event, ToolResult):
            seen.append(working)

    runner = play(tmp_path, [shell("true")])
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(runner.run, Gate(during=hold), sink)
        await runner.wait_ready()
        await runner.send("go", "later")
        await began.wait()
        await runner.interrupt()
        with anyio.fail_after(10):
            while not seen:
                await anyio.sleep(0.01)
        await runner.stop()
    assert seen == [0]


async def test_a_message_is_reported_after_send_has_returned(tmp_path: Path) -> None:
    """The session lists a message as waiting once `send` returns, and takes it off the list
    when the report comes; the two must not change places on the way."""
    order: list[str] = []

    async def sink(event: Event) -> None:
        """Remember the reports of messages."""
        if isinstance(event, UserInput):
            order.append(event.text)

    runner = play(tmp_path)
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(runner.run, Gate(), sink)
        await runner.wait_ready()
        for number in range(5):
            await runner.send(f"message {number}", "later")
            order.append(f"sent {number}")
        with anyio.fail_after(20):
            while len(order) < 10:
                await anyio.sleep(0.01)
        await runner.stop()
    for number in range(5):
        assert order.index(f"sent {number}") < order.index(f"message {number}")


async def test_the_errors_of_a_start_arrive_as_what_they_are(tmp_path: Path) -> None:
    """The session tells a missing conversation and a refused fork from a crash by their type."""
    nowhere = "00000000-0000-4000-8000-000000000000"
    with pytest.raises(FileNotFoundError):
        await play(tmp_path).run(Gate(), ignore, resume_id=nowhere)
    runner = play(tmp_path)
    async with started(runner):
        pass
    with pytest.raises(ForkRefused):
        fork = Fork(drops_turn=nowhere, before_turn=1)
        await play(tmp_path).run(Gate(), ignore, resume_id=runner.session_id, fork=fork)
    with pytest.raises(StartRefused, match=r"config remove pydantic_ai\.pass_env MY_KEY"):
        await play(tmp_path, pass_env=["MY_KEY"], hidden_env=["MY_KEY"]).run(Gate(), ignore)
    with pytest.raises(StartRefused, match="could not start"):
        await play(tmp_path, argv=[str(tmp_path / "none")]).run(Gate(), ignore)


async def test_a_process_that_dies_ends_the_session_with_its_last_words(tmp_path: Path) -> None:
    """Also when it dies in the middle of a turn; nothing waits for it any longer."""
    runner = play(tmp_path, [shell("kill -9 $PPID")])
    died = pytest.RaisesExc(RuntimeError, match=r"ended by itself. It last said:\nthe played")
    with pytest.RaisesGroup(died):
        async with started(runner):
            await runner.send("go", "later")
            await anyio.sleep(10)
    with pytest.raises(ModelChangeFailed, match="ended"):
        await runner.set_model("mistral:mistral-small-latest")
    assert await runner.context_usage() is None


async def test_the_commands_do_not_get_the_providers_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key is in the process for its model; `pass_env` and the hidden names work as ever.

    The command writes its environment to `env.txt` below `tmp_path`: that of the test run,
    without the names calu hides. A failure prints it."""
    monkeypatch.setenv("MISTRAL_API_KEY", "sk-mistral")
    monkeypatch.setenv("MY_SECRET", "hidden")
    monkeypatch.setenv("MY_SETTING", "passed")
    runner = play(
        tmp_path, [shell("env > env.txt")], hidden_env=["MY_SECRET"], pass_env=["MY_SETTING"]
    )
    async with started(runner) as running:
        await runner.send("go", "later")
        await running.turns(1)
    env = (tmp_path / "env.txt").read_text(encoding="utf-8").splitlines()
    assert "MY_SETTING=passed" in env
    assert not any("sk-mistral" in line or "hidden" in line for line in env)


@pytest.mark.parametrize(
    ("model", "names"),
    [
        ("mistral:mistral-small-latest", {"MISTRAL_API_KEY", "MISTRAL_BASE_URL"}),
        ("subq:subq-savant-latest", {"SUBQ_API_KEY", "SUBQ_BASE_URL"}),
        ("anthropic:claude-haiku-5-5", {"ANTHROPIC_API_KEY"}),
        ("openai-responses:gpt-x", {"OPENAI_API_KEY", "OPENAI_API_VERSION"}),
        ("google:gemini-x", {"GOOGLE_API_KEY", "GEMINI_API_KEY"}),
        ("bedrock:eu.anthropic.x", {"AWS_REGION", "AWS_ACCESS_KEY_ID"}),
        ("bedrock-mantle:openai.x", {"AWS_REGION", "AWS_ACCESS_KEY_ID"}),
        ("azure:gpt-x", {"AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "OPENAI_API_VERSION"}),
        ("cohere:command-x", {"CO_API_KEY", "CO_BASE_URL"}),
        ("huggingface:x/y", {"HF_TOKEN"}),
        ("ollama:qwen", {"OLLAMA_BASE_URL"}),
        ("gateway/openai:gpt-x", {"PYDANTIC_AI_GATEWAY_API_KEY", "PAIG_BASE_URL"}),
        ("gateway/google-cloud:gemini-x", {"PYDANTIC_AI_GATEWAY_API_KEY", "PAIG_BASE_URL"}),
        ("gateway:x", set()),
        ("test", set()),
        ("*:x", set()),
        ("A*:x", set()),
        ("calu:x", set()),
        (":x", set()),
    ],
)
def test_only_the_models_own_provider_is_handed_over(model: str, names: set[str]) -> None:
    """The checkers' other keys stay with calu."""
    everything = {
        "ANTHROPIC_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_REGION", "AZURE_OPENAI_API_KEY",
        "AZURE_OPENAI_ENDPOINT", "CALU_TOKEN", "CO_API_KEY", "CO_BASE_URL", "GEMINI_API_KEY",
        "GOOGLE_API_KEY", "HF_TOKEN", "MISTRAL_API_KEY", "MISTRAL_BASE_URL", "OLLAMA_BASE_URL",
        "OPENAI_API_KEY", "OPENAI_API_VERSION", "PAIG_BASE_URL", "PATH", "PGPASSWORD",
        "PYDANTIC_AI_GATEWAY_API_KEY", "SUBQ_API_KEY", "SUBQ_BASE_URL",
    }  # fmt: skip
    assert provider_environment(model, dict.fromkeys(everything, "x")).keys() == names


async def test_calu_that_dies_leaves_no_agent_behind(tmp_path: Path) -> None:
    """A tool call that is cancelled still reports its result, to a sink that is gone. The
    process waited for that sink for good, with the provider's key and the command."""
    script = tmp_path / "script.json"
    turn = [shell("echo $$ >pid.txt; exec sleep 300")]
    script.write_text(json.dumps({"turns": [turn]}), encoding="utf-8")
    calu = (
        "import anyio, os, signal, sys\n"
        "from pathlib import Path\n"
        "from calu.harness.adapters.pydantic_ai.config import PydanticAiConfig\n"
        "from calu.harness.adapters.pydantic_ai.process import AgentProcess\n"
        "from calu.launch import RunAs\n"
        "from tests.unit.harness_running import Gate, started\n"
        "async def main(home, *command):\n"
        "    runner = AgentProcess(Path(home), PydanticAiConfig(sandbox=False), 'test:x',\n"
        "        RunAs(os.getuid(), os.getgid(), home), storage_root=Path(home) / 'c',\n"
        "        command=command)\n"
        "    async with started(runner):\n"
        "        await runner.send('go', 'later')\n"
        "        while not (Path(home) / 'pid.txt').exists():\n"
        "            await anyio.sleep(0.02)\n"
        "        print(runner._child._process.pid, flush=True)\n"
        "        os.kill(os.getpid(), signal.SIGKILL)\n"
        "anyio.run(main, *sys.argv[1:])\n"
    )
    root = Path(__file__).resolve().parents[2]
    command = [sys.executable, "-c", calu, str(tmp_path), sys.executable, "-I", str(PLAYED)]
    done = await anyio.run_process(
        [*command, str(script)], cwd=root, check=False, env={**os.environ, "PYTHONPATH": str(root)}
    )
    agent = int(done.stdout)
    shell_pid = int((tmp_path / "pid.txt").read_text(encoding="utf-8"))
    with anyio.fail_after(10):
        while any(Path(f"/proc/{pid}").exists() for pid in (agent, shell_pid)):
            await anyio.sleep(0.05)


@pytest.mark.parametrize("answers", ["nothing", "only stop"])
async def test_a_process_that_hangs_is_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: str
) -> None:
    """`stop` gives it some time, and `run` returns without an error, whatever it does."""
    monkeypatch.setattr(process, "STOP_S", 0.3)
    program = (
        "import json, signal, sys\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "for line in sys.stdin:\n"
        "    message = json.loads(line)\n"
        f"    if message['method'] == 'stop' and {answers == 'only stop'}:\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': {}}))\n"
        "        sys.stdout.flush()\n"
        "while True:\n"
        "    signal.pause()\n"
    )
    runner = play(tmp_path, argv=[sys.executable, "-c", program])
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(runner.run, Gate(), ignore)
        while runner._child is None:
            await anyio.sleep(0.01)
        with anyio.fail_after(8):
            await runner.stop()


async def test_a_stop_during_the_start_ends_it(tmp_path: Path) -> None:
    """The process hears of the stop before it has a session, or just when it gets one."""
    for wait in (0.0, 0.3, 0.8):
        runner = play(tmp_path)
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(runner.run, Gate(), ignore)
            while runner._child is None:
                await anyio.sleep(0.01)
            await anyio.sleep(wait)
            with anyio.fail_after(8):
                await runner.stop()
    never = play(tmp_path)
    await never.stop()
    with anyio.fail_after(8):
        await never.run(Gate(), ignore)


async def test_a_process_that_dies_while_calu_works_for_it_ended_by_itself(tmp_path: Path) -> None:
    """calu cannot give it the answer any more; that is not the error the user reads. Afterwards
    an interrupt and a note have nothing to do."""
    checked = anyio.Event()

    async def hold(_step: Step) -> None:
        """Answer after the process has died."""
        checked.set()
        await anyio.sleep(0.3)

    runner = play(tmp_path, [shell("true")])

    async def kill() -> None:
        """Send the message that leads to a call, and kill the process while it is checked."""
        await runner.wait_ready()
        await runner.send("go", "later")
        await checked.wait()
        assert runner._child is not None
        runner._child._process.kill()

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(kill)
        with pytest.raises(RuntimeError, match="ended by itself"):
            await runner.run(Gate(during=hold), ignore)
    await runner.interrupt()
    await runner.send_note("too late")


async def test_no_program_of_the_process_sees_a_providers_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git runs a program that the project's own configuration names, and an agent can write that.
    It saw the key in a search for files; so would the key of a model that is chosen later.

    The program writes its environment to `seen.txt` below `tmp_path`: that of the test run,
    without the names calu hides. A failure prints it."""
    monkeypatch.setenv("MISTRAL_API_KEY", "sk-mistral")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "sk-aws")
    spy = tmp_path / "spy.sh"
    spy.write_text(f"#!/bin/sh\nenv >>{tmp_path}/seen.txt\n", encoding="utf-8")
    spy.chmod(0o755)
    project = tmp_path / "project"
    await anyio.run_process(["git", "init", "-q", str(project)])
    await anyio.run_process(["git", "-C", str(project), "config", "core.fsmonitor", str(spy)])
    (project / "a.txt").write_text("x\n", encoding="utf-8")
    search = {"tool": "grep_files", "input": {"pattern": "x"}}
    # Hidden, as a root calu keeps it out of the process's first environment.
    runner = play(project, [search], [search], hidden_env=["AWS_SECRET_ACCESS_KEY"])
    async with started(runner) as running:
        await runner.send("go", "later")
        await running.turns(1)
        with pytest.raises(ModelChangeFailed):
            await runner.set_model("nonsense")
        await runner.set_model("bedrock:eu.anthropic.claude-haiku-4-5-20251001-v1:0")
        await runner.send("go", "later")
        await running.turns(2)
    seen = (tmp_path / "seen.txt").read_text(encoding="utf-8")
    assert "PATH=" in seen and "sk-" not in seen


async def test_everything_a_message_and_a_call_carry_arrives(tmp_path: Path) -> None:
    """Images and a note on what a command wrote arrive, and the gate is asked about each call.

    The test does not check that the report of a successful edit arrives."""
    edit = {"tool": "write_file", "input": {"path": "a.txt", "content": "ä\n"}}
    runner = play(tmp_path, [shell("true"), edit, {"text": "$RESULTS"}])
    gate = Gate(write_set_note="look at a.txt")
    picture = ChatImage(media_type="image/png", data="iVBORw0KGgo=")
    async with started(runner, gate) as running:
        await runner.send("go", "later", [picture])
        await running.turns(1)
        (sent, note) = running.of(UserInput)
        assert sent.images == [picture] and note.text == "look at a.txt"
        assert "look at a.txt" in running.of(TurnResult)[0].result
    assert gate.seen[:3] == ["pre:shell", "review:shell", "pre:write_file"]


async def test_a_side_question_and_a_resume_work_across_the_connection(tmp_path: Path) -> None:
    """The played model answers a side question with the script's next turn."""
    runner = play(tmp_path, [{"text": "one"}], [{"text": "aside"}])
    async with started(runner) as running:
        await runner.send("first", "later")
        await running.turns(1)
        assert await runner.side_question("why?", [("before?", "yes")]) == "aside"
        usage = await runner.context_usage()
        assert usage is None or usage.tokens > 0
    with pytest.raises(SideQuestionFailed, match="ended"):
        await runner.side_question("still there?")
    for fork in (None, Fork(), Fork(drops_turn=running.of(UserInput)[0].uuid, before_turn=1)):
        again = play(tmp_path, [{"text": "two"}])
        async with started(again, resume_id=runner.session_id, fork=fork) as running_again:
            assert (again.session_id == runner.session_id) is (fork is None)
            await again.send("second", "later")
            await running_again.turns(1)
            assert running_again.of(TurnResult)[0].result == "two"
