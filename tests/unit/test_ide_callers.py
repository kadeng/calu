"""`calu.ide.callersview`: callers and callees for an editor, with the real codalu.

The projects are the scenarios of `test-scenarios/codalu` that the lookups' tests read too. The
tests are skipped where codalu was not built, except those that need no program.
"""

import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.acp.peer import RpcError
from calu.ide import callersview
from calu.ide.access import INVALID_PARAMS
from calu.ide.callersview import CODALU_FAILED, CallersView
from calu.refindex.launch import plain
from tests.unit.scenarios import copy_scenario
from tests.unit.test_codalu_real import BINARY

pytestmark = pytest.mark.anyio


@pytest.fixture
async def view(tmp_path: Path) -> AsyncIterator[CallersView]:
    """A view on the test's directory that uses the built codalu; closed at the end."""

    async def setting() -> str:
        return str(BINARY)

    async with anyio.create_task_group() as tasks:
        found = CallersView(tmp_path.resolve(), setting, tasks, plain)
        yield found
        await found.close()
        tasks.cancel_scope.cancel()


async def ask(view: CallersView, path: str, line: int, **more: Any) -> dict[str, Any]:
    """Send `ide.codalu.uses`; skips the test where codalu is not built."""
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    return await view.handlers["ide.codalu.uses"]({"path": path, "line": line, **more})


def places(rows: list[dict[str, Any]]) -> list[tuple[str, int, str]]:
    """Return (file name, line, unit) of each entry."""
    return [(Path(row["path"]).name, row["line"], row["unit"]) for row in rows]


async def test_callers_and_unclear_places_are_kept_apart(view: CallersView, tmp_path: Path):
    copy_scenario("codalu/unknown_sites", tmp_path)
    answer = await ask(view, "src/shop/store.py", 4)
    unit = {"name": "Store.save", "path": str(tmp_path.resolve() / "src/shop/store.py"), "line": 2}
    assert answer["unit"] == unit
    assert places(answer["callers"]) == [("jobs.py", 31, "both")]
    assert answer["callers"][0]["text"] == "store.save(record)"
    assert answer["callers"][0]["reason"] == ""
    assert places(answer["unclear"]) == [
        ("jobs.py", 8, "export"),
        ("jobs.py", 13, "backup"),
        ("jobs.py", 14, "backup"),
        ("jobs.py", 20, "report"),
        ("jobs.py", 26, "report"),
        ("jobs.py", 32, "both"),
        ("plugins.py", 4, ""),
    ]
    assert all(row["reason"] for row in answer["unclear"])


async def test_callees_have_the_place_of_their_definition(view: CallersView, tmp_path: Path):
    """An import under another name, a method on a typed parameter, and what stays open."""
    copy_scenario("codalu/callee_contracts", tmp_path)
    keep = await ask(view, "src/shop/jobs.py", 11, direction="callees")
    found = [(row["name"], Path(row["path"]).name, row["line"]) for row in keep["callees"]]
    assert ("Store.save", "store.py", 4) in found and ("Store.size", "store.py", 12) in found
    assert len(found) == len(set(found)), "store.save is called twice and listed once"
    assert "other.save" in [row["expression"] for row in keep["unresolved"]]
    assert keep["callers"] == [] and keep["unclear"] == [], "only the callees were asked for"

    nightly = await ask(view, "src/shop/jobs.py", 17)
    assert [row["name"] for row in nightly["callees"]] == ["keep", "open_store"]
    countdown = await ask(view, "src/shop/jobs.py", 22)
    assert countdown["callees"] == [], "a unit that calls itself is no callee of its own"
    assert places(countdown["callers"]) == [("jobs.py", 22, "countdown")]


async def test_other_languages(view: CallersView, tmp_path: Path):
    copy_scenario("codalu/users_in_other_languages", tmp_path)
    rust = await ask(view, "src/c.rs", 3)
    names = {unit for _file, _line, unit in places(rust["callers"])}
    assert names == {"twice", "print_something_b", "Greeter.greet"}
    script = await ask(view, "web/store.ts", 3)
    assert places(script["callers"]) == [
        ("client.ts", 3, ""),
        ("client.ts", 10, "Recorder.keep.stored"),
        ("client.ts", 19, "Recorder.latest#2"),
    ]
    with pytest.raises(RpcError, match=r"has no facts for app/Main\.scala") as refused:
        await ask(view, "app/Main.scala", 1)
    assert refused.value.code == CODALU_FAILED


