"""`calu.codalu.views.ViewLedger` against the scripted worker of `fake_codalu.py`.

The scripted worker counts the handles of each view as codalu does and reports them with
every query, so the tests can tell whether the ledger frees what it replaces.
"""

import json
import os
import signal
from pathlib import Path

import anyio
import pytest

from calu.codalu.scope import Scope
from calu.codalu.views import ViewLedger
from calu.codalu.worker import CodaluError, CodaluLost, CodaluRefused
from tests.unit.test_codalu_service import sent, service_on

pytestmark = pytest.mark.anyio

SCOPE = Scope(("a.py", "b.py"), ("a.py",), ("",))


class fixed:
    """A scope function that answers with the scope it holds and records its calls."""

    def __init__(self, scope: Scope = SCOPE) -> None:
        """Start with a scope and no recorded call.

        Args:
            scope: The scope to answer with; a test may replace `scope` later.
        """
        self.scope = scope
        self.asked: list[frozenset[str]] = []

    def __call__(self, also: frozenset[str]) -> Scope:
        """Record the call and return the scope.

        Args:
            also: The files the ledger wants in the scope besides the ones on disk.

        Returns:
            The scope held now.
        """
        self.asked.append(also)
        return self.scope


def methods(control: Path) -> list[str]:
    """Name the methods the scripted workers of a test were sent, oldest first.

    Args:
        control: The control file of the test.

    Returns:
        The method of each request.
    """
    return [entry["method"] for entry in sent(control)]


async def test_the_checkout_is_opened_once_and_refreshed_after_that(tmp_path: Path) -> None:
    """The first `present` opens the checkout with the scope's files and roots. The next
    ones refresh it and free the handle the refresh added, so one handle stays."""
    control = tmp_path / "control.json"
    service = service_on(control)
    ledger = ViewLedger(service, fixed())
    try:
        first = await ledger.present()
        assert sent(control)[0]["params"] == {
            "root": str(tmp_path),
            "analysis": ["a.py", "b.py"],
            "judgement": ["a.py"],
            "source_roots": [""],
        }
        assert await ledger.present() == first
        assert await ledger.present(full_hash=True) == first
        assert methods(control) == ["open", "view", "release", "view", "release"]
        assert sent(control)[1]["params"] == {"base": first}
        assert sent(control)[3]["params"] == {"base": first, "full_hash": True}
        assert (await ledger.ask("stats", view=first))["handles"] == {first: 1}
        await ledger.close()
        assert (await service.call("types", {})).result["handles"] == {first: 0}
    finally:
        await service.close()


async def test_a_changed_scope_opens_the_checkout_anew(tmp_path: Path) -> None:
    """When a file was added, the old view is freed and the checkout is opened with the new
    list. The files asked for with `also` reach the scope function."""
    control = tmp_path / "control.json"
    service = service_on(control)
    scope = fixed()
    ledger = ViewLedger(service, scope)
    try:
        first = await ledger.present()
        scope.scope = Scope(("a.py", "b.py", "gone.py"), ("a.py", "gone.py"), ("",))
        second = await ledger.present(also=["gone.py"])
        assert second != first
        assert scope.asked == [frozenset(), frozenset({"gone.py"})]
        assert methods(control) == ["open", "release", "open"]
        assert sent(control)[2]["params"]["analysis"] == ["a.py", "b.py", "gone.py"]
        assert (await ledger.ask("stats", view=second))["handles"] == {first: 0, second: 1}
    finally:
        await service.close()


async def test_a_derived_view_is_freed_when_its_block_ends(tmp_path: Path) -> None:
    """`derived` overlays files on a base view and frees the new view at the end of the
    block, also when the block raises. The present view keeps its handle."""
    control = tmp_path / "control.json"
    service = service_on(control)
    ledger = ViewLedger(service, fixed())
    try:
        present = await ledger.present()
        async with ledger.derived(present, {"a.py": "x = 1\n", "b.py": None}) as judged:
            assert judged != present
            asked = await ledger.ask("changes", old=judged, new=present)
            assert asked["echo"] == {"old": judged, "new": present}
            assert asked["handles"] == {present: 1, judged: 1}
        assert sent(control)[1]["params"] == {
            "base": present,
            "files": {"a.py": "x = 1\n", "b.py": None},
        }
        second = ""
        with pytest.raises(ZeroDivisionError):
            async with ledger.derived(present, {"a.py": "y = 2\n"}) as second:
                raise ZeroDivisionError
        handles = (await ledger.ask("stats", view=present))["handles"]
        assert second and handles == {present: 1, judged: 0, second: 0}
    finally:
        await service.close()


async def test_a_refused_request_is_no_failure_and_keeps_the_present_view(
    tmp_path: Path,
) -> None:
    """A file codalu does not know raises `CodaluRefused`. The ledger counts no failure and
    refreshes the same view afterwards."""
    control = tmp_path / "control.json"
    service = service_on(control)
    ledger = ViewLedger(service, fixed())
    try:
        present = await ledger.present()
        control.write_text(json.dumps({"refuse": "outline"}), "utf-8")
        with pytest.raises(CodaluRefused):
            await ledger.ask("outline", view=present, path="c.java")
        assert ledger.failures == 0 and not ledger.given_up
        assert await ledger.present() == present
    finally:
        await service.close()


