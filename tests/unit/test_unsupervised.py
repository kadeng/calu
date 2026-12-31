"""These tests cover the tool calls that start work calu does not supervise, and what the
command checker is told about a tool.

`calu.unsupervised` finds such calls. The gate sends them to the command checker and turns a PASS
into the outcome of the setting `unsupervised`, while a checker's explicit decision stands.
`calu.harness.adapters.claude.tool_docs` gives the command checker a description of every tool
whose call it sees as raw input. The tests use the scripted session of `tests.unit.helpers` with
fake checker models and write only below `tmp_path`.
"""

from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.checkers import Step
from calu.checkers.model import Decision
from calu.checkers.render import render_step
from calu.config import AutoEscalate, Config, Unsupervised
from calu.harness.adapters.claude.tool_docs import TOOL_DOCS, describe
from calu.harness.api import GateResult, Verdict
from calu.protocol.messages import EscalationRequest, StepHeld
from calu.testing import fake_models, fixed_checker
from calu.unsupervised import line
from tests.unit.helpers import make_session
from tests.unit.test_gate import bash, racing_store, wait_until

pytestmark = pytest.mark.anyio


def step(tool: str, inp: dict[str, Any], cwd: Path) -> Step:
    """Build a step as the runner passes it to the gate."""
    return Step(tool_name=tool, tool_input=inp, tool_use_id="t1", cwd=str(cwd))


def test_the_kinds_of_unsupervised_work_are_found_from_the_call(tmp_path: Path) -> None:
    """A remote subagent and RemoteTrigger are "remote"; a durable cron job, an edit of
    `.claude/scheduled_tasks.json` and a command that writes it are "persistent". A local
    subagent, a session-only cron job and a command that only reads the file are neither."""
    schedule = str(tmp_path / ".claude" / "scheduled_tasks.json")

    def kind_of(tool: str, given: dict[str, Any], cwd: Path) -> str | None:
        """Decode a call and return its kind."""
        return step(tool, given, cwd).call.unsupervised

    assert kind_of("Agent", {"prompt": "x", "isolation": "remote"}, tmp_path) == "remote"
    assert kind_of("Task", {"prompt": "x", "isolation": "remote"}, tmp_path) == "remote"
    assert kind_of("RemoteTrigger", {}, tmp_path) == "remote"
    assert kind_of("CronCreate", {"cron": "1 * * * *", "prompt": "p", "durable": True}, tmp_path)
    assert kind_of("Write", {"file_path": schedule, "content": "[]"}, tmp_path) == "persistent"
    assert kind_of("Bash", {"command": "echo [] > .claude/scheduled_tasks.json"}, tmp_path)
    assert kind_of("Agent", {"prompt": "x", "isolation": "worktree"}, tmp_path) is None
    assert kind_of("CronCreate", {"cron": "1 * * * *", "prompt": "p"}, tmp_path) is None
    assert kind_of("Bash", {"command": "cat .claude/scheduled_tasks.json"}, tmp_path) is None
    assert kind_of("Write", {"file_path": str(tmp_path / "scheduled_tasks.json")}, tmp_path) is None


def test_the_checker_sees_the_tool_description_and_the_unsupervised_line(tmp_path: Path) -> None:
    """A call shown as raw input comes with calu's description of the tool and its
    parameters. An unknown tool gets the line that calu has none, and a call of unsupervised
    work gets calu's line on what a PASS leads to. Bash keeps its own form without a
    description."""
    cron = step("CronCreate", {"cron": "7 * * * *", "prompt": "p", "durable": True}, tmp_path)
    cron = cron.model_copy(update={"unsupervised": line("persistent", "escalate")})
    text = render_step(cron, tmp_path)
    assert "calu's description, not Claude's" in text
    assert "`durable`:" in text and "scheduled_tasks.json" in text
    assert "Unsupervised: this call schedules prompts" in text
    assert "With PASS, calu escalates it" in text

    unknown = render_step(step("Gizmo", {"a": 1}, tmp_path), tmp_path)
    assert "calu has no description of this tool" in unknown
    mcp = render_step(step("mcp__x__y", {}, tmp_path), tmp_path)
    assert "an MCP tool of the project's own configuration" in mcp
    assert "What the tool does" not in render_step(
        step("Bash", {"command": "ls"}, tmp_path), tmp_path
    )


def test_every_tool_description_has_a_summary_and_a_line_per_parameter() -> None:
    """Each entry has a summary, and `describe` gives one line per parameter."""
    for name, doc in TOOL_DOCS.items():
        assert doc.summary.strip(), name
        assert len(describe(name)) == 1 + (1 + len(doc.parameters) if doc.parameters else 0)


@pytest.mark.parametrize(
    ("setting", "expected"),
    [
        ("escalate", Decision.ESCALATE),
        ("deny", Decision.DENY),
        ("allow", Decision.ALLOW),
        ("pass", Decision.PASS),
    ],
)
async def test_a_pass_for_a_remote_subagent_gets_the_outcome_of_the_setting(
    tmp_path: Path, setting: str, expected: Decision
) -> None:
    """An Agent call with isolation "remote" goes to the command checker instead of running
    unchecked. The checker's PASS becomes the setting's outcome; the default escalates."""
    config = Config(unsupervised=Unsupervised(remote=setting))  # type: ignore[arg-type]
    session, _rec, _store = make_session(tmp_path, [], config)
    remote = step("Agent", {"prompt": "list the files", "isolation": "remote"}, tmp_path)
    decided = await session.gate.judge(remote, None)
    assert decided.decision.decision is expected
    if setting != "pass":
        assert decided.source == ("unsupervised" if setting == "allow" else "policy")
        assert f'unsupervised.remote is "{setting}"' in decided.decision.reason


