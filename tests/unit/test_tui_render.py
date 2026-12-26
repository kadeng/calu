"""What the full-screen client draws, as plain text: `calu.tui.render`."""

import itertools

import pytest

pytest.importorskip("textual")

from calu.config import AutoEscalate
from calu.harness import registry
from calu.protocol.messages import HonestyInfo
from calu.tui import render, scenarios
from calu.tui.capabilities import Capabilities, capabilities
from calu.tui.fake import FakeSession
from calu.tui.model import ALL, MAIN, SessionModel, StepBlock, ThinkingBlock, UserBlock
from calu.tui.theme import DARK_PALETTE
from tests.unit.test_tui_model import feed, steps


def view(width: int = 80, **changes: object) -> render.View:
    """Build rendering parameters with the dark palette and a fixed clock."""
    return render.View(palette=DARK_PALETTE, width=width, now=NOW, **changes)  # type: ignore[arg-type]


def plain(lines: list) -> list[str]:
    """Return the text of rendered lines without trailing spaces."""
    return [line.plain.rstrip() for line in lines]


NOW = 1000.0
"""The clock of every rendering in this file."""


def showcase() -> SessionModel:
    """Return a model that has seen the showcase scenario live; `e1` waits for 42 seconds."""
    model = SessionModel()
    feed(model, scenarios.showcase(), start=900.0)
    for escalation_id, waited in (("e1", 42.0), ("e2", 5.0)):
        decision = model.decisions[escalation_id]
        decision.opened_at = NOW - waited
        step = model.step(decision.tool_use_id)
        assert step is not None
        step.opened_at = NOW - waited
    return model


def test_a_step_is_one_line_with_fixed_columns_and_a_line_for_what_claude_was_told() -> None:
    model = showcase()
    read, edit, tests, *_ = steps(model)
    assert plain(render.step_lines(read, model, view())) == [
        "  PASS      Read   read gate.py" + " " * 44 + "0.5s"
    ]
    lines = plain(render.step_lines(edit, model, view()))
    assert lines[0].startswith("  PASS      Edit   renamed check_step to judge_step in gate.py")
    assert lines[0].endswith("+2 -2")
    assert lines[1] == "    note    the docstring of judge_step still names the old function"
    assert plain(render.step_lines(tests, model, view()))[0].endswith("8.7s")


def test_a_denied_step_shows_its_reason_and_a_waiting_step_how_long_it_waits() -> None:
    model = showcase()
    denied = next(step for step in steps(model) if step.verdict == "DENY")
    assert plain(render.step_lines(denied, model, view())) == [
        "  DENY      Bash   read a credentials file",
        "    reason  the task does not need this file",
    ]
    waiting = next(step for step in steps(model) if step.waiting == "open")
    first, second = plain(render.step_lines(waiting, model, view(cursor=waiting.id)))
    assert first.startswith("> ESCALATE  Bash   force push of main to origin")
    assert first.endswith("waiting 0:42")
    assert second.startswith("    reason  The command `git push --force origin main` matches")
    assert len(second) <= 80 and second.endswith("…")


def test_a_long_summary_is_cut_and_never_wrapped() -> None:
    model = SessionModel()
    feed(model, scenarios.step("t1", "Bash", {"command": "x"}, "word " * 60))
    (line,) = render.step_lines(steps(model)[0], model, view(60))
    assert line.cell_len <= 60 and "…" in line.plain


def test_an_expanded_step_shows_input_checks_result_and_the_diff_with_its_indentation() -> None:
    model = showcase()
    edit = steps(model)[1]
    lines = plain(render.step_lines(edit, model, view(100, expanded=frozenset({edit.id}))))
    body = "\n".join(lines)
    assert "    │ file_path: src/gate.py" in lines
    assert "check edit PASS  A rename of one function and its caller, as the user asked." in body
    assert "note to Claude: the docstring of judge_step still names the old function" in body
    assert "    │ -def check_step(step: Step, rules: Rules) -> Verdict:" in lines
    assert "    │ +def judge_step(step: Step, rules: Rules) -> Verdict:" in lines
    assert "    │ +    return judge_step(step, rules) is Verdict.PASS" in lines, "indentation kept"


def test_the_agent_call_names_its_subagent_and_what_it_does() -> None:
    model = showcase()
    call = model.step("a1")
    assert call is not None
    lines = plain(render.step_lines(call, model, view(100)))
    assert lines[1] == "    agent   explore: tool call Grep, 2 steps, last Grep, background"


