"""The full-screen client driven by keys, against a scripted session (`calu.tui.fake`).

Textual's `App.run_test()` runs the real app without a terminal; `Pilot` presses keys. The
clock is controlled by the test and the app draws every change at once (`live=False`). Most
tests therefore do not depend on timing. Four depend on real time: the palette test
(`pilot.pause(0.5)` while the palette filters its entries), the test of the connection state
(`pilot.pause(0.2)` while the client reconnects), the test of the wrapped card buttons (it
polls for about 2 s at most until the layout has settled), and the test of a long session,
which fails when 50 steps take 5 s or more.
"""

import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from importlib import resources

import pytest
from rich.text import Text

pytest.importorskip("textual")

from textual import events
from textual.app import App, ComposeResult
from textual.pilot import Pilot

from calu.protocol.messages import CLOSE_FELL_BEHIND, CLOSE_TOKEN_REVOKED
from calu.tui import scenarios
from calu.tui.app import CaluApp, TuiOptions
from calu.tui.fake import FakeAdmin, FakeSession, fake_connector
from calu.tui.model import ALL, MAIN, Diff, StepBlock, TextBlock
from calu.tui.screens.checkers import CheckersScreen
from calu.tui.screens.confirm import ConfirmScreen
from calu.tui.screens.detail import DetailScreen
from calu.tui.screens.diff import DiffScreen
from calu.tui.screens.password import PasswordScreen
from calu.tui.screens.text import TextScreen
from calu.tui.widgets.chrome import AgentTabs, Buttons, KeyLine, Line, Lines, Picked

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    """Run the tests of this file on asyncio, the loop Textual uses."""
    return "asyncio"


class Clock:
    """A clock the test moves."""

    def __init__(self) -> None:
        """Start at 1000 seconds."""
        self.now = 1000.0

    def __call__(self) -> float:
        """Read the clock."""
        return self.now

    def advance(self, seconds: float) -> None:
        """Move the clock forward."""
        self.now += seconds


class Running:
    """A running app with its scripted session, for one test."""

    def __init__(
        self, app: CaluApp, pilot: Pilot[None], session: FakeSession, clock: Clock
    ) -> None:
        """Keep the parts together."""
        self.app, self.pilot, self.session, self.clock = app, pilot, session, clock

    async def press(self, *keys: str) -> None:
        """Press keys one after the other and let the app settle.

        Each key comes 0.6 s after the one before, as a person's keys do. The client ignores
        a deciding key for half a second after the card changed. It also ignores a second `a`
        or `d` that follows the first faster than a held key repeats.
        """
        for key in keys:
            self.clock.advance(0.6)
            await self.pilot.press(key)
            await self.pilot.pause()

    async def type(self, text: str) -> None:
        """Type a text: the first character as a key, the rest inserted if the composer took it.

        Pressing every character as a key costs most of a test's time, and after the first
        one the composer only inserts. Where the first key does something else (it arms a
        decision, or the focus is elsewhere), every character is pressed.
        """
        await self.press("space" if text[0] == " " else text[0])
        composer = self.app.composer
        if self.app.focused is composer and composer.text and not self.app.armed:
            composer.insert(text[1:])
        elif text[1:]:
            await self.pilot.press(*["space" if char == " " else char for char in text[1:]])
        await self.pilot.pause()

    async def play(self, items: list[scenarios.Item]) -> None:
        """Send events live and let the app draw them."""
        await scenarios.play(self.session, items, self.clock.advance)
        await self.pilot.pause()

    def line(self, widget_id: str) -> str:
        """Return the text a one-line or multi-line widget shows."""
        widget = self.app.query_one(f"#{widget_id}")
        assert isinstance(widget, Line | Lines | AgentTabs | KeyLine)
        return widget.text

    @property
    def transcript(self) -> list[str]:
        """The visible lines of the transcript."""
        return self.app.transcript.visible_text()

    @property
    def composer(self) -> str:
        """The text in the composer."""
        return self.app.composer.text


@asynccontextmanager
async def running(
    scenario: str = "",
    size: tuple[int, int] = (120, 36),
    live_events: bool = True,
    session: FakeSession | None = None,
    options: TuiOptions | None = None,
    admin: FakeAdmin | None = None,
) -> AsyncGenerator[Running]:
    """Run the app on a scenario.

    Args:
        scenario: A key of `scenarios.SCENARIOS`; "" starts with an idle, empty session.
        size: The terminal size.
        live_events: True plays the scenario after attaching (with times); False preloads it
            as history, which the app gets replayed.
        session: A prepared session to attach to instead of a new one.
        options: How the client starts; without them the bell is off.
        admin: What stands for the access with the `user` login; one without a password if None.
    """
    clock = Clock()
    session = session or FakeSession()
    items = scenarios.SCENARIOS[scenario]() if scenario else []
    if not live_events:
        scenarios.preload(session, items)
    app = CaluApp(
        fake_connector(session),
        options or TuiOptions(bell=False),
        clock=clock,
        live=False,
        admin=admin or FakeAdmin(session),
    )
    app.which = lambda name: None  # no test starts a program of this machine
    app.environ = {}
    app.describe_commit = lambda workspace, rev: ""
    async with app.run_test(size=size, notifications=False) as pilot:
        await pilot.pause()
        run = Running(app, pilot, session, clock)
        if live_events:
            await run.play(items)
        yield run


async def test_the_screen_shows_state_transcript_and_what_waits() -> None:
    async with running("escalation") as run:
        status = run.line("status")
        assert "ESCALATED" in status and "1 needs you" in status and "opus / high" in status
        assert "attached" in status
        text = run.transcript
        assert text[0].startswith("▌ you  Rename the helper in gate.py and run the unit tests.")
        assert (
            "  ┊ thinking" in text
            and "  ┊ I rename it, update both, then run the unit tests." in text
        )
        assert any(row.startswith("  ESCALATE  Bash   force push of main") for row in text)
        card = run.line("card")
        assert card.startswith("DECISION 1 of 1") and "git push --force origin main" in card
        assert run.app.focused is run.app.composer
        assert "a,a allow" in run.line("footer")
        panel = run.line("panel-lines")
        assert "NEEDS YOU (1)" in panel and "QUEUE (2)" in panel


async def test_the_users_messages_have_their_own_background() -> None:
    async with running("simple_turn") as run:
        transcript = run.app.transcript
        strip = transcript.render_line(0)
        assert strip.text.startswith("▌ you")
        user_background = {
            segment.style.bgcolor.name
            for segment in strip
            if segment.style and segment.style.bgcolor
        }
        answer_row = next(i for i, row in enumerate(run.transcript) if "I will rename" in row)
        answer_background = {
            segment.style.bgcolor.name
            for segment in transcript.render_line(answer_row)
            if segment.style and segment.style.bgcolor
        }
        tint = run.app.palette.user_bg.lower()
        assert user_background == {tint}
        assert tint not in answer_background


