"""Shadow mode: codalu's answer beside the search's, and the row a session stores.

`compare` and `summary` are tested on answers built by hand. The tests with the real
program read the scenario `test-scenarios/codalu/search_and_codalu_differ`, whose README
has the table of what each side finds. They are skipped when the program was not built.
"""

import json
from collections.abc import Collection
from pathlib import Path

import anyio
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from calu import dependents
from calu.codalu.lookups import Gap, Impact, Site
from calu.codalu.shadow import Missing, ShadowRow, compare, summary, to_explain
from calu.codalu.sweep import DISMISSES, Swept
from calu.config import CodaluConfig
from calu.refindex.launch import plain
from calu.session import Session, codalu_link
from calu.session import dependents as session_dependents
from tests.unit import test_honesty_session
from tests.unit.scenarios import copy_scenario
from tests.unit.test_codalu_real import BINARY
from tests.unit.test_codalu_service import FAKE, scripted
from tests.unit.test_honesty_session import session_on

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""

SCENARIO = "codalu/search_and_codalu_differ"
STORE, CLIENT = "src/app/store.py", "src/app/client.py"


async def judged(session: Session, changes: list[dependents.ContractChange]) -> bool:
    """Run `_judge_dependents` as a started session does, and wait for its background work.

    A started session has a task group for its background tasks; the sessions of these
    tests are not started, so this gives them one for the call.

    Args:
        session: The session.
        changes: The contract changes.

    Returns:
        What `_judge_dependents` returned, once the background tasks have ended.
    """
    worked = False
    async with anyio.create_task_group() as tg:
        session._run_state.tg = tg
        try:
            worked = await session_dependents._judge_dependents(session, changes)
        finally:
            session._run_state.tg = None
    return worked


def site(path: str, unit: str, answer: str, decorates: str = "") -> Site:
    """Build one site of an answer of codalu.

    Args:
        path: The file.
        unit: The unit that owns the site.
        answer: codalu's answer.
        decorates: The decorated unit, for a decorator site.

    Returns:
        The site, on line 1, of the kind "decorate" with `decorates`, else "call".
    """
    kind = "decorate" if decorates else "call"
    return Site(path, 1, unit, answer, kind, "a reason", decorates)  # type: ignore[arg-type]


def test_the_units_of_both_sides_are_compared_by_name() -> None:
    """A unit counts for codalu if one of its sites reaches, is covered or is unknown. The
    search's units that are not among them are named with what codalu held against them:
    a ruled-out site, the changed unit's own bare name, or nothing at all. A unit with
    unknown sites only is counted apart. codalu's number for a second definition of a
    name does not make two units of one."""
    impact = Impact(
        target="app.store.Store.save",
        sites=(
            site("a.py", "keep", "reaches"),
            site("a.py", "keep", "unknown"),
            site("a.py", "through_base", "covered"),
            site("a.py", "loose", "unknown"),
            site("a.py", "warm", "ruled_out"),
            site("b.py", "far", "reaches"),
            site("s.py", "Store.size#2", "reaches"),
        ),
        gaps=(Gap("broken.py", "syntax error"), Gap(None, "ambiguous binding")),
        pending_matches=2,
        unknown_causes={"unresolved member on ?": 2},
    )
    found = [
        ("a.py", "keep"),
        ("a.py", "through_base"),
        ("a.py", "loose"),
        ("a.py", "warm"),
        ("a.py", "missed"),
        ("s.py", "Cache.save"),
        ("s.py", "Store.size"),
    ]
    row = compare("/work", "s.py", "Store.save", found, False, 12.5, impact, 3.25)
    assert row == ShadowRow(
        checkout="/work",
        path="s.py",
        qualname="Store.save",
        outcome="compared",
        target="app.store.Store.save",
        search_units=tuple(sorted(found)),
        search_complete=False,
        search_ms=12.5,
        codalu_units=(
            ("a.py", "keep"),
            ("a.py", "loose"),
            ("a.py", "through_base"),
            ("b.py", "far"),
            ("s.py", "Store.size"),
        ),
        codalu_unknown_only=(("a.py", "loose"),),
        codalu_ms=3.25,
        answers={"reaches": 3, "unknown": 2, "covered": 1, "ruled_out": 1},
        unknown_causes={"unresolved member on ?": 2},
        gaps=(("broken.py", "syntax error"), (None, "ambiguous binding")),
        pending_matches=2,
        search_only=(
            Missing(("a.py", "missed"), "no site"),
            Missing(("a.py", "warm"), "ruled out"),
            Missing(("s.py", "Cache.save"), "defines the name"),
        ),
        codalu_only=(("b.py", "far"),),
    )


