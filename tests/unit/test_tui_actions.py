"""What the full-screen client asks of the session: `calu.tui.actions.Actions`.

The tests run against the scripted session of `calu.tui.fake`, without an app. They check
the exact request of each intention and how a refusal reaches the user.
"""

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Any

import anyio
import anyio.lowlevel
import pytest

from calu.attach import HELP
from calu.protocol.answers import compose_answer
from calu.protocol.messages import CLOSE_FELL_BEHIND, CLOSE_TOKEN_REVOKED
from calu.tui import connection as connection_module
from calu.tui import scenarios
from calu.tui.actions import NOT_ATTACHED, Actions
from calu.tui.capabilities import Capabilities
from calu.tui.commands import COMMANDS, by_slash, completions, slash_names
from calu.tui.connection import Link
from calu.tui.fake import FakeSession, fake_connector
from calu.tui.model import Change, Diff, SessionModel, StepBlock

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    """Run the tests of this file on asyncio, the loop Textual uses."""
    return "asyncio"


@asynccontextmanager
async def attached(
    session: FakeSession, notify: Callable[[Change], None] | None = None
) -> AsyncGenerator[tuple[Actions, SessionModel, Link]]:
    """Attach a model to a scripted session and yield the actions, the model and the link.

    The link is detached when the block ends.
    """
    model = SessionModel()
    link = Link(fake_connector(session), model, notify or (lambda change: None), lambda: 10.0)
    async with anyio.create_task_group() as tg:
        tg.start_soon(link.run)
        with anyio.fail_after(5):
            while model.connection.status != "attached":
                await anyio.sleep(0.01)
        try:
            yield Actions(link, model), model, link
        finally:
            link.detach()


def waiting_session() -> FakeSession:
    """Return a session whose history ends with one open escalation and two queued messages."""
    session = FakeSession()
    scenarios.preload(session, scenarios.escalation_scenario())
    return session


async def test_attaching_replays_the_history_and_takes_the_snapshot() -> None:
    session = waiting_session()
    async with attached(session) as (_, model, link):
        assert list(model.decisions) == ["e1"] and model.state == "escalated"
        assert [entry.text for entry in model.queue] == [
            "also bump the version",
            "then write the changelog entry",
        ]
        assert model.model_name == "opus" and link.capabilities.has("side_question")
        assert session.sent("state.get") == [{}]
        steps = [block for block in model.blocks if isinstance(block, StepBlock)]
        assert all(step.duration is None for step in steps), "replayed events carry no time"
    assert model.connection.status == "detached"


async def test_each_send_mode_is_one_chat_send_with_its_delivery_and_target() -> None:
    session = FakeSession()
    scenarios.preload(session, scenarios.two_subagents())
    async with attached(session) as (actions, model, _):
        assert (await actions.send("next please")).ok
        assert (await actions.send("now", delivery="inject")).ok
        assert (await actions.send("look at docs/ too", target="a1", delivery="queued")).ok
        assert session.sent("chat.send") == [
            {"text": "next please", "delivery": "queued", "to": "main"},
            {"text": "now", "delivery": "inject", "to": "main"},
            {"text": "look at docs/ too", "delivery": "inject", "to": "a1"},
        ]
        assert [entry.to for entry in model.queue] == ["main", "main", "a1"]
        refused = await actions.send("hello", target="a2")
        assert not refused.ok and "not a running background subagent" in refused.message
        assert not (await actions.send("   ")).ok and len(session.sent("chat.send")) == 4


async def test_allow_and_deny_send_the_decision_with_the_note() -> None:
    session = waiting_session()
    async with attached(session) as (actions, model, _):
        outcome = await actions.decide("e1", "deny", "do not publish yet")
        assert outcome.ok and not model.decisions
        assert session.sent("escalation.decide") == [
            {"escalation_id": "e1", "decision": "deny", "note": "do not publish yet"}
        ]
        step = model.step("t5")
        assert step is not None and step.verdict == "DENIED" and step.note == "do not publish yet"