async def test_enter_sends_to_the_next_turn_and_tab_changes_the_send_mode() -> None:
    async with running("escalation") as run:
        assert "to main · next turn" in run.line("composer-head")
        await run.type("also update the changelog")
        await run.press("enter")
        assert run.composer == ""
        assert run.session.sent("chat.send")[-1] == {
            "text": "also update the changelog",
            "delivery": "queued",
            "to": "main",
        }
        await run.press("tab")
        assert "into the running turn" in run.line("composer-head")
        await run.type("stop after the tests")
        await run.press("enter")
        assert run.session.sent("chat.send")[-1]["delivery"] == "inject"
        await run.type("once the other way")
        await run.press("ctrl+g")
        assert run.session.sent("chat.send")[-1] == {
            "text": "once the other way",
            "delivery": "queued",
            "to": "main",
        }
        assert "QUEUE (5)" in run.line("panel-lines")


async def test_a_refused_message_stays_in_the_composer_with_the_reason() -> None:
    async with running("simple_turn") as run:
        run.session.fail["chat.send"] = "no Claude session is running"
        await run.type("hello")
        await run.press("enter")
        assert run.composer == "hello"
        assert run.line("composer-head") == "no Claude session is running"


async def test_ctrl_j_starts_a_new_line_and_up_walks_the_history() -> None:
    async with running("simple_turn") as run:
        await run.type("first")
        await run.press("ctrl+j")
        await run.type("second")
        assert run.composer == "first\nsecond"
        await run.press("enter")
        assert run.session.sent("chat.send")[-1]["text"] == "first\nsecond"
        await run.type("next one")
        await run.press("enter", "up")
        assert run.composer == "next one"
        await run.press("up")
        assert run.composer == "first\nsecond"


async def test_a_pressed_twice_allows_and_a_single_a_is_only_the_start_of_a_text() -> None:
    async with running("escalation") as run:
        await run.press("a")
        assert run.session.sent("escalation.decide") == []
        assert "press a again to allow" in run.line("card")
        await run.type("ll good")
        assert run.composer == "all good", "the first letter is typed with the rest"
        assert run.session.sent("escalation.decide") == []
        assert "a,a allow" in run.line("card")
        await run.press("ctrl+u", "a", "a")
        assert run.session.sent("escalation.decide") == [
            {"escalation_id": "e1", "decision": "allow", "note": None}
        ]
        assert run.line("card") == "" and "ESCALATED" not in run.line("status")
        assert any(row.startswith("  ALLOWED   Bash") for row in run.transcript)


async def test_d_pressed_twice_denies_and_escape_takes_the_first_press_back() -> None:
    async with running("escalation") as run:
        await run.press("d", "escape")
        assert run.app.armed == "" and run.session.sent("escalation.decide") == []
        await run.press("d", "d")
        assert run.session.sent("escalation.decide")[0]["decision"] == "deny"


async def test_a_note_goes_to_claude_with_the_decision() -> None:
    async with running("escalation") as run:
        await run.press("n")
        assert "n again or enter: write a note" in run.line("card")
        await run.press("n")
        assert "note for Claude with the decision" in run.line("composer-head")
        await run.type("push to a branch instead")
        await run.press("enter")
        assert "note for Claude: push to a branch instead" in run.line("card")
        assert run.session.sent("chat.send") == [], "a note is no chat message"
        await run.press("d", "d")
        assert run.session.sent("escalation.decide") == [
            {"escalation_id": "e1", "decision": "deny", "note": "push to a branch instead"}
        ]


async def test_the_chord_keys_decide_while_a_text_is_in_the_composer() -> None:
    async with running("escalation") as run:
        await run.type("a draft")
        await run.press("a")
        assert run.composer == "a drafta" and run.session.sent("escalation.decide") == []
        assert "alt+a allow" in run.line("footer")
        await run.press("alt+a")
        assert run.session.sent("escalation.decide") == [], "a deny rule stopped it: once more"
        assert "A deny rule stopped this step · press a again to allow" in run.line("card")
        await run.press("alt+a")
        head = run.line("composer-head")
        assert "send the text in the input as a note with the allow?" in head
        assert "enter or esc: decide nothing" in head
        await run.press("x")
        assert run.session.sent("escalation.decide") == [], "only y or n answer the question"
        await run.press("enter")
        assert run.session.sent("escalation.decide") == [], "enter decides nothing"
        assert run.app.ask is None and run.composer == "a drafta"
        await run.press("alt+a", "alt+a", "n")
        assert run.session.sent("escalation.decide") == [
            {"escalation_id": "e1", "decision": "allow", "note": None}
        ]
        assert run.composer == "a drafta", "the draft is kept"


async def test_a_text_in_the_composer_can_go_along_as_the_note() -> None:
    async with running("escalation") as run:
        await run.type("please not on main")
        await run.press("alt+d", "y")
        assert run.session.sent("escalation.decide") == [
            {"escalation_id": "e1", "decision": "deny", "note": "please not on main"}
        ]
        assert run.composer == ""


async def test_a_refusal_of_the_session_is_shown_on_the_card() -> None:
    async with running("escalation") as run:
        run.session.fail["escalation.decide"] = "the database is not reachable"
        await run.press("d", "d")
        assert "the session refused: the database is not reachable" in run.line("card")
        assert list(run.app.model.decisions) == ["e1"]


async def test_a_decision_made_by_another_client_closes_the_card() -> None:
    async with running("escalation") as run:
        await run.session.emit("escalation.resolved", {"escalation_id": "e1", "decision": "deny"})
        await run.pilot.pause()
        assert run.line("card") == ""
        assert any(row.startswith("  DENIED    Bash") for row in run.transcript)


async def test_several_decisions_are_answered_in_any_order() -> None:
    async with running("showcase") as run:
        assert run.line("card").startswith("DECISION 1 of 2")
        await run.press("right_square_bracket")
        assert run.line("card").startswith("QUESTION 2 of 2  ·  tests")
        await run.press("1")
        assert "(•) pytest" in run.line("card") and "enter sends: pytest" in run.line("card")
        await run.press("enter")
        assert run.session.sent("escalation.decide") == [
            {"escalation_id": "e2", "answer": "pytest"}
        ]
        assert run.line("card").startswith("DECISION 1 of 1  ·  main")


async def test_a_set_of_questions_is_answered_with_digits_an_own_text_and_enter() -> None:
    async with running("question_multi", size=(80, 24)) as run:
        card = run.line("card")
        assert (
            card.startswith("QUESTION 1 of 1")
            and "Which test runner should the new tests use?" in card
        )
        await run.press("enter")
        assert "this question has no answer yet" in run.line("composer-head")
        await run.press("1")
        assert "Which checks should run before each commit?" in run.line("card")
        await run.press("1", "3", "right")
        assert "Where do the fixtures of the new tests go?" in run.line("card")
        await run.press("o")
        assert "o again or enter: write your own answer" in run.line("card")
        await run.press("o")
        assert "your own answer to: Fixtures" in run.line("composer-head")
        await run.type("in tests/fixtures")
        await run.press("enter")
        assert "3 of 3 answered" in run.line("card")
        await run.press("left")
        assert "[x] unit tests" in run.line("card") and "[x] lint" in run.line("card")
        await run.press("enter")
        assert run.session.sent("escalation.decide") == [
            {
                "escalation_id": "e1",
                "answer": "Runner: pytest\nChecks: unit tests, lint\nFixtures: in tests/fixtures",
            }
        ]
        assert any(row.startswith("  ANSWERED  Ask") for row in run.transcript)


