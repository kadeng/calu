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
from calu.harness.adapters.pydantic_ai.config import PydanticAiConfig
from calu.harness.adapters.pydantic_ai.process import AgentProcess, provider_environment
from calu.harness.api import Fork, ForkRefused, HumanAnswer, ModelChangeFailed, StartRefused
from calu.launch import RunAs
from calu.protocol.messages import Event, ToolResult, TurnResult, UserInput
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
        **more: Settings of the harness, and `hidden_env`.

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
    """The key is in the process for its model; `pass_env` and the hidden names work as ever."""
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
        ("anthropic:claude-haiku-5-5", {"ANTHROPIC_API_KEY"}),
        ("openai-responses:gpt-x", {"OPENAI_API_KEY"}),
        ("google:gemini-x", {"GOOGLE_API_KEY", "GEMINI_API_KEY"}),
        ("bedrock:eu.anthropic.x", {"AWS_REGION", "AWS_ACCESS_KEY_ID"}),
        ("ollama:qwen", {"OLLAMA_BASE_URL"}),
        ("test", set()),
    ],
)
def test_only_the_models_own_provider_is_handed_over(model: str, names: set[str]) -> None:
    """The checkers' other keys stay with calu."""
    everything = {
        "ANTHROPIC_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_REGION", "CALU_TOKEN", "GEMINI_API_KEY",
        "GOOGLE_API_KEY", "MISTRAL_API_KEY", "MISTRAL_BASE_URL", "OLLAMA_BASE_URL",
        "OPENAI_API_KEY", "PATH", "PGPASSWORD",
    }  # fmt: skip
    assert provider_environment(model, dict.fromkeys(everything, "x")).keys() == names