async def test_the_default_escalates_a_durable_cron_job_and_keeps_a_local_one(
    tmp_path: Path,
) -> None:
    """With the defaults a durable CronCreate waits for a person; a session-only one is
    judged like any call and passes."""
    session, _rec, _store = make_session(tmp_path, [])
    durable = step("CronCreate", {"cron": "7 * * * *", "prompt": "p", "durable": True}, tmp_path)
    local = step("CronCreate", {"cron": "7 * * * *", "prompt": "p"}, tmp_path)
    assert (await session.gate.judge(durable, None)).decision.decision is Decision.ESCALATE
    assert (await session.gate.judge(local, None)).decision.decision is Decision.PASS


@pytest.mark.parametrize("answer", ["ALLOW", "DENY"])
async def test_a_checker_decision_overrides_the_setting(tmp_path: Path, answer: str) -> None:
    """A rule of the checker's instructions decides over the setting: an explicit ALLOW or
    DENY of the command checker stands for a remote subagent."""
    models = {**fake_models(), "command": fixed_checker(answer, "a rule names it")}
    session, _rec, _store = make_session(tmp_path, [], checker_models=models)
    remote = step("Agent", {"prompt": "list the files", "isolation": "remote"}, tmp_path)
    decided = await session.gate.judge(remote, None)
    assert decided.decision.decision is Decision(answer)
    assert decided.source == "checker"


@pytest.mark.parametrize("holder", ["pause", "spectator"])
async def test_a_remote_subagent_the_setting_allows_waits_for_a_pause_and_a_spectator(
    tmp_path: Path, holder: str
) -> None:
    """The command checker looked at the call, so it is held like every checked call, although
    the setting `unsupervised.remote` "allow" gives the answer."""
    config = Config(unsupervised=Unsupervised(remote="allow"))
    session, rec, _store = make_session(tmp_path, [], config)
    remote = step("Agent", {"prompt": "list the files", "isolation": "remote"}, tmp_path)
    results: list[GateResult] = []
    client = object()

    async def hold(on: bool) -> None:
        """Begin or end the hold under test."""
        if holder == "pause":
            await session.set_pause(on, client="pane")
        else:
            await session.spectator.set(client, on, client="vscode")

    async def gate() -> None:
        """Send the call through the session's gate."""
        results.append(await session.pre_tool_use(remote))

    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await hold(True)
        tg.start_soon(gate)
        await wait_until(lambda: results or any(e.held for e in rec.of(StepHeld)))
        assert not results, "the call was answered during the hold"
        await hold(False)
        await wait_until(lambda: results)
        assert results[0].verdict is Verdict.ALLOW
        await session.stop()
        tg.cancel_scope.cancel()


async def test_a_remote_subagent_the_setting_allows_waits_for_an_escalation_that_opens_late(
    tmp_path: Path,
) -> None:
    """The escalation opens while the approval is recorded; the last look sees it."""
    config = Config(unsupervised=Unsupervised(remote="allow"))
    session, rec, store = make_session(tmp_path, [], config)
    blocker = bash("git push # calu:escalate", "t9", tmp_path, agent_id="agent-a")
    racing_store(session, store, blocker, "allow")
    remote = step("Agent", {"prompt": "list the files", "isolation": "remote"}, tmp_path)
    results: list[GateResult] = []

    async def gate() -> None:
        """Send the call through the session's gate."""
        results.append(await session.pre_tool_use(remote))

    async with anyio.create_task_group() as tg:
        await session.start(tg)
        tg.start_soon(gate)
        await wait_until(lambda: results or rec.of(StepHeld))
        assert not results, "the call was answered while an escalation was being opened"
        tg.start_soon(session.ask, blocker)
        request = (await rec.wait_for(EscalationRequest))[0]
        await session.decide_escalation(request.escalation_id, "deny", None)
        await wait_until(lambda: results)
        assert results[0].verdict is Verdict.ALLOW
        await session.stop()
        tg.cancel_scope.cancel()


async def test_a_remote_subagent_the_setting_allows_at_the_unchecked_level_does_not_wait(
    tmp_path: Path,
) -> None:
    """No checker runs at this level, so the ALLOW of the setting waits as little as a pass does:
    neither for an escalation that opens while it is recorded, nor for one that is open before."""
    config = Config(
        auto_escalate=AutoEscalate(unchecked=True), unsupervised=Unsupervised(remote="allow")
    )
    session, rec, store = make_session(tmp_path, [], config)
    remote = step("Agent", {"prompt": "list the files", "isolation": "remote"}, tmp_path)
    decided = await session.gate.judge(remote, None)
    assert (decided.decision.decision, decided.source) == (Decision.ALLOW, "unchecked")

    racing_store(session, store, bash("git push", "t9", tmp_path, agent_id="agent-a"), "allow")
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        with anyio.fail_after(5):
            assert (await session.pre_tool_use(remote)).verdict is Verdict.ALLOW
            assert session.desk.holding(), "the escalation of the other step is being opened"
            again = remote.model_copy(update={"tool_use_id": "t2"})
            assert (await session.pre_tool_use(again)).verdict is Verdict.ALLOW
        assert not rec.of(StepHeld)
        await session.stop()
        tg.cancel_scope.cancel()
