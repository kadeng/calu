"""Goals of calu's own coding agent (`/goal`): whole sessions with a scripted model.

`Worker` plays the model. It does one step of work per turn, and answers the check after a turn
from a list of verdicts. So each test says how often the agent has to go on, and why it stops.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo

from calu.harness.adapters.pydantic_ai.runner import PydanticAiRunner
from calu.harness.api import NOT_FROM_USER, Fork
from calu.harness.pydantic_ai import goals
from calu.harness.pydantic_ai.goals import Goal, goal_command
from calu.harness.pydantic_ai.loop import CodingAgent
from calu.harness.pydantic_ai.storage import ConversationStore
from calu.protocol.messages import AssistantText, Event, TurnResult, UserInput
from tests.unit.test_pydantic_ai_harness import Running, call, running

pytestmark = pytest.mark.anyio

CHECK = "This is an automatic check of your goal"


class Worker:
    """A model that calls one tool per turn and ends the turn after it."""

    def __init__(self, *verdicts: str, acts: bool = True) -> None:
        """Prepare the model.

        Args:
            *verdicts: Its answers to the checks, in order; "" makes the request fail.
            acts: Whether it calls a tool in a turn, or only talks.
        """
        self.verdicts = list(verdicts)
        self.acts = acts
        self.turns: list[str] = []
        """What started each turn, as the model read it."""
        self.checks: list[str] = []
        """The questions of the checks."""

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer one request."""
        last = messages[-1].parts[-1]
        content = getattr(last, "content", "")
        text = content if isinstance(content, str) else "".join(map(str, content))
        if CHECK in text:
            self.checks.append(text)
            verdict = self.verdicts.pop(0)
            if not verdict:
                raise ModelHTTPError(529, "scripted", "overloaded")
            return ModelResponse(parts=[TextPart(verdict)])
        if last.part_kind == "user-prompt":
            self.turns.append(text)
            if self.acts:
                step = call("glob_files", f"c{len(self.turns)}", pattern="*")
                return ModelResponse(parts=[step])
        return ModelResponse(parts=[TextPart(f"End of turn {len(self.turns)}.")])


def shown(session: Running) -> list[str]:
    """Return the texts in the chat."""
    return [event.text for event in session.of(AssistantText)]


async def test_the_agent_goes_on_until_the_goal_is_met(tmp_path: Path) -> None:
    """Two checks say what is missing, and each reason reaches the model. The third ends the
    goal, and the user reads why. The checks leave no trace in the conversation, and a session
    that goes on with it later has no goal."""
    model = Worker("NOT MET: no tests.", "**NOT MET** - one test fails.", "MET: 12 passed.")
    async with running(tmp_path, model) as session:
        await session.runner.send("/goal All tests pass", "later")
        await session.turns(3)
        cid = session.runner.session_id or ""
        await session.runner.send("Thanks.", "later")
        await session.turns(4)

    assert "The user has set you a goal:\n\nAll tests pass" in model.turns[0]
    assert "What is missing: no tests." in model.turns[1]
    assert "What is missing: one test fails." in model.turns[2]
    assert "Thanks." in model.turns[3] and len(model.checks) == 3
    assert "Turns so far: 3." in model.checks[2]
    sources = [(event.source, event.text[:5]) for event in session.of(UserInput)]
    assert sources == [
        ("user", "/goal"),
        (NOT_FROM_USER, "This "),
        (NOT_FROM_USER, "This "),
        ("user", "Thank"),
    ]
    assert shown(session)[-2:] == ["**The goal is met.** 12 passed.", "End of turn 4."]
    store = ConversationStore(tmp_path / ".store")
    assert CHECK not in str(store.load(cid)) and store.goal(cid) == ""
    assert store.user_inputs(cid) == ["/goal All tests pass", "Thanks."]


async def test_the_session_hears_of_the_turns_end_after_the_check(tmp_path: Path) -> None:
    """Otherwise it would look idle while the check runs."""
    model = Worker("MET: done.")
    async with running(tmp_path, model) as session:
        await session.runner.send("/goal X", "later")
        await session.turns(1)
        assert isinstance(session.events[-1], TurnResult)
        assert session.events[-1].result == "End of turn 1."
        assert shown(session)[-1] == "**The goal is met.** done."


