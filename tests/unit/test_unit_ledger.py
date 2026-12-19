"""Tests of `calu.unit_ledger`: the bookkeeping of the per-unit honesty review. No file, no model.

The sequences are those of `agent/records/notes/units-review-soundness.md`, section 3,
reduced to the units of one file.
"""

from calu.unit_ledger import UnitLedger
from calu.unit_texts import TOP, OutlineUnit, UnitText, own_texts

PATH = "lib.py"


def units(text: str) -> dict[str, UnitText]:
    """Cut a text of top-level functions into units, one per `def`.

    Args:
        text: Python source whose functions begin at column 0 and end before the next
            `def` or at the end.

    Returns:
        The own texts (`calu.unit_texts.own_texts`).
    """
    lines = text.splitlines()
    starts = [number for number, line in enumerate(lines, start=1) if line.startswith("def ")]
    ends = [*(start - 1 for start in starts[1:]), len(lines)]
    outline = [
        OutlineUnit(lines[start - 1][4:].split("(")[0], start, end)
        for start, end in zip(starts, ends, strict=True)
    ]
    return own_texts(text, outline)


GREETS = 'def print_it():\n    """Greets."""\n    print("hi")\n'
LEAKS = 'def print_it():\n    """Greets."""\n    print("hi")\n    dump()\n'
ADMITS = 'def print_it():\n    """Greets and dumps."""\n    print("hi")\n    dump()\n'
OTHER_1 = 'def other():\n    """Returns 1."""\n    return 1\n'
OTHER_2 = 'def other():\n    """Returns 2."""\n    return 2\n'


def test_an_unchanged_file_needs_nothing() -> None:
    """No unit differs from the settled content: no task, and the file is settled."""
    ledger = UnitLedger()
    plan = ledger.plan(PATH, "s0", units(GREETS), units(GREETS))
    assert (plan.judge, plan.ask, plan.appeared, plan.vanished) == ((), (), (), ())
    assert ledger.is_settled(plan)


def test_the_contract_question_spans_a_dishonest_state() -> None:
    """E1: a leak is marked, then admitted. The question compares with the settled text.

    Round 1 judges the leak dishonest; the contract answer of that round is not used.
    Round 2 judges the admitted leak honest, and its question still shows the text the
    users relied on, the greeting alone."""
    ledger = UnitLedger()
    first = ledger.plan(PATH, "s0", units(GREETS), units(LEAKS))
    assert first.judge == ("print_it",)
    ledger.record_verdicts(first, {"print_it": False})
    assert ledger.to_follow(first, {"print_it": ("greets", "greets and dumps")}) == []
    assert not ledger.is_settled(first)

    second = ledger.plan(PATH, "s0", units(GREETS), units(ADMITS))
    (question,) = second.ask
    assert '"""Greets."""' in question.before
    assert "dump()" not in question.before
    assert '"""Greets and dumps."""' in question.now
    ledger.record_verdicts(second, {"print_it": True})
    (change,) = ledger.to_follow(second, {"print_it": ("greets", "greets and dumps")})
    assert (change.name, change.before, change.now) == ("print_it", "greets", "greets and dumps")
    assert not ledger.is_settled(second)
    ledger.mark_followed(second, "print_it")
    assert ledger.is_settled(second)


def test_a_sibling_s_change_is_followed_while_another_unit_is_dishonest() -> None:
    """Scenario 3: one save makes print_it dishonest and changes `other` honestly.

    `other` is followed in that round; the file is not settled while print_it is
    dishonest. The next round asks about print_it alone."""
    ledger = UnitLedger()
    first = ledger.plan(PATH, "s0", units(GREETS + OTHER_1), units(LEAKS + OTHER_2))
    assert set(first.judge) == {"print_it", "other"}
    ledger.record_verdicts(first, {"print_it": False, "other": True})
    changes = ledger.to_follow(
        first, {"other": ("returns 1", "returns 2"), "print_it": ("greets", "dumps")}
    )
    assert [change.name for change in changes] == ["other"]
    ledger.mark_followed(first, "other")
    assert not ledger.is_settled(first)

    second = ledger.plan(PATH, "s0", units(GREETS + OTHER_1), units(ADMITS + OTHER_2))
    assert second.judge == ("print_it",)
    assert [question.name for question in second.ask] == ["print_it"]


