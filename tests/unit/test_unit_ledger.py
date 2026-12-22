"""Tests of `calu.unit_ledger`: the bookkeeping of the per-unit honesty review. No file, no model.

The sequences are those of `agent/records/notes/units-review-soundness.md`, section 3,
reduced to the units of one file.
"""

from dataclasses import replace

from calu.unit_ledger import UnitLedger, excerpts
from calu.unit_texts import TOP, OutlineUnit, UnitText, own_texts

PATH = "lib.py"


def units(text: str, *binds: str) -> dict[str, UnitText]:
    """Cut a text of top-level functions into units, one per `def`.

    Args:
        text: Python source whose functions begin at column 0 and end before the next
            `def` or at the end.
        binds: The names the top level binds.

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
    return own_texts(text, [OutlineUnit(TOP, 0, 0, binds=frozenset(binds)), *outline])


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
    as changes of their own; no model is asked about them."""
    ledger = UnitLedger()
    plan = ledger.plan(PATH, "s0", units(GREETS), units(OTHER_1))
    assert plan.appeared == ("other",)
    assert [name for name, _before in plan.vanished] == ["print_it"]
    assert [question.name for question in plan.ask] == [TOP]
    ledger.record_verdicts(plan, {"other": True, TOP: True})
    changes = {change.name: change for change in ledger.to_follow(plan, {TOP: None})}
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
    ledger.record_verdicts(gone, {TOP: True})
    for change in ledger.to_follow(gone, {TOP: None}):
        ledger.mark_followed(gone, change.name)
    back = ledger.plan(PATH, "s0", units(GREETS + OTHER_1), units(ADMITS + OTHER_1))
    assert back.appeared == ("print_it",)
    assert back.vanished == ()


def test_a_changed_top_level_line_names_the_units_that_use_what_it_binds() -> None:
    """The third edge: an import bound to another function reaches the function that calls it."""
    before = (
        "from lib import print_it as show\n\n\ndef main():\n    show()\n\n\ndef idle():\n    pass\n"
    )
    after = before.replace("from lib import print_it", "from debug import dump_env")
    ledger = UnitLedger()
    plan = ledger.plan("example.py", "s0", units(before, "show"), units(after, "show"))
    assert plan.judge == (TOP,)
    ledger.record_verdicts(plan, {TOP: True})
    (change,) = ledger.to_follow(plan, {TOP: None})
    assert (change.name, change.inside, change.promise_changed) == (TOP, ("main",), False)


def test_an_import_from_elsewhere_that_means_the_same_reaches_nobody() -> None:
    """`show` and `LIMIT` stand in changed import lines. codalu says that `show` means the
    same as before (requirement 126), so `main` keeps its verdict; `LIMIT` means something
    else, so `bound` does not. A constant is no import, whatever codalu says about it."""
    before = (
        "from lib import print_it as show\nfrom lib import LIMIT\nSIZE = 1\n\n\n"
        "def main():\n    show()\n\n\ndef bound():\n    return LIMIT\n\n\n"
        "def size():\n    return SIZE\n"
    )
    after = before.replace("from lib", "from text").replace("SIZE = 1", "SIZE = 2")

    def cut(text: str) -> dict[str, UnitText]:
        """Cut a text, with the names its top level binds and imports.

        Args:
            text: The text.

        Returns:
            Its units.
        """
        found = units(text, "show", "LIMIT", "SIZE")
        return found | {TOP: replace(found[TOP], imports=frozenset({"show", "LIMIT"}))}

    def reached(other: set[str] | None, drifted: bool = False) -> tuple[str, ...]:
        """Follow the changed top level.

        Args:
            other: The names that mean something else now; None if that is not known.
            drifted: Whether the users of the top level know another text of it than the
                settled one.

        Returns:
            The units that are to be judged again.
        """
        ledger = UnitLedger()
        if drifted:
            ledger.plan(PATH, "s0", cut(before), cut(before))
            ledger.followed[PATH, TOP] = "from old import print_it as show\n"
        plan = ledger.plan(PATH, "s0", cut(before), cut(after))
        assert plan.drifted == ({TOP} if drifted else set())
        ledger.record_verdicts(plan, {TOP: True})
        (change,) = ledger.to_follow(plan, {TOP: None}, other)
        return change.inside

    assert reached({"LIMIT"}) == ("bound", "size")
    assert reached(set()) == ("size",)
    assert reached(None) == ("main", "bound", "size")
    assert reached(set(), drifted=True) == ("main", "bound", "size")


def test_a_content_that_is_honest_as_a_whole_needs_only_contract_questions() -> None:
    """E3: a file back at a trusted content is not judged again, and its units are asked."""
    ledger = UnitLedger()
    plan = ledger.plan(PATH, "s1", units(GREETS), units(ADMITS), known_honest=True)
    assert plan.judge == ()
    assert [question.name for question in plan.ask] == ["print_it"]


def edited(
    before: str, after: str, *answered: str
) -> tuple[dict[str, UnitText], dict[str, UnitText], tuple[str, ...]]:
    """Describe an edit the gate judged, as `UnitLedger.plan` takes it.

    Args:
        before: The file's text before the edit.
        after: Its text after it.
        answered: The units the honesty checker answered for.

    Returns:
        The units before, the units after, and the names.
    """
    return units(before), units(after), answered


