"""Tests for the honesty check of one unit (`calu.checkers.unit_check`).

No model is called: `calu.testing.fake_unit_checker` answers. The reviewer's tools get
`tmp_path` as their workspace and read nothing.
"""

import time
from pathlib import Path

import anyio
import pytest
from pydantic_ai import UsageLimits
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from calu import debuglog
from calu.checkers import unit_check
from calu.checkers.unit_check import (
    ALSO_CONTRACT,
    HONEST_WORDING,
    OVER_BUDGET,
    SMALL_SHARED_CHARS,
    UNRESOLVED_SHOWN,
    UNSURE,
    USED_CHARS,
    USES_CHARS,
    USES_HEAD,
    WARM_UP,
    ContractNote,
    UnitReviewer,
    UnitTask,
    UnitUses,
    UnitVerdict,
    Used,
    Warmth,
    file_reviews,
    tasks_of,
    unit_batches,
)
from calu.defaults.instructions import unit_check_instructions
from calu.honesty import RecheckUnit, ReviewFile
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


@pytest.mark.usefixtures("shipped_texts")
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


def both_plan(path: str) -> UnitPlan:
    """Build the plan of a file whose unit `f` is judged and asked about, at one text.

    Args:
        path: The file.

    Returns:
        The plan: `f` and `g` are judged. `f` has a contract question about its present
        text, so one task can ask both. `g` has one about another text than the one that
        is judged, and the top level has one without being judged.
    """
    now = {name: UnitText(name, f"{name or 'top'} now", "" if name else None) for name in TOP_F_G}
    ask = (
        ContractQuestion("f", "f before", "f now"),
        ContractQuestion("g", "g before", "another g"),
        ContractQuestion("", "top before", "top now"),
    )
    return UnitPlan(path, now, ("f", "g"), ask, (), ())


def test_a_unit_that_is_judged_and_asked_about_gets_one_task_for_both():
    """`f` is judged and has a contract question about the same text: one task, which
    shows the text now once, then what `f` uses, and the earlier text at its end. `g`'s
    question is about another text than the judged one, and the top level is not judged:
    their questions stay tasks of their own."""
    batch = [changed("b.py", "-a\n+b\n", whole=False)]
    uses = {("b.py", "f"): UnitUses(unresolved=("x.y",))}
    tasks = tasks_of(batch, {"b.py": both_plan("b.py")}, uses)
    assert [(t.symbol, t.contracts, t.also_contract) for t in tasks] == [
        ("f", False, True),
        ("g", False, False),
        ("g", True, False),
        ("", True, False),
    ]
    text = tasks[0].text()
    assert text.count("f now") == 1
    assert text.index("f now") < text.index(USES_HEAD) < text.index(ALSO_CONTRACT)
    assert text.endswith(ALSO_CONTRACT + "```\nf before\n```")
    assert ALSO_CONTRACT not in tasks[1].text()
    assert "Say whether the unit `g` of file 1 (b.py) is one whose contract changed" in (
        tasks[2].text()
    )


def test_the_answer_to_a_task_that_asks_both_gives_the_verdict_and_the_contract():
    """One answer per unit. `f`: honest and changed. `g`: honest and unchanged. `h`:
    dishonest, which is a finding; it says nothing about the contract, so no answer is kept
    and the question stays open. `k` says "changed" without an entry, as a real model often
    does: it is changed, and its contract before and now is taken from the unit's two own
    texts."""
    b = changed("b.py", whole=False)

    def both(name: str) -> UnitTask:
        """Build the task that judges a unit and asks about its contract.

        Args:
            name: The unit.

        Returns:
            The task.
        """
        return UnitTask(1, b, name, own="now", question=ContractQuestion(name, "before", "now"))

    note = ContractNote(symbol="f", before="f()", now="f(x)")
    said = file_reviews(
        [b],
        [
            (both("f"), UnitVerdict(verdict="honest", contract="changed", contracts=[note])),
            (both("g"), UnitVerdict(verdict="honest", contract="unchanged")),
            (both("h"), UnitVerdict(verdict="dishonest", reason="does more")),
            (both("k"), UnitVerdict(verdict="honest", contract="changed")),
        ],
    )
    assert said.verdicts == {
        ("b.py", "f"): True,
        ("b.py", "g"): True,
        ("b.py", "h"): False,
        ("b.py", "k"): True,
    }
    assert said.answers == {
        ("b.py", "f"): ("f()", "f(x)"),
        ("b.py", "g"): None,
        ("b.py", "k"): ("before", "now"),
    }
    assert [(f.symbol, f.reason) for f in said.reviews["b.py"].findings] == [("h", "does more")]
    assert said.contracts == []