async def test_a_goal_that_cannot_be_met_is_given_up(tmp_path: Path) -> None:
    """The verdict may stand on a line after others."""
    model = Worker("I tried it.\nIMPOSSIBLE: there is no network.")
    async with running(tmp_path, model) as session:
        await session.runner.send("/goal Upload it", "later")
        await session.turns(1)
        assert shown(session)[-1] == (
            "**The goal is given up, because it can't be met.** there is no network."
        )
    assert len(model.turns) == 1


@pytest.mark.parametrize("failure", ["check", "turn"])
async def test_a_failure_pauses_the_goal_until_the_next_message(
    tmp_path: Path, failure: str
) -> None:
    """The provider refuses the check or the turn itself. Nobody asks it again and again; the
    user's next message continues the goal, and a note of calu's own does not."""
    worker = Worker(*(["", "MET: done."] if failure == "check" else ["MET: done."]))
    broken = failure == "turn"

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Fail in the first turn if the test wants that."""
        nonlocal broken
        if broken:
            broken = False
            raise ModelHTTPError(529, "scripted", "overloaded")
        return worker(messages, info)

    async with running(tmp_path, model) as session:
        await session.runner.send("/goal X", "later")
        await session.turns(1)
        assert "The goal is paused" in shown(session)[-1]
        checks = len(worker.checks)
        await session.runner.send_note("A note.")
        await session.turns(2)
        assert len(worker.checks) == checks
        await session.runner.send("Go on.", "later")
        await session.turns(3)
        assert shown(session)[-1] == "**The goal is met.** done."


async def test_an_interrupt_pauses_the_goal(tmp_path: Path) -> None:
    """In the middle of a turn: no check follows, and the user's next message continues the
    goal."""
    interrupted: list[str] = []

    async def stop_in_the_turn(event: Event, runner: PydanticAiRunner) -> None:
        """Interrupt when the first tool call begins."""
        if event.method == "tool.use" and not interrupted:
            interrupted.append("turn")
            await runner.interrupt()

    model = Worker("MET: done.")
    async with running(tmp_path, model, on_event=stop_in_the_turn) as session:
        await session.runner.send("/goal X", "later")
        await session.turns(1)
        assert interrupted and session.of(TurnResult)[0].subtype == "interrupted"
        assert "because you interrupted the work" in shown(session)[-1] and not model.checks
        await session.runner.send("Go on.", "later")
        await session.turns(2)
        assert shown(session)[-1] == "**The goal is met.** done."


async def test_an_interrupt_between_the_turn_and_the_check_pauses_the_goal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn has ended by itself and is being stored, so there is no request to cancel. No
    check follows, and the user's next message continues the goal."""
    keep = CodingAgent._keep
    stored: list[int] = []

    async def interrupted_while_stored(self: CodingAgent, *args: Any, **more: Any) -> None:
        """Store a turn, and interrupt the agent after the first one."""
        await keep(self, *args, **more)
        stored.append(1)
        if len(stored) == 1:
            self.interrupt()

    monkeypatch.setattr(CodingAgent, "_keep", interrupted_while_stored)
    model = Worker("MET: done.")
    async with running(tmp_path, model) as session:
        await session.runner.send("/goal X", "later")
        await session.turns(1)
        assert session.of(TurnResult)[0].subtype == "success"
        assert "because you interrupted the work" in shown(session)[-1] and not model.checks
        await session.runner.send("Go on.", "later")
        await session.turns(2)
        assert shown(session)[-1] == "**The goal is met.** done."


async def test_a_goal_waits_for_a_decision_of_the_user(tmp_path: Path) -> None:
    """A checker or the user refused a call, or a question is open. To be told "go on" again and
    again would push the agent to do it anyway."""
    model = Worker("WAITING: may I write outside the project?", "MET: written.")
    async with running(tmp_path, model) as session:
        await session.runner.send("/goal Write /srv/x", "later")
        await session.turns(1)
        assert "the work waits for you: may I write outside the project?" in shown(session)[-1]
        await session.runner.send("Yes.", "later")
        await session.turns(2)
        assert shown(session)[-1] == "**The goal is met.** written."
    assert [turn[-4:] for turn in model.turns][1:] == ["Yes."]