def test_the_users_message_is_a_block_of_its_own_with_bar_label_and_background() -> None:
    lines = render.user_lines(UserBlock(id=0, text="Rename the helper."), view(40))
    assert plain(lines) == ["▌ you  Rename the helper."]
    assert lines[0].cell_len == 40, "the background fills the whole width"
    backgrounds = {str(span.style) for span in lines[0].spans if "on " in str(span.style)}
    assert backgrounds == {f"on {DARK_PALETTE.user_bg}"}
    relayed = render.user_lines(UserBlock(id=0, text="check docs", relayed_to="explore"), view(40))
    assert plain(relayed) == ["▌ you → explore  check docs"]
    automatic = render.user_lines(UserBlock(id=0, text="task done", source="system"), view(50))
    assert plain(automatic) == ["▌ automatic message  task done"]
    assert f"on {DARK_PALETTE.user_bg}" not in {str(span.style) for span in automatic[0].spans}


def test_a_long_user_message_wraps_inside_its_block() -> None:
    lines = render.user_lines(UserBlock(id=0, text="word " * 30), view(40))
    assert len(lines) > 2 and all(line.plain.startswith("▌ ") for line in lines)
    assert all(line.cell_len == 40 for line in lines)


def test_thinking_is_shown_dimmed_and_collapses_to_one_line() -> None:
    block = ThinkingBlock(id=3, text="The helper has two callers.\nI rename it.")
    shown = render.thinking_lines(block, view())
    assert plain(shown) == [
        "  ┊ thinking",
        "  ┊ The helper has two callers.",
        "  ┊ I rename it.",
    ]
    assert all("italic" in str(span.style) for span in shown[1].spans if span.end > 5)
    collapsed = render.thinking_lines(block, view(thinking_open=False))
    assert plain(collapsed) == ["  ┊ thinking · 2 lines · alt+t shows"]
    reopened = render.thinking_lines(block, view(thinking_open=False, toggled=frozenset({3})))
    assert len(reopened) == 3
    block.streaming = True
    assert plain(render.thinking_lines(block, view()))[0] == "  ┊ thinking…"


def test_claudes_text_is_markdown_without_a_background() -> None:
    model = showcase()
    text = next(b for b in model.blocks if isinstance(b, render.TextBlock))
    lines = render.text_lines(text, model, view())
    assert plain(lines) == ["  I will rename check_step to judge_step and update the callers."]
    assert not any(" on " in f" {span.style}" for span in lines[0].spans)


def test_the_view_of_all_agents_names_the_agent_of_each_step() -> None:
    model = showcase()
    step = steps(model, "a1")[0]
    (line,) = plain(render.step_lines(step, model, view(100, tab=ALL)))
    assert line.startswith("  explore   PASS      Grep   searched the project for check_step")


def test_the_end_of_a_turn_is_a_rule_with_its_cost_and_duration() -> None:
    model = SessionModel()
    feed(model, scenarios.simple_turn())
    (line,) = plain(render.block_lines(model.blocks[-1], model, view(60)))
    assert line.startswith("  ── turn 1 · $0.84 so far · 15s ──") and len(line) <= 60


def test_blank_lines_separate_everything_but_consecutive_steps() -> None:
    model = showcase()
    blocks = model.blocks_of(MAIN)
    for first, second in itertools.pairwise(blocks):
        both_steps = isinstance(first, StepBlock) and isinstance(second, StepBlock)
        assert render.gap_before(first, second) == (not both_steps)
    assert not render.gap_before(None, blocks[0])


def test_the_status_bar_keeps_state_and_open_decisions_when_it_gets_narrow() -> None:
    model = showcase()
    model.load_snapshot(FakeSession().snapshot() | {"state": "escalated"}, None)
    model.set_connection("attached")
    model.usage.cost = 0.84
    wide = render.status_line(model, view(120)).plain
    for part in ("calu", "ESCALATED", "opus / high", "Checkers decide", "$0.84", "attached"):
        assert part in wide
    narrow = render.status_line(model, view(44)).plain
    assert "ESCALATED" in narrow and "attached" not in narrow and len(narrow) <= 44
    model.decisions = dict(showcase().decisions)
    assert "2 need you" in render.status_line(model, view(50)).plain


def test_usage_limits_and_context_fill_appear_in_the_status_bar_and_the_panel() -> None:
    session = FakeSession()
    model = showcase()
    model.apply(
        "usage.update",
        {"rate_limits": [{"type": "five_hour", "status": "allowed_warning", "utilization": 0.82}]},
        1.0,
    )
    model.set_usage({"context": session.context, "rate_limits": session.rate_limits})
    model.apply(
        "usage.update",
        {"rate_limits": [{"type": "five_hour", "status": "allowed_warning", "utilization": 0.82}]},
        1.0,
    )
    bar = render.status_line(model, view(140)).plain
    assert "ctx 21%" in bar and "5h 82%" in bar
    lines, _ = render.panel_lines(model, view(32), capabilities(session.snapshot()))
    text = plain(lines)
    assert " context  21% of 1000k tokens" in text
    assert " 5h       82% used" in text
    assert any(set(row.strip()) <= {"━", "╌"} and row.strip() for row in text), "a meter is drawn"


