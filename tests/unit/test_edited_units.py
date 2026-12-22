"""Which units an edit touches, and how a checker is shown them. calu parses no code itself.

The first tests ask the real codalu about the scenario `test-scenarios/codalu/edited_units`,
which makes one edit in Python, TypeScript and Rust. They are skipped when codalu was not
built. The others need no program.
"""

import subprocess
from pathlib import Path

import pytest

from calu.checkers.model import Step
from calu.checkers.render import render_step
from calu.codalu import edits
from calu.codalu.edits import edited_in
from calu.refindex.launch import plain
from calu.unit_texts import (
    TOP,
    EditedUnits,
    NewCall,
    OutlineUnit,
    TouchedUnit,
    edited_units,
    own_texts,
)
from tests.unit.scenarios import copy_scenario, scenario_files
from tests.unit.test_codalu_real import BINARY

BEFORE = "codalu/edited_units/before"
AFTER = scenario_files("codalu/edited_units/after")


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the scenario's first state into a git repository, and start codalu unconfined.

    Args:
        tmp_path: The test's temporary directory.
        monkeypatch: Replaces the sandbox launcher.

    Returns:
        The repository.
    """
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    monkeypatch.setattr(edits, "confined", plain)
    root = copy_scenario(BEFORE, tmp_path / "shop")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("path", "mail"),
    [
        ("src/shop/prices.py", "src/shop/mail.py"),
        ("web/prices.ts", "web/mail.ts"),
        ("src/prices.rs", "src/mail.rs"),
    ],
)
async def test_an_edit_touches_the_same_units_in_every_language(
    shop: Path, path: str, mail: str
) -> None:
    """The README of the scenario lists what the edit does to each unit. The signature and
    the documentation tell the two units that say something else from the ones of which only
    the code inside changed. A unit that moved, a unit around a new one and a unit inside a
    removed one are not named."""
    before = (shop / path).read_text("utf-8")
    units = await edited_in(shop, path, before, AFTER[path], str(BINARY))
    assert units is not None
    assert {unit.name: unit.keeps_promise for unit in units.touched} == {
        TOP: True,
        "Price.text": True,
        "Price.rounded": False,
        "discount": False,
    }
    assert [unit.name for unit in units.added] == ["tax"]
    assert [unit.name for unit in units.removed] == ["Old"]
    (call,) = units.calls
    assert (call.path, call.unit.name, call.callers) == (mail, "send", ("Price.text",))
    assert "text to the shop's owner" in call.unit.doc


@pytest.mark.anyio
async def test_what_codalu_does_not_read_has_no_units(shop: Path) -> None:
    """A text file, code with a syntax error before or after the edit, and a missing program
    give None. A new file has only new units."""
    code = AFTER["src/shop/prices.py"]
    assert await edited_in(shop, "src/notes.txt", "a\n", "b\n", str(BINARY)) is None
    for before, after in ((code, code + "def broken(:\n"), ("def broken(:\n", code)):
        assert await edited_in(shop, "src/shop/prices.py", before, after, str(BINARY)) is None
    assert await edited_in(shop, "src/shop/prices.py", "", code, str(shop / "nothing")) is None
    new = await edited_in(shop, "src/shop/new.py", "", "def f():\n    pass\n", str(BINARY))
    assert new is not None
    assert ([unit.name for unit in new.added], new.touched, new.removed) == (["f"], (), ())


def unit(name: str, first: int, last: int, signature: str = "", doc: str = "") -> OutlineUnit:
    """Name a unit as an outline does.

    Args:
        name: Its dotted name.
        first: Its first line.
        last: Its last line.
        signature: Its signature.
        doc: Its documentation.

    Returns:
        The unit.
    """
    return OutlineUnit(name, first, last, signature, doc)


def test_the_units_come_from_the_changed_lines_alone() -> None:
    """The texts are in no language. The lines and the outline decide, whatever they hold:
    a changed line belongs to the innermost unit around it."""
    before = "head\nouter {\n  a\n  inner {\n    b\n  }\n}\n"
    after = before.replace("    b", "    c")
    outline = [unit("outer", 2, 7), unit("outer.inner", 4, 6)]
    assert [u.name for u in edited_units(before, after, outline, outline).touched] == [
        "outer.inner"
    ]
    after = before.replace("  a", "  z").replace("head", "top")
    assert [u.name for u in edited_units(before, after, outline, outline).touched] == [TOP, "outer"]
    assert edited_units(before, before + "\n\n", outline, outline) == EditedUnits()
    # The unit inside is gone. The one around it did not change by that.
    after = "head\nouter {\n  a\n}\n"
    found = edited_units(before, after, outline, [unit("outer", 2, 4)])
    assert ([u.name for u in found.removed], found.touched) == (["outer.inner"], ())
    assert "[unit outer.inner]" in own_texts(before, outline)["outer"].text


def rendered(tmp_path: Path, units: EditedUnits | None) -> str:
    """Render an edit of a file for a checker.

    Args:
        tmp_path: The project.
        units: What the edit does to the units.

    Returns:
        The step's text from the heading of the units on; "" without one.
    """
    (tmp_path / "prices.kt").write_text("val limit = 1\n", encoding="utf-8")
    call = {"file_path": "prices.kt", "old_string": "1", "new_string": "2"}
    step = Step(tool_name="Edit", tool_input=call, cwd=str(tmp_path), units=units)
    _diff, heading, rest = render_step(step, tmp_path).partition("Definitions this edit changes")
    return heading + rest


def test_a_checker_sees_what_the_touched_units_say(tmp_path: Path) -> None:
    """Each unit comes with its signature and documentation after the edit and with what of
    them changed. The top level has neither. A called unit is named with its callers."""
    text = unit("text", 3, 5, "fun text(): String", "Returns the price.")
    was, now = unit("cut", 6, 7, "fun cut()"), unit("cut", 7, 8, "fun cut(n: Int)")
    units = EditedUnits(
        touched=(
            TouchedUnit(TOP, unit(TOP, 1, 9), unit(TOP, 1, 9)),
            TouchedUnit("text", text, text),
            TouchedUnit("cut", was, now),
        ),
        calls=(NewCall("mail.kt", unit("send", 1, 2, "fun send()", "Sends."), ("text", "cut")),),
    )
    shown = rendered(tmp_path, units)
    assert "- `(top level)`: code outside every function and class changed." in shown
    assert "- `text`, line 3: only the code inside changed" in shown
    assert "fun text(): String\nReturns the price." in shown
    assert "- `cut`, line 7: the signature changed." in shown
    assert "fun cut(n: Int)\n[calu: it has no documentation]" in shown
    assert "`send` in `mail.kt`, called by `text`, `cut`:" in shown and "Sends." in shown


def test_without_units_a_checker_sees_the_diff_alone(tmp_path: Path) -> None:
    """No list for a file codalu does not read, and none for an edit that touches no unit
    that existed before."""
    assert rendered(tmp_path, None) == ""
    assert rendered(tmp_path, EditedUnits(added=(unit("tax", 1, 2),))) == ""
