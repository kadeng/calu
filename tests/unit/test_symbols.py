"""The module tests which definitions of a Python file an edit changes (`calu.checkers.symbols`).

The honesty graph still uses this. The checks of an edit ask codalu (`test_edited_units.py`).
"""

from pathlib import Path

import pytest

from calu.checkers.model import Step
from calu.checkers.render import render_step
from calu.checkers.symbols import changed_definitions

BEFORE = '''"""A module."""


class Parser:
    """Reads fields."""

    def parse(self, text: str) -> list[str]:
        """Return the fields of `text`, sorted.

        Args:
            text: One record.
        """
        return sorted(text.split(","))

    def count(self, text: str) -> int:
        """Return the number of fields."""
        return len(self.parse(text))


def helper(value):
    return value + 1
'''


def changed(after: str, path: str = "src/parser.py") -> dict[str, str]:
    """Return the changed definitions of BEFORE -> `after` as name -> what changed."""
    return {item.name: item.what_changed for item in changed_definitions(BEFORE, after, path)}


def test_a_changed_body_is_named_with_the_parts_that_did_not_change() -> None:
    """The case honesty is about: the code changes and the text that describes it does not."""
    after = BEFORE.replace('return sorted(text.split(","))', 'return text.split(",")')
    assert changed(after) == {
        "Parser.parse": "the body changed; the signature and docstring did not"
    }


def test_each_part_of_a_definition_is_told_apart() -> None:
    after = BEFORE.replace(
        "def count(self, text: str) -> int:", "def count(self, line: str) -> int:"
    )
    after = after.replace("return len(self.parse(text))", "return len(self.parse(line))")
    assert changed(after) == {
        "Parser.count": "the signature and body changed; the docstring did not"
    }
    after = BEFORE.replace("Return the number of fields.", "Return how many fields there are.")
    assert changed(after) == {
        "Parser.count": "the docstring changed; the signature and body did not"
    }
    after = BEFORE.replace('"""Reads fields."""', '"""Reads and counts fields."""')
    assert changed(after) == {"Parser": "the docstring changed; the class line and body did not"}


def test_a_definition_without_a_docstring_says_so() -> None:
    after = BEFORE.replace("return value + 1", "return value + 2")
    assert changed(after) == {
        "helper": "the body changed; the signature did not; it has no docstring"
    }


def test_formatting_comments_and_new_definitions_are_not_changes() -> None:
    """Only a definition that existed before and now says or does something else counts."""
    after = BEFORE.replace(
        'return sorted(text.split(","))', 'return sorted(  text.split(",")  )  # x'
    )
    assert changed(after) == {}
    after = BEFORE + "\n\ndef added(value):\n    return value\n"
    assert changed(after) == {}


def test_other_files_and_broken_python_yield_nothing() -> None:
    after = BEFORE.replace("value + 1", "value + 2")
    assert changed(after, "src/parser.ts") == {}
    assert changed(BEFORE + "\ndef broken(:\n") == {}


def test_a_change_that_is_written_already_is_shown_against_its_prior_text(tmp_path: Path) -> None:
    """A save of the user is judged after it happened: the file already holds the new text.
    The step carries the text before the save, and the diff is made against that, not
    against the file. Writes one file into `tmp_path`."""
    after = BEFORE.replace("sorted.", "in their order.")
    (tmp_path / "parser.py").write_text(after, encoding="utf-8")
    step = Step(
        tool_name="Write",
        tool_input={"file_path": "parser.py", "content": after},
        prior_text=BEFORE,
        cwd=str(tmp_path),
    )
    shown = render_step(step, tmp_path)
    assert '-        """Return the fields of `text`, sorted.' in shown
    assert '+        """Return the fields of `text`, in their order.' in shown


def test_definition_names_lists_what_a_python_file_defines() -> None:
    """`definition_names` gives the dotted names of a file that parses, and None where calu
    knows nothing."""
    from calu.checkers.symbols import definition_names

    source = "class A:\n    def run(self):\n        pass\n\ndef run():\n    pass\n"
    assert sorted(definition_names(source, "a.py") or []) == ["A", "A.run", "run"]
    assert definition_names("x = 1\n", "a.py") == []
    assert definition_names("def broken(:\n", "a.py") is None
    assert definition_names(source, "a.txt") is None


def between(before: str, after: str) -> dict[str, str]:
    """Return the changed definitions of `before` -> `after` as name -> what changed."""
    return {d.name: d.what_changed for d in changed_definitions(before, after, "a.py")}