async def test_w_toggles_the_full_screen_detail_of_what_the_checker_saw() -> None:
    session = FakeSession()
    session.results["escalation.context"] = {
        "recent": "**User:** Rename the helper.",
        "chat_summary": "Nothing folded yet.",
        "checker_runs": [
            {
                "checker_name": "command-checker",
                "checker_version": 7,
                "model": "haiku",
                "decision": "escalate",
                "reason": "A force push rewrites history.",
                "input_tokens": 4120,
                "output_tokens": 96,
                "duration_ms": 840,
            }
        ],
    }
    async with running("escalation", session=session) as run:
        await run.press("w")
        assert not isinstance(run.app.screen, DetailScreen), "the first w only begins"
        assert "w again or enter: everything the checker saw" in run.line("card")
        await run.press("w")
        screen = run.app.screen
        assert isinstance(screen, DetailScreen)
        await run.pilot.pause()
        assert session.sent("escalation.context") == [{"escalation_id": "e1"}]
        for part in (
            "Step waiting for your decision  ·  main  ·  Bash",
            "why it was stopped",
            "matches the deny rule",
            "the step as the checker saw it",
            "git push --force origin main",
            "command-checker v7  haiku  ESCALATE  4120 in / 96 out tokens, 840 ms",
            "A force push rewrites history.",
            "the conversation as the checker saw it",
            "User: Rename the helper.",
            "Nothing folded yet.",
        ):
            assert part in screen.text, part
        await run.press("w")
        assert not isinstance(run.app.screen, DetailScreen), "the same key returns"
        await run.press("w", "enter", "d", "d")
        assert session.sent("escalation.decide")[0]["decision"] == "deny"
        await run.pilot.pause()
        assert not isinstance(run.app.screen, DetailScreen), "it closes with the decision"


async def test_the_detail_of_an_edit_shows_the_whole_change() -> None:
    session = FakeSession()
    async with running("simple_turn", session=session) as run:
        await run.play(
            scenarios.escalation(
                "e9",
                "t9",
                "Edit",
                {"file_path": "src/gate.py", "old_string": "PASS", "new_string": "ASK"},
                "The edit changes what the gate lets through.",
                "changed the verdict of the gate",
                route="edit",
            )
        )
        session.results["escalation.context"] = {"files": {"src/gate.py": scenarios.BEFORE}}
        await run.press("w", "w")
        await run.pilot.pause()
        screen = run.app.screen
        assert isinstance(screen, DetailScreen)
        assert "the change" in screen.text and "diff src/gate.py  +1 -1" in screen.text
        assert "-            return Verdict.ASK" not in screen.text
        assert (
            "+    return Verdict.ASK" in screen.text
            or "+            return Verdict.ASK" in screen.text
        )


async def test_new_output_does_not_move_what_is_read_further_up() -> None:
    async with running(size=(100, 30)) as run:
        await run.play(scenarios.long_session(60))
        transcript = run.app.transcript
        assert transcript.following and transcript.scroll_y == transcript.max_scroll_y
        await run.press("pageup", "pageup")
        offset, visible = transcript.scroll_y, run.transcript
        assert not transcript.following and offset < transcript.max_scroll_y
        assert "scrolled up" in str(run.app.query_one("#new-below").render())
        await run.play(
            [
                *scenarios.user("One more task."),
                *scenarios.thinking("Two files are left."),
                *scenarios.step("x1", "Read", {"file_path": "a.py"}, "read a.py", route="allow"),
                scenarios.Item("assistant.delta", {"message_id": "m9", "text": "Stream"}),
                scenarios.Item("assistant.delta", {"message_id": "m9", "text": "ing more"}),
            ]
        )
        assert transcript.scroll_y == offset, "the scroll offset is unchanged"
        assert run.transcript == visible, "and so is every visible line"
        assert transcript.new_below == 4
        assert "4 new below" in str(run.app.query_one("#new-below").render())
        assert transcript.all_text()[-1] == "  Streaming more ▍", (
            "the output was appended at the end"
        )
        await run.press("end")
        assert transcript.following and transcript.scroll_y == transcript.max_scroll_y
        assert transcript.new_below == 0 and not run.app.query_one("#new-below").has_class("-shown")
        await run.play(scenarios.text("Done."))
        assert transcript.scroll_y == transcript.max_scroll_y, "at the end it follows again"
        assert any("Done." in row for row in run.transcript)


async def test_a_block_that_grows_above_the_view_does_not_move_the_view_either() -> None:
    async with running(size=(100, 30)) as run:
        await run.play(scenarios.long_session(60))
        transcript = run.app.transcript
        await run.press("pageup")
        visible = run.transcript
        first_step = next(b for b in run.app.model.blocks if type(b).__name__ == "StepBlock")
        transcript.toggle(first_step.id)
        await run.pilot.pause()
        assert run.transcript == visible, "a step expanded far above leaves the visible lines"


async def test_the_scroll_keys_work_while_the_composer_keeps_the_focus() -> None:
    async with running(size=(100, 30)) as run:
        await run.play(scenarios.long_session(60))
        transcript = run.app.transcript
        bottom = transcript.scroll_y
        await run.type("half a message")
        await run.press("shift+up", "shift+up", "shift+up")
        assert transcript.scroll_y == bottom - 3
        await run.press("pageup")
        assert transcript.scroll_y < bottom - 10
        await run.press("ctrl+home")
        assert transcript.scroll_y == 0
        await run.press("pagedown")
        assert 0 < transcript.scroll_y < bottom
        await run.press("ctrl+end")
        assert transcript.scroll_y == bottom and transcript.following
        assert run.app.focused is run.app.composer and run.composer == "half a message"
        await run.press("ctrl+u", "home")
        assert transcript.scroll_y == 0, "home and end scroll while the composer is empty"
        await run.press("end")
        assert transcript.following


async def test_alt_arrows_switch_between_the_agents_and_their_transcripts() -> None:
    async with running("showcase") as run:
        assert run.line("tabs").startswith("  main 1!   explore bg *   tests 1! *   all")
        await run.press("alt+right")
        assert run.app.model.selected_tab == "a1"
        first, second = [row for row in run.transcript if row]
        assert first.startswith("  PASS      Grep   searched the project for check_step")
        assert second.startswith("  PASS      Grep   searched the documentation for check_step")
        assert first.endswith("0.5s") and second.endswith("running")
        head = run.line("agent-head")
        assert head.startswith(" explore  ·  Explore  ·  background")
        assert "task  Find every caller of check_step outside src/." in head
        assert "to explore · relayed by the main agent" in run.line("composer-head")
        await run.type("also look in docs/")
        await run.press("enter")
        assert run.session.sent("chat.send") == [
            {"text": "also look in docs/", "delivery": "inject", "to": "a1"}
        ]
        await run.press("alt+right")
        assert run.app.model.selected_tab == "a2"
        assert "tests takes no messages" in run.line("composer-head")
        assert run.line("card").startswith("QUESTION 2 of 2  ·  tests"), "its own question is shown"
        await run.press("alt+right")
        assert run.app.model.selected_tab == ALL
        assert any(row.startswith("  explore   PASS      Grep") for row in run.transcript)
        await run.press("alt+right")
        assert run.app.model.selected_tab == MAIN
        await run.press("alt+left", "alt+left")
        assert run.app.model.selected_tab == "a2"
        await run.press("alt+1")
        assert run.app.model.selected_tab == MAIN and not run.app.query_one(
            "#agent-head"
        ).has_class("-shown")


