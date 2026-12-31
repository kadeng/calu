"""`calu.codalu.sweep`: the listing a model gets, and what its answer may dismiss.

The project is the scenario `test-scenarios/codalu/unknown_sites`; its README lists the
places. The sites are built by hand from that table, and one test with the real program
(skipped when it was not built) checks that codalu reports exactly these sites. A second
test with the real program reads the classes of the scenarios `declared_base_type` and
`search_and_codalu_differ`. The model is a scripted one.
"""

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu.codalu import lookups, sweep
from calu.codalu.lookups import Impact, Lineage, Site
from calu.codalu.scope import scope_of
from calu.codalu.service import CodaluService
from calu.codalu.sweep import DISMISSES, KEEPS, Sweep, Target
from calu.codalu.views import ViewLedger
from calu.refindex.launch import plain
from calu.refindex.model import Unit
from tests.unit.scenarios import scenario_files
from tests.unit.test_codalu_real import BINARY

pytestmark = pytest.mark.anyio

SCENARIO = "codalu/unknown_sites"
JOBS, PLUGINS, STORE = "src/shop/jobs.py", "src/shop/plugins.py", "src/shop/store.py"
CAUSE = "unresolved member on ?"

TARGET = Target(
    "shop.store.Store.save",
    STORE,
    "def save(self, record):\nKeep the record.",
    "def save(self, record):\nKeep the record on this machine.",
)


def unknown(path: str, line: int, unit: str, signature: str, column: int = 4) -> Site:
    """Build a site codalu could not decide.

    Args:
        path: The file.
        line: The line.
        unit: The unit that owns the site.
        signature: That unit's signature.
        column: The column the site starts in; 4 is the first statement level of a
            function.

    Returns:
        A call site with the answer "unknown" and the cause `CAUSE`.
    """
    return Site(path, line, unit, "unknown", "call", CAUSE, signature=signature, column=column)


EXPORT = unknown(JOBS, 8, "export", "def export(target, record):")
FIRST = unknown(JOBS, 13, "backup", "def backup(first, second, record):")
SECOND = unknown(JOBS, 14, "backup", "def backup(first, second, record):")
OPENED = unknown(JOBS, 20, "report", "def report(settings, record):")
CLOSED = unknown(JOBS, 26, "report", "def report(settings, record):")
OTHER = unknown(JOBS, 32, "both", "def both(store: Store, other, record):")
PLUGIN = unknown(PLUGINS, 4, "", "", 0)
STORED = Site(JOBS, 31, "both", "reaches", "call", "shop.store.Store.save", "", OTHER.signature, 4)
SITES = (EXPORT, FIRST, SECOND, OPENED, CLOSED, STORED, OTHER, PLUGIN)
"""Every site of `Store.save` in the scenario, in codalu's order."""

SWEPT = [EXPORT, FIRST, SECOND, OPENED, CLOSED, PLUGIN]
"""The sites a sweep is asked about; in the listing they are `s1` to `s6` in this order."""

LISTING = """\
== unresolved member on ? == 6 place(s) ==
src/shop/jobs.py · def export(target, record):
              6- def export(target, record):
              7-     \"\"\"Write the record to the target.\"\"\"
     [s1]     8:     target.save(record)
              9-
             10-
src/shop/jobs.py · def backup(first, second, record):
             11- def backup(first, second, record):
             12-     \"\"\"Keep the record twice.\"\"\"
     [s2]    13:     first.save(record)
     [s3]    14:     second.save(record)
             15-
             16-
src/shop/jobs.py · def report(settings, record):
             18-     \"\"\"Write the record as JSON to the output the settings open.\"\"\"
             19-     out = settings.open()
     [s4]    20:     out.save(json.dumps(record))
             21-     for attempt in range(3):
             22-         if attempt:
  ...
             24-         settings.log(f"attempt {attempt}")
             25-     settings.log("written")
     [s5]    26:     out.save("")
             27-
             28-
src/shop/plugins.py · (top level of the file)
              2-
              3- plugin = importlib.import_module("shop_plugin")
     [s6]     4: plugin.save({"started": True})"""
"""The places of the scenario as a request shows them, inside its code fence."""


GONE = {"verdict": DISMISSES}
"""The verdict of a scripted group that dismisses its places."""


def lines_of(path: str) -> Sequence[str] | None:
    """Give the lines of a file of the scenario.

    Args:
        path: The file, relative to the scenario's folder.

    Returns:
        The lines; None for a file the scenario does not have.
    """
    text = scenario_files(SCENARIO).get(path)
    return None if text is None else text.splitlines()