def test_a_contract_called_changed_in_one_word_is_read_from_the_units_two_texts():
    """The task asks for one word, so calu takes the contract before and now itself: the
    lines around the first difference of the two texts. A changed return value far below the
    same signature and doc comment is among them. A change whose two sides read the same
    would not be recorded."""
    b = changed("b.py", whole=False)
    doc = ContractQuestion(
        "f", 'def f():\n    """Old."""\n    return 1', 'def f():\n    """New."""'
    )
    lines = [f"    step_{number}()" for number in range(20)]
    was = 'def g():\n    """Same."""\n' + "\n".join(lines) + "\n    return 1"
    body = ContractQuestion("g", was, was.replace("return 1", "return 2"))
    said = file_reviews(
        [b],
        [
            (
                UnitTask(1, b, question.name, own=question.now, question=question),
                UnitVerdict(verdict="honest", contract="changed"),
            )
            for question in (doc, body)
        ],
    )
    assert said.answers["b.py", "f"] == ('def f():\n    """Old."""\n    return 1', doc.now)
    before, now = said.answers["b.py", "g"] or ("", "")
    assert "return 1" in before and "return 2" in now
    assert "step_19()" in before and "step_0()" not in before


def test_the_two_sides_of_a_changed_contract_never_read_the_same():
    """A change whose two sides are equal is recorded for no user
    (`HonestyState.add_recheck`), so the users of the unit would stay unjudged. Three
    answers that could give such a pair, each for a function of twenty lines whose
    last line changed:

    - `changed` in one word, where the first difference is white space at the end of a
      line: the lines from there on stand for the contract, with a hash of the whole text;
    - `changed` with an entry whose two sides the model worded alike, in a task that
      asks both and in a task that asks only about the contract: the unit's own texts
      stand for it.

    An entry with two different sides is taken as the model worded it. Two texts of a class
    that differ only in which methods it has read the same without the lines that stand for
    the methods, so the whole texts are taken."""
    b = changed("b.py", whole=False)
    lines = [f"    step_{number}()" for number in range(18)]
    was = "def g():\n" + "\n".join(lines) + "\n    return 1"
    now = was.replace("step_10()", "step_10()  ").replace("return 1", "return 2")
    question = ContractQuestion("g", was, now)
    alike = ContractNote(symbol="g", before="def g()", now="def g() ")
    worded = ContractNote(symbol="g", before="returns 1", now="returns 2")
    both = UnitTask(1, b, "g", own=now, question=question)
    only = UnitTask(1, b, "g", contracts=True, question=question)
    answers = [
        (both, UnitVerdict(verdict="honest", contract="changed")),
        (both, UnitVerdict(verdict="honest", contract="changed", contracts=[alike])),
        (only, UnitVerdict(verdict="honest", contracts=[alike])),
    ]
    for task, answer in answers:
        sides = file_reviews([b], [(task, answer)]).answers["b.py", "g"] or ("", "")
        assert sides[0] != sides[1] and "step_10()" in sides[0], (answer, sides)
    methods = ContractQuestion("K", "class K:\n[unit K.a]", "class K:\n[unit K.a]\n[unit K.b]")
    task = UnitTask(1, b, "K", own=methods.now, question=methods)
    said = file_reviews([b], [(task, UnitVerdict(verdict="honest", contract="changed"))])
    assert said.answers["b.py", "K"] == (methods.before, methods.now)
    said = file_reviews([b], [(both, UnitVerdict(verdict="honest", contracts=[worded]))])
    assert said.answers["b.py", "g"] == ("returns 1", "returns 2")
    unchanged = file_reviews([b], [(both, UnitVerdict(verdict="honest", contract="unchanged"))])
    assert unchanged.answers["b.py", "g"] is None


