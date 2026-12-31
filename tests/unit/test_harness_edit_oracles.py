"""Pin the pre-abstraction edit-prediction oracles and the seven disagreement cases (S0 / T6).

Verifies that `tests.unit.edit_oracles` matches today's `honesty.expected_edit` and
`render._edited_contents` on normal edits. For every row of design section 4.2 it pins the
results of the oracles and of the live functions, which differ on most rows.
Writes only inside `tmp_path`.
"""

from pathlib import Path
from typing import Any

import pytest

from calu.checkers.model import Step
from calu.checkers.render import _edited_contents
from tests.unit.edit_oracles import expected_edit, oracle_edited_contents, oracle_expected_edit


@pytest.mark.parametrize(
    ("tool_name", "tool_input", "initial", "expected_after"),
    [
        ("Write", {"file_path": "a.py", "content": "x = 1\n"}, None, "x = 1\n"),
        ("Write", {"file_path": "a.py", "content": "x = 2\n"}, "x = 1\n", "x = 2\n"),
        (
            "Edit",
            {"file_path": "a.py", "old_string": "foo", "new_string": "bar"},
            "foo and foo\n",
            "bar and foo\n",
        ),
        (
            "Edit",
            {
                "file_path": "a.py",
                "old_string": "foo",
                "new_string": "bar",
                "replace_all": True,
            },
            "foo and foo\n",
            "bar and bar\n",
        ),
        (
            "MultiEdit",
            {
                "file_path": "a.py",
                "edits": [
                    {"old_string": "a", "new_string": "b"},
                    {"old_string": "b", "new_string": "c", "replace_all": True},
                ],
            },
            "a b\n",
            "c c\n",
        ),
        (
            "Edit",
            {"file_path": "a.py", "old_string": "missing", "new_string": "x"},
            "hello\n",
            None,
        ),
        (
            "NotebookEdit",
            {"notebook_path": "a.ipynb", "new_source": "x = 1"},
            "{}",
            None,
        ),
    ],
)
def test_oracles_match_live_functions_on_normal_edits(
    tmp_path: Path,
    tool_name: str,
    tool_input: dict[str, Any],
    initial: str | None,
    expected_after: str | None,
) -> None:
    """Both oracles agree with today's live functions on well-formed edits."""
    target = tmp_path / "a.py"
    if initial is not None:
        target.write_text(initial, encoding="utf-8")
    before_bytes = None if initial is None else initial.encode("utf-8")
    step = Step(tool_name=tool_name, tool_input=tool_input, cwd=str(tmp_path))

    exp_live = expected_edit(tool_name, tool_input, before_bytes)
    exp_oracle = oracle_expected_edit(tool_name, tool_input, before_bytes)
    assert exp_live == exp_oracle
    assert exp_live == (None if expected_after is None else expected_after.encode("utf-8"))

    ren_live = _edited_contents(step, target)
    ren_oracle = oracle_edited_contents(step, target)
    assert ren_live == ren_oracle
    if expected_after is None:
        assert ren_live is None
    else:
        assert ren_live == (initial or "", expected_after)


