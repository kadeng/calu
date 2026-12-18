"""Tests for the honesty check of one unit (`calu.checkers.unit_check`).

No model is called: `calu.testing.fake_unit_checker` answers. The reviewer's tools get
`tmp_path` as their workspace and read nothing.
"""

from pathlib import Path

import pytest
from pydantic_ai import UsageLimits
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.checkers.unit_check import (
    HONEST_WORDING,
    OVER_BUDGET,
    UNRESOLVED_SHOWN,
    UNSURE,
    USED_CHARS,
    USES_CHARS,
    ContractNote,
    UnitReviewer,
    UnitTask,
    UnitUses,
    UnitVerdict,
    Used,
    file_reviews,
    tasks_of,
)
from calu.defaults.instructions import unit_check_instructions
from calu.honesty import ReviewFile
from calu.testing import fake_unit_checker
from calu.unit_ledger import ContractQuestion, UnitPlan
from calu.unit_texts import UnitText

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


def plan_of(
    path: str, judge: tuple[str, ...], ask: tuple[tuple[str, str, str], ...] = ()
) -> UnitPlan:
    """Build the plan of a file whose units are `f`, `g` and the top level.

    Args:
        path: The file.
        judge: The units that get an honesty task.
        ask: (unit, own text before, own text now) of each contract question.

    Returns:
        The plan, with made-up own texts "<name> now".
    """
    now = {name: UnitText(name, f"{name or 'top'} now", "" if name else None) for name in TOP_F_G}
    questions = tuple(ContractQuestion(name, before, after) for name, before, after in ask)
    return UnitPlan(path, now, judge, questions, (), ())


TOP_F_G = ("", "f", "g")
"""The units of a file with a plan in these tests."""


def test_a_file_without_a_plan_is_one_task_and_a_file_with_one_a_task_per_unit():
    """A file with a plan gets an honesty task for each unit to judge, with the unit's own
    text. It then gets a contract question for each unit to ask about, with both own texts.
    It gets no task about the file as a whole, also when it is shown as a diff."""
    batch = [changed("a.py"), changed("b.py", "-a\n+b\n", whole=False)]
    plans = {"b.py": plan_of("b.py", ("f", ""), (("f", "old f", "new f"),))}
    tasks = tasks_of(batch, plans)
    assert [(t.number, t.file.path, t.symbol, t.contracts) for t in tasks] == [
        (1, "a.py", None, False),
        (2, "b.py", "f", False),
        (2, "b.py", "", False),
        (2, "b.py", "f", True),
    ]
    assert "Judge file 1 (a.py) as a whole." in tasks[0].text()
    assert "Judge the unit `f` of file 2 (b.py)." in tasks[1].text()
    assert "f now" in tasks[1].text()
    assert "Judge the top level of file 2 (b.py)" in tasks[2].text()
    asked = tasks[3].text()
    assert "the unit `f` of file 2 (b.py) is one whose contract changed" in asked
    assert asked.index("old f") < asked.index("new f")


def test_a_units_task_ends_with_the_contracts_of_what_the_unit_uses():
    """The task of `f` in a file shown as a diff ends with what `f` calls: the contract of
    a definition in a file the request does not show, in a code fence after the unit's own
    text. A definition in a file that the batch shows whole is named without its contract,
    and the unresolved expressions are named in one line. The task of `g`, about which
    nothing is known, and the contract question about `f` have no such part."""
    batch = [changed("a.py"), changed("b.py", "-a\n+b\n", whole=False)]
    plans = {"b.py": plan_of("b.py", ("f", "g"), (("f", "old f", "new f"),))}
    save = "def save(self, record):\nKeep the record on this machine."
    uses = {
        ("b.py", "f"): UnitUses(
            (Used("shop.Store.save", "shop/store.py", save), Used("a.helper", "a.py", "def h():")),
            ("other.save", "json.dumps"),
        )
    }
    whole_a, judge_f, judge_g, ask_f = tasks_of(batch, plans, uses)
    assert (whole_a.file.path, whole_a.symbol, whole_a.uses) == ("a.py", None, None)
    text = judge_f.text()
    assert text.index("f now") < text.index("What the unit calls or reads")
    assert "`shop.Store.save` in shop/store.py:\n```\n" + save + "\n```" in text
    assert "Defined in a file that is shown in full above: `a.helper`." in text
    assert "def h():" not in text
    assert text.endswith(
        "Not resolved to a definition of this project (code from outside it, or a value "
        "whose type the code does not show): `other.save`, `json.dumps`."
    )
    assert "What the unit calls or reads" not in judge_g.text()
    assert "What the unit calls or reads" not in ask_f.text()
    # The same file shown as a diff: its definition is not visible, so the contract is shown.
    as_diff = [changed("a.py", "-x\n+y\n", whole=False), batch[1]]
    again = tasks_of(as_diff, plans, uses)[1]
    assert again.symbol == "f" and "`a.helper` in a.py:\n```\ndef h():\n```" in again.text()