async def test_a_refused_decision_stays_open_and_carries_the_sessions_message() -> None:
    session = waiting_session()
    session.fail["escalation.decide"] = "the escalation is being decided by another client"
    async with attached(session) as (actions, model, _):
        outcome = await actions.decide("e1", "allow")
        assert not outcome.ok
        decision = model.decisions["e1"]
        assert decision.error == "the escalation is being decided by another client"
        assert not decision.own and not decision.sent


async def test_a_decision_on_its_way_is_marked_as_sent_until_the_answer_arrives() -> None:
    session = waiting_session()
    async with attached(session) as (actions, model, _):
        decision = model.decisions["e1"]
        request = actions.decide("e1", "deny")
        seen: list[str] = []

        async def watch() -> None:
            await anyio.lowlevel.checkpoint()
            seen.append(decision.sent)

        async with anyio.create_task_group() as tg:
            tg.start_soon(watch)
            assert (await request).ok
        assert seen == ["deny"] and decision.own


async def test_an_answer_is_composed_from_the_choices_in_the_shape_every_client_sends() -> None:
    session = FakeSession()
    scenarios.preload(session, scenarios.question_multi())
    async with attached(session) as (actions, model, _):
        decision = model.decisions["e1"]
        assert not (await actions.answer("e1")).ok, "nothing chosen yet"
        decision.picks[0] = {0}
        decision.picks[1] = {1, 2}
        decision.free[2] = "next to each test, but named fixtures_*.py"
        expected = compose_answer(
            scenarios.SETUP_QUESTIONS,
            [["pytest"], ["type check", "lint"], ["next to each test, but named fixtures_*.py"]],
        )
        assert (await actions.answer("e1")).ok
        assert session.sent("escalation.decide") == [{"escalation_id": "e1", "answer": expected}]
        step = model.step("t1")
        assert step is not None and step.verdict == "ANSWERED" and step.note == expected
        assert expected.splitlines()[1] == "Checks: type check, lint"


async def test_a_single_question_is_answered_with_the_bare_text() -> None:
    assert compose_answer(scenarios.RUNNER_QUESTIONS, [["pytest"]]) == "pytest"
    assert compose_answer(scenarios.RUNNER_QUESTIONS, [[]]) == ""


async def test_a_side_question_is_asked_beside_the_conversation_with_its_history() -> None:
    session = waiting_session()
    session.side_answers["What waits?"] = "A force push."
    async with attached(session) as (actions, model, _):
        before = len(session.events)
        outcome = await actions.ask_side("What waits?")
        assert outcome.ok and outcome.data == "A force push."
        assert (model.side[0].answer, model.side[0].pending) == ("A force push.", False)
        await actions.ask_side("And why?")
        assert session.sent("side.ask") == [
            {"question": "What waits?", "history": []},
            {
                "question": "And why?",
                "history": [{"question": "What waits?", "answer": "A force push."}],
            },
        ]
        assert len(session.events) == before, "no event: the conversation did not change"
        assert not session.sent("chat.send") and list(model.decisions) == ["e1"]
        session.fail["side.ask"] = "Claude Code returned no answer to the side question"
        failed = await actions.ask_side("Still there?")
        assert not failed.ok and model.side[-1].error.startswith("Claude Code returned no answer")


async def test_usage_is_fetched_into_the_model() -> None:
    session = waiting_session()
    session.rate_limits = [{"type": "seven_day", "status": "allowed", "utilization": 0.31}]
    async with attached(session) as (actions, model, _):
        assert model.usage.limits[0].type == "seven_day", "already in the snapshot"
        assert model.usage.context is None
        assert (await actions.refresh_usage()).ok
        assert model.usage.context is not None and model.usage.context.model == "claude-opus-5"


async def test_the_model_changes_in_a_running_session_and_starts_a_stopped_one() -> None:
    session = waiting_session()
    async with attached(session) as (actions, model, _):
        outcome = await actions.set_model("sonnet")
        assert outcome.ok and "next step" in outcome.message
        assert session.sent("model.set") == [{"model": "sonnet"}] and model.model_name == "sonnet"
        await actions.set_model("default")
        assert session.sent("model.set")[-1] == {"model": None}
        await actions.stop()
        await actions.set_model("haiku")
        assert session.sent("session.start") == [{"resume_id": "5f0c2a9e-claude", "model": "haiku"}]