def test_an_answered_edit_leaves_no_question() -> None:
    """Two edits in a row, each answered for the unit it changed: nothing to ask."""
    ledger = UnitLedger()
    steps = [
        edited(GREETS + OTHER_1, ADMITS + OTHER_1, "print_it"),
        edited(ADMITS + OTHER_1, ADMITS + OTHER_2, "other"),
    ]
    plan = ledger.plan(
        PATH, "s0", units(GREETS + OTHER_1), units(ADMITS + OTHER_2), known_honest=True, edits=steps
    )
    assert plan.ask == ()
    assert ledger.to_follow(plan, {}) == []
    assert ledger.is_settled(plan)


def test_an_answered_edit_of_a_constant_still_reaches_the_units_that_use_it() -> None:
    """The check of the edit says that the module's contract is unchanged, and no question
    is left. `main` uses the constant, and it was judged with the old value."""
    main = "\n\ndef main():\n    return LIMIT\n\n\ndef idle():\n    pass\n"
    before, after = units("LIMIT = 1" + main, "LIMIT"), units("LIMIT = 2" + main, "LIMIT")
    ledger = UnitLedger()
    plan = ledger.plan(PATH, "s0", before, after, known_honest=True, edits=[(before, after, [TOP])])
    assert plan.ask == () and [question.name for question in plan.told] == [TOP]
    (change,) = ledger.to_follow(plan, {})
    assert (change.name, change.inside, change.promise_changed) == (TOP, ("main",), False)
    assert not ledger.is_settled(plan)
    ledger.mark_followed(plan, TOP)
    assert ledger.is_settled(plan)


def test_excerpts_show_the_difference_and_tell_two_long_texts_apart() -> None:
    """Both texts differ in line 41 of 60. The excerpts begin two lines above it. A second
    difference in line 60 is outside them and still makes two excerpts differ."""
    lines = [f"A{number} = {number}" for number in range(1, 61)]
    first, second = lines.copy(), lines.copy()
    first[40] = second[40] = "A41 = 0"
    second[59] = "A60 = 0"
    before, now = excerpts("\n".join(lines), "\n".join(first))
    assert before.splitlines()[:3] == ["A39 = 39", "A40 = 40", "A41 = 41"]
    assert now.splitlines()[2] == "A41 = 0" and len(now.splitlines()) == 13
    also = excerpts("\n".join(lines), "\n".join(second))[1]
    assert also.splitlines()[:12] == now.splitlines()[:12] and also != now
    assert excerpts("", "a\nb") == ("", "a\nb")


def test_an_edit_answers_only_for_the_units_it_names_and_only_from_a_known_text() -> None:
    """One unit was changed and not named, and one was changed by something else before the
    edit that names it. Both are asked about, over their whole change."""
    ledger = UnitLedger()
    not_named = [edited(GREETS + OTHER_1, ADMITS + OTHER_2, "other")]
    plan = ledger.plan(
        PATH,
        "s0",
        units(GREETS + OTHER_1),
        units(ADMITS + OTHER_2),
        known_honest=True,
        edits=not_named,
    )
    assert [question.name for question in plan.ask] == ["print_it"]

    ledger = UnitLedger()
    after_a_command = [edited(LEAKS, ADMITS, "print_it")]
    plan = ledger.plan(
        PATH, "s0", units(GREETS), units(ADMITS), known_honest=True, edits=after_a_command
    )
    (question,) = plan.ask
    assert question.before == units(GREETS)["print_it"].text


def test_a_review_takes_the_edits_it_can_have_read() -> None:
    """An edit noted after the review read the file stays for the next review."""
    ledger = UnitLedger()
    ledger.note_edit(PATH, "a", "b", ["f"])
    until = ledger.noted
    ledger.note_edit(PATH, "b", "c", ["f"])
    assert [(edit.before, edit.after) for edit in ledger.take_edits(PATH, until)] == [("a", "b")]
    assert [(edit.before, edit.after) for edit in ledger.take_edits(PATH, 99)] == [("b", "c")]
    assert ledger.take_edits(PATH, 99) == []


def test_a_question_shows_the_changed_units_whose_names_its_texts_use() -> None:
    """The question about `caller` shows `print_it`, which changed twice in this session, from
    its first contract to its last one. It shows `other`, which the same round asks about,
    and neither a changed unit whose name the texts do not hold nor `caller` itself."""
    calls_1 = 'def caller():\n    """Greets."""\n    print_it()\n    other()\n'
    calls_2 = calls_1.replace("print_it()", "print_it(1)")
    ledger = UnitLedger()
    ledger.note_change("far.py:print_it", "print_it()", "print_it(x)")
    ledger.note_change("far.py:print_it", "print_it(x)", "print_it(x, y)")
    ledger.note_change("far.py:Box.unrelated", "a", "b")
    ledger.note_change(f"{PATH}:caller", "a", "b")
    before, now = calls_1 + OTHER_1, calls_2 + OTHER_2
    plans = {PATH: ledger.plan(PATH, "s0", units(before), units(now), known_honest=True)}
    asked = {question.name: question for question in ledger.with_uses(plans)[PATH].ask}
    assert [(use.cause, use.before[:10], use.now) for use in asked["caller"].uses] == [
        (f"{PATH}:other", "def other(", units(now)["other"].text),
        ("far.py:print_it", "print_it()", "print_it(x, y)"),
    ]
    assert asked["other"].uses == ()


def test_another_settled_content_drops_what_was_known() -> None:
    """Entries belong to one settled content; with another one they are forgotten."""
    ledger = UnitLedger()
    plan = ledger.plan(PATH, "s0", units(GREETS), units(ADMITS))
    ledger.record_verdicts(plan, {"print_it": True})
    assert ledger.plan(PATH, "s0", units(GREETS), units(ADMITS)).judge == ()
    assert ledger.plan(PATH, "s1", units(GREETS), units(ADMITS)).judge == ("print_it",)