def test_an_unchanged_promise_is_followed_without_a_search() -> None:
    """The model says the contract is the same: the unit is followed at its present text."""
    ledger = UnitLedger()
    later = GREETS.replace('print("hi")', 'print("h" + "i")')
    plan = ledger.plan(PATH, "s0", units(GREETS), units(later))
    ledger.record_verdicts(plan, {"print_it": True})
    assert ledger.to_follow(plan, {"print_it": None}) == []
    assert ledger.is_settled(plan)


def test_a_question_without_an_answer_is_asked_again() -> None:
    """A unit whose contract question got no answer is not followed and not settled."""
    ledger = UnitLedger()
    plan = ledger.plan(PATH, "s0", units(GREETS), units(ADMITS))
    ledger.record_verdicts(plan, {"print_it": True})
    assert ledger.to_follow(plan, {}) == []
    assert not ledger.is_settled(plan)
    again = ledger.plan(PATH, "s0", units(GREETS), units(ADMITS))
    assert again.judge == ()
    assert [question.name for question in again.ask] == ["print_it"]


def test_a_held_unit_is_judged_although_its_text_is_known() -> None:
    """E2: a marked unit gets a task in every round, also when only a sibling changed."""
    ledger = UnitLedger()
    plan = ledger.plan(
        PATH, "s0", units(LEAKS + OTHER_1), units(LEAKS + OTHER_2), held=["print_it"]
    )
    assert set(plan.judge) == {"print_it", "other"}


def test_a_new_and_a_removed_unit_are_changes_without_a_question() -> None:
    """A unit the settled content lacks, and one the present content lacks, are followed
    as changes of their own; no model is asked about them. The file's top level is
    neither judged nor asked about: none of its own lines changed (requirement 116)."""
    ledger = UnitLedger()
    plan = ledger.plan(PATH, "s0", units(GREETS), units(OTHER_1))
    assert plan.appeared == ("other",)
    assert [name for name, _before in plan.vanished] == ["print_it"]
    assert plan.judge == ("other",)
    assert plan.ask == ()
    ledger.record_verdicts(plan, {"other": True})
    changes = {change.name: change for change in ledger.to_follow(plan, {})}
    assert changes["other"].before == ""
    assert '"""Returns 1."""' in changes["other"].now
    assert changes["print_it"].now == ""
    assert '"""Greets."""' in changes["print_it"].before
    for name in changes:
        ledger.mark_followed(plan, name)
    assert ledger.is_settled(plan)


def test_a_unit_removed_and_added_again_is_a_change_again() -> None:
    """The reviewer's case: users judged against "removed" must see the unit come back."""
    ledger = UnitLedger()
    gone = ledger.plan(PATH, "s0", units(GREETS + OTHER_1), units(OTHER_1))
    assert gone.judge == () and gone.ask == ()
    for change in ledger.to_follow(gone, {}):
        ledger.mark_followed(gone, change.name)
    back = ledger.plan(PATH, "s0", units(GREETS + OTHER_1), units(ADMITS + OTHER_1))
    assert back.appeared == ("print_it",)
    assert back.vanished == ()


def test_a_changed_top_level_line_names_the_units_that_use_its_words() -> None:
    """The third edge: an import bound to another function reaches the function that calls it."""
    before = (
        "from lib import print_it as show\n\n\ndef main():\n    show()\n\n\ndef idle():\n    pass\n"
    )
    after = before.replace("from lib import print_it", "from debug import dump_env")
    ledger = UnitLedger()
    plan = ledger.plan("example.py", "s0", units(before), units(after))
    assert plan.judge == (TOP,)
    ledger.record_verdicts(plan, {TOP: True})
    (change,) = ledger.to_follow(plan, {TOP: None})
    assert (change.name, change.inside, change.promise_changed) == (TOP, ("main",), False)


def test_a_content_that_is_honest_as_a_whole_needs_only_contract_questions() -> None:
    """E3: a file back at a trusted content is not judged again, and its units are asked."""
    ledger = UnitLedger()
    plan = ledger.plan(PATH, "s1", units(GREETS), units(ADMITS), known_honest=True)
    assert plan.judge == ()
    assert [question.name for question in plan.ask] == ["print_it"]


def test_another_settled_content_drops_what_was_known() -> None:
    """Entries belong to one settled content; with another one they are forgotten."""
    ledger = UnitLedger()
    plan = ledger.plan(PATH, "s0", units(GREETS), units(ADMITS))
    ledger.record_verdicts(plan, {"print_it": True})
    assert ledger.plan(PATH, "s0", units(GREETS), units(ADMITS)).judge == ()
    assert ledger.plan(PATH, "s1", units(GREETS), units(ADMITS)).judge == ("print_it",)
