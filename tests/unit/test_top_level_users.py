"""A file's top level is judged again only when its own lines use a changed unit.

Requirement 116, on the scenario `test-scenarios/codalu/top_level_user` (its README has
the files and the table of what each change leads to). The per-unit review does not judge
the top level of a file because a function was added to the file, removed from it or
changed its contract there. It judges a top level whose own lines use the unit, in the
unit's file or in another one, and the lookup of the unit's users finds those lines.

Each test starts from the judged project, saves one changed file as a person does, and
reads which units the review asked the model about. The fixture `outlined` runs each test
three times: with a stand-in outline and the word search, with codalu in shadow mode (the
word search still decides) and with codalu in enforce mode (codalu decides). The scripted
model calls everything honest and a contract changed when the doc comment's line did.
"""

import re
from pathlib import Path

import anyio
import pytest

from calu.checkers import Decision
from calu.session import Session
from calu.unit_texts import TOP
from tests.unit import test_honesty_session, test_unit_review_sound
from tests.unit.helpers import Recorder
from tests.unit.scenarios import scenario_files
from tests.unit.test_unit_review_sound import (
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


async def judged_after(
    repo: Path, outlined: Outlined, state: str
) -> tuple[set[tuple[str, str]], Session, Recorder]:
    """Save one changed state over the judged project and name the units judged for it.

    Side effects: writes the scenario's files below `repo`, runs a session there until the
    review after the save has ended, runs the session's last command and stops it.

    Args:
        repo: The test repository.
        outlined: The fixture that gives the session its outlines.
        state: The scenario's folder with the changed file.

    Returns:
        ((file, unit) of every task the review of the save asked, `TOP` for a file's top
        level; the session, stopped; its recorder). The last command of the session was
        approved: every file settled again.
    """
    seen: list[tuple[str, str]] = []
    session, rec = await unit_session(
        repo, scenario_files(f"{SCENARIO}/before"), changed_promise, seen, judge_unit
    )
    outlined(session)
    asked: list[tuple[str, str]] = []
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        await first_command(session, rec)
        del seen[:]
        for path, text in scenario_files(f"{SCENARIO}/{state}").items():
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
