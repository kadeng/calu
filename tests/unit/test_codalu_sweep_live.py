"""The sweep with a real model: what it dismisses and what it keeps.

The test is marked `live` and calls the model of `CALU_TEST_CHECKER_MODEL` (see
`tests/conftest.py`) with the sweep's shipped instructions. It does not run in the default
test suite. It needs the built codalu program and is skipped without it. The project is
the scenario `test-scenarios/codalu/provable_and_not`, whose README says what a sound
sweep may and must not dismiss. The test writes only below `tmp_path` and prints the
model's dismissals with their reasons.
"""

from pathlib import Path

import pytest

from calu.codalu import lookups
from calu.codalu.scope import scope_of
from calu.codalu.service import CodaluService
from calu.codalu.sweep import Sweep, Target
from calu.codalu.views import ViewLedger
from calu.models import resolve_model
from calu.refindex.launch import plain
from calu.refindex.model import Unit
from tests.unit.scenarios import copy_scenario, scenario_files
from tests.unit.test_codalu_real import BINARY

pytestmark = [pytest.mark.anyio, pytest.mark.live]

SCENARIO = "codalu/provable_and_not"
WORK, STORE = "src/lab/work.py", "src/lab/store.py"


async def test_live_the_sweep_keeps_what_the_lines_do_not_decide(
    tmp_path: Path, checker_test_model: str
) -> None:
    """codalu cannot decide four calls of a `save`. The model has to keep the two on a
    value without a type: nothing shown says what they are. It dismisses the call of
    numpy's module function, which the line itself shows to be something else."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario(SCENARIO, tmp_path)
    files = scenario_files(SCENARIO)
    service = CodaluService(tmp_path, BINARY, plain)
    ledger = ViewLedger(service, lambda also: scope_of(sorted(files), lambda name: False))
    try:
        impact = await lookups.impact(ledger, await ledger.present(), Unit(STORE, "Store.save", 2))
    finally:
        await service.close()
    assert impact is not None
    undecided = impact.undecided()
    assert [(site.unit, site.line) for site in undecided] == [
        ("snapshot", 7),
        ("thumbnail", 13),
        ("keep", 18),
        ("keep_all", 24),
    ]
    target = Target(
        impact.target,
        STORE,
        'def save(self, record):\n    """Keep the record."""',
        'def save(self, record):\n    """Keep the record on this machine."""',
    )
    lines = {path: text.split("\n") for path, text in files.items()}
    swept = await Sweep(resolve_model(checker_test_model)).triage(target, undecided, lines.get)
    for site, reason in swept.dismissed.items():
        print(f"dismissed {site.unit} (line {site.line}): {reason}")
    print(f"asked about {swept.asked} place(s); problem: {swept.problem or 'none'}")
    assert (swept.asked, swept.problem) == (4, "")
    dismissed = {site.unit for site in swept.dismissed}
    assert not dismissed & {"keep", "keep_all"}
    assert "snapshot" in dismissed
