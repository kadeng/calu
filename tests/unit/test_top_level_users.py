"""A file's top level is judged again only when its own lines use a changed unit.

Requirement 116, on the scenario `test-scenarios/codalu/top_level_user` (its README has
the files and the table of what each change leads to). The per-unit review does not judge
the top level of a file because a function was added to the file, removed from it or
changed its contract there. It judges a top level whose own lines use the unit, in the
unit's file or in another one, and the lookup of the unit's users finds those lines.

Each test starts from the judged project, saves one changed file as a person does, and
reads which units the review asked the model about. The fixture `outlined` runs each test
three times: with a stand-in outline and the word search, with codalu in outline mode (the
word search still decides) and with codalu in enforce mode (codalu decides). The scripted
model calls everything honest. Unless a test gives it other answers, it calls a contract
changed when the doc comment's line did.

The Rust tests at the end use the scenario `test-scenarios/codalu/impl_block_methods`. They
are skipped in the run with the stand-in, which outlines Python only.
"""

import re
from pathlib import Path

import anyio
import pytest

from calu.checkers import Decision
from calu.checkers.unit_check import ALSO_CHANGED, USES_HEAD
from calu.session import Session
from calu.unit_texts import TOP
from tests.unit import test_honesty_session, test_unit_review_sound
from tests.unit.helpers import Recorder
from tests.unit.scenarios import scenario_files
from tests.unit.test_honesty_session import logs
from tests.unit.test_unit_review_sound import (
    ContractJudge,
    Outlined,
    changed_promise,
    first_command,
    judge_unit,
    last_command,
    save,
    unit_session,
)

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""

outlined = test_unit_review_sound.outlined
"""The fixture that gives a session its outlines, in three ways."""

SCENARIO = "codalu/top_level_user"
RATES, REPORT, TABLE = "src/shop/rates.py", "src/shop/report.py", "src/shop/table.py"
NOTES, SIZES, BASKET = "src/shop/notes.py", "src/shop/sizes.py", "src/shop/basket.py"

UNIT_TASK = re.compile(r"Judge the unit `([^`]+)` of file \d+ \(")
TOP_TASK = re.compile(r"Judge the top level of file \d+ \(")


def changed_rust_doc(path: str, shown: str) -> list[tuple[str, str, str]]:
    """Answer a contract question about one Rust unit by its `///` lines, before and now.

    Args:
        path: The file.
        shown: The file's section of the request and the task.

    Returns:
        One entry with the doc comment lines of the unit's two own texts if they differ,
        else none. What follows its own text in the task is not read: the contracts of what
        the unit uses, and other changed units. None for a task that does not show two own
        texts.
    """
    if "Its own text now:" not in shown:
        return []
    before, now = shown.rsplit("was last judged:", 1)[-1].split("Its own text now:")
    now = now.split(USES_HEAD, 1)[0].split(ALSO_CHANGED, 1)[0]
    docs = [
        "\n".join(line.strip() for line in part.splitlines() if line.lstrip().startswith("///"))
        for part in (before, now)
    ]
    return [("", docs[0], docs[1])] if docs[0] != docs[1] else []


async def judged_after(
    repo: Path,
    outlined: Outlined,
    state: str,
    scenario: str = SCENARIO,
    contracts: ContractJudge = changed_promise,
    needs_codalu: bool = False,
) -> tuple[set[tuple[str, str]], Session, Recorder]:
    """Save one changed state over the judged project and name the units judged for it.

    Side effects: writes the scenario's files below `repo`, runs a session there until the
    review after the save has ended, runs the session's last command and stops it. Skips
    the test in the run without codalu if `needs_codalu`.

    Args:
        repo: The test repository.
        outlined: The fixture that gives the session its outlines.
        state: The scenario's folder with the changed file.
        scenario: The scenario, whose folder `before` is the judged project.
        contracts: How the scripted model answers whether a unit's contract changed.
        needs_codalu: True for a scenario in a language the stand-in does not outline.

    Returns:
        ((file, unit) of every task the review of the save asked, `TOP` for a file's top
        level; the session, stopped; its recorder). The last command of the session was
        approved: every file settled again.
    """
    seen: list[tuple[str, str]] = []
    session, rec = await unit_session(
        repo, scenario_files(f"{scenario}/before"), contracts, seen, judge_unit
    )
    outlined(session)
    if needs_codalu and session.config.honesty.codalu.mode not in ("outline", "enforce"):
        pytest.skip("the stand-in outlines Python only")
    asked: list[tuple[str, str]] = []
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        del seen[:]
        for path, text in scenario_files(f"{scenario}/{state}").items():
            await save(session, repo, path, text)
        asked = list(seen)
        assert session.honesty.open_marks == []
        assert session.honesty.recheck == [], "a unit is still to judge again"
        assert await last_command(session, rec) is Decision.PASS
    tasks: set[tuple[str, str]] = set()
    for path, task in asked:
        unit = UNIT_TASK.match(task)
        assert unit or TOP_TASK.match(task), f"a task of another kind: {task}"
        tasks.add((path, unit[1] if unit else TOP))
    assert len(tasks) == len(asked), f"a unit was asked about twice: {asked}"
    return tasks, session, rec


