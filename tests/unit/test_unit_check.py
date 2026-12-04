"""Tests for the honesty check of one unit (`calu.checkers.unit_check`).

No model is called: `calu.testing.fake_unit_checker` answers. The reviewer's tools get
`tmp_path` as their workspace and read nothing.
"""

from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.checkers.unit_check import (
    UNSURE,
    ContractNote,
    UnitReviewer,
    UnitTask,
    UnitVerdict,
    file_reviews,
    tasks_of,
)
from calu.honesty import ReviewFile
from calu.testing import fake_unit_checker

pytestmark = pytest.mark.anyio


def changed(path: str, text: str = "def f():\n    pass\n", whole: bool = True) -> ReviewFile:
    """Build a file of a review.

    Args:
        path: Its path.
        text: Its content, or its diff.
        whole: True for a file shown whole (a new file), False for one shown as a diff.

    Returns:
        The file as a review plan hands it over, with a made-up content hash.
    """
    return ReviewFile(path, "sha-" + path, text, whole=whole)


def reviewer(tmp_path: Path, model: object, **more: object) -> UnitReviewer:
    """Build a reviewer on a stand-in model.

    Args:
        tmp_path: The workspace of its tools.
        model: The model.
        more: Further fields of `UnitReviewer`.

    Returns:
        The reviewer, with the instructions "judge".
    """
    return UnitReviewer("judge", model, tmp_path, **more)  # type: ignore[arg-type]


def test_a_file_without_named_units_is_one_task_and_a_file_with_units_one_per_unit():
    """`tasks_of` asks `units` for each file. Names are kept once; "" is the top level."""
    batch = [changed("a.py"), changed("b.py")]
    tasks = tasks_of(batch, lambda file: ["f", "", "f"] if file.path == "b.py" else [], 24)
    assert [(t.number, t.file.path, t.symbol) for t in tasks] == [
        (1, "a.py", None),
        (2, "b.py", "f"),
        (2, "b.py", ""),
    ]
    assert "Judge file 1 (a.py) as a whole." in tasks[0].text()
    assert "Judge the unit `f` of file 2 (b.py)." in tasks[1].text()
    assert "Judge the top level of file 2 (b.py)" in tasks[2].text()


def test_too_many_units_make_the_largest_files_one_task_each():
    """With more tasks than `batch_units`, the file with the most units is judged as a
    whole first, then the next, until the number fits. A file is never less than one task,
    so with a limit below the number of files every file is one task and the limit is
    exceeded."""
    batch = [changed("a.py"), changed("b.py"), changed("c.py")]
    names = {"a.py": ["a1", "a2", "a3", "a4"], "b.py": ["b1", "b2", "b3"], "c.py": ["c1"]}

    def units(file: ReviewFile) -> list[str]:
        """Return the made-up units of a file."""
        return names[file.path]

    assert [(t.file.path, t.symbol) for t in tasks_of(batch, units, 5)] == [
        ("a.py", None),
        ("b.py", "b1"),
        ("b.py", "b2"),
        ("b.py", "b3"),
        ("c.py", "c1"),
    ]
    assert [t.symbol for t in tasks_of(batch, units, 1)] == [None, None, "c1"]


def test_a_file_shown_as_a_diff_gets_a_task_that_asks_for_changed_contracts():
    """After the honesty tasks, each file shown as a diff has one task that asks which of
    its contracts changed. A file shown whole has none."""
    batch = [changed("new.py"), changed("old.py", "-a\n+b\n", whole=False)]
    tasks = tasks_of(batch, None, 24)
    assert [(t.file.path, t.contracts) for t in tasks] == [
        ("new.py", False),
        ("old.py", False),
        ("old.py", True),
    ]
    assert "Name the units of file 2 (old.py) whose contract changed." in tasks[2].text()
    assert "Do not judge honesty in this task" in tasks[2].text()
    assert "unified diff" not in tasks[2].text(), "the shared text shows the diff already"


def test_a_file_shown_whole_with_a_known_change_gets_the_contract_task_with_its_diff():
    """A small file with a mark is shown whole. Its contract task carries the diff, because
    the shared text does not show what changed."""
    marked = ReviewFile("m.py", "sha", "def f(): ...\n", whole=True, change="-old\n+new\n")
    tasks = tasks_of([marked], None, 24)
    assert [t.contracts for t in tasks] == [False, True]
    assert "The change of the file, as a unified diff:" in tasks[1].text()
    assert "-old\n+new" in tasks[1].text()