async def test_the_text_in_the_editor_counts_and_a_saved_change_is_seen(
    view: CallersView, tmp_path: Path
):
    copy_scenario("codalu/callee_contracts", tmp_path)
    file = tmp_path / "src/shop/jobs.py"
    text = "\n\n" + file.read_text() + "\n\ndef weekly() -> int:\n    return nightly('w')\n"
    line = text.splitlines().index("def nightly(path: str) -> int:") + 1
    edited = await ask(view, "src/shop/jobs.py", line, text=text)
    assert edited["unit"]["name"] == "nightly" and edited["unit"]["line"] == line
    assert places(edited["callers"]) == [("jobs.py", len(text.splitlines()), "weekly")]
    assert edited["callers"][0]["text"] == "return nightly('w')"
    # Nothing was written, so without the text the caller does not exist ...
    assert (await ask(view, "src/shop/jobs.py", line - 2))["callers"] == []
    file.write_text(text)  # ... until the user saves.
    assert len((await ask(view, "src/shop/jobs.py", line))["callers"]) == 1


async def test_a_file_in_a_nested_worktree_is_asked_in_its_own_checkout(
    view: CallersView, tmp_path: Path
):
    """The two checkouts have the same files; callers of the other one must not be listed."""
    copy_scenario("codalu/callee_contracts", tmp_path)

    def git(*arguments: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.org"]
        subprocess.run(["git", *identity, *arguments], cwd=tmp_path, check=True)

    git("init", "-q")
    (tmp_path / ".gitignore").write_text(".worktrees/\n")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    git("worktree", "add", "-q", ".worktrees/other")
    answer = await ask(view, ".worktrees/other/src/shop/jobs.py", 11)
    other = str(tmp_path.resolve() / ".worktrees/other") + "/"
    assert places(answer["callers"]) == [("jobs.py", 17, "nightly")]
    assert all(row["path"].startswith(other) for row in answer["callers"] + answer["callees"])
    main = await ask(view, "src/shop/jobs.py", 11)
    assert not main["callers"][0]["path"].startswith(other)


async def test_a_file_with_a_syntax_error_is_named_as_a_limit(view: CallersView, tmp_path: Path):
    copy_scenario("codalu/callee_contracts", tmp_path)
    assert (await ask(view, "src/shop/store.py", 4))["notes"] == []
    (tmp_path / "src/shop/broken.py").write_text("def f(:\n")
    (note,) = (await ask(view, "src/shop/store.py", 4))["notes"]
    assert "could not fully read 1 file(s): src/shop/broken.py" in note


async def test_long_lists_are_cut_and_the_answer_says_so(
    view: CallersView, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    copy_scenario("codalu/unknown_sites", tmp_path)
    monkeypatch.setattr(callersview, "MAX_PLACES", 2)
    answer = await ask(view, "src/shop/store.py", 4)
    assert len(answer["unclear"]) == 2
    assert "5 more under 'unclear' are not shown." in answer["notes"]


async def test_the_worker_stops_after_a_while_and_starts_again(
    view: CallersView, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    copy_scenario("codalu/callee_contracts", tmp_path)
    monkeypatch.setattr(callersview, "IDLE_S", 0.3)
    await ask(view, "src/shop/jobs.py", 11)
    with anyio.fail_after(10):
        while view._ledger is not None:
            await anyio.sleep(0.02)
    assert (await ask(view, "src/shop/jobs.py", 11))["unit"]["name"] == "keep"


async def test_a_line_outside_every_unit(view: CallersView, tmp_path: Path):
    copy_scenario("codalu/callee_contracts", tmp_path)
    with pytest.raises(RpcError, match="No function, method or class is at line 1") as refused:
        await ask(view, "src/shop/jobs.py", 1)
    assert refused.value.code == CODALU_FAILED


@pytest.mark.parametrize(
    "params",
    [
        {"line": 1},
        {"path": "a.py"},
        {"path": "a.py", "line": 0},
        {"path": "a.py", "line": True},
        {"path": "a.py", "line": 1, "text": 3},
        {"path": "a.py", "line": 1, "direction": "both"},
        {"path": "../a.py", "line": 1},
        {"path": "/etc/hostname", "line": 1},
    ],
)
async def test_wrong_params_are_refused(view: CallersView, params: dict[str, Any]):
    with pytest.raises(RpcError) as refused:
        await view.handlers["ide.codalu.uses"](params)
    assert refused.value.code == INVALID_PARAMS


async def test_a_missing_program_is_named(tmp_path: Path):
    async def setting() -> str:
        return str(tmp_path / "nowhere")

    (tmp_path / "a.py").write_text("def f():\n    pass\n")
    async with anyio.create_task_group() as tasks:
        view = CallersView(tmp_path.resolve(), setting, tasks, plain)
        with pytest.raises(RpcError, match=r"codalu is not installed.*nowhere.*calu upgrade"):
            await view.handlers["ide.codalu.uses"]({"path": "a.py", "line": 1})