async def test_after_two_requests_without_a_reply_the_ledger_asks_nothing_more(
    tmp_path: Path,
) -> None:
    """Each request of the ledger that the worker dies on counts. In between, `present`
    opens the checkout in a new worker. After the second failure every call raises
    `CodaluLost` and nothing is sent."""
    control = tmp_path / "control.json"
    service = service_on(control)
    ledger = ViewLedger(service, fixed())
    try:
        present = await ledger.present()
        control.write_text(json.dumps({"die_on": "impact"}), "utf-8")
        with pytest.raises(CodaluLost):
            await ledger.ask("impact", view=present, targets=["a.f"])
        assert ledger.failures == 1 and not ledger.given_up
        again = await ledger.present()
        assert again != present and service.generation == 2
        with pytest.raises(CodaluLost):
            await ledger.ask("impact", view=again, targets=["a.f"])
        assert ledger.failures == 2 and ledger.given_up
        before = len(sent(control))
        with pytest.raises(CodaluLost, match="not asked again"):
            await ledger.present()
        with pytest.raises(CodaluLost, match="not asked again"):
            await ledger.ask("stats", view=again)
        await ledger.close()
        assert len(sent(control)) == before
    finally:
        await service.close()


async def test_a_worker_that_another_session_lost_is_no_failure_of_this_one(
    tmp_path: Path,
) -> None:
    """Two ledgers share a service. The worker dies on a request of the first. The second
    then gets `CodaluLost` for its old view without a request being sent, counts no
    failure, and opens the checkout in the new worker with its next `present`."""
    control = tmp_path / "control.json"
    service = service_on(control)
    first, second = ViewLedger(service, fixed()), ViewLedger(service, fixed())
    try:
        mine = await second.present()
        theirs = await first.present()
        control.write_text(json.dumps({"die_on": "impact"}), "utf-8")
        with pytest.raises(CodaluLost):
            await first.ask("impact", view=theirs, targets=["a.f"])
        control.write_text("{}", "utf-8")
        before = len(sent(control))
        with pytest.raises(CodaluLost) as stale:
            await second.ask("stats", view=mine)
        assert stale.value.stale and len(sent(control)) == before
        assert (first.failures, second.failures) == (1, 0)
        opened = await second.present()
        assert opened != mine and methods(control)[before:] == ["open"]
        assert (await second.ask("stats", view=opened))["handles"] == {opened: 1}
    finally:
        await service.close()


async def test_files_that_cannot_be_listed_are_an_incomplete_answer(tmp_path: Path) -> None:
    """A scope function that raises `CodaluError` ends `present` with that error before
    anything is sent, and counts no failure."""
    control = tmp_path / "control.json"
    service = service_on(control)

    def unlisted(also: frozenset[str]) -> Scope:
        """Fail as a scope function does when git cannot list the files.

        Args:
            also: Unused.

        Raises:
            CodaluError: Always.
        """
        raise CodaluError("The files could not be listed (TimeoutExpired).")

    ledger = ViewLedger(service, unlisted)
    with pytest.raises(CodaluError, match="could not be listed"):
        await ledger.present()
    assert ledger.failures == 0 and sent(control) == []


@pytest.mark.parametrize("lost_by", ["parse", "another ledger", "itself"])
async def test_present_opens_the_checkout_anew_when_its_worker_has_ended(
    tmp_path: Path, lost_by: str
) -> None:
    """The worker ends on a `parse` of the ledger, on a request of another ledger, or by
    itself. No new worker runs yet. The next `present` returns a view of a new one, and
    only the ledger's own request counts as its failure."""
    control = tmp_path / "control.json"
    service = service_on(control)
    ledger, other = ViewLedger(service, fixed()), ViewLedger(service, fixed())
    try:
        first = await ledger.present()
        if lost_by == "itself":
            worker = service._worker
            assert worker is not None
            os.kill(worker._child.pid, signal.SIGKILL)
            worker._child.wait()
        else:
            control.write_text(json.dumps({"die_on": "parse"}), "utf-8")
            with pytest.raises(CodaluLost):
                await (ledger if lost_by == "parse" else other).parse("a.py", "x = 1\n")
            control.write_text("{}", "utf-8")
        again = await ledger.present()
        assert again != first and service.generation == 2
        assert ledger.failures == (1 if lost_by == "parse" else 0)
        assert (await ledger.ask("stats", view=again))["handles"] == {again: 1}
    finally:
        await service.close()


async def test_a_refresh_without_a_reply_is_not_repeated(tmp_path: Path) -> None:
    """A worker that dies on the refresh itself is a failure of this ledger: `present`
    raises and does not open the checkout in the same call."""
    control = tmp_path / "control.json"
    service = service_on(control)
    ledger = ViewLedger(service, fixed())
    try:
        await ledger.present()
        control.write_text(json.dumps({"die_on": "view"}), "utf-8")
        with pytest.raises(CodaluLost):
            await ledger.present()
        assert ledger.failures == 1 and methods(control) == ["open", "view"]
    finally:
        await service.close()


async def test_a_cancelled_refresh_frees_the_view_it_replaces(tmp_path: Path) -> None:
    """The caller is cancelled while the worker answers the refresh. The handle the refresh
    added is freed all the same, so none is left after `close`."""
    control = tmp_path / "control.json"
    service = service_on(control)
    ledger = ViewLedger(service, fixed())
    try:
        first = await ledger.present()
        control.write_text(json.dumps({"slow": {"view": 0.4}}), "utf-8")
        with anyio.move_on_after(0.1) as scope:
            await ledger.present()
        assert scope.cancel_called and methods(control) == ["open", "view", "release"]
        await ledger.close()
        assert (await service.call("types", {})).result["handles"] == {first: 0}
    finally:
        await service.close()
