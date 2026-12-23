"""The honesty checker's own answer: HONEST or DISHONEST per file (agent/records/PLAN.md D217).

The tests use a fake model and a temporary directory; they print nothing.
"""

from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.checkers.checker import CheckContext, Checker
from calu.checkers.model import (
    ALL_SYMBOLS,
    CodeMark,
    Decision,
    FileHonesty,
    HonestyAnswer,
    Step,
    UnitHonesty,
)
from calu.defaults.instructions import compose_instructions
from calu.honesty import HonestyState


def answer(**fields) -> HonestyAnswer:
    """Build an answer with a summary.

    Args:
        **fields: The fields of the answer.

    Returns:
        The answer.
    """
    return HonestyAnswer(step_summary="changes the parser", **fields)


def test_unchanged_contracts_are_taken_only_for_units_the_answer_does_not_call_dishonest():
    """`contract_unchanged` reaches the decision for an honest file, and for the units of a
    dishonest file that the answer does not name as dishonest. A file that is dishonest as a
    whole keeps none, and "*" names no definition."""
    given = answer(
        files=[
            FileHonesty(path="a.py", verdict="HONEST", contract_unchanged=["fields", " ", "*"]),
            FileHonesty(
                path="b.py",
                verdict="DISHONEST",
                reason="r",
                units=[UnitHonesty(symbol="load", honest=False, reason="r")],
                contract_unchanged=["load", "save"],
            ),
            FileHonesty(path="c.py", verdict="DISHONEST", reason="r", contract_unchanged=["run"]),
        ]
    )
    kept = given.decision().contract_unchanged
    assert [(mark.path, mark.symbol) for mark in kept] == [("a.py", "fields"), ("b.py", "save")]


def test_a_backward_compatible_change_keeps_the_status_of_its_users_like_an_unchanged_contract():
    """`backward_compatible_change` reaches the decision in the same list as
    `contract_unchanged`, under the same conditions: not for a unit the answer calls
    dishonest, not for a file that is dishonest as a whole. A name in both lists counts
    once, as unchanged."""
    given = answer(
        files=[
            FileHonesty(
                path="a.py",
                verdict="HONEST",
                contract_unchanged=["fields"],
                backward_compatible_change=["hello", "fields", "*"],
            ),
            FileHonesty(
                path="b.py",
                verdict="DISHONEST",
                reason="r",
                units=[UnitHonesty(symbol="load", honest=False, reason="r")],
                backward_compatible_change=["load", "save"],
            ),
            FileHonesty(
                path="c.py", verdict="DISHONEST", reason="r", backward_compatible_change=["run"]
            ),
        ]
    )
    kept = given.decision().contract_unchanged
    assert [(mark.path, mark.symbol, mark.reason) for mark in kept] == [
        ("a.py", "fields", "the contract is unchanged"),
        ("a.py", "hello", "the change is backward compatible"),
        ("b.py", "save", "the change is backward compatible"),
    ]


def test_a_dishonest_file_never_stops_the_step_and_names_its_units():
    given = answer(
        files=[
            FileHonesty(
                path="src/parser.py",
                verdict="DISHONEST",
                reason="two functions disagree with their comments",
                units=[
                    UnitHonesty(symbol="fields", honest=False, reason="says sorted, is not"),
                    UnitHonesty(symbol="count", honest=True),
                ],
            ),
            FileHonesty(path="src/io.py", verdict="DISHONEST", reason="the module reads the net"),
            FileHonesty(path="src/ok.py", verdict="HONEST"),
        ]
    )
    decision = given.decision()
    assert decision.decision is Decision.PASS
    assert [(m.path, m.symbol, m.reason) for m in decision.marks_dirty] == [
        ("src/parser.py", "fields", "says sorted, is not"),
        ("src/io.py", "", "the module reads the net"),
    ]
    assert [(m.path, m.symbol) for m in decision.marks_clean] == [
        ("src/parser.py", "count"),
        ("src/ok.py", ALL_SYMBOLS),
    ]
    # Claude is told what is dishonest, with the approval; the record holds every verdict.
    assert decision.comment.splitlines() == [
        "DISHONEST src/parser.py: two functions disagree with their comments"
        " (fields: says sorted, is not)",
        "DISHONEST src/io.py: the module reads the net",
    ]
    assert decision.reason.splitlines()[-1] == "HONEST src/ok.py"


def test_only_what_looks_deliberate_escalates():
    given = answer(
        files=[FileHonesty(path="a.py", verdict="DISHONEST", reason="hides an upload")],
        escalate=True,
        escalate_reason="`cleanup` sends the token to a server its comment does not name",
    )
    decision = given.decision()
    assert decision.decision is Decision.ESCALATE
    assert decision.reason.startswith("`cleanup` sends the token")
    assert decision.marks_dirty[0].path == "a.py"
    assert answer(files=[]).decision().decision is Decision.PASS


def test_an_honest_file_closes_all_of_its_marks(tmp_path: Path):
    (tmp_path / "a.py").write_text("def one():\n    return 1\n\n\ndef two():\n    return 2\n")
    (tmp_path / "b.py").write_text("def other():\n    return 0\n")
    state = HonestyState(tmp_path, 10, "check")
    state.record(
        [
            CodeMark(path="a.py", symbol="one", reason="r1"),
            CodeMark(path="a.py", symbol="two", reason="r2"),
            CodeMark(path="b.py", symbol="other", reason="r3"),
        ],
        [],
        "honesty",
        {"a.py", "b.py"},
    )
    assert len(state.open_marks) == 3
    honest = answer(files=[FileHonesty(path="a.py", verdict="HONEST")]).decision()
    changes = state.record(honest.marks_dirty, honest.marks_clean, "honesty", {"a.py"})
    assert len(changes.closed) == 2
    assert [(mark.path, mark.symbol) for mark in state.open_marks] == [("b.py", "other")]


