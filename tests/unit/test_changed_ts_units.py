"""TypeScript units whose names calu or codalu used to get wrong, and what was judged again.

A session compares two versions of a file unit by unit, by name, and looks for the code that
uses a changed unit by that name. The scenarios are `test-scenarios/codalu/callback_added` and
`test-scenarios/codalu/private_method`; their READMEs say what has to be judged.

Each test runs twice, with codalu in outline mode (the word search decides who uses a unit) and
in enforce mode (codalu decides), and is skipped when codalu was not built. The scripted model
calls everything honest and a contract changed when the unit's doc comment did.
"""

from collections import Counter
from pathlib import Path

import pytest

from calu.unit_texts import TOP
from tests.unit import test_honesty_session, test_unit_review_sound
from tests.unit.test_top_level_users import codalu_decides, judged_after
from tests.unit.test_unit_review_sound import Outlined

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""

outlined = test_unit_review_sound.outlined
"""The fixture that gives a session its outlines, in three ways."""

STORE, STORE_TEST, SHARED_TEST = "src/store.ts", "tests/store.test.ts", "tests/shared.test.ts"
BASKET = "src/basket.ts"


def changed_block_doc(path: str, shown: str) -> list[tuple[str, str, str]]:
    """Answer a contract question about one unit by its `/** ... */` line, before and now.

    Args:
        path: The file.
        shown: The file's section of the request and the task.

    Returns:
        One entry with the first doc comment line of the unit's two own texts if they differ,
        else none. None for a task that does not show two own texts.
    """
    if "Its own text now:" not in shown:
        return []
    before, now = shown.rsplit("was last judged:", 1)[-1].split("Its own text now:")
    docs = [
        next((line.strip() for line in part.splitlines() if "/**" in line), "")
        for part in (before, now)
    ]
    return [("", docs[0], docs[1])] if docs[0] != docs[1] else []


async def test_a_test_added_above_the_others_sends_nothing_old_to_review(
    repo: Path, outlined: Outlined
) -> None:
    """The units in the callbacks of the tests below keep their names and their verdicts.

    With codalu deciding, only the new code is judged: the file's top level, whose lines hold
    the new test, and the two functions inside it. The word search takes every `createStore` of
    the project for the new one, so in outline mode the units that have the word are judged.
    """
    tasks, session, _rec = await judged_after(
        repo, outlined, "test_added", "codalu/callback_added", changed_block_doc, needs_codalu=True
    )
    judged = Counter((path, unit.rpartition(".")[2]) for path, unit in tasks)
    if codalu_decides(session):
        assert judged == {
            (STORE_TEST, TOP): 1,
            (STORE_TEST, "createStore"): 1,
            (STORE_TEST, "Counter"): 1,
        }
    else:
        assert judged == {
            (STORE_TEST, TOP): 1,
            (STORE_TEST, "createStore"): 3,
            (STORE_TEST, "Counter"): 3,
            (SHARED_TEST, "setup"): 1,
            (STORE, "createStore"): 1,
        }


async def test_the_users_of_a_private_method_are_found(repo: Path, outlined: Outlined) -> None:
    """`Basket.#sum` rounds now and says so. `total` calls it and is judged again, and the
    class. The other methods are not, nor the function `sum` of another file."""
    tasks, _session, _rec = await judged_after(
        repo,
        outlined,
        "private_changed",
        "codalu/private_method",
        changed_block_doc,
        needs_codalu=True,
    )
    assert tasks == {(BASKET, "Basket.#sum"), (BASKET, "Basket.total"), (BASKET, "Basket")}