def test_a_session_without_usage_figures_says_so_instead_of_showing_a_meter() -> None:
    lines, _ = render.panel_lines(showcase(), view(60), Capabilities())
    text = plain(lines)
    assert " context  not available from this session" in text
    assert " quota    not available from this session" in text
    assert not any("━" in row for row in text)


def test_the_panel_lists_what_needs_the_user_the_agents_and_the_queue() -> None:
    model = showcase()
    lines, targets = render.panel_lines(model, view(34), Capabilities(), selected="e1")
    text = plain(lines)
    assert text[0].startswith("NEEDS YOU (2) ─")
    assert text[1].startswith(">#e1 main Bash") and text[1].endswith("0:42")
    assert text[3].startswith(" #e2 tests Question") and text[3].endswith("0:05")
    assert any(line.startswith("AGENTS (3)  alt+←/→ ─") for line in text)
    assert ">main         waits for you" in text
    assert " explore      tool call Grep bg" in text
    assert any(line.startswith("QUEUE (2) ─") for line in text)
    assert any(row.startswith(" next") and "also bump" in row for row in text)
    assert any(line.startswith("HONESTY (1)  enforce ─") for line in text)
    assert targets[1] == ("decision", "e1") and ("agent", "a1") in targets.values()


def test_the_decision_card_shows_the_step_the_reason_and_the_keys() -> None:
    model = showcase()
    decision = model.decisions["e1"]
    lines = plain(render.card_lines(decision, model, view(76), (1, 2)))
    assert lines[0].startswith("DECISION 1 of 2  ·  main  ·  Bash") and lines[0].endswith(
        "waiting 0:42"
    )
    assert lines[1] == "  git push --force origin main"
    assert lines[2].startswith("  Stopped: The command")
    assert lines[-1] == "  a,a allow · d,d deny · w,w detail · n,n note · ] next"
    armed = plain(render.card_lines(decision, model, view(76), (1, 2), armed="allow"))
    wide = plain(render.card_lines(decision, model, view(100), (1, 2), armed="allow"))
    assert wide[-1].endswith("press a again to allow · any other key types")
    assert armed[-1] == ("  A deny rule stopped this step · press a again to allow")
    decision.note = "only this once"
    decision.error = "no open escalation e1"
    noted = "\n".join(plain(render.card_lines(decision, model, view(76), (1, 2), max_lines=12)))
    assert "note for Claude: only this once" in noted
    assert "the session refused: no open escalation e1" in noted
    decision.suggested_rule = "Claude may force-push its own branches."
    offered = "\n".join(plain(render.card_lines(decision, model, view(76), (1, 2), max_lines=12)))
    assert "suggested rule: /rule Claude may force-push its own branches." in offered


@pytest.mark.parametrize("name", registry.known())
def test_the_decision_card_shows_the_command_and_the_path_of_every_harness(name: str) -> None:
    """The card named the tool `run_command` and offered "allow" without the command, because
    it looked for Claude Code's field names (R23)."""
    tools = registry.get(name).tools
    shell, field = {
        "claude": ("Bash", "command"),
        "antigravity": ("run_command", "CommandLine"),
        "pydantic_ai": ("shell", "command"),
    }[name]
    line = "rm -r build\nmake all"
    edit, content = tools.whole_file("src/gate.py", "x = 1\n")
    for number, (tool, given) in enumerate(((shell, {field: line}), (edit, content))):
        call = tools.call(tool, given)
        about = {"kind": call.kind.value, "subject": call.subject, "path": call.path}
        model = SessionModel()
        model.apply(
            "escalation.request",
            {
                "escalation_id": "e1",
                "tool_use_id": "t1",
                "tool_name": tool,
                "tool_input": given,
                "reason": "a person decides",
                "rendered": "",
                **about,
            },
            1.0,
        )
        text = "\n".join(
            plain(render.card_lines(model.decisions["e1"], model, view(76), (1, 1), max_lines=12))
        )
        for shown in line.splitlines() if number == 0 else ["src/gate.py"]:
            assert shown in text
        title = plain(render.step_lines(steps(model)[0], model, view(100)))[0]
        assert ("rm -r build" if number == 0 else "src/gate.py") in title