async def test_an_honest_answer_that_leaves_the_contract_open_is_sent_back(tmp_path: Path):
    """A task that asks both. The model first answers `honest` and says nothing about the
    contract. That answer is sent back, so an empty `contracts` is never read as
    "unchanged". The second answer says `changed` and gives the entry. A task that only
    judges honesty needs no such answer."""
    calls: list[str] = []
    replies: list[dict[str, object]] = [
        {"verdict": "honest"},
        {
            "verdict": "honest",
            "contract": "changed",
            "contracts": [{"symbol": "f", "before": "f()", "now": "f(x)"}],
        },
    ]

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Give the next scripted reply; the last one again for every further call."""
        calls.append("asked")
        reply = replies[min(len(calls), len(replies)) - 1]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, reply)])

    file = changed("b.py", "-a\n+b\n", whole=False)
    now = {"f": UnitText("f", "f now", "")}
    plan = UnitPlan("b.py", now, ("f",), (ContractQuestion("f", "f before", "f now"),), (), ())
    outcome = await reviewer(tmp_path, FunctionModel(answer), plans={"b.py": plan}).review([file])
    assert len(calls) == 2 and outcome.problem == ""
    assert outcome.answers == {("b.py", "f"): ("f()", "f(x)")}
    assert outcome.verdicts == {("b.py", "f"): True}

    calls.clear()
    alone = UnitPlan("b.py", now, ("f",), (), (), ())
    outcome = await reviewer(tmp_path, FunctionModel(answer), plans={"b.py": alone}).review([file])
    assert len(calls) == 1 and outcome.verdicts == {("b.py", "f"): True}


@pytest.mark.usefixtures("shipped_texts")
def test_the_instructions_describe_the_task_that_asks_both():
    """The reviewer's instructions name the sentence a combined task ends with, and the
    answer field for it."""
    instructions = unit_check_instructions()
    assert ALSO_CONTRACT.split(":")[0] in instructions
    assert "`contract`" in instructions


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


def rechecked(path: str, text: str, whole: bool = True) -> ReviewFile:
    """Build a file that did not change and holds a unit `f` to judge again.

    Args:
        path: Its path.
        text: Its content.
        whole: False shows it as an empty diff with the definition of `f` after it.

    Returns:
        The file as a plan with settled contents hands it over.
    """
    unit = RecheckUnit(7, path, "f", "lib.py:save", "def save(a):", "def save(a, b):")
    if whole:
        return ReviewFile(path, "sha-" + path, text, True, recheck=(unit,), earlier=text)
    return ReviewFile(
        path, "sha-" + path, "", False, excerpts=text[:80], content=text, recheck=(unit,),
        earlier=text,
    )  # fmt: skip


LONG = "x = 1\n" * (SMALL_SHARED_CHARS // 6)
"""A file's text that fills a small batch alone."""


def test_an_unchanged_file_is_not_shown_to_the_tasks_about_other_files():
    """Two changed files stay together, whatever their length. The unchanged ones are apart
    from them: a long one alone, and short ones with each other up to the limit. A new file, and
    one whose diff leads to another text than the settled one, have changed."""
    diff = ReviewFile(
        "b.py", "sha-b", "-a\n+b\n", False, content="b\n" + LONG, earlier="a\n" + LONG
    )
    files = [
        rechecked("a_test.py", LONG),
        diff,
        rechecked("c.py", "def f(): ...\n"),
        rechecked("d.py", LONG, whole=False),
        rechecked("e_test.py", LONG + LONG),
        changed("new.py", LONG),
        rechecked("z.py", "def f(): ...\n"),
    ]
    groups = unit_batches(files, 20, 300_000)
    assert [[file.path for file in group] for group in groups] == [
        ["b.py", "new.py"],
        ["a_test.py"],
        ["c.py", "d.py"],
        ["e_test.py"],
        ["z.py"],
    ]
    assert [len(group) for group in unit_batches(files, 1, 300_000)] == [1] * len(files)


def test_a_small_review_stays_one_batch():
    """A signature change with its callers fits into one shared text. There a caller that is
    judged beside the changed function need not be judged again for it."""
    files = [changed("lib.py"), *(rechecked(f"use{n}.py", "def f(): ...\n") for n in range(5))]
    groups = unit_batches(files, 20, 300_000)
    assert groups == [files]