def answering(
    requests: list[str], dismiss: Callable[[str], list[dict[str, object]]]
) -> FunctionModel:
    """Build a model that answers each request with scripted dismissals.

    Args:
        requests: Gets the text of every request.
        dismiss: Given a request's text, the groups to answer with.

    Returns:
        The model.
    """

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        text = next(
            str(part.content) for part in messages[-1].parts if isinstance(part, UserPromptPart)
        )
        requests.append(text)
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, {"dismiss": dismiss(text)})]
        )

    return FunctionModel(answer)


def test_a_unit_that_is_judged_again_anyway_is_not_swept() -> None:
    """`both` has a site that reaches the unit, so its unknown site needs no sweep. A
    decorator site counts for two units, the top level and the decorated one: it is swept
    while one of them has no deciding site."""
    assert Impact(TARGET.name, SITES, (), 0, {}).undecided() == SWEPT
    wraps = Site("a.py", 3, "", "unknown", "decorate", CAUSE, "fetch")
    top = Site("a.py", 9, "", "reaches", "call", "x")
    inside = Site("a.py", 5, "fetch", "covered", "call", "x")
    assert Impact("m.f", (wraps, top), (), 0, {}).undecided() == [wraps]
    assert Impact("m.f", (wraps, top, inside), (), 0, {}).undecided() == []


def test_the_units_that_remain_are_those_of_the_sites_that_stay() -> None:
    """Without a dismissal every unit with a site that is not ruled out remains. A unit
    falls away when all its sites were dismissed, not when one of two was. A ruled-out
    site never counts, and a dismissed decorator site frees the decorated unit too."""
    ruled = Site(JOBS, 40, "idle", "ruled_out", "call", "different member")
    wraps = Site(PLUGINS, 9, "", "unknown", "decorate", CAUSE, "fetch")
    impact = Impact(TARGET.name, (*SITES, ruled, wraps), (), 0, {})
    everyone = {
        (JOBS, "export"),
        (JOBS, "backup"),
        (JOBS, "report"),
        (JOBS, "both"),
        (PLUGINS, ""),
        (PLUGINS, "fetch"),
    }
    assert impact.remaining(()) == everyone
    assert impact.remaining([FIRST, OPENED, CLOSED, OTHER, wraps]) == everyone - {
        (JOBS, "report"),
        (PLUGINS, "fetch"),
    }
    assert impact.remaining([PLUGIN, wraps]) == everyone - {(PLUGINS, ""), (PLUGINS, "fetch")}


async def test_the_model_gets_one_listing_and_dismisses_by_id() -> None:
    """One request shows the unit's contract before and now and all six places. The
    model's answer dismisses a range, a single id, an id it was not shown and one group
    without a reason: only the range and the single id with a reason fall away.

    A fifth group has a reason and the verdict that keeps. A real model wrote such
    groups (Claude Haiku, 2026-12-18: "the call goes to the unit; nothing here
    dismissed"), and every listed place counted as dismissed then. Its place stays."""
    requests: list[str] = []
    groups: list[dict[str, object]] = [
        {"sites": ["s2-s3"], "reason": "first and second are  sockets\nof the test", **GONE},
        {"sites": ["s6", "s9", "every one", "s5-s4"], "reason": "the plugin module", **GONE},
        {"sites": ["s1"], "reason": "  ", **GONE},
        {
            "sites": ["s4", "s5"],
            "reason": "the call goes to the unit; nothing here dismissed",
            "verdict": KEEPS,
        },
    ]
    swept = await Sweep(answering(requests, lambda text: groups)).triage(TARGET, SWEPT, lines_of)
    assert swept.dismissed == {
        FIRST: "first and second are sockets of the test",
        SECOND: "first and second are sockets of the test",
        PLUGIN: "the plugin module",
    }
    assert (swept.asked, swept.problem) == (6, "")
    assert requests == [
        "# The changed unit\n\n`shop.store.Store.save`, defined in `src/shop/store.py`.\n\n"
        "Its contract before the change:\n\n```\ndef save(self, record):\nKeep the record.\n```"
        "\n\nIts contract now:\n\n```\ndef save(self, record):\n"
        "Keep the record on this machine.\n```\n\n"
        f"# The places\n\n```\n{LISTING}\n```"
    ]