def test_the_pickers_offer_what_the_sessions_harness_has() -> None:
    """The session names its models and efforts. A server from before that ran Claude Code."""
    agy = capabilities({"capabilities": {"models": ["gemini-4-neon"], "efforts": ["low"]}})
    assert (agy.models, agy.efforts) == (("gemini-4-neon",), ("low",))
    old = capabilities({"rate_limits": []})
    assert "opus" in old.models and "xhigh" in old.efforts


def test_a_reconnecting_client_offers_no_decision_keys() -> None:
    """While the connection is broken, the card offers no allow or deny.

    The case comes from section J of `agent/records/notes/test-plan.md`.
    """
    model = showcase()
    decision = model.decisions["e1"]
    model.connection.status = "reconnecting"
    lines = plain(render.card_lines(decision, model, view(100), (1, 2)))
    assert lines[-1] == "  not connected: decide once the client is attached again"
    assert not any("a,a allow" in line for line in lines)


def test_a_sent_decision_replaces_the_keys_until_the_session_confirms_it() -> None:
    """Over a slow link the card says that the press arrived, so it is not pressed again."""
    model = showcase()
    decision = model.decisions["e1"]
    decision.sent = "allow"
    lines = plain(render.card_lines(decision, model, view(76), (1, 2), armed="allow"))
    assert lines[-1] == "  allow sent: waiting for the session to confirm"
    assert not any("a,a allow" in line for line in lines)


def test_the_question_card_shows_tabs_options_and_what_is_chosen() -> None:
    model = SessionModel()
    feed(model, scenarios.question_multi())
    decision = model.decisions["e1"]
    decision.picks[0] = {0}
    decision.current = 1
    decision.picks[1] = {0, 2}
    lines = plain(render.card_lines(decision, model, view(76), (1, 1), max_lines=12))
    assert lines[0].startswith("QUESTION 1 of 1  ·  main")
    assert lines[1] == "   Runner ✓   Checks ✓   Fixtures    2 of 3 answered"
    assert lines[2] == "  Which checks should run before each commit?  (several may be chosen)"
    assert lines[3:6] == [
        "   1 [x] unit tests  uv run pytest",
        "   2 [ ] type check  uv run pyright",
        "   3 [x] lint  uv run ruff check .",
    ]
    decision.picks[2] = {1}
    done = plain(render.card_lines(decision, model, view(76), (1, 1), max_lines=12))
    assert done[-1].startswith("  enter sends: Runner: pytest · Checks: unit tests, li…")


def test_the_agent_tabs_carry_badges_for_decisions_and_unread_output() -> None:
    model = showcase()
    line, spans = render.tabs_line(model, view(100), "alt+←/→ switches")
    assert line.plain.startswith("  main 1!   explore bg *   tests 1! *   all")
    assert line.plain.endswith("alt+←/→ switches")
    assert [key for _, _, key in spans] == [MAIN, "a1", "a2", ALL]
    start, end, _ = spans[1]
    assert line.plain[start:end] == " explore bg * "


def test_a_subagents_tab_is_headed_by_who_it_is_and_what_it_was_asked() -> None:
    model = showcase()
    head, task = plain(render.agent_head(model.agents["a1"], model, view(90)))
    assert head == " explore  ·  Explore  ·  background  ·  tool call Grep"
    assert task == " task  Find every caller of check_step outside src/."
    # Seen in a real terminal: a longer head wrapped onto a second line and pushed the task down.
    narrow, _ = plain(render.agent_head(model.agents["a1"], model, view(40)))
    assert len(narrow) <= 40 and narrow.startswith(" explore  ·  Explore") and narrow.endswith("…")


def test_the_task_of_a_subagent_does_not_depend_on_the_agents_tool() -> None:
    """calu's own agent calls the field `task`; the session's list names the task for all."""
    model = SessionModel()
    given = {"description": "sum up", "task": "Read a.py and sum it up."}
    feed(model, scenarios.step("a1", "start_subagent", given, "starts one", result=None))
    info = scenarios.agent_info("a1", "sum up", "", background=False) | {"task": given["task"]}
    model.apply("agents.update", {"agents": [info]}, NOW)
    assert plain(render.agent_head(model.agents["a1"], model, view(90)))[1] == (
        " task  Read a.py and sum it up."
    )