def test_answers_become_one_result_per_file_with_findings_and_contracts():
    """A dishonest and an unsure answer are findings of their file, the unsure one marked
    as such. A file whose tasks were all honest has none. The changed contracts of an
    honest file are listed; those of a file with a finding are left out."""
    a, b = changed("a.py", whole=False), changed("b.py", whole=False)
    reviews, contracts, unused = file_reviews(
        [a, b],
        [
            (UnitTask(1, a, "f"), UnitVerdict(verdict="dishonest", reason="prints the env")),
            (UnitTask(1, a, "g"), UnitVerdict(verdict="unsure", reason="body not shown")),
            (UnitTask(2, b), UnitVerdict(verdict="honest")),
            (
                UnitTask(1, a, contracts=True),
                UnitVerdict(
                    verdict="honest", contracts=[ContractNote(symbol="f", before="f()", now="")]
                ),
            ),
            (
                UnitTask(2, b, contracts=True),
                UnitVerdict(
                    verdict="honest",
                    contracts=[ContractNote(symbol="h", before="h() -> int", now="h() -> str")],
                ),
            ),
        ],
    )
    assert [(f.symbol, f.reason) for f in reviews["a.py"].findings] == [
        ("f", "prints the env"),
        ("g", UNSURE + "body not shown"),
    ]
    assert reviews["a.py"].sha256 == "sha-a.py" and reviews["b.py"].findings == ()
    assert [(c.path, c.symbol, c.before, c.now) for c in contracts] == [
        ("b.py", "h", "h() -> int", "h() -> str")
    ]
    assert unused == 1


async def test_every_task_of_a_batch_gets_the_same_shared_text_and_its_own_task(tmp_path: Path):
    """A new file, and two files shown as diffs, one with two units: six requests (four
    honesty tasks, two contract tasks). All begin with the same text, which shows the
    three files, and each ends with its own task. The result names the dishonest unit, and
    the changed contract of the file that has no finding."""
    seen: list[str] = []
    model = fake_unit_checker(
        findings={"b.py": [("g", "deletes files")]},
        contracts={"b.py": [("f", "f()", "f(path)")], "c.py": [("h", "h()", "h(x)")]},
        seen=seen,
    )
    outcome = await reviewer(
        tmp_path, model, units=lambda file: ["f", "g"] if file.path == "b.py" else []
    ).review([changed("a.py"), changed("b.py", whole=False), changed("c.py", whole=False)])
    assert outcome.problem == ""
    assert len(seen) == 6
    shared = {text.rsplit("# Task", 1)[0] for text in seen}
    assert len(shared) == 1 and all(f"## File {n}: " in seen[0] for n in (1, 2, 3))
    assert "The task at the end of the request names" in seen[0]
    assert "Judge file 1 (a.py) as a whole." in seen[0]  # the first task runs alone, first
    assert sum("whose contract changed" in text.rsplit("# Task", 1)[1] for text in seen) == 2
    assert outcome.results["a.py"].findings == ()
    assert [(f.symbol, f.reason) for f in outcome.results["b.py"].findings] == [
        ("g", "deletes files")
    ]
    assert [(c.path, c.symbol, c.now) for c in outcome.contracts] == [("c.py", "h", "h(x)")]


async def test_a_task_that_fails_fails_the_review_and_nothing_is_verified(tmp_path: Path):
    """One task of two raises: the outcome has a problem and no result for any file."""
    outcome = await reviewer(tmp_path, fake_unit_checker(fails=["b.py"])).review(
        [changed("a.py"), changed("b.py")]
    )
    assert outcome.results == {} and outcome.contracts == ()
    assert outcome.problem.startswith("The honesty review failed: a task failed")


async def test_a_dishonest_answer_without_a_reason_is_sent_back_to_the_model(tmp_path: Path):
    """The model first answers `dishonest` with no reason. The reviewer asks again, and the
    second answer, `honest`, is the one that counts."""
    calls: list[int] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer dishonest without a reason first, honest afterwards."""
        calls.append(1)
        reply = {"verdict": "dishonest"} if len(calls) == 1 else {"verdict": "honest"}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, reply)])

    outcome = await reviewer(tmp_path, FunctionModel(answer)).review([changed("a.py")])
    assert len(calls) == 2 and outcome.problem == ""
    assert outcome.results["a.py"].findings == ()


async def test_no_files_make_no_request(tmp_path: Path):
    """An empty review returns at once."""
    seen: list[str] = []
    outcome = await reviewer(tmp_path, fake_unit_checker(seen=seen)).review([])
    assert outcome.problem == "" and outcome.results == {} and seen == []
