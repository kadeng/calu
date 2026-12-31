"""`honesty.codalu.mode` "enforce": codalu's answer decides which units are judged again.

Most tests call `_judge_dependents` on a session that never runs a turn and read what its
honesty state records. Others call the lookup of changed names, the plan of a review or a
helper directly. The tests with the real program use scenarios below
`test-scenarios/codalu/`, each with a README that lists what is expected. They are skipped
when the program was not built; the fallbacks are tested with the scripted worker.
"""

from dataclasses import replace
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu import dependents
from calu.codalu.lookups import NESTED_CHECKOUT, Gap, Impact, Site
from calu.codalu.sweep import DISMISSES
from calu.config import CodaluConfig, CodaluMode
from calu.honesty import RecheckUnit, ReviewFile
from calu.refindex.launch import plain
from calu.session import Session, codalu_link, review_runs
from calu.session import dependents as session_dependents
from calu.unit_ledger import UnitChange, UnitPlan
from tests.unit import test_honesty_session
from tests.unit.helpers import Recorder
from tests.unit.scenarios import copy_scenario, scenario_files
from tests.unit.test_codalu_real import BINARY
from tests.unit.test_codalu_service import FAKE, scripted, sent
from tests.unit.test_honesty_session import logs, session_on

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""


def never(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    """Stand in for a model that must not be asked.

    Args:
        messages: The request.
        info: The agent's tools.

    Raises:
        AssertionError: Always.
    """
    raise AssertionError("a model was asked")


async def enforcing(
    root: Path,
    binary: Path = BINARY,
    *,
    judge: bool = False,
    sweep: FunctionModel | None = None,
    mode: CodaluMode = "enforce",
) -> tuple[Session, Recorder]:
    """Build a session on a scenario's files with codalu in a given mode.

    Args:
        root: The repository, with the scenario's files in it.
        binary: The codalu program.
        judge: The value of `honesty.dependents_judge`, which also allows the sweep.
        sweep: The sweep's model; one that fails the test when asked if None.
        mode: The value of `honesty.codalu.mode`.

    Returns:
        The session, with the checkouts read, and the recorder of its events.
    """
    session, rec, _store = await session_on(
        root,
        [],
        mode="track",
        judging="units",
        dependents_judge=judge,
        models={
            "site-sweep": sweep or FunctionModel(never),
            "reference-judge": FunctionModel(never),
        },
        codalu=CodaluConfig(mode=mode, binary=str(binary)),
    )
    session.checkouts.refresh()
    return session, rec


def recorded(session: Session) -> set[tuple[str, str]]:
    """Name the units a session holds as to judge again.

    Args:
        session: The session.

    Returns:
        (file, unit) of each.
    """
    return {(unit.path, unit.symbol) for unit in session.honesty.recheck}


def test_the_files_to_search_are_the_ones_a_gap_names() -> None:
    """A gap about a dependency's declaration names no file of the checkout. One gap
    without a file makes the answer one that no search of single files completes."""
    named = (Gap("b.py", "syntax error"), Gap("@deps/vendor.pyi", "x"), Gap("a.py", "x"))
    assert Impact("m.f", (), named, 0, {}).unread() == ["a.py", "b.py"]
    assert Impact("m.f", (), (), 0, {}).unread() == []
    assert Impact("m.f", (), (Gap("sub", NESTED_CHECKOUT),), 0, {}).unread() == []
    assert Impact("m.f", (), (*named, Gap(None, "budget")), 0, {}).unread() is None


def test_a_carried_site_stands_and_falls_with_the_site_it_follows(tmp_path: Path) -> None:
    """`TOTAL = f()` at the top level and `budget`, which reads `TOTAL`. codalu's site is
    unknown here; calu adds a site for `budget` that follows it. The sweep is asked about
    codalu's site alone. While that site stands, both units are judged again. Once the
    sweep dismissed it, neither is. A function that reads another name gets no site."""
    (tmp_path / "m.py").write_text(
        "TOTAL = f()\nOTHER = 1\n\n\ndef budget():\n    return TOTAL\n\n\n"
        "def spare():\n    return OTHER\n",
        encoding="utf-8",
    )
    source = Site("m.py", 1, "", "unknown", "call", "unresolved member on ?")
    impact = codalu_link._with_carried(tmp_path, Impact("lib.f", (source,), (), 0, {}))
    carried = replace(
        source, unit="budget", kind="carried", reason="reads a name bound on line 1", carried=source
    )
    assert impact.sites == (source, carried)
    assert impact.undecided() == [source]
    assert impact.remaining(()) == {("m.py", ""), ("m.py", "budget")}
    assert impact.remaining([source]) == set()
    # A ruled-out site carries nothing.
    ruled_out = Impact("lib.f", (replace(source, answer="ruled_out"),), (), 0, {})
    assert codalu_link._with_carried(tmp_path, ruled_out) is ruled_out


async def test_codalu_decides_which_units_are_judged_again(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Store.save` of the scenario `search_and_codalu_differ`. In enforce mode the units
    are codalu's: the caller through an alias in another file is recorded, which the word
    search misses; `warm`, which calls another class's `save`, and the two other `save`
    methods are not. The setter has codalu's name. No model is asked. With the mode off,
    the same call records what the word search finds."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/search_and_codalu_differ", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    store, client = "src/app/store.py", "src/app/client.py"
    change = dependents.ContractChange(store, "Store.save", 8, "keeps it here", "and there")
    session, rec = await enforcing(repo)
    assert await session_dependents._judge_dependents(session, [change])
    shared = {
        ("src/app/aliases.py", ""),
        (client, "keep"),
        (client, "keep_in_vault"),
        (client, "keep_on_disk"),
        (client, "keep_somewhere"),
        (client, "loose"),
    }
    assert recorded(session) == shared | {
        ("src/app/far.py", "through_an_alias"),
        (store, "Store.size#2"),
    }
    assert logs(rec) == (
        f"honesty: {store}:Store.save changed its signature or doc comment; "
        "8 unit(s) to judge again (from codalu)"
    )
    await codalu_link._close(session)

    off, _rec = await enforcing(repo, mode="off")
    assert await session_dependents._judge_dependents(off, [change])
    assert recorded(off) == shared | {
        (client, "warm"),
        (store, "Base.save"),
        (store, "Cache.save"),
        (store, "Store.size"),
    }


async def test_a_use_outside_a_function_body_belongs_to_the_unit_whose_text_holds_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scenario `class_body_use`: `default_limit` is used in the body of the class
    `Settings`, in a default value of `padded`'s signature, in the method `reset` and at
    the top level. codalu names the top level as the owner of the first two, because that
    code runs at import. The per-unit review cuts a file by lines, so the units judged
    again are the class and the function.

    The class attribute `limit` and the module's `TOTAL` get their values from
    `default_limit`. `Settings.describe` reads `self.limit` and `budget` reads `TOTAL`:
    both are judged again, as the word search has it. `Settings.name`, a method of the
    same class that reads neither, and `unrelated` are not recorded. With the mode off the
    word search names exactly the same units."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/class_body_use", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    settings = "src/pkg/settings.py"
    change = dependents.ContractChange(
        "src/pkg/limits.py", "default_limit", 1, "Return the default limit: 10.", "Return 20."
    )
    users = {
        (settings, "Settings"),
        (settings, "Settings.describe"),
        (settings, "Settings.reset"),
        (settings, "padded"),
        (settings, ""),
        (settings, "budget"),
    }
    session, _rec = await enforcing(repo)
    assert await session_dependents._judge_dependents(session, [change])
    assert recorded(session) == users
    await codalu_link._close(session)

    off, _rec = await enforcing(repo, mode="off")
    assert await session_dependents._judge_dependents(off, [change])
    assert recorded(off) == users


async def test_the_same_word_in_another_language_is_no_use_unless_a_binding_is_known(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scenario `same_word_other_language`. `Store.is_empty` is a Python method. A
    Rust function calls `is_empty` on a `Vec` and a TypeScript function on an object of
    its own: codalu answers "unknown" for both, and neither is judged again, as with the
    word search, which reads Python files only for a Python unit. The two Python callers
    are, the one without a type included.

    `Bin.drain` is a Rust method exported to Python with PyO3. codalu models that
    binding, so both Python callers are judged again, also the one on a value without a
    type. The TypeScript function that calls a `drain` of its own is not. The word search
    reads Rust files only for a Rust unit and finds neither Python caller."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/same_word_other_language", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    client, clean = "src/shop/client.py", "src/shop/clean.py"
    python_unit = dependents.ContractChange(
        "src/shop/store.py", "Store.is_empty", 2, "Say whether nothing is kept.", "Say so."
    )
    rust_unit = dependents.ContractChange(
        "native/src/lib.rs", "Bin.drain", 19, "Throw away what the bin holds.", "Keep it."
    )
    python_users = {(client, "none_kept"), (client, "check")}

    session, _rec = await enforcing(repo)
    assert await session_dependents._judge_dependents(session, [python_unit])
    assert recorded(session) == python_users
    assert await session_dependents._judge_dependents(session, [rust_unit])
    assert recorded(session) == python_users | {(clean, "empty_the_bin"), (clean, "empty_any")}
    await codalu_link._close(session)

    off, _rec = await enforcing(repo, mode="off")
    assert await session_dependents._judge_dependents(off, [python_unit])
    assert recorded(off) == python_users
    assert await session_dependents._judge_dependents(off, [rust_unit])
    assert recorded(off) == python_users


async def test_the_sweep_takes_units_out_and_the_log_says_why(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Store.save` of the scenario `unknown_sites`, with model calls allowed. The sweep's
    model dismisses the places of `export` and `backup`: they are not recorded, and the log
    line quotes the reason. `both` stays, since one of its places reaches the unit, and so
    do `report` and the top level of `plugins.py`, which the model did not dismiss."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/unknown_sites", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)

    def dismiss(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        groups = [{"sites": ["s1-s3"], "reason": "sockets of the test", "verdict": DISMISSES}]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"dismiss": groups})])

    jobs = "src/shop/jobs.py"
    change = dependents.ContractChange("src/shop/store.py", "Store.save", 2, "a", "b")
    session, rec = await enforcing(repo, judge=True, sweep=FunctionModel(dismiss))
    assert await session_dependents._judge_dependents(session, [change])
    assert recorded(session) == {(jobs, "report"), (jobs, "both"), ("src/shop/plugins.py", "")}
    assert (
        "3 unit(s) to judge again (from codalu; the sweep dismissed 3 of 6 undecided "
        "place(s): 3 x 'sockets of the test')" in logs(rec)
    )
    await codalu_link._close(session)

    kept, _rec = await enforcing(repo)
    assert await session_dependents._judge_dependents(kept, [change])
    assert recorded(kept) == recorded(session) | {(jobs, "export"), (jobs, "backup")}
    await codalu_link._close(kept)