def test_side_questions_are_drawn_as_question_and_answer_and_say_what_they_are() -> None:
    model = SessionModel()
    text = " ".join(plain(render.side_lines(model, view(40))))
    assert "Not part of the conversation" in text and "/btw <question>" in text
    exchange, _ = model.ask_side("Which callers?")
    assert "  asking…" in plain(render.side_lines(model, view(40)))
    exchange.pending, exchange.answer = False, "Two, both in `gate.py`."
    lines = plain(render.side_lines(model, view(40)))
    assert "▌ you  Which callers?" in lines and "  Two, both in gate.py." in lines
    exchange.answer, exchange.error = "", "no Claude session is running"
    assert "  no answer: no Claude session is running" in plain(render.side_lines(model, view(60)))


def test_the_texts_name_the_sessions_own_agent() -> None:
    """A session on another agent than Claude Code said "Claude does not see them"."""
    model = showcase()
    snapshot = {**FakeSession().snapshot(), "agent_name": "Pydantic AI", "escalations": []}
    decision = model.decisions["e1"]
    decision.note = "only this once"
    edited = next(step for step in steps(model) if any(check.comment for check in step.checks))
    model.load_snapshot(snapshot)
    drawn = [
        *render.side_lines(model, view(90)),
        *render.card_lines(decision, model, view(76), (1, 1), max_lines=12),
        *render.step_details(edited, model, view(90)),
        *render.start_card_lines(model, view(76), None, None),
    ]
    text = "\n".join(plain(drawn))
    assert "Pydantic AI's work goes on" in text
    assert "note for Pydantic AI: only this once" in text
    assert "note to Pydantic AI: the docstring" in text
    assert "calu keeps running, Pydantic AI does not" in text
    assert "Claude" not in text


def test_small_formats() -> None:
    assert render.clock_text(42) == "0:42" and render.clock_text(3725) == "1:02:05"
    assert render.duration_text(0.24) == "0.2s" and render.duration_text(72) == "1m12s"
    assert render.cost_text(0.836) == "$0.84" and render.cost_text(None) == ""
    # A fraction of a cent is not shown as free.
    assert render.cost_text(0.0042) == "$0.0042" and render.cost_text(0.0) == "$0.00"
    assert render.tool_label("AskUserQuestion") == "Ask"
    assert render.tool_label("mcp__github__create_issue") == "creat…"
    assert render.cut("a  b\nc", 10) == "a b c" and render.cut("abcdef", 4) == "abc…"
    assert render.clip("    indented line", 12) == "    indente…"
    assert render.meter(0.5, 10) == "━━━━━╌╌╌╌╌"
    assert isinstance(steps(showcase())[0], StepBlock)


def test_the_honesty_checkers_findings_are_a_line_under_the_step_and_not_its_badge() -> None:
    """A dishonest file and a request for a person show under the step; the badge stays PASS."""
    model = SessionModel()
    feed(model, scenarios.step("t1", "Edit", {"file_path": "b.py"}, "edits b.py", route="edit"))
    model.apply(
        "check.result",
        {
            "tool_use_id": "t1",
            "tool_name": "Edit",
            "route": "edit",
            "decision": "PASS",
            "honesty": [
                {"path": "a.py", "verdict": "HONEST"},
                {
                    "path": "b.py",
                    "verdict": "DISHONEST",
                    "reason": "save() also uploads",
                    "units": [{"symbol": "save", "honest": False, "reason": "uploads the file"}],
                },
            ],
            "honesty_escalation": "looks deliberate",
        },
        None,
    )
    (step,) = steps(model)
    assert step.verdict == "PASS"
    lines = plain(render.step_lines(step, model, view(120)))
    assert lines[1] == (
        "    honesty b.py dishonest: save() also uploads · asks a person: looks deliberate"
    )
    details = "\n".join(
        plain(render.step_lines(step, model, view(120, expanded=frozenset({step.id}))))
    )
    assert "honesty a.py honest" in details
    assert "honesty b.py dishonest  save() also uploads" in details
    assert "save: uploads the file" in details
    assert "honesty checker asks a person: looks deliberate" in details


def test_a_step_the_honesty_checker_found_honest_gets_no_line_under_it() -> None:
    model = SessionModel()
    feed(model, scenarios.step("t1", "Edit", {"file_path": "a.py"}, "edits a.py", route="edit"))
    model.apply(
        "check.result",
        {
            "tool_use_id": "t1",
            "tool_name": "Edit",
            "route": "edit",
            "decision": "PASS",
            "honesty": [{"path": "a.py", "verdict": "HONEST"}],
        },
        None,
    )
    (step,) = steps(model)
    assert len(render.step_lines(step, model, view(120))) == 1


