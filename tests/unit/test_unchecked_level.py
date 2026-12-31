"""The supervision level "unchecked": no checker runs, calu's rules still apply (requirement 53)."""

from dataclasses import replace
from pathlib import Path

import anyio
import pytest

from calu.checkers import Step
from calu.config import AutoEscalate, ChangesConfig, Config
from calu.gate import unchecked_reason
from calu.harness.adapters.fake.harness import FakeHarness
from calu.harness.adapters.fake.runner import FAKE_CAPABILITIES, FakeRunner, FakeScript
from calu.harness.api import Verdict
from calu.protocol.messages import (
    ChatSendParams,
    CheckResult,
    EscalationRequest,
    StepHeld,
    TurnResult,
    UserInput,
)
from calu.session import Session, claude_notes
from calu.session.subagents import RESULT_UNCHECKED
from calu.store import MemorySessionStore
from calu.testing import fake_models
from tests.unit.helpers import Recorder, default_settings, make_session
from tests.unit.test_gate import bash, racing_store
from tests.unit.test_result_checker import agent_turn, result_checks
from tests.unit.test_rules import run_one

pytestmark = pytest.mark.anyio

UNCHECKED = Config(auto_escalate=AutoEscalate(unchecked=True))

UNCHECKED_REASON = unchecked_reason("Claude Code", own_approval=True)
"""The reason in a session of `make_session`, which runs as Claude Code's."""


async def test_a_command_the_checker_would_deny_passes_without_a_checker(tmp_path: Path) -> None:
    """The fake command checker denies "calu:deny"; with the level unchecked it is not asked."""
    session, rec, store = make_session(
        tmp_path,
        [[{"tool": "Bash", "input": {"command": "python3 run.py  # calu:deny"}}]],
        UNCHECKED,
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult)
        await session.stop()
    result = rec.of(CheckResult)[0]
    assert result.decision == "PASS" and result.reason == UNCHECKED_REASON
    assert not rec.of(EscalationRequest)
    (step,) = store.steps.values()
    assert not step.checker_runs
    assert step.decision is not None and step.decision.decision == "pass"


async def test_the_reason_says_who_decides_on_the_harness_in_use(tmp_path: Path) -> None:
    """An agent without its own approval runs the step: the reason names no Claude Code."""
    script = FakeScript(turns=[[{"tool": "Bash", "input": {"command": "python3 run.py"}}]])
    capabilities = replace(FAKE_CAPABILITIES, own_approval=False)
    rec = Recorder()
    session = Session(
        tmp_path,
        default_settings(tmp_path, UNCHECKED),
        MemorySessionStore(),
        lambda: FakeRunner(script, tmp_path, capabilities=capabilities),
        rec,
        checker_models=fake_models(),
        snapshot_root=tmp_path.parent / f"{tmp_path.name}-snapshots",
        harness=FakeHarness.from_script(
            script, capabilities=capabilities, product_name="Antigravity CLI"
        ),
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult)
        await session.stop()
    (result,) = rec.of(CheckResult)
    assert (result.decision, result.judged) == ("PASS", False)
    assert result.reason == (
        "No checker ran: the supervision level is unchecked (auto_escalate.unchecked). "
        "Antigravity CLI has no approval of its own, so nobody judged this step."
    )


async def test_an_edit_the_checker_would_escalate_passes(tmp_path: Path) -> None:
    """The edit checker is a checker like the others: it does not run either."""
    rec = await run_one(
        tmp_path,
        "Write",
        {"file_path": str(tmp_path / "a.py"), "content": "x = 1  # calu:escalate\n"},
        UNCHECKED,
    )
    result = rec.of(CheckResult)[0]
    assert result.route == "edit" and result.decision == "PASS"
    assert not rec.of(EscalationRequest)


async def test_a_deny_rule_still_asks_a_person(tmp_path: Path) -> None:
    """The unchecked level does not switch calu's rules off (requirement 53).

    A match of the deny list escalates to a person as it does at the other levels.
    """
    rec = await run_one(tmp_path, "Bash", {"command": "sudo rm -rf /"}, UNCHECKED)
    assert rec.of(EscalationRequest)


async def test_a_category_that_always_asks_still_asks(tmp_path: Path) -> None:
    """`commands` with `unchecked`: every command waits for a person, with no checker's opinion."""
    config = Config(auto_escalate=AutoEscalate(commands=True, unchecked=True))
    rec = await run_one(tmp_path, "Bash", {"command": "python3 run.py"}, config)
    reason = rec.of(EscalationRequest)[0].reason
    assert "Auto-escalation for commands is on." in reason
    assert "No checker ran" in reason


async def test_an_edit_checked_after_its_write_asks_without_naming_the_unchecked_level_as_on(
    tmp_path: Path,
) -> None:
    """`edits` with `check_edits` "after": the reason says that no checker ran before, and does
    not claim that the level is unchecked."""
    config = Config(
        auto_escalate=AutoEscalate(edits=True), changes=ChangesConfig(check_edits="after")
    )
    given = {"file_path": str(tmp_path / "a.py"), "content": "x = 1\n"}
    rec = await run_one(tmp_path, "Write", given, config)
    reason = rec.of(EscalationRequest)[0].reason
    assert "Auto-escalation for edits is on. No checker ran before this approval" in reason
    assert "the supervision level is unchecked" not in reason


