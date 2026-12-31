"""The state of the full-screen client: `calu.tui.model.SessionModel` fed with protocol events.

No Textual, no connection: events go in, the model and its `Change` come out.
"""

from typing import Any

import pytest

from calu.protocol.messages import EVENTS
from calu.tui import scenarios
from calu.tui.capabilities import CAPABILITIES, NOT_AVAILABLE, capabilities
from calu.tui.fake import FakeSession
from calu.tui.model import (
    ALL,
    BLOCK_LIMIT,
    BLOCK_SLACK,
    HANDLED,
    MAIN,
    Change,
    JoinBlock,
    SessionModel,
    StepBlock,
    TextBlock,
    ThinkingBlock,
    TurnEndBlock,
    UserBlock,
    parse_questions,
)


def feed(model: SessionModel, items: list[scenarios.Item], start: float | None = 100.0) -> Change:
    """Apply the events of a scenario, advancing a clock by each item's delay.

    Args:
        model: The model.
        items: The scenario.
        start: The clock at the start; None applies the events as replayed (without a time).

    Returns:
        The merged change.
    """
    now = start
    total = Change()
    for item in items:
        if now is not None:
            now += item.after
        if item.method:
            total.merge(model.apply(item.method, item.params, now))
    return total


def steps(model: SessionModel, tab: str = MAIN) -> list[StepBlock]:
    """Return the step blocks of a tab."""
    return [block for block in model.blocks_of(tab) if isinstance(block, StepBlock)]


def test_the_model_handles_exactly_the_events_of_the_protocol() -> None:
    """A new event has to be shown or deliberately ignored, never dropped unseen."""
    assert {event.method for event in EVENTS} == HANDLED


def test_a_live_channel_message_is_a_notice_and_a_replayed_one_is_not_shown() -> None:
    model = SessionModel()
    params = {
        "id": 7,
        "channel": "#dev",
        "nick": "frontend",
        "sender": "agent",
        "kind": "say",
        "text": "pushed to main",
        "created_at": "2026-12-04T10:00:00Z",
    }
    live = model.apply("arc.message", params, time=1.0)
    assert [notice.text for notice in live.notices] == ["#dev <frontend> pushed to main"]
    assert model.apply("arc.message", params).notices == []
    assert model.blocks == []


def test_a_turn_becomes_blocks_in_order_with_one_step_per_tool_call() -> None:
    model = SessionModel()
    feed(model, scenarios.simple_turn())
    kinds = [type(block).__name__ for block in model.blocks]
    assert kinds == [
        "UserBlock",
        "ThinkingBlock",
        "TextBlock",
        "StepBlock",
        "StepBlock",
        "StepBlock",
        "TextBlock",
        "TurnEndBlock",
    ]
    read, edit, tests = steps(model)
    assert (read.tool, read.verdict, read.summary) == ("Read", "PASS", "read gate.py")
    assert edit.checks[0].comment == "the docstring of judge_step still names the old function"
    assert edit.diffs and edit.diffs[0].counts() == (2, 2)
    assert tests.result is not None and "412 passed" in tests.result
    assert tests.duration == pytest.approx(8.7), "from the call to its result, the check included"
    end = model.blocks[-1]
    assert isinstance(end, TurnEndBlock) and end.cost == pytest.approx(0.84) and end.number == 1
    assert model.usage.turns == 1 and model.state == "idle" and model.saw_thinking


def test_a_diff_that_arrives_before_its_tool_call_is_kept_for_it() -> None:
    model = SessionModel()
    diff = {"tool_use_id": "t9", "path": "a.py", "before": "x\n", "after": "y\n"}
    assert not model.apply("edit.diff", diff, 1.0).blocks_added
    model.apply("tool.use", {"tool_use_id": "t9", "name": "Edit", "input": {}}, 1.0)
    assert steps(model)[0].diffs[0].path == "a.py"