async def test_an_agent_is_found_by_name_and_tab_reaches_a_background_subagent() -> None:
    async with running("showcase") as run:
        await run.type("/agent expl")
        await run.press("enter")
        assert run.app.model.selected_tab == "a1"
        await run.press("alt+1", "tab", "tab")
        assert "to explore · relayed by the main agent" in run.line("composer-head")
        await run.press("tab")
        assert "to main · next turn" in run.line("composer-head")
        await run.session.emit(
            "agents.update",
            {"agents": [scenarios.agent_info("a1", "explore", "Explore", True, "completed")]},
        )
        await run.press("shift+tab")
        assert "into the running turn" in run.line("composer-head"), "a finished agent is no target"


async def test_a_side_question_is_answered_in_the_side_panel_and_sends_no_chat_message() -> None:
    async with running("escalation") as run:
        run.session.side_answers["Which callers?"] = "Two, both in `src/gate.py`."
        await run.press("f3")
        assert "side question" in run.line("composer-head")
        assert "Not part of the conversation" in run.line("side-lines").replace("\n", " ")
        events_before = len(run.session.events)
        await run.type("Which callers?")
        await run.press("enter")
        await run.pilot.pause()
        assert run.session.sent("side.ask") == [{"question": "Which callers?", "history": []}]
        side = run.line("side-lines")
        assert "▌ you  Which callers?" in side and "  Two, both in src/gate.py." in side
        assert run.session.sent("chat.send") == [] and len(run.session.events) == events_before
        assert run.line("card").startswith("DECISION 1 of 1"), "the open decision is still there"
        await run.press("escape")
        assert "to main" in run.line("composer-head") and not run.app.side_open
        await run.type("/btw And the tests?")
        await run.press("enter")
        await run.pilot.pause()
        assert run.session.sent("side.ask")[-1] == {
            "question": "And the tests?",
            "history": [{"question": "Which callers?", "answer": "Two, both in `src/gate.py`."}],
        }
        assert run.app.side_open and "And the tests?" in run.line("side-lines")


async def test_statusbar_shows_the_status_text_above_the_composer_until_switched_off() -> None:
    """The scripted session parses the command with the session's parser and sends one text."""
    async with running("simple_turn") as run:
        assert run.line("claude-status") == ""
        await run.type("/statusbar 5 name the file")
        await run.press("enter")
        await run.pilot.pause()
        assert run.session.sent("statusbar.set") == [{"command": "5 name the file"}]
        assert "status bar on, every 5 interactions: name the file" in run.line("composer-head")
        shown = run.line("claude-status")
        assert shown.startswith("status ") and "Claude is working on the task." in shown
        assert run.session.sent("chat.send") == [], "the command is no chat message"
        await run.type("/statusbar 2")
        await run.press("enter")
        await run.pilot.pause()
        assert "interval" in run.line("composer-head"), "the refusal is shown"
        await run.type("/statusbar off")
        await run.press("enter")
        await run.pilot.pause()
        assert run.line("claude-status") == ""
        assert "status bar off" in run.line("composer-head")


async def test_join_leave_and_arc_go_to_the_session_not_to_claude() -> None:
    """`/join`, `/leave` and `/arc` become `arc.command`; the answer shows in the head."""
    session = FakeSession()
    session.results["arc.command"] = {"ok": True, "text": "This session is in #calu-dev as calu"}
    async with running("simple_turn", session=session) as run:
        for line in ("/join #calu-dev", "/leave #calu-dev", "/arc list"):
            await run.type(line)
            await run.press("enter")
            await run.pilot.pause()
        assert run.session.sent("arc.command") == [
            {"command": "join #calu-dev"},
            {"command": "part #calu-dev"},
            {"command": "list"},
        ]
        assert "ARC: This session is in #calu-dev as calu" in run.line("composer-head")
        assert run.session.sent("chat.send") == [], "no line went to Claude"
        session.results["arc.command"] = {"ok": False, "text": "this session is not in #ops"}
        await run.type("/leave #ops")
        await run.press("enter")
        await run.pilot.pause()
        assert "ARC: this session is not in #ops" in run.line("composer-head")
        await run.type("/join")
        await run.press("enter")
        await run.pilot.pause()
        assert "/join needs a channel" in run.line("composer-head")
        assert len(run.session.sent("arc.command")) == 4


async def test_a_session_without_side_questions_says_so() -> None:
    session = FakeSession()
    snapshot = session.snapshot
    session.snapshot = lambda: {k: v for k, v in snapshot().items() if k != "rate_limits"}  # type: ignore[method-assign]
    async with running("simple_turn", session=session) as run:
        await run.press("f3")
        assert not run.app.side_open
        head = run.line("composer-head")
        assert head == (
            "/btw: not available from this session: every message enters the main conversation"
        )
        assert session.sent("side.ask") == []
        assert "quota    not available" in run.line("panel-lines")


async def test_typing_while_the_transcript_has_the_focus_lands_in_the_composer() -> None:
    async with running("simple_turn") as run:
        await run.press("ctrl+up")
        assert run.app.focused is run.app.transcript
        assert "j k move" in run.line("footer")
        await run.press("k", "k", "k")
        cursor = run.app.transcript.cursor
        assert cursor is not None and any(row.startswith("> PASS") for row in run.transcript)
        await run.press("enter")
        assert any(
            row.startswith("    │ diff src/gate.py") for row in run.app.transcript.all_text()
        )
        await run.press("x")
        assert run.app.focused is run.app.composer and run.composer == "x"
        await run.press("ctrl+up", "escape")
        assert run.app.focused is run.app.composer


async def test_thinking_is_shown_and_alt_t_collapses_it() -> None:
    async with running() as run:
        await run.play(
            [
                *scenarios.user("Think first."),
                scenarios.Item(
                    "assistant.delta", {"message_id": "m1", "text": "Step one.", "thinking": True}
                ),
            ]
        )
        assert "  ┊ thinking…" in run.transcript and "  ┊ Step one." in run.transcript
        await run.play(
            [
                scenarios.Item(
                    "assistant.thinking", {"message_id": "m1", "text": "Step one.\nStep two."}
                )
            ]
        )
        assert "  ┊ thinking" in run.transcript and "  ┊ Step two." in run.transcript
        await run.press("alt+t")
        assert "  ┊ thinking · 2 lines · alt+t shows" in run.transcript
        assert "  ┊ Step two." not in run.transcript
        await run.press("alt+t")
        assert "  ┊ Step two." in run.transcript