async def test_a_subagent_result_is_accepted_without_the_result_checker(tmp_path: Path) -> None:
    """The fake result checker would escalate this result; nobody reads it."""
    session, rec, store = make_session(
        tmp_path, agent_turn("Rewrite everything calu:escalate-result"), UNCHECKED
    )
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult)
        await session.stop()
    assert not rec.of(EscalationRequest)
    # The first check is the task's, passed without the subagent checker; the second the result's.
    task, check = result_checks(rec)
    assert task.decision == "PASS" and task.reason == UNCHECKED_REASON
    assert check.decision == "PASS" and check.step_summary == RESULT_UNCHECKED
    assert (task.judged, check.judged) == (False, False)
    assert not [u for u in rec.of(UserInput) if "result checker" in u.text]
    reviewed = next(s for s in store.steps.values() if s.row.tool_name == "SubagentResult")
    assert not reviewed.checker_runs
    assert reviewed.decision is not None
    assert (reviewed.decision.decision, reviewed.decision.judged) == ("pass", False)
    assert reviewed.decision.summary == RESULT_UNCHECKED


async def test_the_level_set_in_a_running_session_takes_effect_at_the_next_step(
    tmp_path: Path,
) -> None:
    """A level set before the session starts applies to its first step and is in the audit log.

    The test calls `Session.set_auto_escalate`, the method behind the clients' request
    `auto_escalate.set`. It does not change the level while the session runs.
    """
    session, rec, store = make_session(
        tmp_path, [[{"tool": "Bash", "input": {"command": "python3 run.py  # calu:deny"}}]]
    )
    await session.set_auto_escalate(AutoEscalate(unchecked=True), client="vscode")
    assert store.setting_changes[-1][2] == AutoEscalate(unchecked=True).model_dump()
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        await rec.wait_for(TurnResult)
        await session.stop()
    assert rec.of(CheckResult)[0].reason == UNCHECKED_REASON


def test_the_unchecked_level_switches_the_write_set_review_off_and_keeps_the_snapshots(
    tmp_path: Path,
) -> None:
    """At the unchecked level the session's changes setting has `review` off and `snapshot` on.

    The test reads `calu.session.claude_notes._changes_config()` and does not run a command.
    The review of a write set is a check by the changeset checkers; the measuring of the write
    set stays.
    With the level back to the default, the review is on again.
    """
    config = Config(
        auto_escalate=AutoEscalate(unchecked=True),
        changes=ChangesConfig(snapshot=True, review=True),
    )
    session, _rec, _store = make_session(tmp_path, [], config)
    assert claude_notes._changes_config(session).review is False
    assert claude_notes._changes_config(session).snapshot is True
    session.config.auto_escalate = AutoEscalate()
    assert claude_notes._changes_config(session).review is True


async def test_an_unchecked_subagent_result_that_a_person_must_see_is_stored_as_escalated(
    tmp_path: Path,
) -> None:
    """`subagents` with `unchecked`: the stored decision is calu's own escalation, so it counts
    as judged, although no checker ran."""
    config = Config(auto_escalate=AutoEscalate(subagents=True, unchecked=True))
    session, rec, store = make_session(tmp_path, agent_turn("All done."), config)
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await session.send_chat(ChatSendParams(text="go"))
        request = (await rec.wait_for(EscalationRequest))[0]
        await session.decide_escalation(request.escalation_id, "allow", None)
        await rec.wait_for(TurnResult)
        await session.stop()
    reviewed = next(s for s in store.steps.values() if s.row.tool_name == "SubagentResult")
    assert not reviewed.checker_runs
    assert reviewed.decision is not None
    assert (reviewed.decision.decision, reviewed.decision.judged) == ("escalate", True)
    assert "No checker ran" in reviewed.decision.reason
    _task, check = result_checks(rec)
    assert (check.decision, check.judged) == ("ESCALATE", True)


@pytest.mark.parametrize(
    "config",
    [UNCHECKED, Config(changes=ChangesConfig(check_edits="after"))],
    ids=["unchecked", "check_edits after"],
)
async def test_an_edit_that_no_checker_sees_first_does_not_wait_behind_an_escalation(
    tmp_path: Path, config: Config
) -> None:
    """The escalation opens while the edit's pass is recorded, or is open before the edit.
    Neither holds the edit."""
    session, rec, store = make_session(tmp_path, [], config)
    racing_store(session, store, bash("git push", "t9", tmp_path, agent_id="agent-a"))

    def edit(name: str) -> Step:
        """Build a Write of a new file."""
        given = {"file_path": str(tmp_path / name), "content": "x = 1\n"}
        return Step(tool_name="Write", tool_input=given, tool_use_id=name, cwd=str(tmp_path))

    async with anyio.create_task_group() as tg:
        await session.start(tg)
        with anyio.fail_after(5):
            assert (await session.pre_tool_use(edit("a.py"))).verdict is Verdict.PASS
            assert session.desk.holding(), "the escalation of the other step is being opened"
            assert (await session.pre_tool_use(edit("b.py"))).verdict is Verdict.PASS
        assert not rec.of(StepHeld)
        await session.stop()
        tg.cancel_scope.cancel()