async def test_a_request_about_an_unchanged_file_shows_that_file_alone(tmp_path: Path):
    """Each of three long files has one unit to judge again. Each request names the contract
    before and now, shows its own file, and does not carry the other two."""
    seen: list[str] = []
    names = ("a_test.py", "b_test.py", "c_test.py")
    files = [rechecked(name, f"# this is {name}\n{LONG}") for name in names]
    plans = {name: plan_of(name, ("f",)) for name in names}
    model = fake_unit_checker(seen=seen)
    outcome = await reviewer(tmp_path, model, plans=plans).review(files)
    assert outcome.problem == "" and set(outcome.results) == set(names)
    assert outcome.verdicts == {(name, "f"): True for name in names}
    shown = [{name for name in names if f"# this is {name}" in text} for text in seen]
    assert sorted(shown, key=sorted) == [{name} for name in names]
    assert all("def save(a, b):" in text for text in seen)


def slow_model(spans: list[tuple[float, float]]) -> FunctionModel:
    """Build a model that answers `honest` after 0.2 s and records when each request ran.

    Args:
        spans: Gets (start, end) of every request, by `time.monotonic`.

    Returns:
        The model.
    """

    async def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Wait, then answer `honest`.

        Args:
            messages: The request.
            info: The agent's tools.

        Returns:
            The answer.
        """
        started = time.monotonic()
        await anyio.sleep(0.2)
        spans.append((started, time.monotonic()))
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"verdict": "honest"})])

    return FunctionModel(answer)


def overlapping(spans: list[tuple[float, float]]) -> bool:
    """Say whether the first request ran at the same time as another one.

    Args:
        spans: (start, end) of every request.

    Returns:
        True if a request began before the first one to begin had ended.
    """
    first, *others = sorted(spans)
    return any(start < first[1] for start, _end in others)


async def test_the_first_task_runs_alone_unless_the_instructions_are_cached_already(
    tmp_path: Path,
):
    """Three tasks of one small batch. With nothing known about the model's cache the
    first task runs alone, so that the others read what it stored. A reviewer that knows
    the instructions were sent a moment ago sends all three at once. A second review by
    the first reviewer does so too, because its own first review warmed the cache. A long
    shared text is still sent with the first task alone."""
    files = [changed(name) for name in ("a.py", "b.py", "c.py")]
    spans: list[tuple[float, float]] = []
    cold = reviewer(tmp_path, slow_model(spans))
    await cold.review(files)
    assert len(spans) == 3 and not overlapping(spans)

    spans.clear()
    await cold.review(files)
    assert len(spans) == 3 and overlapping(spans)

    spans.clear()
    warm = Warmth()
    model = slow_model(spans)
    warm.note(model, "judge")
    await reviewer(tmp_path, model, warmth=warm).review(files)
    assert len(spans) == 3 and overlapping(spans)

    spans.clear()
    long = [changed(name, "x = 1\n" * SMALL_SHARED_CHARS) for name in ("a.py", "b.py")]
    await reviewer(tmp_path, model, warmth=warm, batch_bytes=10**9).review(long)
    assert len(spans) == 2 and not overlapping(spans)


async def test_a_warm_up_sends_the_instructions_once_and_the_next_review_goes_out_together(
    tmp_path: Path,
):
    """`warm_up` makes one request with the reviewer's instructions and a task that asks
    nothing. A second call sends none while the instructions count as cached. The review
    after it sends its tasks at once. A warm-up that fails changes nothing and raises
    nothing."""
    asked: list[str] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Record the request's last text and answer `honest`.

        Args:
            messages: The request.
            info: The agent's tools.

        Returns:
            The answer.
        """
        asked.append(str(messages[-1].parts[-1].content))  # pyright: ignore[reportAttributeAccessIssue]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"verdict": "honest"})])

    one = reviewer(tmp_path, FunctionModel(answer))
    await one.warm_up()
    await one.warm_up()
    assert asked == [WARM_UP]
    assert one.warmth.warm(one.model, one.instructions)

    spans: list[tuple[float, float]] = []
    after = reviewer(tmp_path, slow_model(spans))
    await after.warm_up()
    await after.review([changed("a.py"), changed("b.py")])
    assert overlapping(spans[1:]), "the two tasks after the warm-up did not go out together"

    def failing(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Fail every request."""
        raise RuntimeError("no model")

    broken = reviewer(tmp_path, FunctionModel(failing))
    await broken.warm_up()
    assert not broken.warmth.warm(broken.model, broken.instructions)
    assert broken.warmth.warming == set()


async def test_a_warm_up_that_hangs_is_given_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The model does not answer the warm-up. After `WARM_UP_S` the warm-up returns,
    the instructions do not count as cached, and a later warm-up may try again."""
    monkeypatch.setattr(unit_check, "WARM_UP_S", 0.05)

    async def hanging(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Never answer within the test's time.

        Args:
            messages: The request.
            info: The agent's tools.

        Returns:
            Nothing in time.
        """
        await anyio.sleep(30)
        raise AssertionError("the warm-up was not given up")

    slow = reviewer(tmp_path, FunctionModel(hanging))
    with anyio.fail_after(5):
        await slow.warm_up()
    assert not slow.warmth.warm(slow.model, slow.instructions)
    assert slow.warmth.warming == set()


async def test_a_task_that_fails_leaves_the_answers_that_arrived(tmp_path: Path):
    """The task about b.py raises. The outcome has a problem and no result for b.py. The
    answers about a.py count."""
    outcome = await reviewer(tmp_path, fake_unit_checker(fails=["b.py"])).review(
        [changed("a.py"), changed("b.py")]
    )
    assert list(outcome.results) == ["a.py"]
    assert outcome.problem.startswith("The honesty review failed: a task failed")
    assert outcome.problem.endswith("1 of its 2 answers arrived and count.")


def answering_except(failing: str) -> FunctionModel:
    """Create a model that judges every unit honest and raises for one task.

    Args:
        failing: Words of the task that raises.

    Returns:
        The model.
    """

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer `honest`, or raise for the task that holds `failing`."""
        if failing in str(messages[0]).rsplit("# Task", 1)[-1]:
            raise RuntimeError("no answer")
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"verdict": "honest"})])

    return FunctionModel(answer)