def test_a_decorator_counts_for_the_unit_it_decorates_and_for_the_top_level() -> None:
    """A decorator runs when the file is imported, so codalu names the file's top level as
    its owner. The decorated unit is to judge again as well: the changed decorator applies
    to every call of it."""
    impact = Impact("app.log_calls", (site("a.py", "", "reaches", "fetch"),), (), 0, {})
    row = compare("/work", "d.py", "log_calls", [("a.py", "fetch")], True, 1.0, impact, 1.0)
    assert row.codalu_units == (("a.py", ""), ("a.py", "fetch"))
    assert row.search_only == () and row.codalu_only == (("a.py", ""),)


def test_the_details_of_a_row_are_json_data() -> None:
    """`details` holds every list and count of a row as lists, dictionaries and numbers,
    and leaves out the columns the table has of its own."""
    impact = Impact("m.f", (site("a.py", "g", "ruled_out"),), (Gap(None, "x"),), 1, {})
    row = compare("/work", "m.py", "f", [("a.py", "g")], True, 1.0, impact, 1.0)
    assert row.details() == {
        "search_units": [["a.py", "g"]],
        "search_complete": True,
        "codalu_units": [],
        "codalu_unknown_only": [],
        "answers": {"ruled_out": 1},
        "unknown_causes": {},
        "gaps": [[None, "x"]],
        "pending_matches": 1,
        "search_only": [["a.py", "g", "ruled out"]],
        "codalu_only": [],
        "swept": 0,
        "sweep_dismissed": [],
        "sweep_problem": "",
    }


def test_a_unit_the_sweep_took_out_is_a_unit_to_explain() -> None:
    """The sweep dismissed both unknown sites of `loose` and one of two of `half`. `loose`
    leaves the review: the search found it, so it has to be explained as "dismissed by the
    sweep". `half` stays in review. A unit with a site that reaches stays whatever the
    sweep says about its unknown site."""
    first, second = (
        site("a.py", "loose", "unknown"),
        Site("a.py", 2, "loose", "unknown", "call", "r"),
    )
    one, other = site("a.py", "half", "unknown"), Site("a.py", 5, "half", "unknown", "call", "r")
    also = Site("a.py", 9, "keep", "unknown", "call", "r")
    impact = Impact(
        "m.f", (first, second, one, other, site("a.py", "keep", "reaches"), also), (), 0, {}
    )
    swept = Swept({first: "a socket", second: "a socket", one: "a file", also: "x"}, 5, "odd")
    found = [("a.py", "loose"), ("a.py", "half"), ("a.py", "keep")]
    row = compare("/work", "m.py", "f", found, True, 1.0, impact, 2.0, swept)
    assert row.codalu_units == (("a.py", "half"), ("a.py", "keep"), ("a.py", "loose"))
    assert (row.swept, row.sweep_dismissed, row.sweep_problem) == (5, (("a.py", "loose"),), "odd")
    assert row.search_only == (Missing(("a.py", "loose"), "dismissed by the sweep"),)
    assert row.codalu_only == ()
    assert summary([row])[1:4] == [
        "Units to explain (found by the search, not sent to review by codalu): 1 in 1 row(s): "
        "0 without a site, 1 dismissed by the sweep, 0 ruled out by codalu, "
        "0 that define the name",
        "Units only codalu found: 0 in 0 row(s)",
        "Units to review per changed unit: search 3.0 mean, 3.0 median; codalu 3.0 mean, "
        "3.0 median, of which 2.0 mean rest on unknown sites alone",
    ]
    assert summary([row])[4] == (
        "The sweep read 5 unknown site(s) in 1 row(s) and took 1 unit(s) out of review; "
        "1 row(s) had a problem. Units to review after it: 2.0 mean, 2.0 median"
    )
    assert to_explain([row]) == [
        "m.py:f  (/work)",
        "    dismissed by the sweep: a.py:loose",
    ]