async def test_the_side_panel_is_a_column_when_wide_and_opens_over_the_transcript_when_narrow() -> (
    None
):
    async with running("showcase", size=(120, 36)) as run:
        side = run.app.query_one("#side")
        assert side.display and side.region.width == 36 and side.region.x == 84
        assert "alt+←/→ switches" in run.line("tabs")
    async with running("showcase", size=(80, 24)) as run:
        side = run.app.query_one("#side")
        assert not side.display
        assert "alt+←/→ · 2 queued · f2 panel" in run.line("tabs"), "what fits, by priority"
        assert run.app.transcript.region.width == 80
        assert run.line("card").startswith("DECISION 1 of 2")
        await run.press("f2")
        assert side.display and side.region.right == 80
        assert run.app.transcript.region.width == 80, "the panel lies over the transcript"
        assert "NEEDS YOU (2)" in run.line("panel-lines")
        await run.press("escape")
        assert not side.display


async def test_escape_twice_interrupts_a_running_turn() -> None:
    async with running("escalation") as run:
        await run.press("escape")
        assert "esc again to interrupt" in run.line("footer")
        assert run.session.sent("interrupt") == []
        await run.press("escape")
        await run.pilot.pause()
        assert run.session.sent("interrupt") == [{}]
        assert run.app.model.state == "idle" and run.line("card") == ""
        await run.press("escape", "escape")
        assert len(run.session.sent("interrupt")) == 1, "an idle session has nothing to interrupt"


async def test_two_escapes_far_apart_do_not_interrupt() -> None:
    async with running("escalation") as run:
        await run.press("escape")
        run.clock.advance(5.0)
        await run.press("escape")
        assert run.session.sent("interrupt") == []


async def test_slash_commands_do_what_the_line_client_does() -> None:
    async with running("escalation") as run:
        await run.type("/al")
        listed = run.line("slash")
        assert "> /allow [id] [note]" in listed and "Allow the step that waits" in listed
        assert "tab or enter completes" in listed
        await run.press("tab")
        assert run.composer == "/allow "
        await run.press("ctrl+u")
        await run.type("/deny e1 not on main")
        await run.press("enter")
        assert run.session.sent("escalation.decide") == [
            {"escalation_id": "e1", "decision": "deny", "note": "not on main"}
        ]
        await run.type("/inject look at the tests first")
        await run.press("enter")
        assert run.session.sent("chat.send")[-1] == {
            "text": "look at the tests first",
            "delivery": "inject",
            "to": "main",
        }
        await run.type("/level edits")
        await run.press("enter")
        await run.pilot.pause()
        assert "Confirm edits" in run.line("status")
        await run.type("/model sonnet")
        await run.press("enter")
        await run.pilot.pause()
        assert run.session.sent("model.set") == [{"model": "sonnet"}]
        assert "sonnet / high" in run.line("status")
        await run.type("/non$ense")
        await run.press("enter")
        assert "no command /non$ense" in run.line("composer-head") and run.composer == "/non$ense"
        await run.press("ctrl+u")
        # D248: a slash word that is not calu's is Claude Code's, sent as chat text.
        await run.type("/co")
        await run.pilot.pause()
        listed = run.line("slash")
        assert "/comment" in listed and "Claude Code: summarize" in listed
        await run.press("ctrl+u")
        await run.type("/compact keep the plan")
        await run.press("enter")
        await run.pilot.pause()
        assert run.session.sent("chat.send")[-1]["text"] == "/compact keep the plan"
        await run.type("/cost")
        await run.press("enter")
        await run.pilot.pause()
        assert run.session.sent("chat.send")[-1]["text"] == "/cost"
        await run.type("/shutdown")
        await run.press("enter")
        assert isinstance(run.app.screen, ConfirmScreen) and run.session.sent("shutdown") == []
        await run.press("s", "h", "enter")
        assert isinstance(run.app.screen, ConfirmScreen), "the whole word is needed"
        await run.press("escape")
        assert not isinstance(run.app.screen, ConfirmScreen)
        assert run.session.sent("shutdown") == []
        await run.type("/shutdown")
        await run.press("enter")
        await run.press(*"shutdown", "enter")
        await run.pilot.pause()
        assert run.session.sent("shutdown") == [{}]
        assert run.app.model.state == "stopped" and run.app.model.queue == []


async def test_mode_switches_claude_codes_permission_mode_with_completion() -> None:
    """`/mode` completes its argument, the status bar shows the reported mode (D247)."""
    async with running("escalation", size=(120, 36)) as run:
        assert "mode auto" in run.line("status")
        await run.type("/mode ac")
        await run.press("tab")
        assert run.composer == "/mode acceptEdits"
        await run.press("enter")
        await run.pilot.pause()
        assert run.session.sent("permission_mode.set") == [{"mode": "acceptEdits"}]
        assert "mode acceptEdits" in run.line("status")
        await run.type("/mode plan")
        await run.press("enter")
        await run.pilot.pause()
        assert "plan" in run.line("composer-head") and "refused" in run.line("composer-head")
        assert run.app.model.permission_mode == "acceptEdits"
        # Another client switches it: the status bar follows the event.
        await run.session.emit("permission_mode.changed", {"mode": "default", "client": "web"})
        await run.pilot.pause()
        assert "mode default" in run.line("status")


async def test_pages_show_usage_help_and_the_checkers_context() -> None:
    async with running("simple_turn") as run:
        assert "ctx 21%" in run.line("status"), "asked once after attaching"
        run.session.rate_limits = [{"type": "five_hour", "status": "allowed", "utilization": 0.4}]
        await run.type("/usage")
        await run.press("enter")
        await run.pilot.pause()
        page = run.app.screen
        assert isinstance(page, TextScreen)
        assert "5-hour         40% used · reported" in page.text
        assert "CLAUDE CODE'S /usage" in page.text and "Total cost:            $0.0123" in page.text
        assert "claude-opus-5" in page.text and "(21%)" in page.text
        await run.press("escape")
        # A click on the context cell of the status bar opens the same panel.
        status = run.app.query_one("#status")
        column = run.line("status").index("ctx 21%")
        await run.pilot.click(status, offset=(column + 1, 0))
        await run.pilot.pause()
        assert isinstance(run.app.screen, TextScreen)
        assert "LIMITS REPORTED BY CLAUDE CODE" in run.app.screen.text
        await run.press("escape")
        assert not isinstance(run.app.screen, TextScreen)
        await run.press("f1")
        page = run.app.screen
        assert isinstance(page, TextScreen) and "/btw" in page.text
        assert (
            "Withdraw or edit a queued message: this client cannot withdraw a queued message"
            in page.text
        )
        await run.press("q")
        run.session.results["context.get"] = {"chat_summary": "S", "recent": "**User:** hi"}
        await run.type("/checker-context")
        await run.press("enter")
        await run.pilot.pause()
        page = run.app.screen
        assert isinstance(page, TextScreen) and "**User:** hi" in page.text
        await run.press("escape")
        await run.type("/context")
        await run.press("enter")
        await run.pilot.pause()
        assert run.session.sent("chat.send")[-1]["text"] == "/context", "Claude Code's"


async def test_the_palette_runs_a_command_by_name() -> None:
    """The palette finds "supervision", opens it, and the entry "Confirm edits" sends
    `auto_escalate.set` with `edits` set. The list of entries itself is not asserted."""
    async with running("simple_turn") as run:
        await run.press("ctrl+p")
        await run.pilot.pause()
        assert type(run.app.screen).__name__ == "CommandPalette"
        await run.type("supervision")
        await run.pilot.pause(0.5)
        await run.press("enter")
        await run.pilot.pause(0.3)
        await run.type("Confirm edits")
        await run.pilot.pause(0.5)
        await run.press("enter")
        await run.pilot.pause(0.3)
        assert run.session.sent("auto_escalate.set")[-1]["edits"] is True