def test_several_checks_of_one_step_give_the_strictest_verdict() -> None:
    model = SessionModel()
    model.apply("tool.use", {"tool_use_id": "t1", "name": "Bash", "input": {}}, 1.0)
    check: dict[str, Any] = {"tool_use_id": "t1", "tool_name": "Bash", "route": "command"}
    model.apply("check.result", {**check, "decision": "PASS", "step_summary": "first"}, 1.0)
    model.apply("check.result", {**check, "decision": "DENY", "reason": "no"}, 1.0)
    step = steps(model)[0]
    assert len(step.checks) == 2 and step.verdict == "DENY" and step.summary == "first"


def test_a_pass_that_nobody_judged_shows_unjudged() -> None:
    """At the level without checkers, `judged` false turns the badge PASS into UNJUDGED. An
    event without the field (an older server) keeps PASS."""
    model = SessionModel()
    for call in ("t1", "t2"):
        model.apply("tool.use", {"tool_use_id": call, "name": "Edit", "input": {}}, 1.0)
    check: dict[str, Any] = {"tool_name": "Edit", "route": "edit", "decision": "PASS"}
    model.apply("check.result", {**check, "tool_use_id": "t1", "judged": False}, 1.0)
    model.apply("check.result", {**check, "tool_use_id": "t2"}, 1.0)
    assert [step.verdict for step in steps(model)] == ["UNJUDGED", "PASS"]


def test_streamed_text_is_collected_and_replaced_by_the_final_text() -> None:
    model = SessionModel()
    model.apply("assistant.delta", {"message_id": "m1", "text": "Hel"}, 1.0)
    change = model.apply("assistant.delta", {"message_id": "m1", "text": "lo"}, 1.1)
    block = model.blocks[0]
    assert isinstance(block, TextBlock) and block.text == "Hello" and block.streaming
    assert change.blocks_updated == {0} and not change.blocks_added
    model.apply("assistant.text", {"message_id": "m1", "text": "Hello there."}, 1.2)
    assert block.text == "Hello there." and not block.streaming and len(model.blocks) == 1


def test_thinking_streams_into_its_own_block_before_the_text() -> None:
    model = SessionModel()
    model.apply("assistant.delta", {"message_id": "m1", "text": "hm", "thinking": True}, 1.0)
    model.apply("assistant.delta", {"message_id": "m1", "text": "Answer"}, 1.1)
    thinking, text = model.blocks
    assert isinstance(thinking, ThinkingBlock) and thinking.streaming
    assert isinstance(text, TextBlock)
    model.apply("assistant.thinking", {"message_id": "m1", "text": "hm, done"}, 1.2)
    assert thinking.text == "hm, done" and not thinking.streaming


def test_an_escalation_opens_a_decision_and_its_resolution_closes_it() -> None:
    model = SessionModel()
    change = feed(model, scenarios.escalation_scenario())
    assert change.bell and model.state == "escalated"
    (decision,) = model.open_decisions()
    assert decision.by_rule and decision.opened_at is not None and not decision.is_question
    step = model.step(decision.tool_use_id)
    assert step is not None and step.verdict == "ESCALATE" and step.waiting == "open"
    assert model.activity_of(model.agents[MAIN]) == "waits for you"
    resolved = model.apply(
        "escalation.resolved", {"escalation_id": "e1", "decision": "allow", "note": "ok"}, 200.0
    )
    assert not model.decisions and step.verdict == "ALLOWED" and step.note == "ok"
    assert [notice.text for notice in resolved.notices] == ["decided elsewhere: allowed"]


def test_a_replayed_decision_of_another_client_is_not_announced_again() -> None:
    """On attach, the replay holds decisions made before. The step lines show them. A toast
    "decided elsewhere" per decision would only repeat old news."""
    model = SessionModel()
    feed(model, scenarios.escalation_scenario(), start=None)
    replayed = model.apply(
        "escalation.resolved", {"escalation_id": "e1", "decision": "allow", "note": ""}
    )
    assert not model.decisions and replayed.notices == []


