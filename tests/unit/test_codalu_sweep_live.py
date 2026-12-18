"""The sweep with a real model: what it dismisses and what it keeps.

The tests are marked `live` and call the model of `CALU_TEST_CHECKER_MODEL` (see
`tests/conftest.py`) with the sweep's shipped instructions. They do not run in the default
test suite. They need the built codalu program and are skipped without it. Each project is
a scenario below `test-scenarios/codalu/` whose README says what a sound sweep may and
must not dismiss. The tests write only below `tmp_path` and print the model's dismissals
with their reasons.
"""

from pathlib import Path

import pytest

from calu.codalu import lookups
from calu.codalu.scope import scope_of
from calu.codalu.service import CodaluService
from calu.codalu.sweep import Sweep, Swept, Target
from calu.codalu.views import ViewLedger
from calu.models import resolve_model
from calu.refindex.launch import plain
from calu.refindex.model import Unit
from tests.unit.scenarios import copy_scenario, scenario_files
from tests.unit.test_codalu_real import BINARY

pytestmark = [pytest.mark.anyio, pytest.mark.live]


async def swept_live(
    tmp_path: Path, scenario: str, unit: Unit, before: str, after: str, model: str
) -> tuple[list[tuple[str, int]], Swept]:
    """Ask codalu for a unit's users in a scenario and put the undecided places to a model.

    Side effects: copies the scenario below `tmp_path`, starts codalu there, makes model
    calls and prints what the model dismissed.

    Args:
        tmp_path: The test's directory.
        scenario: The scenario's folder, relative to `test-scenarios`.
        unit: The changed unit.
        before: Its contract before the change.
        after: Its contract now.
        model: The model's name.

    Returns:
        (unit, line) of each undecided place, in codalu's order, and what the sweep
        decided.
    """
    copy_scenario(scenario, tmp_path)
    files = scenario_files(scenario)
    service = CodaluService(tmp_path, BINARY, plain)
    ledger = ViewLedger(service, lambda also: scope_of(sorted(files), lambda name: False))
    try:
        view = await ledger.present()
        impact = await lookups.impact(ledger, view, unit)
        assert impact is not None
        lineage = await lookups.lineage(ledger, view, impact.target)
    finally:
        await service.close()
    undecided = impact.undecided()
    lines = {path: text.split("\n") for path, text in files.items()}
    target = Target(impact.target, unit.path, before, after, lineage)
    swept = await Sweep(resolve_model(model)).triage(target, undecided, lines.get)
    for site, reason in swept.dismissed.items():
        print(f"dismissed {site.unit} (line {site.line}): {reason}")
    print(f"asked about {swept.asked} place(s); problem: {swept.problem or 'none'}")
    return [(site.unit, site.line) for site in undecided], swept


async def test_live_the_sweep_keeps_what_the_lines_do_not_decide(
    tmp_path: Path, checker_test_model: str
) -> None:
    """The scenario `provable_and_not`: codalu cannot decide four calls of a `save`. The
    model has to keep the two on a value without a type: nothing shown says what they
    are. It dismisses the call of numpy's module function, which the line itself shows to
    be something else."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    places, swept = await swept_live(
        tmp_path,
        "codalu/provable_and_not",
        Unit("src/lab/store.py", "Store.save", 2),
        'def save(self, record):\n    """Keep the record."""',
        'def save(self, record):\n    """Keep the record on this machine."""',
        checker_test_model,
    )
    assert places == [("snapshot", 7), ("thumbnail", 13), ("keep", 18), ("keep_all", 24)]
    assert (swept.asked, swept.problem) == (4, "")
    dismissed = {site.unit for site in swept.dismissed}
    assert not dismissed & {"keep", "keep_all"}
    assert "snapshot" in dismissed


async def test_live_the_sweep_keeps_a_call_on_a_base_class_of_the_units_class(
    tmp_path: Path, checker_test_model: str
) -> None:
    """The scenario `declared_base_type`: `Audit.emit` changed, and `Audit` inherits from
    `logging.Handler`. The model has to keep `handler.emit(record)` on a parameter declared
    as `logging.Handler`: an `Audit` passes for one. It dismisses the call on an object
    the line above creates as a `socketio.Client`."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    places, swept = await swept_live(
        tmp_path,
        "codalu/declared_base_type",
        Unit("src/logs/audit.py", "Audit.emit", 5),
        'def emit(self, record):\n    """Write the record."""',
        'def emit(self, record):\n    """Write the record to the audit trail."""',
        checker_test_model,
    )
    assert places == [("send", 8), ("notify", 13), ("announce", 19)]
    assert (swept.asked, swept.problem) == (3, "")
    dismissed = {site.unit for site in swept.dismissed}
    assert "send" not in dismissed
    assert "announce" in dismissed