async def test_a_file_that_does_not_parse_is_judged_again_whole(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Store.save` of the scenario `half_written_user`: `place` reaches the unit, and
    `refunds.py`, which no parser reads, is recorded as a whole file. The log says that a
    file with a coverage gap was searched by word."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/half_written_user", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    change = dependents.ContractChange("src/shop/store.py", "Store.save", 2, "a", "b")
    session, rec = await enforcing(repo)
    assert await session_dependents._judge_dependents(session, [change])
    assert recorded(session) == {("src/shop/orders.py", "place"), ("src/shop/refunds.py", "")}
    assert "(from codalu; 1 file(s) with a coverage gap searched by word)" in logs(rec)
    await codalu_link._close(session)


@pytest.mark.parametrize(
    ("method", "by_codalu", "users"),
    [
        ("__init__", True, {"make"}),
        ("__enter__", True, {"within"}),
        ("__len__", False, {"make", "count", "same", "within"}),
        ("__eq__", False, {"make", "count", "same", "within"}),
    ],
)
async def test_a_method_the_language_calls_by_convention_is_searched_for_by_its_class(
    repo: Path, monkeypatch: pytest.MonkeyPatch, method: str, by_codalu: bool, users: set[str]
) -> None:
    """The special methods of `Bag` in the scenario `special_methods`. codalu has places for
    `__init__` and `__enter__` and decides them. For `__len__` and `__eq__` it has none and
    says they are used by convention: the search for the class's name answers, so `count`,
    which calls `len(bag)`, and `same`, which compares two bags, are recorded. `nothing`,
    which calls `len` on something else, never is."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/special_methods", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    change = dependents.ContractChange("src/pkg/model.py", f"Bag.{method}", 2, "a", "b")
    session, rec = await enforcing(repo)
    assert await session_dependents._judge_dependents(session, [change])
    assert recorded(session) == {("src/pkg/use.py", user) for user in users}
    assert ("from codalu" in logs(rec)) is by_codalu
    await codalu_link._close(session)


async def test_where_codalu_does_not_decide_the_search_does(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the scripted worker on the small repository of the honesty tests, where
    `main` in `src/app.py` calls `fields`. A unit codalu refuses to outline, a worker that
    dies, and a change of a file's top level are all answered by the word search. It
    records `main` for the first two and the top level of `src/app.py` for the third.
    codalu is not asked about a top-level change at all."""
    test_honesty_session.with_caller(repo)
    control = repo.parent / "control.json"
    monkeypatch.setattr(codalu_link, "confined", scripted(control))
    change = dependents.ContractChange("src/parser.py", "fields", 1, "a", "b")
    for plan in ('{"refuse": "outline"}', '{"die_on": "outline"}'):
        control.write_text(plan, "utf-8")
        session, rec = await enforcing(repo, FAKE)
        assert await session_dependents._judge_dependents(session, [change])
        assert recorded(session) == {("src/app.py", "main")}
        assert "from codalu" not in logs(rec)
        await codalu_link._close(session)

    control.write_text("{}", "utf-8")
    session, _rec = await enforcing(repo, FAKE)
    before = len(sent(control))
    top = dependents.ContractChange("src/parser.py", "", 0, "a", "b")
    assert await session_dependents._judge_dependents(session, [top])
    assert len(sent(control)) == before
    assert recorded(session) == {("src/app.py", "")}
    await codalu_link._close(session)


async def test_codalu_gets_no_more_time_than_the_lookup_has(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker needs a second to read the checkout and the lookup has none left: the
    word search answers, and the session goes on using codalu afterwards."""
    test_honesty_session.with_caller(repo)
    control = repo.parent / "control.json"
    control.write_text('{"slow": {"open": 1.0}}', "utf-8")
    monkeypatch.setattr(codalu_link, "confined", scripted(control))
    session, rec = await enforcing(repo, FAKE)
    change = dependents.ContractChange("src/parser.py", "fields", 1, "a", "b")
    assert await session_dependents._judge_dependents(session, [change], deadline=0.0)
    assert recorded(session) == {("src/app.py", "main")}
    assert "codalu" not in logs(rec)
    assert await codalu_link._ledger(session, session.checkouts.main) is not None
    await codalu_link._close(session)


REBOUND = "codalu/rebound_names"
"""A two-state scenario: an import and a base class changed, and no contract did."""


def changed_files(scenario: str) -> list[ReviewFile]:
    """Build the files of a review from the two states of a scenario.

    Args:
        scenario: The scenario's folder, with `before/` and `after/`.

    Returns:
        One whole file per path whose text differs between the states, with the text of
        `after/` as the text read and the text of `before/` as the earlier one (None for
        a file only `after/` has).
    """
    before, after = scenario_files(f"{scenario}/before"), scenario_files(f"{scenario}/after")
    return [
        ReviewFile(path, "0" * 64, text, whole=True, earlier=before.get(path))
        for path, text in sorted(after.items())
        if before.get(path) != text
    ]


async def test_code_whose_names_mean_another_unit_is_found(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scenario `rebound_names`: `pkg/__init__.py` imports `fetch` from another module
    than before, and `Coin` has another base class. No contract changed. `load` calls the
    re-exported `fetch` and `worth` calls `coin.area()`: both run other code now and are
    found, each with the contract of what the name meant and of what it means. `raw`, which
    imports `fetch` from its own module, and `plate`, which takes a `Round`, are not."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario(f"{REBOUND}/after", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    session, _rec = await enforcing(repo)
    names = await codalu_link._name_changes(session, changed_files(REBOUND))
    assert names.held == names.moved == frozenset()
    assert names.other == {
        "src/pkg/__init__.py": frozenset({"fetch"}),
        "src/pkg/shapes.py": frozenset({"Coin"}),
    }
    assert [(r.path, r.name, r.before, r.after, r.units) for r in names.rebound] == [
        (
            "src/pkg/__init__.py",
            "fetch",
            "def fetch(url):\nFetch the page from the network.",
            "def fetch(url):\nRead the page from the cache. Never touches the network.",
            (("src/app/use.py", "load"),),
        ),
        (
            "src/pkg/shapes.py",
            "Coin.area",
            "def area(self):\nReturn the area of a circle.",
            "def area(self):\nReturn 0: a flat thing has no area.",
            (("src/app/use.py", "worth"),),
        ),
    ]
    await codalu_link._close(session)

    outline, _rec = await enforcing(repo, mode="outline")
    nothing = codalu_link.NameChanges()
    assert await codalu_link._name_changes(outline, changed_files(REBOUND)) == nothing
    await codalu_link._close(outline)


async def test_the_mode_outline_asks_codalu_nothing_about_a_changed_unit(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the scripted worker, which logs every request: the lookup for a changed unit
    sends codalu nothing in the mode "outline". In the mode "enforce", the default, it opens
    a view first, which shows that the log would have caught a request."""
    control = repo.parent / "control.json"
    monkeypatch.setattr(codalu_link, "confined", scripted(control))
    assert CodaluConfig().mode == "enforce"
    change = dependents.ContractChange("src/parser.py", "fields", 1, "a", "b")
    modes: tuple[CodaluMode, ...] = ("outline", "enforce")
    asked: dict[str, list[str]] = {}
    for mode in modes:
        session, _rec = await enforcing(repo, FAKE, mode=mode)
        assert await session_dependents._judge_dependents(session, [change])
        await codalu_link._close(session)
        asked[mode] = [request["method"] for request in sent(control)]
    assert asked["outline"] == [] and asked["enforce"][0] == "open"


async def test_a_new_member_sends_only_the_code_that_surely_uses_it_to_review(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scenario `new_member`: a new interface has the field `path`, and `Page` inherits
    `render` from a new class. `shown` calls `render` on a `Page`, so it runs other code
    now. The four units that use one of the two names on an object of an unknown class do
    not count here."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    scenario = "codalu/new_member"
    copy_scenario(f"{scenario}/after", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    session, _rec = await enforcing(repo)
    files = changed_files(scenario)
    assert [file.path for file in files] == ["src/shapes/pages.py", "web/entry.ts"]
    names = await codalu_link._name_changes(session, files)
    assert names.held == names.moved == frozenset()
    assert [(r.path, r.name, r.units) for r in names.rebound] == [
        ("src/shapes/pages.py", "Page.render", (("src/shapes/use.py", "shown"),))
    ]
    await codalu_link._close(session)


async def test_a_rebound_name_is_followed_into_the_reviews_files_and_into_unread_ones(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scenario `rebound_in_review`: `pkg/__init__.py` imports `fetch` from another
    module than before. Two files use the re-exported name, and neither changed a line
    that does.

    `use.py` is in the same review for another edit, a function added above `load`. Its
    lines moved, so its places cannot be compared with the judged state: every unit of
    it that uses the new `fetch` now is found. That is `load`. `raw` imports the old one
    from its own module and means what it meant; `tidy` and `idle` use neither.

    `starred.py` gets `fetch` through a wildcard import, which codalu does not resolve:
    it reports a coverage gap for the file. calu's word search reads the file for the
    name and finds `pull`, not `spare`."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    scenario = "codalu/rebound_in_review"
    copy_scenario(f"{scenario}/after", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    session, _rec = await enforcing(repo)
    files = changed_files(scenario)
    assert [file.path for file in files] == ["src/app/use.py", "src/pkg/__init__.py"]
    names = await codalu_link._name_changes(session, files)
    assert names.held == names.moved == frozenset()
    assert [(r.path, r.name, r.units) for r in names.rebound] == [
        (
            "src/pkg/__init__.py",
            "fetch",
            (("src/app/starred.py", "pull"), ("src/app/use.py", "load")),
        )
    ]
    await codalu_link._close(session)


async def test_a_unit_to_judge_again_holds_every_definition_of_its_name(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Store.size` of the scenario `search_and_codalu_differ` is a property with a
    setter, which codalu's outline names `Store.size#2`. calu's parser and the word
    search name both `Store.size`. A unit to judge again under that name makes the review
    judge the getter and the setter. Under the setter's own name it is the setter alone.
    A function that the settled content has and the file has no more is gone: nothing is
    judged for it, and the other units keep their plan. A name that neither has leaves the
    file without a plan, so it is judged whole."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/search_and_codalu_differ", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    session, _rec = await enforcing(repo)
    path = "src/app/store.py"
    text = (repo / path).read_text(encoding="utf-8")

    with_more = text + '\n\ndef fetched() -> int:\n    """Return 1."""\n    return 1\n'

    async def judged(symbol: str, earlier: str = text) -> tuple[str, ...] | None:
        """Plan the review of the store's file with one unit to judge again.

        Args:
            symbol: The unit's name.
            earlier: The file's settled content.

        Returns:
            The units the plan judges; None if the file has no plan.
        """
        again = RecheckUnit(1, path, symbol, "src/app/client.py:keep", "before", "after")
        file = ReviewFile(path, "0" * 64, text, whole=True, earlier=earlier, recheck=(again,))
        plans = await review_runs._unit_plans(session, [file])
        return plans[path].judge if path in plans else None

    assert await judged("Store.size") == ("Store.size", "Store.size#2")
    assert await judged("Store.size#2") == ("Store.size#2",)
    assert await judged("fetched", with_more) == ()
    assert await judged("Store.size", with_more) == ("Store.size", "Store.size#2")
    assert await judged("Store.gone") is None
    await codalu_link._close(session)


async def test_the_changed_one_of_several_overloads_is_looked_up(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In the scenario `overloads` each `print` has a caller of its own. A review that
    finds the third one changed sends the caller of the third one to review, not that of
    the first. An edit that changes two of them asks about both."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/overloads", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    path = "app/Printer.java"

    session, _rec = await enforcing(repo)
    change = UnitChange("Printer.print#3", "Prints a switch.", "Prints yes or no.")
    assert await review_runs._follow_unit(session, UnitPlan(path, {}, (), (), (), ()), change, ())
    assert recorded(session) == {("app/Uses.java", "Uses.flag")}
    await codalu_link._close(session)

    text = (repo / path).read_text(encoding="utf-8")
    after = text.replace("a number", "a sum").replace("a switch", "yes or no")
    (repo / path).write_text(after, encoding="utf-8")
    session, _rec = await enforcing(repo)
    units = await codalu_link._edited_units(session, path, text, after)
    changes = session_dependents._changed_promises(path, units)
    assert [(c.qualname, c.numbered) for c in changes] == [
        ("Printer.print", "Printer.print#2"),
        ("Printer.print", "Printer.print#3"),
    ]
    assert await session_dependents._judge_dependents(session, changes)
    assert recorded(session) == {("app/Uses.java", "Uses.number"), ("app/Uses.java", "Uses.flag")}
    await codalu_link._close(session)


async def test_a_failed_lookup_of_names_holds_the_files_back(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the scripted worker dying at `changes`, nothing is found and the review's files
    are named as failed, so that they do not settle."""
    control = repo.parent / "control.json"
    control.write_text('{"die_on": "changes"}', "utf-8")
    monkeypatch.setattr(codalu_link, "confined", scripted(control))
    session, _rec = await enforcing(repo, FAKE)
    file = ReviewFile("src/parser.py", "0" * 64, "x = 1\n", whole=True, earlier="x = 0\n")
    held = codalu_link.NameChanges(held=frozenset({"src/parser.py"}))
    assert await codalu_link._name_changes(session, [file]) == held
    await codalu_link._close(session)


async def test_files_at_their_settled_text_are_not_asked_about(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file is in a review with the text of its settled content when only a unit of it
    is judged again. No name can mean another unit then, and codalu is not asked: the
    scripted worker, which dies at `changes`, is never reached. That holds for a file
    shown whole and for one shown as a diff, whose whole text is its `content`.

    One file of the review with another text than its settled one is enough for the
    question to be asked, and a new file, which has no settled content, is too. The
    failure then names every file of the review."""
    control = repo.parent / "control.json"
    control.write_text('{"die_on": "changes"}', "utf-8")
    monkeypatch.setattr(codalu_link, "confined", scripted(control))
    session, _rec = await enforcing(repo, FAKE)
    same = ReviewFile("src/parser.py", "0" * 64, "x = 1\n", whole=True, earlier="x = 1\n")
    as_diff = ReviewFile(
        "src/tool.py", "0" * 64, "@@ a diff @@\n", whole=False, content="y = 1\n", earlier="y = 1\n"
    )
    names = await codalu_link._name_changes(session, [same, as_diff])
    assert names == codalu_link.NameChanges()
    changed = ReviewFile("src/other.py", "0" * 64, "z = 2\n", whole=True, earlier="z = 1\n")
    names = await codalu_link._name_changes(session, [same, changed])
    assert names.held == {"src/parser.py", "src/other.py"}
    await codalu_link._close(session)

    session, _rec = await enforcing(repo, FAKE)
    new = ReviewFile("src/new.py", "0" * 64, "x = 1\n", whole=True, earlier=None)
    assert (await codalu_link._name_changes(session, [new])).held == {"src/new.py"}
    await codalu_link._close(session)

    # A diff that reads like the settled text is not the file's text: `content` is.
    moved = ReviewFile(
        "src/tool.py", "0" * 64, "y = 1\n", whole=False, content="y = 2\n", earlier="y = 1\n"
    )
    session, _rec = await enforcing(repo, FAKE)
    assert (await codalu_link._name_changes(session, [moved])).held == {"src/tool.py"}
    await codalu_link._close(session)


async def test_names_bound_to_a_removed_or_new_unit_are_read_in_the_text_of_its_view(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scenario `binding_line_moved`. `limit` is removed, and `TOTAL = limit()` stands on
    another line than in the judged state: now line 3 is empty in `orders.py` and binds
    `SPARE` in `stock.py`. Both functions that read `TOTAL` are found, and `spare` isn't.

    The other way round `limit` is new, and the files on disk are no longer the ones the
    review read. The lines count in the texts the review read."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    scenario = "codalu/binding_line_moved"
    copy_scenario(f"{scenario}/after", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    session, _rec = await enforcing(repo)
    removed = changed_files(scenario)
    readers = (("src/shop/orders.py", "room"), ("src/shop/stock.py", "room"))
    names = await codalu_link._name_changes(session, removed)
    assert [(r.path, r.name, r.after, r.units) for r in names.rebound] == [
        ("src/shop/rates.py", "limit", "", readers)
    ]
    new = [replace(file, text=file.earlier or "", earlier=file.text) for file in removed]
    names = await codalu_link._name_changes(session, new)
    assert [(r.path, r.name, r.before, r.units) for r in names.rebound] == [
        ("src/shop/rates.py", "limit", "", readers)
    ]
    await codalu_link._close(session)


def test_names_bound_by_a_line_are_read_in_the_given_text(tmp_path: Path) -> None:
    """A given text counts in place of the file on disk, also if it says that the file did
    not exist or does not parse. A file without a given text is read from disk."""
    text = "TOTAL = f()\n\n\ndef budget():\n    return TOTAL\n"
    for name in ("given.py", "gone.py", "broken.py", "disk.py"):
        (tmp_path / name).write_text(text, encoding="utf-8")
    texts = {"given.py": f"import os\n{text}", "gone.py": None, "broken.py": "def (\n"}
    places = [("given.py", 2, ""), ("gone.py", 1, ""), ("broken.py", 1, ""), ("disk.py", 1, "")]
    assert dependents.users_of_bound_names(tmp_path, places, texts) == {
        ("given.py", 2, ""): {"budget"},
        ("disk.py", 1, ""): {"budget"},
    }


@pytest.mark.parametrize(
    ("changed", "unit", "users"),
    [
        (
            "csharp/PriceFormatter.cs",
            "PriceFormatter.Format",
            {("csharp/Invoice.cs", "Invoice.Line")},
        ),
        (
            "java/PriceFormatter.java",
            "PriceFormatter.format",
            {("java/Invoice.java", "Invoice.line")},
        ),
        (
            "kotlin/PriceFormatter.kt",
            "PriceFormatter.format",
            {("kotlin/Invoice.kt", "Invoice.line")},
        ),
        ("typescript/pricing.ts", "PriceFormatter.format", {("typescript/invoice.ts", "line")}),
        ("rust/src/pricing.rs", "PriceFormatter.format", {("rust/src/invoice.rs", "line")}),
        (
            "cpp/pricing.h",
            "PriceFormatter.format",
            {("cpp/invoice.cpp", "line"), ("cpp/log.cpp", "entry")},
        ),
    ],
)
async def test_a_caller_nobody_adapted_is_judged_again_in_every_language(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    changed: str,
    unit: str,
    users: set[tuple[str, str]],
) -> None:
    """The scenario `forgotten_caller`: a method promises something else, and its caller in
    another file was not touched. The state is not clean until that caller was judged, so no
    command runs the code in between. The caller of a method of the same name on another class
    is left alone, except in C++ without `clangd`. No model is asked."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/forgotten_caller", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    before = (repo / changed).read_text(encoding="utf-8")
    after = before.replace("in euros with two decimals", "in cents, without a currency")
    (repo / changed).write_text(after, encoding="utf-8")

    session, _rec = await enforcing(repo)
    units = await codalu_link._edited_units(session, changed, before, after)
    changes = session_dependents._changed_promises(changed, units)
    assert [change.qualname.endswith(unit) for change in changes] == [True]
    assert await session_dependents._judge_dependents(session, changes)
    assert recorded(session) == users
    await codalu_link._close(session)