def test_section_4_2_disagreement_rows_are_pinned(tmp_path: Path) -> None:
    """Every row of the section 4.2 table now follows strict `FileChange.result` rules.

    The pre-abstraction oracles (`oracle_expected_edit` and `oracle_edited_contents`) stay
    pinned to their original behaviour, while both live `expected_edit` and `_edited_contents`
    now agree strictly on `FileChange.result`.
    """
    target = tmp_path / "a.py"
    target.write_text("ab", encoding="utf-8")

    # Row 1a: old_string is "" and file is non-empty (replace_all=False)
    inp_empty_old: dict[str, Any] = {"file_path": "a.py", "old_string": "", "new_string": "X"}
    step_1a = Step(tool_name="Edit", tool_input=inp_empty_old, cwd=str(tmp_path))
    assert oracle_expected_edit("Edit", inp_empty_old, b"ab") is None
    assert oracle_edited_contents(step_1a, target) == ("ab", "Xab")
    assert expected_edit("Edit", inp_empty_old, b"ab") is None
    assert _edited_contents(step_1a, target) is None

    # Row 1b: old_string is "" and file is non-empty (replace_all=True)
    inp_empty_old_all = {**inp_empty_old, "replace_all": True}
    step_1b = Step(tool_name="Edit", tool_input=inp_empty_old_all, cwd=str(tmp_path))
    assert oracle_expected_edit("Edit", inp_empty_old_all, b"ab") is None
    assert oracle_edited_contents(step_1b, target) == ("ab", "XaXbX")
    assert expected_edit("Edit", inp_empty_old_all, b"ab") is None
    assert _edited_contents(step_1b, target) is None

    # Row 2: old_string is "" and there is no file
    missing = tmp_path / "missing.py"
    inp_missing: dict[str, Any] = {"file_path": "missing.py", "old_string": "", "new_string": "hi"}
    step_2 = Step(tool_name="Edit", tool_input=inp_missing, cwd=str(tmp_path))
    assert oracle_expected_edit("Edit", inp_missing, None) == b"hi"
    assert oracle_edited_contents(step_2, missing) is None
    assert expected_edit("Edit", inp_missing, None) == b"hi"
    assert _edited_contents(step_2, missing) == ("", "hi")

    # Row 3: content / old_string / new_string is not a string
    inp_non_str_write: dict[str, Any] = {"file_path": "a.py", "content": 123}
    step_3a = Step(tool_name="Write", tool_input=inp_non_str_write, cwd=str(tmp_path))
    assert oracle_expected_edit("Write", inp_non_str_write, b"ab") is None
    assert oracle_edited_contents(step_3a, target) == ("ab", "123")
    assert expected_edit("Write", inp_non_str_write, b"ab") is None
    assert _edited_contents(step_3a, target) is None

    target.write_text("123", encoding="utf-8")
    inp_non_str_edit: dict[str, Any] = {"file_path": "a.py", "old_string": 123, "new_string": 456}
    step_3b = Step(tool_name="Edit", tool_input=inp_non_str_edit, cwd=str(tmp_path))
    assert oracle_expected_edit("Edit", inp_non_str_edit, b"123") is None
    assert oracle_edited_contents(step_3b, target) == ("123", "456")
    assert expected_edit("Edit", inp_non_str_edit, b"123") is None
    assert _edited_contents(step_3b, target) is None

    # Row 4: replace_all is a truthy non-boolean -> first occurrence only
    target.write_text("aa", encoding="utf-8")
    inp_truthy: dict[str, Any] = {
        "file_path": "a.py",
        "old_string": "a",
        "new_string": "b",
        "replace_all": 1,
    }
    step_4 = Step(tool_name="Edit", tool_input=inp_truthy, cwd=str(tmp_path))
    assert oracle_expected_edit("Edit", inp_truthy, b"aa") == b"ba"
    assert oracle_edited_contents(step_4, target) == ("aa", "bb")
    assert expected_edit("Edit", inp_truthy, b"aa") == b"ba"
    assert _edited_contents(step_4, target) == ("aa", "ba")

    # Row 5: MultiEdit with empty edits list -> None
    inp_empty_multi: dict[str, Any] = {"file_path": "a.py", "edits": []}
    step_5 = Step(tool_name="MultiEdit", tool_input=inp_empty_multi, cwd=str(tmp_path))
    assert oracle_expected_edit("MultiEdit", inp_empty_multi, b"aa") is None
    assert oracle_edited_contents(step_5, target) == ("aa", "aa")
    assert expected_edit("MultiEdit", inp_empty_multi, b"aa") is None
    assert _edited_contents(step_5, target) is None

    # Row 6: MultiEdit with an edits entry that is not an object -> None (does not raise)
    inp_bad_entry: dict[str, Any] = {"file_path": "a.py", "edits": ["not-a-dict"]}
    step_6 = Step(tool_name="MultiEdit", tool_input=inp_bad_entry, cwd=str(tmp_path))
    assert oracle_expected_edit("MultiEdit", inp_bad_entry, b"aa") is None
    with pytest.raises(AttributeError):
        oracle_edited_contents(step_6, target)
    assert expected_edit("MultiEdit", inp_bad_entry, b"aa") is None
    assert _edited_contents(step_6, target) is None

    # Row 7: old_string occurs more than once, no replace_all (both replace first occurrence)
    inp_multi_occ: dict[str, Any] = {"file_path": "a.py", "old_string": "a", "new_string": "b"}
    step_7 = Step(tool_name="Edit", tool_input=inp_multi_occ, cwd=str(tmp_path))
    assert oracle_expected_edit("Edit", inp_multi_occ, b"aa") == b"ba"
    assert oracle_edited_contents(step_7, target) == ("aa", "ba")
    assert expected_edit("Edit", inp_multi_occ, b"aa") == b"ba"
    assert _edited_contents(step_7, target) == ("aa", "ba")