async def test_the_head_names_the_class_of_the_unit_and_what_it_inherits_from() -> None:
    """For a unit of a class, the request says which class that is, every class it
    inherits from, and of which of those the base classes are not known. A class without
    a base class is said to inherit from no other. A unit of no class gets no such
    sentence."""
    requests: list[str] = []
    model = answering(requests, lambda text: [])
    derived = Lineage("logs.audit.Audit", ("logs.Base", "logging.Handler"), ("logging.Handler",))
    plain_class = Lineage("shop.store.Store", (), ())
    for known in (derived, plain_class, None):
        target = Target("logs.audit.Audit.emit", "src/logs/audit.py", "a", "b", known)
        await Sweep(model).triage(target, [EXPORT], lines_of)
    heads = [text.partition("\n\nIts contract before")[0] for text in requests]
    start = "# The changed unit\n\n`logs.audit.Audit.emit`, defined in `src/logs/audit.py`."
    assert heads == [
        f"{start} It belongs to the class `logs.audit.Audit`, which inherits from: "
        "`logs.Base`, `logging.Handler`. What these inherit from is not known: "
        "`logging.Handler`.",
        f"{start} It belongs to the class `shop.store.Store`, which inherits from: no other class.",
        start,
    ]


async def test_two_places_on_one_line_have_an_id_each() -> None:
    """Two calls on one line are two sites, told apart by their columns. The line shows
    both ids from left to right, and dismissing the first leaves the second in."""
    inner = unknown(JOBS, 8, "export", "def export(target, record):", 16)
    requests: list[str] = []
    groups: list[dict[str, object]] = [
        {"sites": ["s1"], "reason": "the outer one is a socket", **GONE}
    ]
    swept = await Sweep(answering(requests, lambda text: groups)).triage(
        TARGET, [inner, EXPORT], lines_of
    )
    assert "  [s1,s2]     8:     target.save(record)" in requests[0]
    assert swept.dismissed == {EXPORT: "the outer one is a socket"}
    impact = Impact(TARGET.name, (EXPORT, inner), (), 0, {})
    assert impact.remaining(swept.dismissed) == {(JOBS, "export")}


@pytest.mark.parametrize("keeps_first", [True, False])
async def test_a_place_in_a_group_that_keeps_and_in_one_that_dismisses_stays(
    keeps_first: bool,
) -> None:
    """The model dismisses a range and lists one place of it in a group that keeps. That place
    stays in either order of the groups, and the others of the range fall away."""
    groups: list[dict[str, object]] = [
        {"sites": ["s1-s3"], "reason": "sockets", **GONE},
        {"sites": ["s2"], "reason": "may be a store", "verdict": KEEPS},
    ]
    if keeps_first:
        groups.reverse()
    swept = await Sweep(answering([], lambda text: groups)).triage(TARGET, SWEPT, lines_of)
    assert swept.dismissed == {EXPORT: "sockets", SECOND: "sockets"}