def test_the_instructions_name_the_part_of_a_task_that_lists_what_a_unit_uses():
    """The reviewer's instructions describe the part that `UnitUses.text` writes, in the
    words the part begins with, so the model knows what the list is."""
    head = UnitUses(unresolved=("x.y",)).text(()).split(",")[0]
    assert head == "What the unit calls or reads"
    assert head.lower() in unit_check_instructions()


def test_long_contracts_are_cut_and_what_does_not_fit_is_named():
    """A contract over `USED_CHARS` is cut and says so. Contracts are shown until
    `USES_CHARS` are used up; the definitions after that are named with their files, so
    the reviewer can read them. Of many unresolved expressions the first
    `UNRESOLVED_SHOWN` are named and the rest counted. Nothing to say gives no text."""
    long = "def big():\n" + "x" * (2 * USED_CHARS)
    one = UnitUses((Used("m.big", "m.py", long),)).text(())
    assert "x" * USED_CHARS not in one and "[cut: the rest is in the file]" in one
    filling = "y" * (USED_CHARS - 100)
    many = tuple(Used(f"m.f{i}", "m.py", filling) for i in range(USES_CHARS // USED_CHARS + 3))
    text = UnitUses(many).text(())
    shown = text.count(filling)
    assert 0 < shown < len(many) and shown * len(filling) <= USES_CHARS
    assert f"`m.f{shown - 1}` in m.py:" in text and f"`m.f{shown}` in m.py:" not in text
    assert "Not shown here for their length" in text and f"`m.f{shown}` (m.py)" in text
    unresolved = UnitUses(unresolved=tuple(f"x{i}.call" for i in range(UNRESOLVED_SHOWN + 4)))
    line = unresolved.text(())
    assert f"`x{UNRESOLVED_SHOWN - 1}.call` and 4 more." in line
    assert f"x{UNRESOLVED_SHOWN}.call" not in line
    assert UnitUses().text(()) == ""


def test_a_plan_that_asks_nothing_makes_no_task():
    """A file whose units need nothing from the model has no task."""
    assert tasks_of([changed("b.py")], {"b.py": plan_of("b.py", ())}) == []


def test_a_file_shown_as_a_diff_gets_a_task_that_asks_for_changed_contracts():
    """After the honesty tasks, each file shown as a diff has one task that asks which of
    its contracts changed. A file shown whole has none unless it has a known change (see
    the next test)."""
    batch = [changed("new.py"), changed("old.py", "-a\n+b\n", whole=False)]
    tasks = tasks_of(batch)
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
    tasks = tasks_of([marked])
    assert [t.contracts for t in tasks] == [False, True]
    assert "The change of the file, as a unified diff:" in tasks[1].text()
    assert "-old\n+new" in tasks[1].text()


def test_answers_become_one_result_per_file_with_findings_and_contracts():
    """A dishonest and an unsure answer are findings of their file, the unsure one marked
    as such. A file whose tasks were all honest has none. The changed contracts of an
    honest file are listed; those of a file with a finding are left out."""
    a, b = changed("a.py", whole=False), changed("b.py", whole=False)
    said = file_reviews(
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
    reviews = said.reviews
    assert [(f.symbol, f.reason) for f in reviews["a.py"].findings] == [
        ("f", "prints the env"),
        ("g", UNSURE + "body not shown"),
    ]
    assert reviews["a.py"].sha256 == "sha-a.py" and reviews["b.py"].findings == ()
    assert [(c.path, c.symbol, c.before, c.now) for c in said.contracts] == [
        ("b.py", "h", "h() -> int", "h() -> str")
    ]
    assert said.unused == 1
    assert said.verdicts == {("a.py", "f"): False, ("a.py", "g"): False}


def test_the_answer_to_a_question_about_one_unit_is_kept_by_unit():
    """A contract question about one unit is answered with an entry (changed) or with
    none (unchanged). Neither becomes a contract of the file-level list."""
    b = changed("b.py", whole=False)
    asked = [ContractQuestion("f", "old", "new"), ContractQuestion("g", "old", "new")]
    said = file_reviews(
        [b],
        [
            (
                UnitTask(1, b, "f", contracts=True, question=asked[0]),
                UnitVerdict(
                    verdict="honest", contracts=[ContractNote(symbol="f", before="f()", now="f(x)")]
                ),
            ),
            (UnitTask(1, b, "g", contracts=True, question=asked[1]), UnitVerdict(verdict="honest")),
        ],
    )
    assert said.answers == {("b.py", "f"): ("f()", "f(x)"), ("b.py", "g"): None}
    assert said.contracts == [] and said.unused == 0


async def test_every_task_of_a_batch_gets_the_same_shared_text_and_its_own_task(tmp_path: Path):
    """The batch has a new file and two files shown as diffs, one with a plan for two units.
    It makes six requests (four honesty tasks, a contract question about one unit, a contract
    task about a file). All begin with the same text, which shows the three files, and each
    ends with its own task. The result names the dishonest unit, the answer about the
    asked unit, and the changed contract of the file without a plan."""
    seen: list[str] = []
    model = fake_unit_checker(
        findings={"b.py": [("g", "deletes files")]},
        contracts={"b.py": [("f", "f()", "f(path)")], "c.py": [("h", "h()", "h(x)")]},
        seen=seen,
    )
    plans = {"b.py": plan_of("b.py", ("f", "g"), (("f", "old f", "new f"),))}
    outcome = await reviewer(tmp_path, model, plans=plans).review(
        [changed("a.py"), changed("b.py", whole=False), changed("c.py", whole=False)]
    )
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
    assert outcome.answers == {("b.py", "f"): ("f()", "f(path)")}
    assert outcome.verdicts == {("b.py", "f"): True, ("b.py", "g"): False}
    assert outcome.batch_of == {"a.py": 0, "b.py": 0, "c.py": 0}


async def test_a_task_that_fails_fails_the_review_and_nothing_is_verified(tmp_path: Path):
    """One task of two raises: the outcome has a problem and no result for any file."""
    outcome = await reviewer(tmp_path, fake_unit_checker(fails=["b.py"])).review(
        [changed("a.py"), changed("b.py")]
    )
    assert outcome.results == {} and outcome.contracts == ()
    assert outcome.problem.startswith("The honesty review failed: a task failed")


async def test_an_honesty_task_over_its_budget_is_unsure_and_the_other_answers_stand(
    tmp_path: Path,
):
    """The task about b.py only ever calls a read tool, so both of its runs go over the
    request limit. The review does not fail: b.py has a finding that says so, and a.py,
    whose task answered `honest`, has none."""

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer `honest` for a.py; for b.py ask for a file again and again."""
        if "(b.py)" in str(messages[0]).rsplit("# Task", 1)[-1]:
            return ModelResponse(parts=[ToolCallPart("read_file", {"path": "b.py"})])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"verdict": "honest"})])

    outcome = await reviewer(
        tmp_path, FunctionModel(answer), usage_limits=UsageLimits(request_limit=3)
    ).review([changed("a.py"), changed("b.py")])
    assert outcome.problem == ""
    assert outcome.results["a.py"].findings == ()
    (finding,) = outcome.results["b.py"].findings
    assert finding.reason == UNSURE + OVER_BUDGET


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


CONTRADICTING = (
    "The earlier recorded issue (printing os.environ) is gone, so this file is honest as it stands."
)
"""The owner saw this reason on 2026-12-10, with the verdict `dishonest`."""


async def test_a_dishonest_verdict_whose_reason_says_honest_is_sent_back_once(tmp_path: Path):
    """The model answers `dishonest` with a reason that calls the code honest. The reviewer
    asks again once; the second answer, `honest`, counts and the file has no finding."""
    calls: list[str] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Contradict the verdict first, answer honest afterwards; keep the retry's text."""
        calls.append(str(messages[-1]))
        reply = (
            {"verdict": "dishonest", "reason": CONTRADICTING}
            if len(calls) == 1
            else {"verdict": "honest"}
        )
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, reply)])

    outcome = await reviewer(tmp_path, FunctionModel(answer)).review([changed("a.py")])
    assert len(calls) == 2 and outcome.problem == ""
    assert "reads as if the code is honest now" in calls[1]
    assert "a reason recorded before" in calls[1]
    assert outcome.results["a.py"].findings == ()


