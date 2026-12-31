"""`calu.session.codalu_link`: when a session uses codalu, and what it says when it stops.

The worker is the scripted one of `fake_codalu.py`. Four tests use the real program and
are skipped when it was not built: two of the honesty graph, on the scenario
`test-scenarios/codalu/search_and_codalu_differ`, the one about a review that mixes
languages, on `test-scenarios/codalu/users_in_other_languages`, and the one about what the
judged units use, on `test-scenarios/codalu/callee_contracts`.
The sessions are built on the small repository of the honesty session tests and never run
a turn.
"""

import json
from pathlib import Path

import pytest

from calu.codalu.service import SHARED
from calu.codalu.worker import CodaluLost
from calu.config import CodaluConfig, CodaluMode
from calu.honesty import ReviewFile
from calu.refindex.launch import plain
from calu.refindex.model import Place, Referrers, Unit
from calu.refindex.search import SearchIndex
from calu.session import Session, codalu_link, review_runs
from tests.unit import test_honesty_session
from tests.unit.helpers import Recorder
from tests.unit.scenarios import copy_scenario
from tests.unit.test_codalu_real import BINARY
from tests.unit.test_codalu_service import FAKE, scripted, sent
from tests.unit.test_honesty_session import logs, session_on

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""


async def session_with(
    repo: Path, monkeypatch: pytest.MonkeyPatch, mode: CodaluMode = "outline", binary: Path = FAKE
) -> tuple[Session, Recorder, Path]:
    """Build a session whose codalu program is the scripted worker.

    Args:
        repo: The test repository.
        monkeypatch: Makes `codalu_link` start the scripted worker in place of the program.
        mode: `honesty.codalu.mode`.
        binary: `honesty.codalu.binary`; the scripted worker's file by default.

    Returns:
        The session, its event recorder and the worker's control file, which lies beside
        the repository.
    """
    control = repo.parent / "control.json"
    monkeypatch.setattr(codalu_link, "confined", scripted(control))
    session, rec, _store = await session_on(
        repo, [], judging="units", codalu=CodaluConfig(mode=mode, binary=str(binary))
    )
    session.checkouts.refresh()
    return session, rec, control