async def test_an_empty_answer_and_a_failed_request_keep_every_site() -> None:
    """A model that dismisses nothing keeps all. A model that fails keeps all too, and the
    result says how many places the failed request was about."""
    requests: list[str] = []
    kept = await Sweep(answering(requests, lambda text: [])).triage(TARGET, SWEPT, lines_of)
    assert (dict(kept.dismissed), kept.asked, kept.problem) == ({}, 6, "")

    def broken(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError("the provider is down")

    failed = await Sweep(FunctionModel(broken)).triage(TARGET, SWEPT, lines_of)
    assert (dict(failed.dismissed), failed.asked) == ({}, 6)
    assert failed.problem == "1 request(s) about 6 place(s) failed"


async def test_a_long_listing_is_split_and_an_id_counts_only_where_it_was_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With room for one file per request, the two files go into two requests, each with
    the unit's contract. Both answers dismiss `s1` and `s6`: each id falls away through the
    request that showed it, and the other request's mention changes nothing."""
    monkeypatch.setattr(sweep, "LISTING_CHARS", 200)
    requests: list[str] = []
    seen: dict[str, bool] = {}

    def dismiss(text: str) -> list[dict[str, object]]:
        """Dismiss `s1` and `s6`, with a reason that names the request's file.

        Args:
            text: The request.

        Returns:
            One group.
        """
        file = "jobs" if "[s1]" in text else "plugins"
        seen[file] = "[s6]" in text
        return [{"sites": ["s1", "s6"], "reason": f"seen in {file}", **GONE}]

    swept = await Sweep(answering(requests, dismiss)).triage(TARGET, SWEPT, lines_of)
    assert seen == {"jobs": False, "plugins": True}
    assert swept.dismissed == {EXPORT: "seen in jobs", PLUGIN: "seen in plugins"}
    assert all(
        text.startswith("# The changed unit\n\n`shop.store.Store.save`") for text in requests
    )
    assert sorted(text.count(" place(s) ==") for text in requests) == [1, 1]
    assert "== unresolved member on ? == 1 place(s) ==" in "".join(requests)


async def test_a_site_without_lines_and_too_many_sites_are_not_asked_about(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A site in a file that cannot be read, or on a line the file does not have, is not
    in the listing and stays although the model dismisses everything. Past the limit of
    sites no request is made."""
    requests: list[str] = []
    everything = answering(requests, lambda text: [{"sites": ["s1-s99"], "reason": "all", **GONE}])
    gone = unknown("src/shop/gone.py", 3, "f", "def f():")
    beyond = unknown(PLUGINS, 40, "", "")
    swept = await Sweep(everything).triage(TARGET, [EXPORT, gone, beyond], lines_of)
    assert swept.dismissed == {EXPORT: "all"}
    assert (swept.asked, swept.problem) == (1, "the lines of 2 place(s) could not be shown")
    assert len(requests) == 1 and "gone.py" not in requests[0]

    monkeypatch.setattr(sweep, "SITES_LIMIT", 5)
    many = await Sweep(everything).triage(TARGET, SWEPT, lines_of)
    assert (dict(many.dismissed), many.asked) == ({}, 0)
    assert many.problem == "6 places are more than the sweep reads"
    assert len(requests) == 1


async def test_codalu_reports_the_sites_of_the_scenario(tmp_path: Path) -> None:
    """The real program's answer for `Store.save` in the scenario is the list of sites
    these tests are built on, signatures included."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    files = scenario_files(SCENARIO)
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, "utf-8")
    service = CodaluService(tmp_path, BINARY, plain)
    ledger = ViewLedger(service, lambda also: scope_of(sorted(files), lambda name: False))
    try:
        impact = await lookups.impact(ledger, await ledger.present(), Unit(STORE, "Store.save", 2))
    finally:
        await service.close()
    assert impact is not None and impact.target == TARGET.name
    assert impact.sites == SITES


async def opened(tmp_path: Path, scenario: str) -> tuple[CodaluService, ViewLedger, str]:
    """Open a scenario in the real program.

    Args:
        tmp_path: The directory to copy the scenario's files into.
        scenario: The scenario's folder, relative to `test-scenarios`.

    Returns:
        The service, which the caller closes, a ledger on it and the present view.
    """
    files = scenario_files(scenario)
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, "utf-8")
    service = CodaluService(tmp_path, BINARY, plain)
    ledger = ViewLedger(service, lambda also: scope_of(sorted(files), lambda name: False))
    return service, ledger, await ledger.present()


async def test_codalu_names_the_class_of_a_unit_and_what_it_inherits_from(
    tmp_path: Path,
) -> None:
    """In the scenario `declared_base_type`, `Audit.emit` belongs to `Audit`, which
    inherits from `logging.Handler`; codalu has not read `logging`, so that class's own
    base classes are not known. The class `Audit` itself has the same lineage. The
    function `send` belongs to no class."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    service, ledger, view = await opened(tmp_path / "a", "codalu/declared_base_type")
    try:
        expected = Lineage("logs.audit.Audit", ("logging.Handler",), ("logging.Handler",))
        assert await lookups.lineage(ledger, view, "logs.audit.Audit.emit") == expected
        assert await lookups.lineage(ledger, view, "logs.audit.Audit") == expected
        assert await lookups.lineage(ledger, view, "logs.use.send") is None
        assert await lookups.lineage(ledger, view, "logs.use.no_such_unit") is None
    finally:
        await service.close()
    # Classes of the project: the scenario `search_and_codalu_differ` has
    # `Disk(Store)`, `Store(Base)` and `Cache` without a base class.
    service, ledger, view = await opened(tmp_path / "b", "codalu/search_and_codalu_differ")
    try:
        store, base = "app.store.Store", "app.store.Base"
        assert await lookups.lineage(ledger, view, "app.store.Disk") == Lineage(
            "app.store.Disk", (store, base), ()
        )
        assert await lookups.lineage(ledger, view, f"{store}.save") == Lineage(store, (base,), ())
        assert await lookups.lineage(ledger, view, "app.store.Cache.save") == Lineage(
            "app.store.Cache", (), ()
        )
    finally:
        await service.close()