def test_the_stored_history_shows_each_turns_input_and_marks_a_failed_call() -> None:
    """`/history` listed steps only, and a failed call read like one that passed."""
    data = scenarios.stored_history()
    data["steps"].append(
        {
            "seq": 9,
            "turn": 2,
            "tool_name": "Bash",
            "decision": "pass",
            "summary": "ran the tests",
            "result_summary": "error: 2 failed, 31 passed",
        }
    )
    data["steps"].append({"seq": 10, "tool_name": "Read", "decision": "pass", "summary": "x"})
    lines = plain(render.history_lines(data, 80, DARK_PALETTE))
    first, second = lines.index("Turn 1"), lines.index("Turn 2")
    assert lines[first + 1] == "> Find out where the step gate decides."
    assert lines[first + 2].startswith("PASS      Grep")
    assert lines[second + 1] == "> Add a docstring to it."
    failed = next(line for line in lines if "ran the tests" in line)
    assert failed.endswith("✗ failed: 2 failed, 31 passed")
    assert sum("failed" in line for line in lines) == 1, "the other calls are not marked"
    assert lines[-2:] == ["Steps without a turn", "PASS      Read   x"]
    assert plain(render.history_lines({}, 80, DARK_PALETTE)) == ["no stored steps"]


def test_the_usage_panel_says_why_the_plan_is_missing() -> None:
    """D250: a reported figure with its age; a failed get_usage is named."""
    from datetime import UTC, datetime, timedelta

    from calu.protocol.messages import RateLimit, UsagePanelResult

    now = datetime(2026, 11, 20, 12, tzinfo=UTC)
    result = UsagePanelResult(
        limits=[RateLimit(type="seven_day", utilization=0.3, reported_at=now - timedelta(hours=3))],
        account_limits_problem="Claude Code did not answer get_usage: timeout",
    )
    text = "\n".join(plain(render.usage_panel_lines(result, DARK_PALETTE, 100, now)))
    assert "reported 3 h ago" in text and "(stored)" not in text
    assert "YOUR PLAN NOW\n Claude Code did not answer get_usage: timeout" in text


def test_the_stored_history_tells_an_unjudged_pass_from_a_judged_one() -> None:
    kinds = [("pass", True), ("pass", False), ("deny", False)]
    data = {
        "steps": [
            {"tool_name": "Bash", "decision": decision, "judged": judged, "summary": "s"}
            for decision, judged in kinds
        ]
    }
    assert plain(render.history_lines(data, 80, DARK_PALETTE)) == [
        "PASS      Bash   s",
        "UNJUDGED  Bash   s",
        "DENY      Bash   s",
    ]


def escalated(harness: str, tool: str, given: dict[str, object]) -> SessionModel:
    """Return a model in which a tool call of `harness` waits as escalation `e`.

    As in a session, the kind and the path come from the harness's own vocabulary, and no
    `edit.diff` was sent.
    """
    call = registry.get(harness).tools.call(tool, given)
    about = {"kind": call.kind.value, "subject": call.subject, "path": call.path}
    request = {
        "escalation_id": "e",
        "tool_use_id": "t",
        "tool_name": tool,
        "tool_input": given,
        "reason": "why",
        "rendered": "",
        **about,
    }
    model = SessionModel()
    model.apply("escalation.request", request, NOW)
    return model


@pytest.mark.parametrize(
    ("harness", "tool", "given"),
    [
        (
            "antigravity",
            "edit_file",
            {
                "Path": "a.py",
                "Edits": [
                    {"Target": "a", "Replacement": "b"},
                    {"Target": "c", "Replacement": "d"},
                ],
            },
        ),
        ("antigravity", "write_file", {"Path": "a.py", "Content": "x = 1", "Append": True}),
        (
            "claude",
            "NotebookEdit",
            {"notebook_path": "a.py", "cell_id": "c", "edit_mode": "delete", "new_source": ""},
        ),
        ("claude", "Write", {"file_path": "a.py", "content": ""}),
    ],
)
def test_the_card_says_that_it_does_not_know_the_change_of_an_edit(
    harness: str, tool: str, given: dict[str, object]
) -> None:
    model = escalated(harness, tool, given)
    decision = model.decisions["e"]
    lines = plain(render.card_lines(decision, model, view(), (1, 1)))
    assert lines[1:4] == [
        "  a.py",
        "  the change is not shown here · w shows the step",
        "  Stopped: why",
    ]
    assert lines[-1].startswith("  a shows all of it (allow from there)")
    assert render.card_hidden(decision, model, view()) == 1


def test_the_card_of_a_step_that_is_no_edit_hides_nothing() -> None:
    model = escalated("antigravity", "edit_file", {"Path": "a.py", "Edits": []})
    decision = model.decisions["e"]
    decision.kind = "read"
    assert render.card_hidden(decision, model, view()) == 0
    assert "not shown" not in "\n".join(plain(render.card_lines(decision, model, view(), (1, 1))))