async def test_with_the_mode_off_a_session_has_no_ledger(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`honesty.codalu.mode` "off" gives no ledger and no warning, and nothing is started."""
    session, rec, control = await session_with(repo, monkeypatch, mode="off")
    assert await codalu_link._ledger(session, session.checkouts.main) is None
    assert "codalu" not in logs(rec) and sent(control) == []


async def test_a_missing_program_switches_codalu_off_with_one_warning(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a file at the named place there is no ledger. The session says once why and
    where it looked, and stays silent the second time."""
    missing = repo.parent / "no-codalu"
    session, rec, _control = await session_with(repo, monkeypatch, binary=missing)
    for _ in range(2):
        assert await codalu_link._ledger(session, session.checkouts.main) is None
    assert logs(rec).count("codalu is not used in this session") == 1
    assert f"no program at `{missing}`" in logs(rec)


async def test_a_session_keeps_one_ledger_per_checkout_and_gives_it_back(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ledger is made once and opens the checkout with git's files. `_close` frees its
    view and stops the worker, since no other session uses the checkout's service."""
    session, _rec, control = await session_with(repo, monkeypatch)
    ledger = await codalu_link._ledger(session, session.checkouts.main)
    assert ledger is not None
    assert await codalu_link._ledger(session, session.checkouts.main) is ledger
    await ledger.present()
    assert sent(control)[0]["params"]["analysis"] == [".gitignore", "README", "src/parser.py"]
    assert sent(control)[0]["params"]["source_roots"] == ["src"]
    worker = ledger.service._worker
    assert worker is not None and worker.alive
    await codalu_link._close(session)
    assert session._codalu == {} and not worker.alive
    assert [entry["method"] for entry in sent(control)] == ["open", "release"]
    assert SHARED._held == {}


async def test_a_program_of_another_version_switches_codalu_off(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first question finds that the program speaks protocol version 1. The unit around
    a place is then not known, the session says once that it does not use codalu, and it
    has no ledger afterwards."""
    session, rec, control = await session_with(repo, monkeypatch)
    control.write_text(json.dumps({"version": 1}), "utf-8")
    around = await codalu_link._around(session, session.checkouts.main)
    assert around is not None
    assert await around([("src/parser.py", 1)]) == [None]
    assert "speaks protocol version 1" in logs(rec)
    assert logs(rec).count("codalu is not used in this session") == 1
    assert await codalu_link._ledger(session, session.checkouts.main) is None
    assert await codalu_link._around(session, session.checkouts.main) is None
    assert sent(control) == [] and SHARED._held == {}


async def test_two_requests_without_a_reply_end_codalu_for_the_checkout(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker dies on every `outline`. The first failure is noted without a warning,
    the second one makes the ledger give up: the session says so once, names the checkout,
    and has no ledger for it afterwards."""
    session, rec, control = await session_with(repo, monkeypatch)
    control.write_text(json.dumps({"die_on": "outline"}), "utf-8")
    main = session.checkouts.main
    around = await codalu_link._around(session, main)
    assert around is not None
    assert await around([("src/parser.py", 1)]) == [None]
    assert "gave no reply to two requests" not in logs(rec)
    assert await around([("src/parser.py", 1)]) == [None]
    assert logs(rec).count(f"gave no reply to two requests about {main.root}") == 1
    assert await codalu_link._ledger(session, main) is None
    assert await codalu_link._around(session, main) is None
    await codalu_link._close(session)


async def test_a_failure_that_is_no_lost_worker_is_only_logged(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_failed` with a lost worker that did not make the ledger give up warns nobody."""
    session, rec, _control = await session_with(repo, monkeypatch)
    main = session.checkouts.main
    assert await codalu_link._ledger(session, main) is not None
    await codalu_link._failed(session, main, CodaluLost("the process ended"))
    assert "codalu" not in logs(rec)
    assert await codalu_link._ledger(session, main) is not None
    await codalu_link._close(session)


async def test_a_file_codalu_does_not_read_costs_the_other_files_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A review of a Rust file and a Scala file of the scenario
    `users_in_other_languages`. codalu refuses a view that replaces a Scala file, so the
    Scala file is left out of the views: the Rust file gets both outlines, of the text
    read and of the earlier text, and the Scala file gets none."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/users_in_other_languages", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    session, rec, _store = await session_on(
        repo, [], mode="track", codalu=CodaluConfig(mode="outline", binary=str(BINARY))
    )
    session.checkouts.refresh()
    rust = (repo / "src/c.rs").read_text("utf-8")
    scala = (repo / "app/Main.scala").read_text("utf-8")
    earlier = "pub fn print_something_c() {}\n"
    found = await codalu_link._outlines(
        session,
        [
            ReviewFile("src/c.rs", "0" * 64, rust, whole=True, earlier=earlier),
            ReviewFile("app/Main.scala", "1" * 64, scala, whole=True, earlier=scala),
        ],
    )
    assert list(found) == ["src/c.rs"]
    now, before = found["src/c.rs"]
    # The first entry has only the names the top level binds.
    assert [(unit.name, unit.first_line, unit.last_line) for unit in now] == [
        ("", 0, 0),
        ("print_something_c", 1, 4),
        ("twice", 6, 10),
    ]
    assert [unit.name for unit in before] == ["", "print_something_c"]
    assert "codalu" not in logs(rec)
    await codalu_link._close(session)


async def test_what_the_judged_units_use_is_asked_in_the_text_the_review_read(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scenario `callee_contracts`, in the default mode "outline". The review read a
    text of `jobs.py` in which `keep` also calls `opened`, which the file on disk does
    not. `keep` is the one unit that differs from the earlier text, so it is the one
    asked about. Its uses are those of the text read: `Store.save`, `Store.size` and
    `open_store`, each with signature and doc comment and with its file named as the
    review names files, and the unresolved `other.save`. With the mode "off" nothing is
    asked and nothing comes back."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/callee_contracts", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    path = "src/shop/jobs.py"
    on_disk = (repo / path).read_text("utf-8")
    read = on_disk.replace(
        "    return store.size()\n", "    opened('x')\n    return store.size()\n"
    )
    assert read != on_disk
    file = ReviewFile(path, "0" * 64, read, whole=True, earlier=on_disk)
    found = []
    for mode in ("outline", "off"):
        session, rec, _store = await session_on(
            repo, [], mode="track", codalu=CodaluConfig(mode=mode, binary=str(BINARY))
        )
        session.checkouts.refresh()
        plans = await review_runs._unit_plans(session, [file])
        found.append((plans, await codalu_link._uses(session, [file], plans)))
        assert "codalu" not in logs(rec)
        await codalu_link._close(session)
    plans, uses = found[0]
    assert plans[path].judge == ("keep",)
    assert list(uses) == [(path, "keep")]
    kept = uses[path, "keep"]
    assert [(used.name, used.path) for used in kept.used] == [
        ("shop.store.Store.save", "src/shop/store.py"),
        ("shop.store.open_store", "src/shop/store.py"),
        ("shop.store.Store.size", "src/shop/store.py"),
    ]
    assert kept.used[1].contract == (
        "def open_store(path: str) -> Store:\n"
        "Open the store at `path`, creating its file if it is missing."
    )
    assert kept.unresolved == ("other.save",)
    assert found[1] == ({}, {})


class Elsewhere:
    """An index that gives one fixed answer and counts how often it is asked."""

    def __init__(self) -> None:
        """Start with no question asked."""
        self.asked = 0

    async def referrers(self, unit: Unit) -> Referrers:
        """Count the question and give the fixed answer.

        Args:
            unit: The unit, unused.

        Returns:
            One unclear place in `elsewhere.py`.
        """
        self.asked += 1
        return Referrers(unclear=(Place("elsewhere.py", 1, 0),))


async def test_the_graphs_users_come_from_the_other_index_when_codalu_has_none(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the mode "off", with a file codalu refuses, and after the worker died, the
    answer is the other index's. The failure is noted and warns nobody the first time."""
    unit = Unit("src/parser.py", "fields", 1)
    off, _rec, control = await session_with(repo, monkeypatch, mode="off")
    other = Elsewhere()
    users = codalu_link.GraphUsers(off, off.checkouts.main, other)
    assert (await users.referrers(unit)).unclear == (Place("elsewhere.py", 1, 0),)
    assert sent(control) == []

    session, rec, control = await session_with(repo, monkeypatch)
    users = codalu_link.GraphUsers(session, session.checkouts.main, other)
    control.write_text(json.dumps({"refuse": "outline"}), "utf-8")
    assert (await users.referrers(unit)).unclear == (Place("elsewhere.py", 1, 0),)
    control.write_text(json.dumps({"die_on": "outline"}), "utf-8")
    assert (await users.referrers(unit)).unclear == (Place("elsewhere.py", 1, 0),)
    assert other.asked == 3 and "codalu" not in logs(rec)
    await codalu_link._close(session)


async def test_the_graphs_users_are_codalus_sites(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For `Store.save` of the scenario, codalu's sites are the places: the caller through
    an alias in another file is confirmed, which the word search does not find. The call
    on a `Cache` is dismissed, and the call on an untyped value is unclear."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/search_and_codalu_differ", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    session, _rec, _store = await session_on(
        repo, [], mode="track", codalu=CodaluConfig(mode="outline", binary=str(BINARY))
    )
    session.checkouts.refresh()
    users = codalu_link.GraphUsers(session, session.checkouts.main, SearchIndex(repo))
    found = await users.referrers(Unit("src/app/store.py", "Store.save", 8))
    assert [(place.path, place.line) for place in found.referrers] == [
        ("src/app/aliases.py", 3),
        ("src/app/client.py", 7),
        ("src/app/client.py", 12),
        ("src/app/client.py", 17),
        ("src/app/client.py", 22),
        ("src/app/far.py", 6),
        ("src/app/store.py", 19),
    ]
    assert [(place.path, place.line) for place in found.unclear] == [("src/app/client.py", 32)]
    assert (found.dismissed, found.complete, found.problem) == (1, True, "")
    await codalu_link._close(session)


async def test_the_honesty_graph_draws_the_callers_codalu_finds(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person marks `Store.save` of the scenario as dishonest. With codalu the graph has
    the caller through an alias and leaves out `warm`, which calls another class's `save`.
    Without codalu it is the other way round: the word search goes by the name."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario("codalu/search_and_codalu_differ", repo)
    monkeypatch.setattr(codalu_link, "confined", plain)
    callers: dict[str, set[str]] = {}
    for mode in ("outline", "off"):
        session, _rec, _store = await session_on(
            repo, [], mode="track", codalu=CodaluConfig(mode=mode, binary=str(BINARY))
        )
        session.checkouts.refresh()
        await session.mark_by_hand("src/app/store.py", "Store.save", "sends it away", client="t")
        graph = await session.honesty_graph()
        callers[mode] = {node.id for node in graph.nodes if node.state == "caller"}
        await codalu_link._close(session)
    far, warm = "src/app/far.py:through_an_alias", "src/app/client.py:warm"
    assert far in callers["outline"] and warm not in callers["outline"]
    assert far not in callers["off"] and warm in callers["off"]
    assert "src/app/client.py:keep" in callers["outline"] & callers["off"]