def test_a_decision_of_this_client_is_not_reported_as_made_elsewhere() -> None:
    model = SessionModel()
    feed(model, scenarios.escalation_scenario())
    model.decisions["e1"].own = True
    resolved = model.apply("escalation.resolved", {"escalation_id": "e1", "decision": "deny"}, 1.0)
    assert not resolved.notices


def test_an_answered_question_is_shown_as_answered_not_as_denied() -> None:
    model = SessionModel()
    feed(model, scenarios.question_multi())
    (decision,) = model.open_decisions()
    assert decision.is_question and [q.header for q in decision.questions] == [
        "Runner",
        "Checks",
        "Fixtures",
    ]
    decision.picks[0] = {0}
    decision.picks[1] = {0, 2}
    decision.free[2] = "in a new fixtures module"
    assert decision.complete() and decision.answered() == 3
    assert decision.answer_text() == (
        "Runner: pytest\nChecks: unit tests, lint\nFixtures: in a new fixtures module"
    )
    decision.own = True
    model.apply(
        "escalation.resolved",
        {"escalation_id": "e1", "decision": "deny", "note": "The user answered: ..."},
        5.0,
    )
    step = steps(model)[0]
    assert step.verdict == "ANSWERED" and step.note.startswith("Runner: pytest")


def test_a_malformed_question_set_falls_back_to_one_free_text_question() -> None:
    (question,) = parse_questions([{"question": "ok?", "options": ["not", "objects"]}])
    assert question.options == [] and "ok?" in question.question
    assert parse_questions([]) == []


def test_each_agent_has_its_own_blocks_state_and_badges() -> None:
    model = SessionModel()
    feed(model, scenarios.showcase())
    assert model.tabs() == [MAIN, "a1", "a2", ALL]
    assert [agent.label for agent in model.agents.values()] == ["main", "explore", "tests"]
    explore, tests = model.agents["a1"], model.agents["a2"]
    assert explore.background and explore.takes_messages and not tests.takes_messages
    assert [step.tool for step in steps(model, "a1")] == ["Grep", "Grep"]
    assert all(block.agent_id == "a2" for block in model.blocks_of("a2"))
    assert len(model.blocks_of(ALL)) == len(model.blocks)
    assert model.activity_of(tests) == "waits for you"
    assert model.activity_of(explore) == "tool call Grep"
    assert [d.escalation_id for d in model.open_decisions("a2")] == ["e2"]
    assert explore.unread and tests.unread
    model.select("a1")
    assert not explore.unread and tests.unread


def test_the_result_of_an_agent_call_ends_a_foreground_subagent() -> None:
    model = SessionModel()
    feed(model, scenarios.two_subagents())
    model.apply("tool.result", {"tool_use_id": "a2", "content": "done"}, 300.0)
    assert model.agents["a2"].status == "completed"
    model.apply("tool.result", {"tool_use_id": "a1", "content": "started"}, 300.0)
    assert model.agents["a1"].status == "running", "a background agent goes on after its call"


def test_a_message_relayed_to_a_subagent_is_labelled_with_its_target() -> None:
    model = SessionModel()
    feed(model, scenarios.two_subagents())
    queued = {"id": "q1", "text": "also check docs/", "delivery": "inject", "to": "a1"}
    model.apply("chat.queue", {"messages": [queued]}, 1.0)
    assert model.queue[0].to == "a1"
    model.apply("user.input", {"text": "Relay this to explore:\nalso check docs/"}, 2.0)
    model.apply("chat.queue", {"messages": []}, 2.0)
    block = model.blocks[-1]
    assert isinstance(block, UserBlock)
    assert (block.text, block.relayed_to) == ("also check docs/", "explore")
    assert model.queue == []