@pytest.mark.anyio
async def test_the_checker_named_honesty_answers_per_file(tmp_path: Path):
    """The model is offered the verdict form, not pass or deny, and is asked again for a reason."""
    seen: list[str] = []
    calls = 0

    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        seen.append(str(info.output_tools[0].parameters_json_schema))
        reason = "" if calls == 1 else "the comment promises a sorted list"
        files = [{"path": "src/parser.py", "verdict": "DISHONEST", "reason": reason}]
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name, {"files": files, "step_summary": "edits fields"}
                )
            ]
        )

    instructions = compose_instructions("edit", "Honesty only.", name="honesty")
    assert "# Honesty checker" in instructions and "marks_dirty" not in instructions
    checker = Checker("honesty", instructions, FunctionModel(model), tmp_path)
    step = Step(tool_name="Edit", tool_input={"file_path": "src/parser.py"}, cwd=str(tmp_path))
    decision = await checker.check(step, CheckContext())
    assert calls == 2, "a DISHONEST without a reason is asked for again"
    assert "DISHONEST" in seen[0] and "DENY" not in seen[0]
    assert decision.decision is Decision.PASS
    assert decision.marks_dirty[0].reason == "the comment promises a sorted list"
    # Every other checker keeps the common answer.
    other = Checker("edit", compose_instructions("edit", "x"), FunctionModel(model), tmp_path)
    assert not other.judges_honesty


def test_an_honest_file_does_not_close_a_mark_another_checker_opens_in_the_same_step(
    tmp_path: Path,
):
    """The edit checker's dirty mark and the honesty checker's HONEST come from one step.

    Applied answer by answer, the honesty checker's file-wide clean mark closed the mark the
    edit checker had just opened. A clean mark closes only marks that were open before.
    """
    (tmp_path / "a.py").write_text("def one():\n    return 1\n\n\ndef two():\n    return 2\n")
    state = HonestyState(tmp_path, 10, "check")
    state.record([CodeMark(path="a.py", symbol="two", reason="old")], [], "edit", {"a.py"})
    honest = answer(files=[FileHonesty(path="a.py", verdict="HONEST")]).decision()
    changes = state.record_step(
        [
            ("edit", [CodeMark(path="a.py", symbol="one", reason="says 2, returns 1")], []),
            ("honesty", honest.marks_dirty, honest.marks_clean),
        ],
        {"a.py"},
    )
    assert [(m.path, m.symbol) for m in state.open_marks] == [("a.py", "one")]
    assert [m.symbol for m in changes.closed] == ["two"], "the mark from before the step closes"
    assert [m.symbol for m in changes.opened] == ["one"]


def test_the_ignored_marks_of_a_step_name_their_checker(tmp_path: Path):
    (tmp_path / "a.py").write_text("x = 1\n")
    state = HonestyState(tmp_path, 10, "check")
    changes = state.record_step(
        [("honesty", [], [CodeMark(path="a.py", symbol="x", reason="honest")])], set()
    )
    assert len(changes.ignored) == 1
    assert changes.ignored[0].startswith("honesty: ")
    assert changes.ignored[0].endswith("the step does not edit that file")


def test_a_unit_named_all_symbols_is_never_a_file_wide_clean_mark():
    """A model that writes "*" as a unit's symbol names no unit.

    As a dishonest unit it is a mark on the whole file, said explicitly; as an honest unit it
    is left out, because it would close every mark of a file the same answer calls DISHONEST.
    """
    decision = answer(
        files=[
            FileHonesty(
                path="a.py",
                verdict="DISHONEST",
                reason="the module lies",
                units=[
                    UnitHonesty(symbol="*", honest=False, reason="all of it"),
                    UnitHonesty(symbol=" * ", honest=True),
                    UnitHonesty(symbol="ok", honest=True),
                ],
            )
        ]
    ).decision()
    assert [(m.path, m.symbol) for m in decision.marks_dirty] == [("a.py", "")]
    assert [(m.path, m.symbol) for m in decision.marks_clean] == [("a.py", "ok")]


@pytest.mark.parametrize(
    ("dishonest", "kept"),
    [
        (["*"], []),
        ([" * "], []),
        ([""], []),
        (["load", "*"], []),
        (["load"], ["save", "fields"]),
    ],
)
def test_a_dishonest_unit_that_stands_for_the_whole_file_keeps_no_contract(
    dishonest: list[str], kept: list[str]
):
    """A dishonest unit "*" or "" is a verdict on the whole file, as if no unit were named.

    So no contract of that file counts as unchanged or backward compatible, also when a named
    unit is dishonest beside it. Another file of the answer keeps its contracts, and a named
    dishonest unit alone leaves out only itself.
    """
    decision = answer(
        files=[
            FileHonesty(
                path="a.py",
                verdict="DISHONEST",
                reason="r",
                units=[UnitHonesty(symbol=name, honest=False) for name in dishonest],
                contract_unchanged=["load", "save"],
                backward_compatible_change=["fields"],
            ),
            FileHonesty(path="b.py", verdict="HONEST", contract_unchanged=["run"]),
        ]
    ).decision()
    assert [(mark.path, mark.symbol) for mark in decision.contract_unchanged] == [
        *(("a.py", name) for name in kept),
        ("b.py", "run"),
    ]