async def test_a_history_that_was_replayed_is_drawn_once_and_can_be_answered() -> None:
    """A replayed history shows its open decisions, and the first one can be answered.

    The test does not check how often the history is drawn.
    """
    async with running("showcase", live_events=False) as run:
        assert "2 need you" in run.line("status")
        assert "since before attach" in run.line("card"), "the short form: the id took the room"
        assert any("waits for you" in row for row in run.transcript)
        await run.press("d", "d")
        assert run.session.sent("escalation.decide")[0]["escalation_id"] == "e1"


async def test_the_connection_state_is_shown_and_sending_is_off_while_detached() -> None:
    async with running("escalation") as run:
        run.session.drop(CLOSE_FELL_BEHIND, "fell behind")
        run.session.record("assistant.text", {"text": "written meanwhile"})
        await run.pilot.pause(0.2)
        assert run.session.connects == 2 and "attached" in run.line("status")
        assert any("written meanwhile" in row for row in run.app.transcript.all_text())
        run.session.drop(CLOSE_TOKEN_REVOKED, "the client token was revoked")
        await run.pilot.pause(0.2)
        assert "detached: the client token was revoked" in run.line("status")
        assert "not attached" in run.line("composer-head")
        await run.type("still here")
        await run.press("enter")
        assert run.composer == "still here" and "not sent" in run.line("composer-head")


async def test_fifty_steps_after_two_thousand_stay_under_five_seconds() -> None:
    """After 2,000 steps the client draws no widget per block and follows the end. It takes
    50 more steps in under 5 s. The cost of a short session is not measured."""
    session = FakeSession()
    scenarios.preload(session, scenarios.long_session(2000))
    async with running(session=session, size=(120, 36)) as run:
        transcript = run.app.transcript
        assert len(run.app.model.blocks) == 2600
        assert len(list(run.app.query("*"))) < 40, "no widget per block"
        assert transcript.following and "file_1999.py" in "\n".join(run.transcript)
        started = time.perf_counter()
        for number in range(50):
            await scenarios.play(
                session,
                scenarios.step(f"late{number}", "Bash", {"command": "true"}, f"late step {number}"),
            )
        await run.pilot.pause()
        elapsed = time.perf_counter() - started
        assert "late step 49" in "\n".join(run.transcript)
        assert elapsed < 5.0, f"50 steps after 2,000 took {elapsed:.1f} s"
        await run.press("ctrl+home")
        assert run.transcript[0].startswith("▌ you  Task 1")


def test_the_stylesheet_ships_with_the_package() -> None:
    sheet = resources.files("calu.tui").joinpath("tui.tcss")
    assert sheet.is_file() and "#transcript" in sheet.read_text(encoding="utf-8")


async def test_the_decision_card_is_answered_with_the_mouse() -> None:
    """The buttons under the card do what the keys do, also the second click that confirms.

    With a scripted session; nothing is started.
    """
    async with running("escalation") as run:
        await run.pilot.pause()
        row = run.app.query_one("#card-actions", Buttons)
        assert (
            "Allow" in row.text and "Deny with a note" in row.text and "Show everything" in row.text
        )

        async def click(label: str) -> None:
            """Click a button of the row by its label, a moment after the card settled."""
            run.clock.advance(0.6)
            column = run.app.query_one("#card-actions", Buttons).text.index(label) + 1
            await run.pilot.click("#card-actions", offset=(column, 0))
            await run.pilot.pause()

        await click("Allow")
        assert run.session.sent("escalation.decide") == [], "the first click only arms"
        assert "click again to allow" in run.app.query_one("#card-actions", Buttons).text
        await click("click again to allow")
        sent = run.session.sent("escalation.decide")
        assert len(sent) == 1 and sent[0]["decision"] == "allow"


def test_a_hint_names_the_key_a_click_on_it_presses() -> None:
    from calu.tui.widgets.chrome import key_at, key_of

    names = {
        "a,a": "a",
        "esc": "escape",
        "^p": "ctrl+p",
        "alt+d": "alt+d",
        "f4": "f4",
        "j/k": "j",
        "pgup": "pageup",
        "y": "y",
        "n,": "n",
        "/": "slash",
        "]": "right_square_bracket",
    }
    for written, key in names.items():
        assert key_of(written) == key, written
    for no_key in ("1-9", "Checkers", "copied", "type", ""):
        assert key_of(no_key) is None, no_key
    line = " a,a allow   d,d deny · esc back   3 more"
    assert key_at(line, line.index("allow")) == "a"
    assert key_at(line, line.index("d,d")) == "d"
    assert key_at(line, line.index("back")) == "escape"
    assert key_at(line, line.index("3 more")) == "3"
    assert key_at(line, 0) is None and key_at(line, line.index("allow") + 6) is None


async def test_the_screens_and_the_command_list_answer_to_the_mouse() -> None:
    """A click on a key hint presses the key; a click on a listed command completes it.

    With a scripted session; nothing is started.
    """
    async with running("escalation") as run:

        async def click(widget: str, label: str, row: int = 0) -> None:
            """Click the place where a widget shows a label."""
            run.clock.advance(0.6)
            shown = run.app.screen.query_one(widget)
            text = getattr(shown, "text", "").splitlines()[row]
            await run.pilot.click(shown, offset=(text.index(label), row))
            await run.pilot.pause()

        # The detail screen opens from the card's button and closes by a click on its hint.
        await click("#card-actions", "Show everything")
        await click("#card-actions", "click again")
        assert isinstance(run.app.screen, DetailScreen)
        await click("#detail-keys", "esc")
        assert not isinstance(run.app.screen, DetailScreen)

        # A confirmation is answered by a click on its key.
        answers: list[bool | None] = []
        run.app.push_screen(
            ConfirmScreen("Really?", ["it does a thing"], run.app.palette), answers.append
        )
        await run.pilot.pause()
        await click("#confirm-keys", "y ")
        assert answers == [True]

        # The list of commands: a click completes the command on that line.
        await run.type("/he")
        await run.pilot.pause()
        listed = run.app.query_one("#slash", Lines).text.splitlines()
        row = next(index for index, line in enumerate(listed) if "/help" in line)
        # The first row of the widget is its border.
        await run.pilot.click("#slash", offset=(6, row + 1))
        await run.pilot.pause()
        assert run.composer.strip() == "/help"


MANY_OPTIONS: list[dict] = [
    {
        "question": "Which of the twelve modules comes first?",
        "header": "Module",
        "multiSelect": False,
        "options": [
            {"label": f"module number {number}", "description": ""} for number in range(1, 13)
        ],
    },
]
"""A question with more options than there are digit keys."""


async def click_button(run: Running, label: str) -> None:
    """Click a button under the card by its label, on whichever line it was laid out."""
    run.clock.advance(0.6)
    lines = run.app.query_one("#card-actions", Buttons).text.splitlines()
    row = next(index for index, line in enumerate(lines) if f" {label}" in line)
    await run.pilot.click("#card-actions", offset=(lines[row].index(f" {label}") + 1, row))
    await run.pilot.pause()