async def test_an_agent_that_only_talks_is_stopped(tmp_path: Path) -> None:
    """Three turns without a tool call: it would go on like this for ever."""
    model = Worker(*["NOT MET: nothing was done."] * 5, acts=False)
    async with running(tmp_path, model) as session:
        await session.runner.send("/goal X", "later")
        await session.turns(3)
        assert "the last 3 turns did nothing but talk" in shown(session)[-1]
    assert len(model.turns) == 3


async def test_a_goal_does_not_run_for_ever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After many turns somebody has to look; the user's message gives it as many again."""
    monkeypatch.setattr(goals, "MAX_TURNS", 4)
    model = Worker(*["not sure, more is needed"] * 8)
    async with running(tmp_path, model) as session:
        await session.runner.send("/goal X", "later")
        await session.turns(4)
        assert "it has had 4 turns since your last message" in shown(session)[-1]
        assert "What is missing: not sure, more is needed" in model.turns[-1]
        await session.runner.send("Go on.", "later")
        await session.turns(8)
    assert len(model.turns) == 8


async def test_a_turn_at_its_request_limit_goes_on_without_a_check(tmp_path: Path) -> None:
    """The limit is there to end a turn, not the work."""
    model = Worker("MET: done.")
    requests = 0

    def slow(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Call tools until the first turn is cut off."""
        nonlocal requests
        requests += 1
        if requests <= 2:
            return ModelResponse(parts=[call("glob_files", f"s{requests}", pattern="*")])
        return model(messages, info)

    async with running(tmp_path, slow, max_requests_per_turn=2) as session:
        await session.runner.send("/goal X", "later")
        await session.turns(2)
        assert [end.is_error for end in session.of(TurnResult)] == [True, False]
        assert shown(session)[-1] == "**The goal is met.** done."
    assert "cut off after its largest number of requests" in model.turns[0]
    assert len(model.checks) == 1


async def test_a_message_of_the_user_goes_before_the_next_check(tmp_path: Path) -> None:
    """`/goal clear`, typed while a turn runs, ends the goal after this turn: the work is not
    judged any more, and the command never reaches the model."""
    model = Worker()

    def once(act: Callable[[PydanticAiRunner], Awaitable[None]]) -> Callable[..., Awaitable[None]]:
        """Do something at the first tool call."""
        done: list[bool] = []

        async def on_event(event: Event, runner: PydanticAiRunner) -> None:
            if event.method == "tool.use" and not done:
                done.append(True)
                await act(runner)

        return on_event

    clear = once(lambda runner: runner.send("/goal clear", "next"))
    async with running(tmp_path, model, on_event=clear) as session:
        await session.runner.send("/goal X", "later")
        await session.turns(2)
        assert shown(session) == ["End of turn 1.", "The goal is cleared."]
        cid = session.runner.session_id or ""
    assert len(model.turns) == 1 and not model.checks
    assert ConversationStore(tmp_path / ".store").goal(cid) == ""


async def test_the_commands_answer_without_the_model(tmp_path: Path) -> None:
    """Also when there is no goal, and for a condition that is too long."""
    model = Worker("NOT MET: more.", "")
    async with running(tmp_path, model) as session:
        for number, text in enumerate(("/goal", "/goal off", "/goal " + "x" * 4001), 1):
            await session.runner.send(text, "later")
            await session.turns(number)
        assert shown(session) == [
            "There is no goal. `/goal <text>` sets one.",
            "There is no goal.",
            "A goal may have 4000 characters; this one has 4001.",
        ]
        assert model.turns == []
        await session.runner.send("/goal Two files\nand a test", "later")
        await session.turns(5)
        await session.runner.send("/goal", "later")
        await session.turns(6)
        assert shown(session)[-1] == (
            "The goal is paused until your next message (turns so far: 2):\n\n"
            "Two files\nand a test\n\nThe last check said: more."
        )
    assert len(model.turns) == 2


async def test_a_goal_survives_the_session_and_a_fork_has_the_one_of_its_turn(
    tmp_path: Path,
) -> None:
    """A session that goes on with the conversation tells the user, and waits for a message."""
    model = Worker("")
    async with running(tmp_path, model) as session:
        await session.runner.send("Hello.", "later")
        await session.turns(1)
        await session.runner.send("/goal X", "later")
        await session.turns(2)
        cid = session.runner.session_id or ""
        setting = session.of(UserInput)[1].uuid

    again = Worker("MET: done.")
    async with running(tmp_path, again, resume_id=cid) as session:
        await session.runner.send("Go on.", "later")
        await session.turns(1)
        assert "because the session was started again" in shown(session)[0]
        assert shown(session)[-1] == "**The goal is met.** done."

    fork = Worker()
    before = Fork(drops_turn=setting)
    async with running(tmp_path, fork, resume_id=cid, fork=before) as session:
        await session.runner.send("Go on.", "later")
        await session.turns(1)
        assert shown(session) == ["End of turn 1."] and not fork.checks


@pytest.mark.parametrize(
    ("text", "given"),
    [
        ("/goal", ""),
        ("  /goal  ", ""),
        ("/goal clear", "clear"),
        ("/goal\nAll tests pass\nand ruff is clean", "All tests pass\nand ruff is clean"),
        ("/goals are good", None),
        ("The /goal command", None),
        ("", None),
    ],
)
def test_only_a_line_that_begins_with_the_command_is_one(text: str, given: str | None) -> None:
    """A text about goals is a message like every other."""
    assert goal_command(text) == given


@pytest.mark.parametrize(
    ("answer", "verdict", "reason"),
    [
        ("MET: the suite passed", "met", "the suite passed"),
        ("NOT MET: MET would need a test run", "not met", "MET would need a test run"),
        ("It is not met yet.", "not met", "It is not met yet."),
        ("**IMPOSSIBLE:** no key", "impossible", "no key"),
        ("WAITING: which of the two?", "waiting", "which of the two?"),
        ("UNMET, two left", "not met", "UNMET, two left"),
    ],
)
def test_the_verdict_is_read_from_the_first_of_the_words(
    answer: str, verdict: str, reason: str
) -> None:
    """ "NOT MET" is no "MET", and an answer without one of the words does not end the goal."""
    goal = Goal("X")
    assert goal.judge(answer) == verdict
    assert goal.reason.strip("*: ") == reason


@pytest.mark.parametrize(
    ("answer", "verdict", "reason"),
    [
        ("NOT YET MET: two tests fail", "not met", "two tests fail"),
        ("The goal is NOT YET MET: no run", "not met", "The goal is NOT YET MET: no run"),
        ("Still WAITING for the build", "not met", "Still WAITING for the build"),
        ("**MET**: 12 passed", "met", "12 passed"),
        ("I looked at the run.\n**NOT MET**: one fails", "not met", "one fails"),
        ("I looked at the run.\nMET: 12 passed", "met", "12 passed"),
        ("## MET\n- tests pass: MET\n- lint: MET", "met", "tests pass: MET\n- lint: MET"),
        ('NOT YET MET: it must say "Status: MET"', "not met", 'it must say "Status: MET"'),
        ("NOT YET MET: one is open.\nMET: tests", "not met", "one is open.\nMET: tests"),
        ("MET: tests pass\nNOT MET: lint", "not met", "lint"),
        ("MET: tests pass\nWAITING: which linter?", "waiting", "which linter?"),
    ],
)
def test_a_verdict_begins_a_line(answer: str, verdict: str, reason: str) -> None:
    """One of the words inside a sentence can mean the opposite, and must not end the goal."""
    goal = Goal("X")
    assert goal.judge(answer) == verdict
    assert goal.reason == reason


@pytest.mark.parametrize(
    "answer",
    [
        "The goal is NOT YET MET.\n- tests pass: MET\n- lint is clean: still two errors",
        "Two parts:\n- tests pass: MET\n- lint is clean: NOT MET",
        "Two parts:\n- MET: tests pass\n- open: lint",
        "Two parts:\n* **MET**: tests pass\n* open: lint",
        "Tests: MET\nLint: open",
    ],
)
def test_a_verdict_on_a_part_of_the_goal_does_not_end_it(answer: str) -> None:
    """The model lists the parts of the goal, and one of them is met."""
    goal = Goal("X")
    assert goal.judge(answer) == "not met"
    assert goal.reason == answer
