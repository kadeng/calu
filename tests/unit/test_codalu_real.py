"""`calu.codalu` against the real codalu program, on a scenario project and on calu itself.

The program is the release build in `lib/codalu/target/release`. The tests are skipped when
it was not built (`cargo build --locked --release` in `lib/codalu`). They start the program
without a sandbox, as a child of the test.

The project is the scenario `test-scenarios/codalu/judged_and_present`: its `after/` is
copied into the test's directory as the checkout on disk, and its `before/` is the state
the checkout was judged at last. The scenario's README says what differs.
"""

import os
import signal
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from calu.codalu.binary import unusable
from calu.codalu.scope import Scope, scope_of
from calu.codalu.service import CodaluService
from calu.codalu.views import ViewLedger
from calu.codalu.worker import CodaluLost, CodaluRefused
from calu.refindex.launch import plain
from calu.refindex.search import checkout_files
from tests.unit.scenarios import copy_scenario, judged_overlay

pytestmark = pytest.mark.anyio

REPOSITORY = Path(__file__).resolve().parents[2]
BINARY = REPOSITORY / "lib" / "codalu" / "target" / "release" / "codalu"
SCENARIO = "codalu/judged_and_present"
SAVE = "app.store.save"


@pytest.fixture
async def project(tmp_path: Path) -> AsyncIterator[tuple[Path, CodaluService]]:
    """The present state of the scenario on disk, and codalu's service for it.

    Skips the test if the program was not built. Stops the worker at the end.

    Args:
        tmp_path: The test's temporary directory.

    Yields:
        (the project directory, the service).
    """
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario(f"{SCENARIO}/after", tmp_path)
    service = CodaluService(tmp_path, BINARY, plain)
    yield tmp_path, service
    await service.close()


def ledger_for(root: Path, service: CodaluService) -> ViewLedger:
    """Make a ledger whose scope is the files on disk, with `generated/` left out.

    Args:
        root: The project directory.
        service: Its service.

    Returns:
        The ledger. Its scope function walks the directory, since the project is no git
        repository, and adds the files asked for with `also`.
    """

    def scope(also: frozenset[str]) -> Scope:
        """List the project's files now and build the scope from them.

        Args:
            also: Files the scope has to hold though they are not on disk.

        Returns:
            The scope, without users in `generated/`.
        """
        names = [*checkout_files(root).names, *also]
        return scope_of(names, lambda name: name.startswith("generated/"))

    return ViewLedger(service, scope)


def calls(reply: dict[str, Any]) -> list[tuple[str, str]]:
    """Reduce an `impact` reply to its call sites.

    Args:
        reply: The reply.

    Returns:
        (owner, answer) of each site of kind "call", sorted.
    """
    return sorted((s["owner"], s["answer"]) for s in reply["sites"] if s["kind"] == "call")