def test_a_message_for_a_subagent_that_names_its_target_needs_no_queue_entry() -> None:
    """The session says whom the user wrote to (`user.input {to}`) and sends the user's own
    text, so a client that attached after the message left the queue labels it too."""
    model = SessionModel()
    feed(model, scenarios.two_subagents())
    model.apply("user.input", {"text": "also check docs/", "to": "a1"}, 2.0)
    echo, block = model.blocks[-1], model.blocks[-2]
    assert isinstance(block, UserBlock) and isinstance(echo, UserBlock)
    assert (block.text, block.relayed_to, block.agent_id) == ("also check docs/", "explore", None)
    assert (echo.text, echo.agent_id, echo.echo) == ("also check docs/", "a1", True)


def test_a_message_to_the_main_agent_is_not_taken_for_a_queued_one_of_a_subagent() -> None:
    """A session that names the target is believed, also if the text has the queued one in it."""
    model = SessionModel()
    feed(model, scenarios.two_subagents())
    queued = {"id": "q1", "text": "continue", "delivery": "inject", "to": "a1"}
    model.apply("chat.queue", {"messages": [queued]}, 1.0)
    model.apply("user.input", {"text": "continue with the tests", "to": "main"}, 2.0)
    block = model.blocks[-1]
    assert isinstance(block, UserBlock) and not block.echo
    assert (block.text, block.relayed_to) == ("continue with the tests", None)


@pytest.mark.parametrize("known_from", ["replay", "snapshot"])
def test_a_turn_that_began_before_the_attach_ends_without_a_duration(known_from: str) -> None:
    """A live return to "running" within that turn is not its beginning. The next turn, which
    the client saw begin, has a duration although the session did not turn idle between."""
    model = SessionModel()
    if known_from == "replay":
        model.apply("user.input", {"text": "go"}, None)
        model.apply("session.state", {"state": "running"}, None)
    else:
        session = FakeSession()
        session.record("session.state", {"state": "running"})
        model.load_snapshot(session.snapshot(), 5.0)
    model.apply("session.state", {"state": "checking"}, 10.0)
    model.apply("session.state", {"state": "running"}, 12.0)
    model.apply("turn.result", {}, 15.0)
    first = model.blocks[-1]
    assert isinstance(first, TurnEndBlock) and first.duration is None
    model.apply("user.input", {"text": "go on"}, 20.0)
    model.apply("session.state", {"state": "checking"}, 21.0)
    model.apply("session.state", {"state": "running"}, 22.0)
    model.apply("turn.result", {}, 27.0)
    second = model.blocks[-1]
    assert isinstance(second, TurnEndBlock) and second.duration == pytest.approx(7)


def test_a_snapshot_opens_escalations_the_events_did_not_carry_and_closes_stale_ones() -> None:
    session = FakeSession()
    scenarios.preload(session, scenarios.escalation_scenario())
    model = SessionModel()
    change = model.load_snapshot(session.snapshot(), 50.0)
    assert change.decisions and list(model.decisions) == ["e1"]
    assert model.decisions["e1"].opened_at is None, "it was open before this client attached"
    assert (model.model_name, model.effort, model.project) == ("opus", "high", "myproject")
    session.record("escalation.resolved", {"escalation_id": "e1", "decision": "allow"})
    model.load_snapshot(session.snapshot(), 60.0)
    assert not model.decisions and steps(model)[0].verdict == "RESOLVED"


def test_replayed_events_get_no_times() -> None:
    model = SessionModel()
    feed(model, scenarios.escalation_scenario(), start=None)
    assert all(step.duration is None for step in steps(model))
    assert model.decisions["e1"].opened_at is None


def test_usage_limits_and_the_context_fill_reach_the_model() -> None:
    model = SessionModel()
    limit = {"type": "five_hour", "status": "allowed_warning", "utilization": 0.82}
    assert model.apply("usage.update", {"rate_limits": [limit]}, 1.0).status
    assert model.usage.limits[0].utilization == pytest.approx(0.82)
    reached = model.apply("usage.update", {"rate_limits": [{**limit, "status": "rejected"}]}, 2.0)
    assert reached.notices and reached.notices[0].severity == "error"
    context = {"tokens": 10, "max_tokens": 100, "percent": 10.0, "model": "m"}
    model.set_usage({"context": context, "rate_limits": [], "cost_usd": 1.5})
    assert model.usage.context is not None and model.usage.context.percent == pytest.approx(10.0)
    assert model.usage.limits == [] and model.usage.cost == pytest.approx(1.5)