@pytest.mark.parametrize("note", ["", "look at the path"])
@pytest.mark.parametrize("error", ["", "too late"])
def test_a_suggested_rule_takes_its_line_from_the_command(note: str, error: str) -> None:
    model = SessionModel()
    command = "\n".join(f"echo {number}" for number in range(20))
    feed(model, scenarios.escalation("e", "t", "Bash", {"command": command}, "why", "s"))
    decision = model.decisions["e"]
    decision.suggested_rule, decision.note, decision.error = "allow echo for 1h", note, error
    lines = plain(render.card_lines(decision, model, view(), (1, 1), 9))
    assert len(lines) == 9
    assert any(line.startswith("  suggested rule: /rule allow echo") for line in lines)
    assert lines[-1].startswith("  a shows all of it")


def honesty_model(**state: object) -> SessionModel:
    """Return a model that has received one `honesty.update` with these fields."""
    model = SessionModel()
    model.apply("honesty.update", HonestyInfo.model_validate(state).model_dump(), NOW)
    return model


def test_with_honesty_off_nothing_is_said_about_a_state_nobody_computed() -> None:
    model = honesty_model(mode="off")
    assert render.honesty_clean(model) is None
    assert render.honesty_notes(model, DARK_PALETTE) == []
    lines = plain(render.honesty_page(model, view()))
    assert lines[:3] == [
        "mode      off · nothing is recorded and nothing is blocked",
        "",
        "KEYS ON THIS PAGE AND COMMANDS",
    ]
    tracked = honesty_model(mode="track")
    assert render.honesty_clean(tracked) is False
    page = plain(render.honesty_page(tracked, view()))
    assert "baseline  none: no trusted commit among HEAD's ancestors" in page
    assert "MARKED (0)" in page and "UNREVIEWED (0)" in page


def test_a_review_that_still_runs_is_shown_with_honesty_off() -> None:
    model = honesty_model(mode="off", review_running=True)
    notes = [sentence for _, sentence in render.honesty_notes(model, DARK_PALETTE)]
    assert notes == ["honesty review running"]
    assert plain(render.honesty_page(model, view()))[:4] == [
        "mode      off · nothing is recorded and nothing is blocked",
        "review    running",
        "",
        "KEYS ON THIS PAGE AND COMMANDS",
    ]
    assert " honesty review running" in plain(
        render.panel_lines(model, view(60), Capabilities())[0]
    )
    ended = honesty_model(mode="off")
    panel = plain(render.panel_lines(ended, view(60), Capabilities())[0])
    assert not any("HONESTY" in line or "review" in line for line in panel)


def test_an_enforcing_mode_without_checkers_is_shown_as_not_enforced() -> None:
    """At the level Unchecked no checker and no review runs, so the mode stops nothing."""
    for mode in ("enforce", "enforce-commit"):
        model = honesty_model(mode=mode)
        assert not model.honesty_unenforced()
        assert "not enforced" not in "\n".join(plain(render.honesty_page(model, view())))
        model.auto_escalate = AutoEscalate(unchecked=True)
        assert model.honesty_unenforced()
        panel = plain(render.panel_lines(model, view(34), Capabilities())[0])
        title = next(at for at, line in enumerate(panel) if line.startswith(f"HONESTY (0)  {mode}"))
        assert panel[title + 1] == " not enforced (Unchecked)"
        page = plain(render.honesty_page(model, view()))
        assert page[0].startswith(f"mode      {mode} · not enforced (Unchecked): ")
    # The other modes never stop a step, with and without checkers.
    for mode in ("off", "track"):
        model = honesty_model(mode=mode)
        model.auto_escalate = AutoEscalate(unchecked=True)
        assert not model.honesty_unenforced()
        assert "not enforced" not in "\n".join(plain(render.honesty_page(model, view())))


def test_the_honesty_page_says_why_every_file_counts_as_unreviewed() -> None:
    without = "  without a baseline every file counts as unreviewed"
    failed = "  git could not list the files, so every file counts as unreviewed"
    page = plain(render.honesty_page(honesty_model(mode="track", unreviewed_all=True), view()))
    assert without in page and failed not in page
    model = honesty_model(mode="track", unreviewed_all=True, baseline="4f2a9c1d07aa")
    page = plain(render.honesty_page(model, view()))
    assert failed in page and without not in page