async def test_the_program_speaks_the_protocol_this_code_was_written_for() -> None:
    """The built program prints the protocol version `calu.codalu.binary` expects."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    assert unusable(BINARY, REPOSITORY, plain) == ""


async def test_a_caller_is_found_through_the_detected_import_root(
    project: tuple[Path, CodaluService],
) -> None:
    """With `src` detected as import root, `from app.store import save` resolves: the call
    in `client.py` reaches `app.store.save`. The call in the left-out folder is read but
    not reported. Nothing is unknown, and there is no coverage gap."""
    root, service = project
    ledger = ledger_for(root, service)
    present = await ledger.present()
    outline = await ledger.ask("outline", view=present, path="src/app/store.py")
    assert outline["module"] == "app.store"
    reply = await ledger.ask("impact", view=present, targets=[SAVE])
    assert calls(reply) == [("app.client.run", "reaches")]
    assert reply["coverage_gaps"] == []
    # The left-out file was read: it has an outline of its own.
    bundle = await ledger.ask("outline", view=present, path="generated/bundle.py")
    assert [unit["name"] for unit in bundle["units"]] == ["", "bundled"]


async def test_the_judged_view_needs_a_place_for_a_file_deleted_since(
    project: tuple[Path, CodaluService],
) -> None:
    """The judged state has `src/app/removed.py`, which the disk no longer has. codalu
    refuses a view with a file outside its scope, and that is no failure of the worker.
    With the file named in `also` the scope holds it and the view is made."""
    root, service = project
    ledger = ledger_for(root, service)
    judged_files = judged_overlay(SCENARIO)
    assert sorted(judged_files) == ["src/app/removed.py", "src/app/store.py"]
    present = await ledger.present()
    with pytest.raises(CodaluRefused, match="invalid overlay path"):
        async with ledger.derived(present, judged_files):
            pass
    assert ledger.failures == 0
    present = await ledger.present(also=judged_files)
    async with ledger.derived(present, judged_files) as judged:
        assert judged != present


async def test_the_judged_view_shows_what_changed_since(
    project: tuple[Path, CodaluService],
) -> None:
    """`changes` between the judged and the present view names the changed `save` and the
    units of the deleted file. `impact` over both views finds the unchanged caller in both
    and the deleted caller in the judged view only."""
    root, service = project
    ledger = ledger_for(root, service)
    judged_files = judged_overlay(SCENARIO)
    present = await ledger.present(also=judged_files)
    async with ledger.derived(present, judged_files) as judged:
        delta = await ledger.ask("changes", old=judged, new=present)
        assert delta["candidates"] == ["app.removed", "app.removed.removed", SAVE]
        reply = await ledger.ask("impact", old=judged, view=present, targets=[SAVE])
        assert {(s["owner"], s["answer"], s["view"]) for s in reply["sites"]} == {
            ("app.client.run", "reaches", present),
            ("app.client.run", "reaches", judged),
            ("app.removed.removed", "reaches", judged),
        }


async def test_a_new_file_is_seen_after_the_next_present(
    project: tuple[Path, CodaluService],
) -> None:
    """A file written after the checkout was opened is not in codalu's scope. The next
    `present` lists the files again, opens the checkout anew and finds the new caller."""
    root, service = project
    ledger = ledger_for(root, service)
    first = await ledger.present()
    (root / "src/app/later.py").write_text(
        "from app.store import save\n\n\ndef later():\n    return save(4)\n", "utf-8"
    )
    second = await ledger.present()
    assert second != first
    reply = await ledger.ask("impact", view=second, targets=[SAVE])
    assert calls(reply) == [("app.client.run", "reaches"), ("app.later.later", "reaches")]


async def test_a_killed_worker_is_no_answer_and_the_ledger_opens_the_checkout_again(
    project: tuple[Path, CodaluService],
) -> None:
    """After the worker process is killed, the next question raises `CodaluLost` and
    returns no sites. The following `present` starts a new worker, and the same question
    gets the same answer as before."""
    root, service = project
    ledger = ledger_for(root, service)
    present = await ledger.present()
    before = calls(await ledger.ask("impact", view=present, targets=[SAVE]))
    assert before == [("app.client.run", "reaches")]
    assert service._worker is not None
    os.kill(service._worker._child.pid, signal.SIGKILL)
    with pytest.raises(CodaluLost):
        await ledger.ask("impact", view=present, targets=[SAVE])
    assert ledger.failures == 1
    again = await ledger.present()
    assert service.generation == 2
    assert calls(await ledger.ask("impact", view=again, targets=[SAVE])) == before


async def test_codalu_opens_calus_own_checkout() -> None:
    """codalu reads this repository with the scope calu builds for it: git's list of files,
    users reported in `src/` only. `scope_of` is found as the one caller of `import_roots`
    there, which needs `src` among the detected import roots."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    service = CodaluService(REPOSITORY, BINARY, plain)

    def scope(also: frozenset[str]) -> Scope:
        """Build the scope of this repository from git's list of its files.

        Args:
            also: Unused.

        Returns:
            The scope, with users reported in `src/` only.
        """
        return scope_of(checkout_files(REPOSITORY).names, lambda name: not name.startswith("src/"))

    ledger = ViewLedger(service, scope)
    try:
        present = await ledger.present()
        reply = await ledger.ask("impact", view=present, targets=["calu.codalu.scope.import_roots"])
        assert calls(reply) == [("calu.codalu.scope.scope_of", "reaches")]
    finally:
        await service.close()