def test_side_questions_are_kept_beside_the_conversation() -> None:
    model = SessionModel()
    exchange, change = model.ask_side("what now?")
    assert change.side and exchange.pending and model.blocks == []
    assert model.side_history() == [], "an unanswered question is no history"
    exchange.answer, exchange.pending = "this", False
    assert model.side_history() == [{"question": "what now?", "answer": "this"}]
    model.reset()
    assert model.side == [exchange], "a rebuild of the session data keeps them"


def test_an_event_that_does_not_fit_the_protocol_becomes_a_log_line() -> None:
    model = SessionModel()
    change = model.apply("tool.use", {"name": 3}, 1.0)
    assert change.notices and model.blocks == [] and "tool.use" in model.logs[-1].message
    assert not model.apply("no.such.event", {}, 1.0)
    assert "not known" in model.logs[-1].message


@pytest.mark.parametrize("name", sorted(scenarios.SCENARIOS))
def test_every_prefix_of_a_scenario_applies_without_an_error(name: str) -> None:
    items = scenarios.SCENARIOS[name]()
    if name == "long_session":
        items = scenarios.long_session(40)
    model = SessionModel()
    for index, item in enumerate(items):
        if item.method:
            model.apply(item.method, item.params, float(index))
        assert all(block.id == position for position, block in enumerate(model.blocks))
        assert all(
            step.waiting == "open"
            for step in steps(model, ALL)
            if step.escalation_id in model.decisions
        )


def test_the_client_can_add_a_line_of_its_own() -> None:
    model = SessionModel()
    change = model.note("above: stored history")
    assert change.blocks_added == [0] and isinstance(model.blocks[0], JoinBlock)


def test_a_session_with_the_new_requests_offers_them_and_an_older_one_says_why_not() -> None:
    session = FakeSession()
    new = capabilities(session.snapshot())
    assert new.has("side_question") and new.has("usage") and new.has("live_model_change")
    assert new.reason("side_question") is None
    assert not new.has("queue_withdraw") and not new.has("stop_subagent")
    assert new.has("permission_mode")
    old_snapshot = {
        k: v for k, v in session.snapshot().items() if k not in {"rate_limits", "permission_mode"}
    }
    old = capabilities(old_snapshot)
    assert not old.has("side_question") and not old.has("permission_mode")
    others = [entry.key for entry in old.missing() if not entry.reason.startswith(NOT_AVAILABLE)]
    assert others == ["queue_withdraw"], "the only function this client lacks, not the session"
    assert len(old.missing()) == len(CAPABILITIES)


def history_with_a_subagent() -> dict[str, Any]:
    """Return a stored conversation of one ended turn whose subagent `tA` made one call."""
    return {
        "calu_session_id": "calu-1",
        "conversation_id": "claude-1",
        "chat_summary": "",
        "turns": [
            {
                "index": 1,
                "user_inputs": ["Look around."],
                "answer": "Done.",
                "ended_at": "2026-11-12T09:14:00Z",
            }
        ],
        "steps": [
            {
                "seq": 1,
                "turn": 1,
                "tool_use_id": "tA",
                "tool_name": "Agent",
                "tool_input": {"description": "look"},
                "kind": "agent_start",
                "result_summary": "found it",
            },
            {
                "seq": 2,
                "turn": 1,
                "tool_use_id": "tB",
                "agent_id": "tA",
                "tool_name": "Bash",
                "tool_input": {"command": "ls"},
                "result_summary": "src",
            },
        ],
    }