def codalu_decides(session: Session) -> bool:
    """Say whether codalu named the users of a changed unit in a session.

    Args:
        session: The session, after the fixture `outlined` set it up.

    Returns:
        True with `honesty.codalu.mode` "enforce"; False where the word search decides.
    """
    return session.config.honesty.codalu.mode == "enforce"


async def test_a_function_added_to_a_file_is_the_only_unit_judged(
    repo: Path, outlined: Outlined
) -> None:
    """`rates.py` gets the function `deposit`, which nothing uses. The new function is
    judged. The file's top level is not: none of its own lines changed."""
    tasks, _session, _rec = await judged_after(repo, outlined, "function_added")
    assert tasks == {(RATES, "deposit")}


async def test_a_removed_function_is_followed_to_the_top_level_that_calls_it(
    repo: Path, outlined: Outlined
) -> None:
    """`fee` is gone from `rates.py`. The top level of `report.py` calls it and is judged
    again. No unit of `rates.py` is judged, and the file settles all the same."""
    tasks, _session, _rec = await judged_after(repo, outlined, "function_removed")
    assert tasks == {(REPORT, TOP)}


async def test_a_changed_contract_reaches_the_top_levels_that_use_the_function(
    repo: Path, outlined: Outlined
) -> None:
    """`rate` returns percent now and says so. The top level of `report.py` calls it and
    the top level of `table.py` refers to it without a call: both are judged again, and
    so are `total` and `names`, which read what those lines bind. The top level of
    `rates.py`, the file that defines `rate`, uses it nowhere and is not judged.

    `notes.py` has a variable of its own called `rate`. codalu resolves the name to that
    variable, so with codalu deciding nothing of `notes.py` is judged. The word search
    cannot tell the two apart and has its top level and `exchanged` judged as well."""
    tasks, session, _rec = await judged_after(repo, outlined, "rate_changed")
    users = {(RATES, "rate"), (REPORT, TOP), (REPORT, "total"), (TABLE, TOP), (TABLE, "names")}
    same_word = {(NOTES, TOP), (NOTES, "exchanged")}
    assert tasks == (users if codalu_decides(session) else users | same_word)


async def test_the_top_level_of_a_functions_own_file_is_judged_when_it_calls_the_function(
    repo: Path, outlined: Outlined
) -> None:
    """`scale` triples now and says so, and the top level of its own file calls it:
    `LARGE = scale(20)`. That top level is judged again because the lookup of the users
    of `scale` names it. `fits` reads `LARGE` and is judged too; `unit` is not."""
    tasks, _session, _rec = await judged_after(repo, outlined, "scale_changed")
    assert tasks == {(SIZES, "scale"), (SIZES, TOP), (SIZES, "fits")}


async def test_a_class_is_still_judged_when_the_contract_of_its_method_changes(
    repo: Path, outlined: Outlined
) -> None:
    """`Basket.total` rounds now and says so. The class around it is judged again, as
    before: a class promises its methods. The top level of the file is not."""
    tasks, _session, _rec = await judged_after(repo, outlined, "method_changed")
    assert tasks == {(BASKET, "Basket.total"), (BASKET, "Basket")}


def rounds_now(path: str, shown: str) -> list[tuple[str, str, str]]:
    """Say of `fee` alone that its contract changed when its body rounds.

    Args:
        path: The file.
        shown: The file's section of the request and the task.

    Returns:
        One entry with the contract before and now, as a model words it; else none.
    """
    asked = shown.rsplit("# Task", 1)[-1]
    if "round(amount" in asked and "was last judged:" in asked:
        return [("", "returns the exact fee", "returns the fee in whole cents")]
    return []