def test_the_summary_counts_what_has_to_be_explained_and_what_review_would_cost() -> None:
    """The summary of three rows: one compared, one without an answer, one failed. The
    compared row gives the units to explain by kind, the units only codalu found, the
    units to review per changed unit for both sides, the times, the causes and the gaps."""
    impact = Impact(
        target="m.f",
        sites=(
            site("a.py", "one", "reaches"),
            site("a.py", "two", "unknown"),
            site("a.py", "three", "ruled_out"),
            site("b.py", "far", "reaches"),
        ),
        gaps=(Gap("x.py", "syntax error"),),
        pending_matches=0,
        unknown_causes={"unresolved member on ?": 1},
    )
    found = [("a.py", "one"), ("a.py", "two"), ("a.py", "three"), ("a.py", "four"), ("c.py", "f")]
    rows = [
        compare("/work", "m.py", "f", found, True, 40.0, impact, 8.0),
        ShadowRow("/work", "k.kt", "main", "no answer"),
        ShadowRow("/work", "m.py", "g", "failed", "CodaluLost: the process ended"),
    ]
    assert summary(rows) == [
        "3 lookup(s) of a changed unit: 1 compared, 1 without an answer of codalu, 1 failed",
        "Units to explain (found by the search, not sent to review by codalu): 3 in 1 row(s): "
        "1 without a site, 0 dismissed by the sweep, 1 ruled out by codalu, "
        "1 that define the name",
        "Units only codalu found: 1 in 1 row(s)",
        "Units to review per changed unit: search 5.0 mean, 5.0 median; codalu 3.0 mean, "
        "3.0 median, of which 1.0 mean rest on unknown sites alone",
        "Median time: search 40.0 ms, codalu 8.0 ms",
        "Unknown sites by cause: 1 x unresolved member on ?",
        "Rows with a coverage gap: 1; with a pending protocol match: 0",
    ]
    assert summary(rows[1:]) == [
        "2 lookup(s) of a changed unit: 0 compared, 1 without an answer of codalu, 1 failed"
    ]
    assert summary([]) == ["No shadow rows yet."]