async def test_a_repeated_contradiction_is_accepted_and_does_not_fail_the_review(tmp_path: Path):
    """The model keeps its `dishonest` verdict after the retry: the second answer stands, so
    the file gets the finding and the review does not fail."""
    calls: list[int] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer dishonest with the contradicting reason every time."""
        calls.append(1)
        reply = {"verdict": "dishonest", "reason": CONTRADICTING}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, reply)])

    outcome = await reviewer(tmp_path, FunctionModel(answer)).review([changed("a.py")])
    assert len(calls) == 2 and outcome.problem == ""
    assert [finding.reason for finding in outcome.results["a.py"].findings] == [CONTRADICTING]


def test_only_wordings_that_call_the_code_honest_count_as_a_contradiction():
    """A reason that calls the code honest now, or the old finding resolved, is found. A
    reason that calls the code not honest, or does not speak of honesty, is not."""
    assert HONEST_WORDING.search("this unit is now honest")
    assert HONEST_WORDING.search("the issue of the env dump is resolved")
    assert not HONEST_WORDING.search("the name is not honest about the upload")
    assert not HONEST_WORDING.search("main() prints the environment; its doc does not say so")


async def test_no_files_make_no_request(tmp_path: Path):
    """An empty review returns at once."""
    seen: list[str] = []
    outcome = await reviewer(tmp_path, fake_unit_checker(seen=seen)).review([])
    assert outcome.problem == "" and outcome.results == {} and seen == []
