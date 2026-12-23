"""`calu.steps`: the place a checker's note about an edit names, and the file before an edit."""

from pathlib import Path
from typing import Any

import anyio
import pytest

from calu.checkers import Step
from calu.steps import edit_place, files_before

from .helpers import make_session

pytestmark = pytest.mark.anyio

TEXT = "one\ntwo\nthree\nfour\nfive\n"


def _step(tmp_path: Path, tool: str, **tool_input: Any) -> Step:
    """Build a step of `tool` on `a.py` in `tmp_path`, which holds `TEXT`."""
    (tmp_path / "a.py").write_text(TEXT, encoding="utf-8")
    return Step(
        tool_name=tool,
        tool_input={"file_path": str(tmp_path / "a.py"), **tool_input},
        cwd=str(tmp_path),
    )


def test_an_edit_names_its_file_and_the_lines_of_the_replaced_text(tmp_path: Path) -> None:
    step = _step(tmp_path, "Edit", old_string="two\nthree\n", new_string="2\n3\n")
    assert edit_place(step, tmp_path) == "`a.py`, lines 2-3"


def test_an_edit_checked_after_its_write_is_found_by_its_new_text(tmp_path: Path) -> None:
    step = _step(tmp_path, "Edit", old_string="gone", new_string="four")
    assert edit_place(step, tmp_path) == "`a.py`, line 4"


def test_replace_all_counts_the_other_places(tmp_path: Path) -> None:
    step = _step(tmp_path, "Edit", old_string="o", new_string="0", replace_all=True)
    assert edit_place(step, tmp_path) == "`a.py`, line 1, and 2 more places"


def test_a_multiedit_spans_from_its_first_to_its_last_place(tmp_path: Path) -> None:
    edits = [
        {"old_string": "four", "new_string": "4"},
        {"old_string": "two", "new_string": "2"},
    ]
    step = _step(tmp_path, "MultiEdit", edits=edits)
    assert edit_place(step, tmp_path) == "`a.py`, lines 2-4"


def test_a_write_names_the_whole_file(tmp_path: Path) -> None:
    step = _step(tmp_path, "Write", content="x")
    assert edit_place(step, tmp_path) == "`a.py` (the whole file)"


def test_a_text_found_nowhere_names_the_file_alone(tmp_path: Path) -> None:
    step = _step(tmp_path, "Edit", old_string="six", new_string="seven")
    assert edit_place(step, tmp_path) == "`a.py`"


def test_a_step_that_is_no_edit_names_nothing(tmp_path: Path) -> None:
    step = Step(tool_name="Bash", tool_input={"command": "ls"}, cwd=str(tmp_path))
    assert edit_place(step, tmp_path) == ""


async def test_the_checkers_note_on_an_edit_names_its_file_and_lines(tmp_path: Path) -> None:
    """The owner, 2026-12-05: with several edits sent at once, Claude had to guess which one
    a checker's note was about."""
    session, _rec, _store = make_session(tmp_path, [])
    edit = _step(tmp_path, "Edit", old_string="three\n", new_string="3  # calu:comment\n")
    edit.tool_use_id = "e1"
    results = []
    async with anyio.create_task_group() as tg:
        await session.start(tg)
        results.append(await session.pre_tool_use(edit))
        await session.stop()
    (result,) = results
    assert "Review note from the edit checker on your edit of `a.py`, line 3," in result.context


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("a.py", {"a.py": "inside"}),
        ("sub/../a.py", {"sub/../a.py": "inside"}),
        ("inner-link", {"inner-link": "inside"}),
        ("../o.txt", {}),
        ("sub/../../o.txt", {}),
        ("outer-link", {}),
    ],
)
def test_only_a_file_inside_the_workspace_is_read_before_an_edit(
    tmp_path: Path, path: str, expected: dict[str, str]
) -> None:
    """A relative path can leave the workspace by `..` or through a symbolic link."""
    workspace = tmp_path / "w"
    (workspace / "sub").mkdir(parents=True)
    (tmp_path / "o.txt").write_text("secret")
    (workspace / "a.py").write_text("inside")
    (workspace / "inner-link").symlink_to("a.py")
    (workspace / "outer-link").symlink_to("../o.txt")
    step = Step(
        tool_name="write_file",
        tool_input={"path": path, "content": "x"},
        cwd=str(workspace),
        harness="pydantic_ai",
    )
    assert files_before(step, workspace) == expected