def test_a_subagent_known_from_the_stored_history_alone_counts_as_finished() -> None:
    """The session of a resumed conversation does not list the subagents of earlier runs."""
    model = SessionModel()
    model.load_history(history_with_a_subagent())
    snapshot = FakeSession().snapshot()
    model.load_snapshot({**snapshot, "agents": []})
    model.apply("agents.update", {"agents": []}, 1.0)
    agent = model.agents["tA"]
    assert model.activity_of(agent) == "completed" and not agent.running
    assert model.agents[MAIN].running

    listed = SessionModel()
    listed.load_history(history_with_a_subagent())
    info = {"agent_id": "tA", "description": "look", "status": "running"}
    listed.load_snapshot({**snapshot, "agents": [info]})
    assert listed.agents["tA"].running, "the session's own list decides"


def test_an_event_of_a_subagent_from_the_stored_history_shows_it_running_again() -> None:
    call = {"tool_use_id": "tC", "agent_id": "tA", "name": "Bash", "input": {"command": "pwd"}}
    model = SessionModel()
    model.load_history(history_with_a_subagent())
    model.apply("tool.use", call, 1.0)
    assert model.activity_of(model.agents["tA"]) == "checking Bash"

    # A subagent the session itself reported as finished stays finished.
    info = {"agent_id": "tA", "description": "look", "status": "stopped"}
    model.apply("agents.update", {"agents": [info]}, 2.0)
    model.apply("tool.use", {**call, "tool_use_id": "tD"}, 3.0)
    assert model.agents["tA"].status == "stopped"

    # The replayed result of the Agent call says more than the stored steps.
    failed = SessionModel()
    failed.load_history(history_with_a_subagent())
    failed.apply("tool.result", {"tool_use_id": "tA", "is_error": True, "content": "no"})
    assert failed.agents["tA"].status == "failed"


def test_the_line_above_a_folded_transcript_counts_every_block_that_is_gone() -> None:
    model = SessionModel()

    def gone_after(total: int) -> str:
        """Send user inputs until there were `total` of them and check the count in the first
        line. Return the text of the oldest input that is still kept."""
        for number in range(len(model.blocks), total):
            model.apply("user.input", {"text": f"input {number}", "source": "user"})
        line, oldest = model.blocks.kept[0], model.blocks.kept[1]
        assert isinstance(line, JoinBlock) and isinstance(oldest, UserBlock)
        gone = int(oldest.text.removeprefix("input "))
        assert line.text.startswith(f"above: {gone} older blocks ")
        return oldest.text

    total = BLOCK_LIMIT + BLOCK_SLACK + 1
    assert gone_after(total) == f"input {BLOCK_SLACK + 2}"
    # The second fold also drops the line of the first, which stood for one input.
    assert gone_after(total + BLOCK_SLACK + 1) == f"input {2 * BLOCK_SLACK + 3}"


@pytest.mark.parametrize("reason", ["the user's pause", "a spectator's queue of diffs"])
def test_a_step_held_without_an_open_decision_does_not_name_one(reason: str) -> None:
    model = SessionModel()
    model.apply("session.state", {"state": "running"}, 1.0)
    call = {"tool_use_id": "t1", "name": "Bash", "input": {"command": "ls"}}
    model.apply("tool.use", call, 1.0)
    held = {"tool_use_id": "t1", "tool_name": "Bash", "held": True, "reason": reason}
    model.apply("step.held", held, 2.0)
    assert model.activity_of(model.agents[MAIN]) == "held"
    question = {
        "escalation_id": "q",
        "agent_id": "a1",
        "tool_use_id": "t2",
        "tool_name": "AskUserQuestion",
        "tool_input": {},
        "reason": "",
        "rendered": "",
        "questions": [{"question": "Which?", "header": "", "options": []}],
    }
    model.apply("escalation.request", question, 3.0)
    assert model.activity_of(model.agents[MAIN]) == "held", "a question holds no step"
    decision = {**question, "escalation_id": "7", "tool_use_id": "t3", "tool_name": "Bash"}
    decision |= {"tool_input": {"command": "rm x"}, "questions": []}
    model.apply("escalation.request", decision, 4.0)
    assert model.activity_of(model.agents[MAIN]) == "held by a decision"
