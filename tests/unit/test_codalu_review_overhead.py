"""A measurement, not a check: calu's own time in an honesty review, without any model.

`CALU_MEASURE_OVERHEAD=1 uv run pytest -s tests/unit/test_codalu_review_overhead.py`
runs it; without the variable it is skipped, because it clones this repository and takes
a minute or two. It needs the built codalu program and no key.

It is the measurement of `tests/unit/test_codalu_review_live.py` with the models taken
out: a scripted reviewer finds every unit honest at once and says that the contract of
each changed unit changed, and neither the judge of the word search nor the sweep is
asked. What is left of a review's time is what calu and
codalu do themselves: listing the checkout's files, hashing, the requests to codalu, the
word search, the ledger. That part repeats from run to run within a few percent, so a
change to it can be measured, which the provider's speed hides in the live measurement.

What it does not show is the difference between the modes for a person: without a judge
every place the word search finds counts, so "outline" has more units to judge again
than with a judge, and the time of the judge's requests is not in it.

`CALU_MEASURE_UNITS` sets how many functions are changed (8), `CALU_MEASURE_MODES` which
modes run ("outline,enforce").
"""

import os
import subprocess
from pathlib import Path

import pytest

from calu.refindex.launch import plain
from calu.session import codalu_link
from tests.unit.test_codalu_real import BINARY
from tests.unit.test_codalu_review_live import MODELS, REPOSITORY, Used, counting, reviewed

pytestmark = pytest.mark.anyio


async def test_measure_calu_s_own_time_in_a_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run the measurement for each mode and print the tables.

    It asserts what makes the numbers comparable: every mode looked up the users of a
    changed unit, the scripted reviewer left no mark, and the only model asked was the
    reviewer. The numbers of lookups and units are not asserted, because they change with
    every commit to the code that is cloned."""
    if not os.environ.get("CALU_MEASURE_OVERHEAD"):
        pytest.skip("a measurement of a minute or two; set CALU_MEASURE_OVERHEAD=1 to run it")
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    used: Used = {}
    for name, module in MODELS.items():
        monkeypatch.setattr(module, "run_bounded", counting(name, module.run_bounded, used))
    monkeypatch.setattr(codalu_link, "confined", plain)
    count = int(os.environ.get("CALU_MEASURE_UNITS", "8"))
    tables: list[str] = []
    for mode in os.environ.get("CALU_MEASURE_MODES", "outline,enforce").split(","):
        assert mode in ("off", "outline", "enforce"), mode
        root = tmp_path / mode
        subprocess.run(["git", "clone", "-q", "--local", str(REPOSITORY), str(root)], check=True)
        lines = await reviewed(root, mode, None, count, used)
        assert " 0 lookup(s)" not in lines[0], lines[0]
        assert lines[0].endswith(" 0 open mark(s)"), lines[0]
        assert set(used) <= {"unit review", "file review"}, sorted(used)
        tables += lines
    print("\n".join(tables))