async def test_the_default_model_for_a_stopped_session_is_set_after_its_start() -> None:
    """A start cannot ask for the default model: without a model, a resume takes the model
    of the conversation's last run. So "default" for a stopped session resumes it and then
    sends `model.set` without a model."""
    session = waiting_session()
    async with attached(session) as (actions, model, _):
        await actions.stop()
        outcome = await actions.set_model("default")
        assert outcome.ok and outcome.message == "session started with the model default"
        assert session.sent("session.start") == [{"resume_id": "5f0c2a9e-claude"}]
        assert session.sent("model.set") == [{"model": None}]
        assert model.model_name is None


async def test_level_interrupt_stop_and_start_are_single_requests() -> None:
    session = waiting_session()
    async with attached(session) as (actions, model, _):
        assert (await actions.set_level("edits")).ok
        assert session.sent("auto_escalate.set")[0]["edits"] is True
        assert model.level() == "Confirm edits"
        assert not (await actions.set_level("nonsense")).ok
        assert (await actions.interrupt()).ok
        assert not model.decisions and model.state == "idle"
        assert (await actions.stop()).ok and model.state == "stopped"
        assert (await actions.start("abc", effort="high")).ok
        assert session.sent("session.start") == [{"resume_id": "abc", "effort": "high"}]
        why = await actions.why("e1")
        assert why.ok and why.data["tool_name"] == "Bash"