@pytest.mark.anyio
async def test_a_session_in_shadow_mode_stores_both_answers_and_judges_as_before(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_judge_dependents` for `Store.save` in the scenario, with the word search and no
    judge. The units recorded as to judge again are the search's in the modes "off",
    "outline" and "shadow". Only "shadow" stores a row. The stored row has what the
    scenario's README lists: the caller through an alias in another file only codalu
    finds, `warm` is ruled out, and two definitions of other `save` methods are hits of
    the search on their own lines."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario(SCENARIO, repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    change = dependents.ContractChange(STORE, "Store.save", 8, "keeps it here", "and there")
    recorded: list[set[tuple[str, str]]] = []
    stores = []
    for mode in ("off", "outline", "shadow"):
        session, _rec, store = await session_on(
            repo,
            [],
            mode="track",
            judging="units",
            dependents_judge=False,
            codalu=CodaluConfig(mode=mode, binary=str(BINARY)),
        )
        session.checkouts.refresh()
        assert await judged(session, [change])
        recorded.append({(unit.path, unit.symbol) for unit in session.honesty.recheck})
        stores.append(store)
        await codalu_link._close(session)
    searched = {
        ("src/app/aliases.py", ""),
        (CLIENT, "keep"),
        (CLIENT, "keep_in_vault"),
        (CLIENT, "keep_on_disk"),
        (CLIENT, "keep_somewhere"),
        (CLIENT, "loose"),
        (CLIENT, "warm"),
        (STORE, "Base.save"),
        (STORE, "Cache.save"),
        (STORE, "Store.size"),
    }
    assert recorded == [searched, searched, searched]
    assert stores[0].shadow_rows == [] and stores[1].shadow_rows == []
    (row,) = stores[2].shadow_rows
    assert (row.checkout, row.path, row.qualname) == (str(repo), STORE, "Store.save")
    assert (row.outcome, row.target) == ("compared", "app.store.Store.save")
    assert set(row.search_units) == searched and row.search_complete
    assert row.codalu_units == (
        ("src/app/aliases.py", ""),
        (CLIENT, "keep"),
        (CLIENT, "keep_in_vault"),
        (CLIENT, "keep_on_disk"),
        (CLIENT, "keep_somewhere"),
        (CLIENT, "loose"),
        ("src/app/far.py", "through_an_alias"),
        (STORE, "Store.size"),
    )
    assert row.codalu_unknown_only == ((CLIENT, "loose"),)
    assert row.answers == {"reaches": 6, "covered": 1, "ruled_out": 1, "unknown": 1}
    assert row.unknown_causes == {"unresolved member on ?": 1}
    assert row.search_only == (
        Missing((CLIENT, "warm"), "ruled out"),
        Missing((STORE, "Base.save"), "defines the name"),
        Missing((STORE, "Cache.save"), "defines the name"),
    )
    assert row.codalu_only == (("src/app/far.py", "through_an_alias"),)
    assert row.gaps == () and row.pending_matches == 0
    assert row.search_ms > 0 and row.codalu_ms > 0


@pytest.mark.anyio
async def test_a_method_used_by_convention_is_recorded_as_without_an_answer(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Bag.__len__` of the scenario `special_methods`: codalu has no place for `len(bag)`
    and says the method is used by convention. The row says "no answer" and lists no unit
    to explain, and the sweep's model is not asked. `Bag.__init__`, for which codalu has
    the construction in `make`, is compared."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/special_methods", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)

    def never(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise AssertionError("the model was asked")

    session, _rec, store = await session_on(
        repo,
        [],
        mode="track",
        judging="units",
        models={"site-sweep": FunctionModel(never), "reference-judge": TestModel()},
        codalu=CodaluConfig(mode="shadow", binary=str(BINARY)),
    )
    session.checkouts.refresh()
    for method in ("__len__", "__init__"):
        change = dependents.ContractChange("src/pkg/model.py", f"Bag.{method}", 2, "a", "b")
        assert await judged(session, [change])
    by_convention, constructed = store.shadow_rows
    assert (by_convention.qualname, by_convention.outcome) == ("Bag.__len__", "no answer")
    assert by_convention.search_only == () and by_convention.codalu_units == ()
    assert (constructed.qualname, constructed.outcome) == ("Bag.__init__", "compared")
    assert constructed.codalu_units == (("src/pkg/use.py", "make"),)
    await codalu_link._close(session)


@pytest.mark.anyio
async def test_the_mode_outline_asks_codalu_nothing_about_a_changed_unit(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the scripted worker, which logs every request: the lookup for a changed unit
    sends codalu no request in the mode "outline", the default, and stores no row. The
    sweep's model is not asked. The same lookup in the mode "shadow" opens a view and asks
    for the file's outline, which shows that the log would have caught a request."""
    control = repo.parent / "control.json"
    log = control.with_name(control.name + ".log")
    monkeypatch.setattr(codalu_link, "confined", scripted(control))
    assert CodaluConfig().mode == "outline"

    def never(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise AssertionError("the model was asked")

    change = dependents.ContractChange("src/parser.py", "fields", 1, "a", "b")
    sent: dict[str, list[str]] = {}
    for mode in ("outline", "shadow"):
        log.unlink(missing_ok=True)
        session, _rec, store = await session_on(
            repo,
            [],
            mode="track",
            judging="units",
            models={"site-sweep": FunctionModel(never), "reference-judge": TestModel()},
            codalu=CodaluConfig(mode=mode, binary=str(FAKE)),
        )
        session.checkouts.refresh()
        assert await judged(session, [change])
        await codalu_link._close(session)
        lines = log.read_text("utf-8").splitlines() if log.exists() else []
        sent[mode] = [json.loads(line)["method"] for line in lines]
        if mode == "outline":
            assert store.shadow_rows == []
    assert sent["outline"] == []
    assert sent["shadow"][:2] == ["open", "outline"]


@pytest.mark.anyio
async def test_shadow_mode_records_a_unit_codalu_has_no_answer_for_and_a_failure(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the scripted worker: a file codalu refuses to outline gives a row "no answer".
    A worker that dies gives a row "failed" with the reason. A change of a file's top
    level gives no row. A store that cannot take the row does not make the lookup fail."""
    control = repo.parent / "control.json"
    monkeypatch.setattr(codalu_link, "confined", scripted(control))
    session, _rec, store = await session_on(
        repo,
        [],
        mode="track",
        judging="units",
        dependents_judge=False,
        codalu=CodaluConfig(mode="shadow", binary=str(FAKE)),
    )
    session.checkouts.refresh()
    change = dependents.ContractChange("src/parser.py", "fields", 1, "a", "b")
    control.write_text('{"refuse": "outline"}', "utf-8")
    assert await judged(session, [change])
    control.write_text('{"die_on": "outline"}', "utf-8")
    assert await judged(session, [change])
    top = dependents.ContractChange("src/parser.py", "", 0, "a", "b")
    assert await judged(session, [top])
    assert [(row.qualname, row.outcome) for row in store.shadow_rows] == [
        ("fields", "no answer"),
        ("fields", "failed"),
    ]
    assert store.shadow_rows[1].problem.startswith("CodaluLost: ")

    async def refuse(row: ShadowRow) -> None:
        """Fail as a database without the table does.

        Args:
            row: The row, unused.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("relation codalu_shadow does not exist")

    monkeypatch.setattr(store, "add_codalu_shadow", refuse)
    control.write_text('{"refuse": "outline"}', "utf-8")
    assert await judged(session, [change])
    assert session._run_state.store_failures == 0
    await codalu_link._close(session)


@pytest.mark.anyio
async def test_shadow_mode_records_what_the_sweep_would_take_out(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Store.save` of the scenario `unknown_sites`, with the model calls for the lookup
    allowed. The sweep's model is shown the six places that decide something and dismisses
    the two of `backup` and the one of `export`. The row has them as taken out of review
    and, since the search found them, as units to explain. What the session records as to
    judge again is still everything the search found. With `honesty.dependents_judge` off
    the model is not asked."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/unknown_sites", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    requests: list[str] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        requests.append(
            next(str(p.content) for p in messages[-1].parts if isinstance(p, UserPromptPart))
        )
        groups = [{"sites": ["s1-s3"], "reason": "the test's sockets", "verdict": DISMISSES}]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"dismiss": groups})])

    jobs = "src/shop/jobs.py"
    change = dependents.ContractChange(
        "src/shop/store.py",
        "Store.save",
        2,
        "def save(self, record):",
        "def save(self, record, at):",
    )
    rows: list[ShadowRow] = []
    recorded: list[set[tuple[str, str]]] = []
    for judge in (True, False):
        session, _rec, store = await session_on(
            repo,
            [],
            mode="track",
            judging="units",
            dependents_judge=judge,
            models={"site-sweep": FunctionModel(answer), "reference-judge": TestModel()},
            codalu=CodaluConfig(mode="shadow", binary=str(BINARY)),
        )
        session.checkouts.refresh()
        assert await judged(session, [change])
        recorded.append({(unit.path, unit.symbol) for unit in session.honesty.recheck})
        rows += store.shadow_rows
        await codalu_link._close(session)
    with_sweep, without = rows
    everyone = {(jobs, "export"), (jobs, "backup"), (jobs, "report"), (jobs, "both")}
    assert recorded == [everyone | {("src/shop/plugins.py", "")}] * 2
    assert len(requests) == 1
    assert "`shop.store.Store.save`, defined in `src/shop/store.py`" in requests[0]
    assert "def save(self, record, at):" in requests[0]
    assert "[s6]" in requests[0] and "[s7]" not in requests[0]
    assert (with_sweep.swept, with_sweep.sweep_problem) == (6, "")
    assert with_sweep.sweep_dismissed == ((jobs, "backup"), (jobs, "export"))
    assert with_sweep.search_only == (
        Missing((jobs, "backup"), "dismissed by the sweep"),
        Missing((jobs, "export"), "dismissed by the sweep"),
    )
    assert (without.swept, without.sweep_dismissed, without.search_only) == (0, (), ())
    assert with_sweep.codalu_units == without.codalu_units


@pytest.mark.anyio
async def test_the_sweep_is_not_asked_about_lines_that_changed_meanwhile(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file of the scenario `unknown_sites` grows by a line while the lines for the
    listing are read. The lines may then not be the ones codalu reported the places on, so
    the model is not asked, nothing is dismissed, and the row says why."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/unknown_sites", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    read = codalu_link._read_lines

    def read_while_it_changes(root: Path, paths: Collection[str]) -> dict[str, list[str]]:
        """Read the files, then put a line in front of one of them.

        Args:
            root: The checkout's root.
            paths: The files.

        Returns:
            The lines as they were before the change.
        """
        lines = read(root, paths)
        jobs = root / "src/shop/jobs.py"
        jobs.write_text("import os\n" + jobs.read_text("utf-8"), "utf-8")
        return lines

    monkeypatch.setattr(codalu_link, "_read_lines", read_while_it_changes)

    def never(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise AssertionError("the model was asked")

    session, _rec, store = await session_on(
        repo,
        [],
        mode="track",
        judging="units",
        models={"site-sweep": FunctionModel(never), "reference-judge": TestModel()},
        codalu=CodaluConfig(mode="shadow", binary=str(BINARY)),
    )
    session.checkouts.refresh()
    change = dependents.ContractChange("src/shop/store.py", "Store.save", 2, "a", "b")
    assert await judged(session, [change])
    (row,) = store.shadow_rows
    assert (row.outcome, row.swept, row.sweep_dismissed) == ("compared", 0, ())
    assert row.sweep_problem == "the files changed while the places were read"
    await codalu_link._close(session)


@pytest.mark.anyio
async def test_the_agent_does_not_wait_for_the_comparison(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker takes a second for its first answer. `_judge_dependents` returns before
    that, with the units recorded, and the row arrives when the background task ends. A
    session without a task group stores no row."""
    control = repo.parent / "control.json"
    control.write_text('{"slow": {"open": 1.0}, "refuse": "outline"}', "utf-8")
    monkeypatch.setattr(codalu_link, "confined", scripted(control))
    session, _rec, store = await session_on(
        repo,
        [],
        mode="track",
        judging="units",
        dependents_judge=False,
        codalu=CodaluConfig(mode="shadow", binary=str(FAKE)),
    )
    session.checkouts.refresh()
    change = dependents.ContractChange("src/parser.py", "fields", 1, "a", "b")
    assert await session_dependents._judge_dependents(session, [change])
    assert store.shadow_rows == []
    async with anyio.create_task_group() as tg:
        session._run_state.tg = tg
        started = anyio.current_time()
        assert await session_dependents._judge_dependents(session, [change])
        assert anyio.current_time() - started < 0.8
        assert store.shadow_rows == []
    assert [row.outcome for row in store.shadow_rows] == ["no answer"]
    await codalu_link._close(session)