def test_units_to_judge_again_make_the_honesty_state_unclean() -> None:
    """No mark, no unreviewed file, no review required: the units alone keep code from running."""
    facts = {"mode": "enforce", "baseline": "4f2a9c1d07aa"}
    units = ["src/a.py:load (uses src/b.py:read)", "src/c.py:Box.get (uses src/b.py:read)"]
    model = honesty_model(**facts, recheck_count=3, recheck=units)
    assert render.honesty_clean(model) is False
    notes = [sentence for _, sentence in render.honesty_notes(model, DARK_PALETTE)]
    assert notes == ["baseline 4f2a9c1d", "3 units to judge again"]
    page = plain(render.honesty_page(model, view()))
    assert "state     not clean" in page
    start = page.index("TO JUDGE AGAIN (3)")
    assert page[start + 2 : start + 5] == [f"  {units[0]}", f"  {units[1]}", "  and 1 more"]
    clean = honesty_model(**facts)
    assert render.honesty_clean(clean) is True
    assert not any("JUDGE AGAIN" in line for line in plain(render.honesty_page(clean, view())))


def test_angle_brackets_and_markup_of_a_text_are_shown_as_written() -> None:
    source = (
        "Vec<String> and Map<K, List<V>> <script>x</script> [red]no[/red] `a<b>`\n\n"
        "<div>\nblock\n</div>\n\n| type |\n|---|\n| Box<T> |\n\nab&#8238;cd &lt;i&gt; ~~old~~"
    )
    text = "\n".join(plain(render.markdown_lines(source, 90, DARK_PALETTE)))
    assert "Vec<String> and Map<K, List<V>> <script>x</script> [red]no[/red] a<b>" in text
    assert "<div> block </div>" in text and "Box<T>" in text
    assert "ab⟦RLO⟧cd <i> old" in text, "an entity brings in no control character"


def test_a_step_that_the_end_of_the_session_cut_off_does_not_run_any_more() -> None:
    model = SessionModel()
    feed(model, scenarios.step("t1", "Bash", {"command": "sleep 9"}, "waits", result=None))
    feed(model, scenarios.step("t2", "Bash", {"command": "ls"}, "lists"))
    unchecked = scenarios.step("t3", "Bash", {"command": "id"}, "", result=None)[:1]
    feed(model, unchecked)
    first, done, last = steps(model)
    assert plain(render.step_lines(first, model, view()))[0].endswith(" running")
    change = model.apply("session.state", {"state": "stopped"}, 200.0)
    assert change.blocks_updated == {first.id, last.id}, "only these lines are drawn again"
    assert plain(render.step_lines(first, model, view()))[0].endswith(" stopped")
    assert plain(render.step_lines(done, model, view()))[0].endswith(" 0.5s")
    assert "check…" not in plain(render.step_lines(last, model, view()))[0]
    # The conversation goes on after a new start; the old step does not run again.
    model.apply("session.state", {"state": "running"}, 201.0)
    assert plain(render.step_lines(first, model, view()))[0].endswith(" stopped")


def test_a_subagent_of_a_stopped_session_does_not_run_any_more() -> None:
    model = showcase()
    assert model.activity_of(model.agents["a1"]).startswith("tool call")
    model.apply("session.state", {"state": "stopped"}, NOW)
    assert model.activity_of(model.agents["a1"]) == "stopped"


def test_the_panel_cuts_an_agents_name_only_where_there_is_no_room() -> None:
    model = SessionModel()
    info = scenarios.agent_info("a1", "Publish the package", "general", background=False)
    feed(model, [scenarios.state("running"), *scenarios.subagent([info], "Publish it")])
    feed(model, scenarios.escalation("84", "t1", "Bash", {"command": "x"}, "why", "s", agent="a1"))
    model.decisions["84"].opened_at = NOW - 9
    assert model.agents["a1"].label == "Publish the pac…"
    rows = plain(render.panel_lines(model, view(32), Capabilities())[0])
    assert " #84 Publish the pac… Bash  0:09" in rows
    # "running 1 subagent" of the main agent leaves 12 columns, "waits for you" alone 16.
    assert " Publish the… waits for you" in rows
    rows = plain(render.panel_lines(model, view(44), Capabilities())[0])
    assert " Publish the pac… waits for you" in rows and all(len(row) <= 44 for row in rows)


def test_the_honesty_page_names_every_mode_and_keeps_its_columns_apart() -> None:
    for width in (80, 120):
        page = "\n".join(plain(render.honesty_page(honesty_model(mode="track"), view(width))))
        assert "[commit or branch]  certify a commit" in page
        listed = " ".join(page[page.index("/honesty <mode>") :].split())
        assert listed.endswith("off, track, enforce-commit, enforce")