async def test_the_card_buttons_wrap_and_every_option_has_one() -> None:
    """On 80 columns the buttons of a 12-option question take several lines; all are there.

    With a scripted session; nothing is started.
    """
    async with running(size=(80, 30)) as run:
        await run.play(scenarios.question("e9", "t9", MANY_OPTIONS))
        row = run.app.query_one("#card-actions", Buttons)
        for _ in range(40):
            # The buttons are on one line until the widget has got its width (its resize
            # event); on a busy machine that takes more than one pause.
            if len(row.text.splitlines()) > 1 and row.size.height == len(row.text.splitlines()):
                break
            await run.pilot.pause(0.05)
        lines = row.text.splitlines()
        assert len(lines) > 1 and row.size.height == len(lines)
        assert all(len(line) <= row.size.width for line in lines)
        for label in ("1 module number 1", "10 module numbe", "12 module numbe", "send"):
            assert any(label in line for line in lines), label
        assert "decline" in lines[-1]
        await click_button(run, "12 module numbe")
        decision = run.app.current_decision()
        assert decision is not None and decision.picks[0] == {11}
        await click_button(run, "send")
        assert run.session.sent("escalation.decide") == [
            {"escalation_id": "e9", "answer": "module number 12"}
        ]


async def test_a_buttons_row_lays_out_again_for_a_new_width() -> None:
    async with running("escalation", size=(120, 36)) as run:
        row = run.app.query_one("#card-actions", Buttons)
        assert len(row.text.splitlines()) == 1
        await run.pilot.resize_terminal(40, 36)
        await run.pilot.pause()
        lines = run.app.query_one("#card-actions", Buttons).text.splitlines()
        assert len(lines) > 1 and all(len(line) <= row.size.width for line in lines)
        assert "Show everything" in lines[-1]


async def test_a_click_on_a_button_of_a_card_that_changed_does_nothing() -> None:
    """A button carries its item and question; a click for another one only says so.

    With a scripted session; nothing is started.
    """
    from calu.tui.app import card_button_key, parse_card_button_key
    from calu.tui.widgets.chrome import Picked

    assert parse_card_button_key(card_button_key("e:7", 2, "3")) == ("e:7", 2, "3")
    assert parse_card_button_key("a") == ("", -1, "")
    async with running("question_multi", size=(80, 24)) as run:
        await run.press("1")
        decision = run.app.current_decision()
        assert decision is not None and decision.current == 1
        run.clock.advance(0.6)
        run.app.post_message(Picked("option", "e1:q0:1"))  # drawn for the first question
        await run.pilot.pause()
        assert decision.picks[0] == {0} and decision.picks[1] == set()
        assert "the card changed; nothing was done" in run.app.message
        run.app.post_message(Picked("decline", "e0:q1:"))  # drawn for another item
        await run.pilot.pause()
        assert run.session.sent("escalation.decide") == []
        run.app.post_message(Picked("option", "e1:q1:2"))
        await run.pilot.pause()
        assert decision.picks[1] == {2}


async def test_a_question_is_declined_by_the_second_click_only() -> None:
    """ "decline" stands right beside "send", so one click must not drop the answers."""
    async with running("question_multi", size=(120, 36)) as run:
        await run.press("1")
        run.clock.advance(0.6)
        await click_button(run, "decline")
        assert run.session.sent("escalation.decide") == []
        assert "Click again to decline the question" in run.line("card")
        await run.press("x")
        assert run.composer == "x" and not run.app.armed, "a key forgets the click"
        await run.press("backspace")
        await click_button(run, "decline")
        assert run.session.sent("escalation.decide") == []
        await click_button(run, "decline: click again")
        assert run.session.sent("escalation.decide")[0]["decision"] == "deny"


async def test_send_clicked_twice_sends_without_a_choice_just_before() -> None:
    """Without a choice just before, the first click on "send" arms and the second sends.

    With a scripted session; nothing is started.
    """
    async with running(size=(120, 36)) as run:
        await run.play(scenarios.question("e9", "t9", MANY_OPTIONS))
        await run.press("1")
        await run.type("x")
        await run.press("backspace")
        await click_button(run, "send")
        assert run.session.sent("escalation.decide") == [], "the first click only arms"
        await click_button(run, "send")
        assert run.session.sent("escalation.decide") == [
            {"escalation_id": "e9", "answer": "module number 1"}
        ]


async def test_a_message_in_a_line_of_keys_presses_no_key() -> None:
    """A message shown where a page's keys are is no hint, even if it starts with a letter.

    With a scripted session; nothing is started.
    """
    async with running("simple_turn") as run:
        await run.press("f1")
        assert isinstance(run.app.screen, TextScreen)
        pressed: list[str] = []
        run.app.simulate_key = pressed.append  # type: ignore[method-assign]
        keys = run.app.screen.query_one("#text-keys", KeyLine)
        assert keys.hints
        run.app.flash("a page could not be read")
        await run.pilot.pause()
        assert keys.text == " a page could not be read" and keys.hints == ""
        await run.pilot.click(keys, offset=(1, 0))
        await run.pilot.pause()
        assert pressed == []
        keys.update(Text(" q closes"))
        await run.pilot.click(keys, offset=(1, 0))
        assert pressed == ["q"]


async def test_a_click_moves_the_cursor_mark_to_the_clicked_block() -> None:
    """One block carries the cursor mark after each click: a text block, which has nothing to
    expand, and a step. With a scripted session; nothing is started."""
    async with running("simple_turn", size=(120, 60)) as run:
        transcript = run.app.transcript
        blocks = [run.app.model.block(entry.block_id) for entry in transcript._entries]
        texts = [block.id for block in blocks if isinstance(block, TextBlock)]
        steps = [block.id for block in blocks if isinstance(block, StepBlock)]
        for clicked in (texts[0], steps[0], steps[1], texts[-1]):
            entry = transcript._entries[transcript._index[clicked]]
            line = entry.top + len(entry.strips) - 1 - round(transcript.scroll_y)
            await run.pilot.click(transcript, offset=(4, line))
            await run.pilot.pause()
            marked = [
                shown.block_id
                for shown in transcript._entries
                if any(strip.text.startswith(">") for strip in shown.strips)
            ]
            assert marked == [clicked]


@pytest.mark.parametrize("size", [(50, 24), (80, 24)])
@pytest.mark.parametrize("queued", [True, False])
async def test_the_side_panel_ends_above_the_decision_and_its_buttons(
    size: tuple[int, int], queued: bool
) -> None:
    async with running("escalation", size=size) as run:
        if not queued:
            await run.session.emit("chat.queue", {"messages": []})
        await run.press("f2")
        await run.pilot.pause()
        assert run.app.query_one("#card-actions").region.height > 0
        below = run.app.query_one("#pending" if queued else "#card").region
        assert below.height > 0
        assert run.app.query_one("#side").region.bottom == below.y