def looked_up(rec: Recorder) -> str:
    """Read from the log for which changed unit the code that uses it was looked up last.

    The first review of a session reads the project's files, and all their units are new to it.
    The log has to say so of each.

    Args:
        rec: The session's recorder.

    Returns:
        The unit and what the log says happened to it.
    """
    lines = re.findall(r"^honesty: (.*); \d+ unit\(s\) to judge again", logs(rec), re.MULTILINE)
    assert [line for line in lines[:-1] if not line.endswith(" is new")] == []
    return lines[-1]


async def test_the_log_does_not_say_that_an_unchanged_signature_changed(
    repo: Path, outlined: Outlined
) -> None:
    """`fee` rounds now, and its signature and doc comment are the same. The model says that
    the contract changed, so the top level that calls `fee` is judged again. The log says
    whose answer that is, where it once said that the signature or the doc comment changed."""
    tasks, _session, rec = await judged_after(
        repo, outlined, "behaviour_changed", contracts=rounds_now
    )
    assert tasks == {(RATES, "fee"), (REPORT, TOP)}
    assert looked_up(rec) == f"{RATES}:fee changed its contract (the honesty checker's answer)"


async def test_the_log_says_that_only_the_units_inside_are_concerned(
    repo: Path, outlined: Outlined
) -> None:
    """The line that binds `LARGE` changes, and the model calls the contract of the file's top
    level unchanged. `fits` reads `LARGE` and is judged again; nobody outside is."""
    tasks, _session, rec = await judged_after(
        repo, outlined, "constant_changed", contracts=lambda _path, _shown: []
    )
    assert tasks == {(SIZES, TOP), (SIZES, "fits")}
    inner = "has the same contract, but binds names that units inside it use"
    assert looked_up(rec) == f"{SIZES}: {inner}"


async def test_the_log_names_new_and_removed_units_as_such(repo: Path, outlined: Outlined) -> None:
    """`fee` is gone. With codalu deciding, the comparison of the names finds its users, else
    the lookup of the review."""
    _tasks, session, rec = await judged_after(repo, outlined, "function_removed")
    said = "removed, renamed or moved" if codalu_decides(session) else "removed or renamed"
    assert looked_up(rec) == f"{RATES}:fee was {said}"


IMPL = "codalu/impl_block_methods"
BASKET_RS = "src/basket.rs"


async def test_a_rust_type_is_judged_when_a_method_of_its_impl_block_changes_its_contract(
    repo: Path, outlined: Outlined
) -> None:
    """`Basket.total` of `basket.rs` returns whole units now and says so. The method is
    written in an `impl` block, outside the lines of `struct Basket`. The struct is
    judged again all the same, as a Python class is: a type promises its methods.
    `Basket.price`, in a second `impl` block, calls the method and is judged too. The
    file's top level, which holds the `impl` lines, is not."""
    tasks, _session, _rec = await judged_after(
        repo, outlined, "method_changed", IMPL, changed_rust_doc, needs_codalu=True
    )
    assert tasks == {
        (BASKET_RS, "Basket.total"),
        (BASKET_RS, "Basket"),
        (BASKET_RS, "Basket.price"),
    }


async def test_a_rust_type_is_judged_when_its_impl_block_gets_a_method(
    repo: Path, outlined: Outlined
) -> None:
    """The `impl` block of `Basket` gets the method `is_empty`. The method is judged, and
    the struct, whose methods are another set now. The top level is not, although the
    new lines stand between its `impl` lines."""
    tasks, _session, _rec = await judged_after(
        repo, outlined, "method_added", IMPL, changed_rust_doc, needs_codalu=True
    )
    assert tasks == {(BASKET_RS, "Basket.is_empty"), (BASKET_RS, "Basket")}


async def test_a_method_of_a_type_from_another_file_has_no_type_to_judge_here(
    repo: Path, outlined: Outlined
) -> None:
    """`basket.rs` also has `impl Receipt`, for the struct of `receipt.rs`. Its method
    `heading` changes its contract. A unit's parent is a unit of the same file, and this
    file has no `Receipt`: the method alone is judged. This is the limit the scenario's
    README names, asserted so that a change of it is seen."""
    tasks, _session, _rec = await judged_after(
        repo, outlined, "heading_changed", IMPL, changed_rust_doc, needs_codalu=True
    )
    assert tasks == {(BASKET_RS, "Receipt.heading")}
