"""Which units rely on a changed line around them: codalu's names, calu's choice of lines.

The parametrized test checks the table in the README of the project
`test-scenarios/codalu/changed_names`. It starts the real codalu program without a sandbox and is
skipped when the program was not built. The last test only compares two texts. No model is asked.
"""

from pathlib import Path

import pytest

from calu.codalu import lookups
from calu.codalu.scope import Scope
from calu.codalu.service import CodaluService
from calu.codalu.views import ViewLedger
from calu.refindex.launch import plain
from calu.unit_ledger import UnitLedger, changed_names
from calu.unit_texts import own_texts
from tests.unit.scenarios import scenario_files
from tests.unit.test_codalu_real import BINARY

pytestmark = pytest.mark.anyio

SCENARIO = "codalu/changed_names"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/limits.py", {"": ("fits",)}),
        ("src/words.py", {}),
        ("src/query.py", {"": ("orders",)}),
        ("src/rates.py", {"": ("gross",), "Table": ("Table.head",)}),
        ("src/limits.rs", {"": ("gross",)}),
        # `line` only mentions the word `limits` in its documentation comment.
        ("web/limits.ts", {"": ("fits",)}),
    ],
)
async def test_the_units_that_use_a_changed_name_are_found(
    path: str, expected: dict[str, tuple[str, ...]], tmp_path: Path
) -> None:
    """Every contract question is answered with "unchanged". Then only the units inside a
    changed unit that use a name of its changed lines are left to judge again."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    service = CodaluService(tmp_path, BINARY, plain)
    codalu = ViewLedger(service, lambda also: Scope((), (), ()))
    texts = [scenario_files(f"{SCENARIO}/{state}")[path] for state in ("before", "after")]
    try:
        outlines = [await lookups.parse(codalu, path, text) for text in texts]
    finally:
        await service.close()
    before, after = (
        own_texts(text, outline or []) for text, outline in zip(texts, outlines, strict=True)
    )
    ledger = UnitLedger()
    plan = ledger.plan(path, "s0", before, after, known_honest=True)
    assert {"", *expected} == {question.name for question in plan.ask}
    changes = ledger.to_follow(plan, {question.name: None for question in plan.ask})
    assert {change.name: change.inside for change in changes} == expected


def test_a_removed_line_counts_like_a_changed_one() -> None:
    """The name of a removed constant is found from the earlier text."""
    before = "import os\nLIMIT = 1\n[unit f]"
    assert changed_names(before, "import os\n[unit f]", {"os", "LIMIT"}) == {"LIMIT"}