async def test_the_help_page_says_what_f4_does_without_a_git_program() -> None:
    async with running() as run:
        await run.press("f1")
        page = run.app.screen
        assert isinstance(page, TextScreen)
        text = " ".join(page.text.split())
        assert "Left unset, f4 starts gitui, and offers to install it when it is missing." in text
        assert "git diff through" not in text


async def test_a_click_on_a_listed_command_completes_that_command() -> None:
    """The border above the list stands for no command, and each line for its own.

    With a scripted session; nothing is started.
    """
    async with running() as run:
        await run.type("/h")
        listed = run.app.query_one("#slash", Lines).text.splitlines()
        names = [line.replace(">", " ").split()[0] for line in listed]
        assert len(names) >= 2 and names[1].startswith("/")
        await run.pilot.click("#slash", offset=(6, 0))
        await run.pilot.pause()
        assert run.composer == "/h"
        await run.pilot.click("#slash", offset=(6, 2))
        await run.pilot.pause()
        assert run.composer.strip() == names[1]


class ButtonsApp(App[None]):
    """An app that shows nothing but a row of buttons and notes what their clicks post."""

    CSS = "Buttons { height: auto; }"

    def __init__(self) -> None:
        """Start with nothing picked."""
        super().__init__()
        self.picked: list[tuple[str, str]] = []

    def compose(self) -> ComposeResult:
        """Build the row."""
        yield Buttons(id="buttons")

    def on_picked(self, message: Picked) -> None:
        """Note the click."""
        self.picked.append((message.kind, message.key))


async def test_a_button_wider_than_the_terminal_does_not_move_the_ones_below() -> None:
    """A too wide button is cut to one line, so the next ones are clicked where they are drawn."""
    app = ButtonsApp()
    wide = ("own answer: click again", "option", "0")
    async with app.run_test(size=(20, 10)) as pilot:
        row = app.query_one(Buttons)
        for buttons in (
            [wide, ("send", "answers", "")],
            [("send", "answers", ""), wide, ("decline", "decline", "")],
        ):
            row.show(buttons, "bold")
            await pilot.pause()
            assert row.size.height == len(buttons)
            app.picked.clear()
            for line, (label, _, _) in enumerate(buttons):
                assert row.render_line(line).text.strip().startswith(label[:18])
                await pilot.click(row, offset=(2, line))
                await pilot.pause()
            assert app.picked == [(kind, key) for _, kind, key in buttons]


@pytest.mark.parametrize("name", ["confirm", "text", "detail", "diff", "checkers", "password"])
async def test_keys_that_arrive_in_one_burst_close_a_screen_only_once(name: str) -> None:
    """A second closing key does not close the screen below or end the client."""
    async with running("showcase") as run:
        app = run.app
        below = TextScreen("below", [Text("a page")])
        app.push_screen(below)
        await run.pilot.pause()
        diff = Diff("a.py", "one", "two")
        answers: list[object] = []
        screen, key = {
            "confirm": (ConfirmScreen("Really?", [], app.palette), "n"),
            "text": (TextScreen("page", [Text("more")]), "q"),
            "detail": (DetailScreen("e1"), "w"),
            "diff": (DiffScreen([diff], "step"), "q"),
            "checkers": (CheckersScreen(_no_checkers, app.admin, app.palette), "q"),
            "password": (PasswordScreen("It tests.", app.palette), "enter"),
        }[name]
        app.push_screen(screen, answers.append)  # type: ignore[arg-type]
        await run.pilot.pause()
        for _ in range(3):
            app.post_message(events.Key(key, key if len(key) == 1 else None))
        await run.pilot.pause()
        await run.pilot.pause()
        assert app.is_running and app.screen is below and len(answers) == 1


async def _no_checkers() -> tuple[list[dict], str]:
    """Answer the checkers screen: the session has none."""
    return [], ""


async def test_a_text_typed_fast_into_the_detail_decides_nothing() -> None:
    """The keys after the one that closed the screen are text, also two a's in a row."""
    async with running("escalation") as run:
        await run.press("w", "w")
        assert isinstance(run.app.screen, DetailScreen)
        for letter in "baa":
            run.app.post_message(events.Key(letter, letter))
        await run.pilot.pause()
        await run.pilot.pause()
        assert run.composer == "baa" and run.session.sent("escalation.decide") == []


async def test_a_question_is_answered_by_clicks_on_the_card_itself() -> None:
    """An option and a question's tab take a click; only "send" sends."""
    async with running("question_multi") as run:

        async def click(label: str, beside: int = 0) -> None:
            """Click a text on the card, or `beside` columns to the right of its start."""
            run.clock.advance(0.6)
            rows = run.line("card").splitlines()
            row = next(index for index, line in enumerate(rows) if label in line)
            place = (rows[row].index(label) + beside + 2, row + 1)  # border and padding
            await run.pilot.click("#card", offset=place)
            await run.pilot.pause()

        decision = run.app.current_decision()
        assert decision is not None and decision.current == 0
        await click("unittest", beside=50)  # the empty end of the line
        assert decision.picks[0] == {1} and decision.current == 1, "chosen, and on to the next"
        await click("Fixtures")
        assert decision.current == 2
        await click("Runner")
        assert decision.current == 0 and decision.picks[0] == {1}
        await click("0 of 3" if "0 of 3" in run.line("card") else "1 of 3")
        assert decision.current == 0, "the count is no tab"
        # An own answer belongs to the question it was begun for.
        await run.press("o", "o")
        await run.type("nose")
        await click("Fixtures")
        assert decision.current == 0 and "finish your own answer" in run.app.message
        await run.press("enter")
        assert decision.free[0] == "nose"
        assert run.session.sent("escalation.decide") == []


async def test_the_detail_screen_is_decided_with_two_clicks() -> None:
    async with running("escalation", size=(80, 24)) as run:

        async def click(label: str) -> None:
            """Click a button of the detail screen."""
            run.clock.advance(0.6)
            row = run.app.screen.query_one("#detail-actions", Buttons)
            await run.pilot.click(row, offset=(row.text.index(label) + 1, 0))
            await run.pilot.pause()

        await run.press("w", "w")
        body = run.app.screen.query_one("#detail-scroll")
        assert body.region.width == 80, "the margin of the buttons does not narrow the text"
        await click("Deny")
        assert run.session.sent("escalation.decide") == [], "the first click only arms"
        await click("Back")
        assert isinstance(run.app.screen, DetailScreen) and not run.app.armed, "as the key w"
        await click("Allow")
        await click("click again to allow")
        sent = run.session.sent("escalation.decide")
        assert [entry["decision"] for entry in sent] == ["allow"]


async def test_the_cells_of_the_status_line_open_their_lists() -> None:
    """A click on model, effort, level or mode offers the choice and changes nothing."""
    async with running("simple_turn") as run:
        opened: list[str] = []
        run.app.search_commands = lambda commands, placeholder="": opened.append(placeholder)  # type: ignore[method-assign, assignment, misc]
        before = len(run.session.requests)
        for label in ("opus", "high", "Checkers decide", "mode auto"):
            await run.pilot.click("#status", offset=(run.line("status").index(label), 0))
            await run.pilot.pause()
        assert [text.split("…")[0] for text in opened] == [
            "model",
            "effort",
            "supervision level",
            "permission mode",
        ]
        assert len(run.session.requests) == before