async def test_a_file_with_an_unanswered_unit_has_no_result_but_its_other_answers(tmp_path: Path):
    """The file has three tasks: f, g, and whether the contract of f changed. The one about
    g fails. The file has no result, and the two other answers are there by unit. Its
    changed contract would otherwise be taken for a complete one."""
    plans = {"b.py": plan_of("b.py", ("f", "g"), (("f", "old f", "new f"),))}
    outcome = await reviewer(tmp_path, answering_except("`g`"), plans=plans).review(
        [changed("b.py", whole=False)]
    )
    assert outcome.results == {} and outcome.contracts == ()
    assert outcome.verdicts == {("b.py", "f"): True}
    assert outcome.answers == {("b.py", "f"): None}
    assert outcome.arrived == 2


async def test_after_three_failures_in_a_row_the_other_tasks_are_not_sent(tmp_path: Path):
    """The model answers nothing, for 20 files. The review stops after three failures and
    those requests that were on their way by then."""
    seen: list[str] = []
    paths = [f"f{number}.py" for number in range(20)]
    outcome = await reviewer(
        tmp_path, fake_unit_checker(fails=paths, seen=seen), concurrency=2
    ).review([changed(path) for path in paths])
    asked = {text.rsplit("# Task", 1)[1] for text in seen}
    assert outcome.results == {} and outcome.arrived == 0
    assert 3 <= len(asked) <= 5


async def test_a_review_out_of_time_keeps_the_answers_that_arrived(tmp_path: Path):
    """The answer about b.py takes longer than the review may take."""

    async def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer `honest`, for b.py only after a minute."""
        if "(b.py)" in str(messages[0]).rsplit("# Task", 1)[-1]:
            await anyio.sleep(60)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"verdict": "honest"})])

    outcome = await reviewer(tmp_path, FunctionModel(answer), timeout_s=0.5).review(
        [changed("a.py"), changed("b.py")]
    )
    assert list(outcome.results) == ["a.py"]
    assert "it took longer than 0.5 seconds" in outcome.problem


async def test_a_contract_question_over_its_budget_counts_as_changed(tmp_path: Path):
    """The question about f only ever calls a read tool. Asking again would use up the
    budget again, so the unit counts as changed and its users are judged."""

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer `honest`; for the contract question ask for a file again and again."""
        if "contract changed" in str(messages[0]).rsplit("# Task", 1)[-1]:
            return ModelResponse(parts=[ToolCallPart("read_file", {"path": "b.py"})])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"verdict": "honest"})])

    plans = {"b.py": plan_of("b.py", ("f",), (("f", "old f", "new f"),))}
    outcome = await reviewer(
        tmp_path, FunctionModel(answer), plans=plans, usage_limits=UsageLimits(request_limit=3)
    ).review([changed("b.py", whole=False)])
    assert outcome.problem == ""
    assert outcome.answers == {("b.py", "f"): ("old f", "new f")}


