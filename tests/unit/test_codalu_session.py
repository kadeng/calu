"""`calu.session.codalu_link`: when a session uses codalu, and what it says when it stops.

The worker is the scripted one of `fake_codalu.py`. The sessions are built on the small
repository of the honesty session tests and never run a turn.
"""

import json
from pathlib import Path

import pytest

from calu.codalu.service import SHARED
from calu.codalu.worker import CodaluLost
from calu.config import CodaluConfig, CodaluMode
from calu.session import Session, codalu_link
from tests.unit import test_honesty_session
from tests.unit.helpers import Recorder
from tests.unit.test_codalu_service import FAKE, scripted, sent
from tests.unit.test_honesty_session import logs, session_on

pytestmark = pytest.mark.anyio

repo = test_honesty_session.repo
"""The fixture of the honesty session tests: a small git repository in a temporary folder."""


async def session_with(
    repo: Path, monkeypatch: pytest.MonkeyPatch, mode: CodaluMode = "shadow", binary: Path = FAKE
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
    """The first question finds that the program speaks protocol version 2. The unit around
    a place is then not known, the session says once that it does not use codalu, and it
    has no ledger afterwards."""
    session, rec, control = await session_with(repo, monkeypatch)
    control.write_text(json.dumps({"version": 2}), "utf-8")
    around = await codalu_link._around(session, session.checkouts.main)
    assert around is not None
    assert await around([("src/parser.py", 1)]) == [None]
    assert "speaks protocol version 2" in logs(rec)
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