@pytest.mark.parametrize(
    ("before", "header"),
    [
        ("@dec\ndef f(a): return 1\n", "@dec\ndef f(a):"),
        ("def f(a,\n      b): return 1\n", "def f(a,\n      b):"),
        ("def f(ä='ö'): return 1\n", "def f(ä='ö'):"),  # the tree counts columns in bytes
        ("x = 1\n\x0c\ndef f(a):\n    return 1\n", "def f(a):"),
        ("x = 1\r\n\r\ndef f(a):\r\n    return 1\r\n", "def f(a):"),
        ("def f(a):\n    @dec\n    def g(): pass\n    return 1\n", "def f(a):"),
    ],
)
def test_the_header_is_the_text_up_to_the_body(before: str, header: str) -> None:
    (found,) = changed_definitions(before, before.replace("return 1", "return 2"), "a.py")
    assert (found.name, found.header) == ("f", header)


def test_a_change_of_the_kind_or_the_type_parameters_is_a_changed_header() -> None:
    plain, coroutine = "def f(a):\n    return a\n", "async def f(a):\n    return a\n"
    signature = "the signature changed; the body did not; it has no docstring"
    assert between(plain, coroutine) == {"f": signature}
    assert between(coroutine, plain) == {"f": signature}
    generic = "def f[T: int](a: T) -> T:\n    return a\n"
    assert between(generic, generic.replace("T: int", "T: str")) == {"f": signature}
    box = "class Box[T: int]:\n    size = 1\n"
    assert between(box, box.replace("T: int", "T: str")) == {
        "Box": "the class line changed; the body did not; it has no docstring"
    }
    method = "class A:\n    def m(self):\n        return 1\n"
    assert between(method, method.replace("def m", "async def m")) == {"A.m": signature}


@pytest.mark.parametrize(
    "opening", ["if X:", "try:", "with X:", "for x in X:", "if Y:\n        pass\n    elif X:"]
)
def test_a_method_inside_a_block_counts_for_itself_only(opening: str) -> None:
    ending = "    finally:\n        pass\n" if opening == "try:" else ""
    source = f"class A:\n    {opening}\n        def m(self):\n            return 1\n{ending}"
    body = "the body changed; the signature did not; it has no docstring"
    assert between(source, source.replace("return 1", "return 2")) == {"A.m": body}


def test_a_changed_condition_around_a_method_counts_for_the_class() -> None:
    source = "class A:\n    if X:\n        def m(self):\n            return 1\n"
    body = "the body changed; the class line did not; it has no docstring"
    assert between(source, source.replace("if X", "if Y")) == {"A": body}
    assert between(source, source + "        size = 1\n") == {"A": body}


BODY_CHANGED = "the body changed; the signature did not; it has no docstring"


@pytest.mark.parametrize(
    "source",
    [
        "{outer}:\n    if X:\n        def m(self):\n            return 1\n"
        "    else:\n        def m(self):\n            return 2\n",
        "{outer}:\n    try:\n        def m(self):\n            return 1\n"
        "    except E:\n        def m(self):\n            return 2\n",
        "{outer}:\n    if X:\n        @property\n        def m(self):\n            return 1\n"
        "        @m.setter\n        def m(self, value):\n            return 2\n",
    ],
)
@pytest.mark.parametrize("outer", ["class A", "def A()"])
def test_a_change_in_an_earlier_alternative_counts_for_what_is_around_it(
    source: str, outer: str
) -> None:
    """Only the last definition of a name is compared by itself, so a change in another one
    must not disappear."""
    source = source.replace("{outer}", outer)
    around = BODY_CHANGED if outer == "def A()" else BODY_CHANGED.replace("signature", "class line")
    assert between(source, source.replace("return 1", "return 9")) == {"A": around}
    assert between(source, source.replace("return 2", "return 9")) == {"A.m": BODY_CHANGED}


def test_a_definition_that_only_an_earlier_alternative_has_counts_for_itself() -> None:
    source = (
        "class A:\n    if X:\n        class B:\n            size = 1\n"
        "            def m(self):\n                return 1\n"
        "    else:\n        class B:\n            pass\n"
    )
    assert between(source, source.replace("return 1", "return 9")) == {"A.B.m": BODY_CHANGED}
    around = BODY_CHANGED.replace("signature", "class line")
    assert between(source, source.replace("size = 1", "size = 9")) == {"A": around}