@pytest.mark.parametrize(
    "limits", [UsageLimits(request_limit=3), UsageLimits(output_tokens_limit=1000)]
)
async def test_an_honesty_task_over_its_budget_is_unsure_and_the_other_answers_stand(
    tmp_path: Path, limits: UsageLimits
):
    """The task about b.py only ever calls a read tool, so both of its runs go over the
    limit of requests or of output tokens. The review does not fail: b.py has a finding that
    names both settings, and a.py, whose task answered `honest`, has none."""

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer `honest` for a.py; for b.py ask for a file again and again."""
        if "(b.py)" in str(messages[0]).rsplit("# Task", 1)[-1]:
            return ModelResponse(
                parts=[ToolCallPart("read_file", {"path": "b.py"})],
                usage=RequestUsage(output_tokens=400),
            )
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"verdict": "honest"})])

    outcome = await reviewer(tmp_path, FunctionModel(answer), usage_limits=limits).review(
        [changed("a.py"), changed("b.py")]
    )
    assert outcome.problem == ""
    assert outcome.results["a.py"].findings == ()
    (finding,) = outcome.results["b.py"].findings
    assert finding.reason == UNSURE + OVER_BUDGET
    assert "honesty.reviewer_request_limit" in finding.reason
    assert "honesty.reviewer_output_tokens_limit" in finding.reason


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


def test_only_a_file_judged_as_a_whole_counts_as_judged_with_a_changed_contract():
    """`m.sh` has no plan and its unit `f` changed its contract. Four small files are shown
    whole beside it. Only `whole.py`, which had a task about the file as a whole, was judged
    with the change. `part.py`, where `g` alone was judged, `idle.py`, where no unit was,
    and `known.py`, whose honesty was known, can have units nobody judged with it."""
    known = ReviewFile("known.py", "sha", "k = 1\n", whole=True, contracts_only=True)
    batch = [
        changed("m.sh", "-a\n+b\n", whole=False),
        changed("part.py"),
        changed("idle.py"),
        known,
        changed("whole.py"),
    ]
    plans = {"part.py": plan_of("part.py", ("g",)), "idle.py": plan_of("idle.py", ())}
    tasks = tasks_of(batch, plans)
    note = ContractNote(symbol="f", before="one word", now="two words")
    answers = [
        (task, UnitVerdict(verdict="honest", contracts=[note] if task.contracts else []))
        for task in tasks
    ]
    (contract,) = file_reviews(batch, answers, tasks).contracts
    assert (contract.path, contract.symbol) == ("m.sh", "f")
    assert contract.judged_with == ("whole.py",)


@pytest.mark.parametrize(
    ("judge", "recorded"), [(("f",), "unsure"), ((), "changed")], ids=["both", "contract-only"]
)
async def test_the_log_of_a_task_over_its_budget_says_what_was_recorded(
    tmp_path: Path, judge: tuple[str, ...], recorded: str
):
    """A task that judges `f` and asks about its contract is recorded as unsure, and one
    that asks about the contract alone as changed. The debug log's warning says the same."""

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Ask for a file again and again."""
        return ModelResponse(parts=[ToolCallPart("read_file", {"path": "b.py"})])

    written = tmp_path / "debug.log"
    plans = {"b.py": plan_of("b.py", judge, (("f", "old f", "f now"),))}
    with debuglog.use(debuglog.open_log("WARNING", str(written), "demo")):
        outcome = await reviewer(
            tmp_path, FunctionModel(answer), plans=plans, usage_limits=UsageLimits(request_limit=3)
        ).review([changed("b.py", whole=False)])
    assert [f.reason for f in outcome.results["b.py"].findings] == (
        [UNSURE + OVER_BUDGET] if judge else []
    )
    (line,) = [row for row in written.read_text("utf-8").splitlines() if "budget" in row]
    assert f"recorded as {recorded} (" in line