async def test_a_file_comment_needs_the_project_directory_on_this_machine(tmp_path: Any) -> None:
    session = FakeSession(workspace=str(tmp_path / "missing"))
    async with attached(session) as (actions, _, _):
        outcome = await actions.comment("a.py", 1, 2, "why?")
        assert not outcome.ok and "on the session's machine" in outcome.message
    (tmp_path / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    session = FakeSession(workspace=str(tmp_path))
    async with attached(session) as (actions, _, _):
        assert (await actions.comment("a.py", 1, 2, "why?")).ok
        (sent,) = session.sent("comment.add")
        assert sent["after_text"] == "one\ntwo\n" and sent["kind"] == "file"


async def test_without_a_connection_nothing_is_sent() -> None:
    session = FakeSession()
    model = SessionModel()
    link = Link(fake_connector(session), model, lambda change: None, lambda: 0.0)
    outcome = await Actions(link, model).send("hello")
    assert not outcome.ok and outcome.message == NOT_ATTACHED and session.requests == []


async def test_a_client_that_fell_behind_reconnects_after_its_last_event() -> None:
    session = waiting_session()
    async with attached(session) as (_, model, _):
        seen = session.seq
        session.drop(CLOSE_FELL_BEHIND, "fell behind")
        session.record("assistant.text", {"text": "written while the client was away"})
        with anyio.fail_after(5):
            while session.connects < 2 or model.connection.status != "attached":
                await anyio.sleep(0.01)
        assert session.seq == seen + 1
        assert model.blocks[-1].text == "written while the client was away"  # type: ignore[attr-defined]
        assert len(model.decisions) == 1, "the model was continued, not rebuilt"


async def test_an_incomplete_replay_rebuilds_the_model_from_the_snapshot() -> None:
    session = waiting_session()
    async with attached(session) as (_, model, _):
        blocks_before = len(model.blocks)
        session.drop(CLOSE_FELL_BEHIND, "fell behind")
        session.record("assistant.text", {"text": "lost"})
        session.record("assistant.text", {"text": "kept"})
        session.buffer_start = session.seq - 1
        with anyio.fail_after(5):
            while session.connects < 2 or model.connection.status != "attached":
                await anyio.sleep(0.01)
        texts = [getattr(block, "text", "") for block in model.blocks]
        assert len(model.blocks) < blocks_before
        assert "rebuilt from the session's current state" in texts[0]
        assert texts[1] == "kept", "what the session could still replay follows the note"
        assert list(model.decisions) == ["e1"], "the open escalation comes from the snapshot"


async def test_a_broken_connection_is_opened_again_and_continues_after_the_last_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dropped SSH tunnel: no close frame, then the address refuses twice, then it works."""
    monkeypatch.setattr(connection_module, "REDIAL_DELAYS_S", (0.01,))
    session = waiting_session()
    states: list[tuple[str, int, int, str]] = []
    model = SessionModel()

    def notify(change: Change) -> None:
        state = model.connection
        seen = (state.status, state.attempt, state.limit, state.reason)
        if not states or states[-1] != seen:
            states.append(seen)

    link = Link(fake_connector(session), model, notify, lambda: 10.0)
    async with anyio.create_task_group() as tg:
        tg.start_soon(link.run)
        with anyio.fail_after(5):
            while model.connection.status != "attached":
                await anyio.sleep(0.01)
        session.unreachable = 2
        session.drop(1006)
        session.record("assistant.text", {"text": "written while the tunnel was down"})
        with anyio.fail_after(5):
            while session.connects < 2 or model.connection.status != "attached":
                await anyio.sleep(0.01)
        link.detach()
    retried = [state for state in states if state[0] == "reconnecting"]
    assert [state[1:3] for state in retried] == [(1, 0), (2, 0), (3, 0)]
    assert retried[0][3] == "the connection broke"
    assert retried[1][3] == "nothing listens at the address (connection refused)"
    assert model.blocks[-1].text == "written while the tunnel was down"  # type: ignore[attr-defined]
    assert len(model.decisions) == 1 and not link.lost


async def test_a_broken_connection_is_given_up_after_a_while_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connection_module, "REDIAL_DELAYS_S", (0.01,))
    now = [10.0]
    session = waiting_session()
    model = SessionModel()
    link = Link(fake_connector(session), model, lambda change: None, lambda: now[0])
    async with anyio.create_task_group() as tg:
        tg.start_soon(link.run)
        with anyio.fail_after(5):
            while model.connection.status != "attached":
                await anyio.sleep(0.01)
        session.unreachable = 1000
        session.drop(1006)
        with anyio.fail_after(5):
            while model.connection.attempt < 3:
                await anyio.sleep(0.01)
        now[0] += connection_module.REDIAL_FOR_S + 1
        with anyio.fail_after(5):
            while model.connection.status != "detached":
                await anyio.sleep(0.01)
    assert link.lost and "stopped trying" in link.closed_reason
    assert link.closed_reason.startswith("nothing listens at the address")


async def test_a_session_that_refuses_the_token_after_a_break_ends_the_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The session ended while the tunnel was down: the next attempt is refused for good."""
    monkeypatch.setattr(connection_module, "REDIAL_DELAYS_S", (0.01,))
    session = waiting_session()
    async with attached(session) as (_, model, link):
        session.refuse_token = "invalid client token"
        session.drop(1006)
        with anyio.fail_after(5):
            while model.connection.status != "detached":
                await anyio.sleep(0.01)
        assert not link.lost
        assert "the session has ended or the token was revoked" in link.closed_reason


async def test_a_session_that_closes_the_connection_itself_is_not_called_again() -> None:
    session = waiting_session()
    async with attached(session) as (_, model, link):
        session.drop(1001)
        with anyio.fail_after(5):
            while model.connection.status != "detached":
                await anyio.sleep(0.01)
        assert link.closed_reason == "the session ended" and session.connects == 1


async def test_a_revoked_token_ends_the_link_with_the_reason() -> None:
    session = waiting_session()
    changes: list[Change] = []
    async with attached(session, changes.append) as (_, model, link):
        session.drop(CLOSE_TOKEN_REVOKED, "the client token was revoked")
        with anyio.fail_after(5):
            while model.connection.status != "detached":
                await anyio.sleep(0.01)
        assert link.closed_reason == "the client token was revoked" and session.connects == 1
        notices = [notice.text for change in changes for notice in change.notices]
        assert any("the client token was revoked" in text for text in notices)


async def test_a_revoked_server_token_names_the_relay_as_the_closer() -> None:
    from calu.protocol.messages import CLOSE_SERVER_TOKEN_REVOKED

    session = waiting_session()
    changes: list[Change] = []
    async with attached(session, changes.append) as (_, model, link):
        session.drop(CLOSE_SERVER_TOKEN_REVOKED, "the server token was revoked")
        with anyio.fail_after(5):
            while model.connection.status != "detached":
                await anyio.sleep(0.01)
        assert link.closed_by == "the relay of the `calu serve`" and session.connects == 1
        notices = [notice.text for change in changes for notice in change.notices]
        assert (
            "the relay of the `calu serve` closed the connection: the server token was revoked"
            in notices
        )


def test_every_command_of_the_line_client_exists_in_the_full_screen_client() -> None:
    words = {word.split()[0] for word in HELP.replace("(or /exit)", "/exit").split("  ") if word}
    words = {word for word in words if word.startswith("/")}
    assert len(words) >= 18
    missing = sorted(word for word in words if by_slash(word) is None)
    assert missing == [], f"the line client's {missing} have no entry in COMMANDS"


def test_the_command_table_is_consistent_and_says_why_something_is_unavailable() -> None:
    ids = [command.id for command in COMMANDS]
    assert len(ids) == len(set(ids))
    names = [command.name for command in COMMANDS if command.name]
    assert len(names) == len(set(names)) and all(name.startswith("/") for name in names)
    assert completions("/a") == ["/allow", "/answer", "/agent", "/arc"]
    assert "/btw" in slash_names() and by_slash("/exit") is by_slash("/quit")
    none = Capabilities()
    side = next(command for command in COMMANDS if command.id == "side")
    assert "not available from this session" in str(side.unavailable(none))
    assert side.unavailable(Capabilities(frozenset({"side_question"}))) is None
    later = [command for command in COMMANDS if command.later]
    assert all(command.unavailable(none) == command.later for command in later)
    withdraw = next(command for command in COMMANDS if command.id == "withdraw")
    assert "this client cannot withdraw" in str(
        withdraw.unavailable(Capabilities(frozenset({"usage"})))
    )


async def test_a_comment_on_diff_lines_carries_both_texts_and_the_side() -> None:
    session = FakeSession()
    diff = Diff("src/gate.py", "a\nb\n", "a\nB\n")
    async with attached(session) as (actions, _, _):
        outcome = await actions.comment_diff(diff, "before", 2, 2, "  why this line?  ")
        assert outcome.ok and outcome.message == (
            "comment on src/gate.py:2 (old content) sent to Claude"
        )
        assert session.sent("comment.add") == [
            {
                "kind": "diff",
                "path": "src/gate.py",
                "side": "before",
                "start_line": 2,
                "end_line": 2,
                "after_text": "a\nB\n",
                "before_text": "a\nb\n",
                "ref": None,
                "text": "why this line?",
            }
        ]
        ranged = await actions.comment_diff(diff, "after", 1, 2, "both")
        assert ranged.message == "comment on src/gate.py:1-2 sent to Claude"
        empty = await actions.comment_diff(diff, "after", 1, 1, "  ")
        assert not empty.ok and len(session.sent("comment.add")) == 2
        # The diff of one of Claude's edits names it, as VSCode does (D250).
        edited = Diff("src/gate.py", "a\n", "b\n", ref="edit:toolu_1")
        await actions.comment_diff(edited, "after", 1, 1, "why?")
        assert session.sent("comment.add")[-1]["ref"] == "edit:toolu_1"


async def test_a_restart_stops_first_and_then_starts_with_what_was_chosen() -> None:
    session = FakeSession()
    scenarios.preload(session, scenarios.simple_turn())
    async with attached(session) as (actions, model, _):
        outcome = await actions.restart("5f0c2a9e-claude", "sonnet", "max")
        assert outcome.ok and outcome.message == "the session starts with sonnet / max"
        order = [name for name, _ in session.requests if name.startswith("session.s")]
        assert order == ["session.stop", "session.start"]
        assert session.sent("session.start") == [
            {"resume_id": "5f0c2a9e-claude", "model": "sonnet", "effort": "max"}
        ]
        with anyio.fail_after(5):
            while model.model_name != "sonnet":
                await anyio.sleep(0.01)
        assert model.effort == "max", "the snapshot after the start carries model and effort"


async def test_a_restart_reports_which_of_its_two_steps_failed() -> None:
    session = FakeSession()
    async with attached(session) as (actions, model, _):
        session.fail["session.stop"] = "busy"
        refused = await actions.restart(None)
        assert not refused.ok and refused.message == "not stopped: busy"
        assert session.sent("session.start") == []
        del session.fail["session.stop"]
        session.fail["session.start"] = "claude was not found"
        failed = await actions.restart(None, effort="low")
        assert (
            failed.message == "the session is stopped, and the start failed: claude was not found"
        )
        with anyio.fail_after(5):
            while model.state != "stopped":
                await anyio.sleep(0.01)
        del session.fail["session.start"]
        again = await actions.restart(None, effort="low")
        assert again.ok and len(session.sent("session.stop")) == 2, "a stopped one is not stopped"


async def test_a_reload_shows_the_stored_history_of_the_conversation_that_runs_now() -> None:
    session = FakeSession()
    scenarios.preload(session, scenarios.simple_turn())
    changes: list[Change] = []
    async with attached(session, changes.append) as (_, model, link):
        before = len(model.blocks)
        assert before > 3 and model.stored_blocks == 0
        session.results["session.history"] = scenarios.stored_history()
        link.reload()
        with anyio.fail_after(5):
            while model.stored_blocks == 0:
                await anyio.sleep(0.01)
        assert len(model.blocks) == 10 and any(change.rebuilt for change in changes)
        assert model.state == "idle", "the snapshot follows the reload"


async def test_the_permission_mode_is_switched_and_a_change_elsewhere_is_noticed() -> None:
    """`permission_mode.set`, a refusal with the reason, and the event of another client."""
    from calu.tui.commands import argument_completions

    session = waiting_session()
    notices: list[str] = []

    def notify(change: Change) -> None:
        notices.extend(notice.text for notice in change.notices)

    async with attached(session, notify) as (actions, model, _):
        assert model.permission_mode == "auto", "from the snapshot"
        outcome = await actions.set_permission_mode("default")
        assert outcome.ok and session.sent("permission_mode.set") == [{"mode": "default"}]
        with anyio.fail_after(5):
            while model.permission_mode != "default":
                await anyio.sleep(0.01)
        assert not [n for n in notices if "permission mode" in n], "its own change is not news"
        refused = await actions.set_permission_mode("bypassPermissions")
        assert not refused.ok and "dangerously-skip-permissions" in refused.message
        await session.emit("permission_mode.changed", {"mode": "auto", "client": "vscode"})
        with anyio.fail_after(5):
            while model.permission_mode != "auto":
                await anyio.sleep(0.01)
        assert any("changed by vscode: auto" in n for n in notices)
    assert argument_completions("/mode a") == ["acceptEdits", "auto"]
    assert argument_completions("/mode ") == ["default", "acceptEdits", "auto"]
    assert argument_completions("/level a") == []


@pytest.mark.parametrize("code", [1006, CLOSE_FELL_BEHIND])
async def test_a_reload_that_the_connection_cuts_off_is_done_on_the_next_one(
    code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connection ends while the reload waits for the stored history."""
    monkeypatch.setattr(connection_module, "REDIAL_DELAYS_S", (0.01,))
    session = FakeSession()
    async with attached(session) as (_, model, link):
        asked_before = len(session.sent("session.history"))
        handle = session.handle
        cut = False

        async def cut_off(method: str, params: dict[str, Any]) -> Any:
            """Close the connection at the first request for the history, as a break would."""
            nonlocal cut
            if method == "session.history" and not cut:
                cut = True
                session.drop(code)
                raise ConnectionError("the connection closed before the response arrived")
            return await handle(method, params)

        monkeypatch.setattr(session, "handle", cut_off)
        session.results["session.history"] = scenarios.stored_history()
        link.reload()
        with anyio.fail_after(5):
            while session.connects < 2 or model.connection.status != "attached":
                await anyio.sleep(0.01)
        with anyio.move_on_after(1):
            while not model.blocks:
                await anyio.sleep(0.01)
        assert len(session.sent("session.history")) == asked_before + 1
        assert any("above: stored history" in getattr(b, "text", "") for b in model.blocks)


@pytest.mark.parametrize("code", [1006, CLOSE_FELL_BEHIND])
async def test_a_reload_whose_history_got_no_answer_before_a_break_is_done_on_the_next_one(
    code: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The network is silent: the history times out, then the connection ends."""
    monkeypatch.setattr(connection_module, "REDIAL_DELAYS_S", (0.01,))
    monkeypatch.setattr(connection_module, "HISTORY_TIMEOUT_S", 0.05)
    session = FakeSession()
    async with attached(session) as (_, model, link):
        handle = session.handle
        unanswered: list[str] = []

        async def silent(method: str, params: dict[str, Any]) -> Any:
            """Answer nothing on the first connection, and end it at the snapshot's request."""
            if session.connects > 1:
                return await handle(method, params)
            unanswered.append(method)
            if method == "session.history":
                await anyio.sleep_forever()
            session.drop(code)
            raise ConnectionError("the connection closed before the response arrived")

        monkeypatch.setattr(session, "handle", silent)
        session.results["session.history"] = scenarios.stored_history()
        link.reload()
        with anyio.fail_after(5):
            while session.connects < 2 or model.connection.status != "attached":
                await anyio.sleep(0.01)
        with anyio.move_on_after(1):
            while not model.blocks:
                await anyio.sleep(0.01)
        assert unanswered == ["session.history", "state.get"]
        assert any("above: stored history" in getattr(b, "text", "") for b in model.blocks)


async def test_a_reload_whose_history_is_only_slow_ends_with_the_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The session answers the snapshot, so a later break does not reload the view again."""
    monkeypatch.setattr(connection_module, "REDIAL_DELAYS_S", (0.01,))
    monkeypatch.setattr(connection_module, "HISTORY_TIMEOUT_S", 0.05)
    session = FakeSession()
    async with attached(session) as (_, model, link):
        handle = session.handle
        asked: list[str] = []

        async def slow(method: str, params: dict[str, Any]) -> Any:
            """Leave every request for the history without an answer."""
            asked.append(method)
            if method == "session.history":
                await anyio.sleep_forever()
            return await handle(method, params)

        monkeypatch.setattr(session, "handle", slow)
        link.reload()
        with anyio.fail_after(5):
            while asked != ["session.history", "state.get"]:
                await anyio.sleep(0.01)
        await anyio.sleep(0.05)
        session.drop(1006)
        with anyio.fail_after(5):
            while session.connects < 2 or model.connection.status != "attached":
                await anyio.sleep(0.01)
        await anyio.sleep(0.2)
        assert asked == ["session.history", "state.get", "state.get"]


async def test_a_reload_asked_for_as_the_connection_closes_is_done_on_the_next_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The link sees the request and the closed connection at the same moment."""
    monkeypatch.setattr(connection_module, "REDIAL_DELAYS_S", (0.01,))
    session = FakeSession()
    async with attached(session) as (_, model, link):
        asked_before = len(session.sent("session.history"))
        session.results["session.history"] = scenarios.stored_history()
        link.reload()
        session.drop(1006)
        with anyio.fail_after(5):
            while session.connects < 2 or model.connection.status != "attached":
                await anyio.sleep(0.01)
        with anyio.move_on_after(1):
            while not model.blocks:
                await anyio.sleep(0.01)
        assert len(session.sent("session.history")) == asked_before + 1
        assert any("above: stored history" in getattr(b, "text", "") for b in model.blocks)
