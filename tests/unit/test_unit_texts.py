"""Tests of `calu.unit_texts`. They read no file."""

from calu.unit_texts import (
    TOP,
    OutlineUnit,
    code_lines,
    differing,
    edited_units,
    own_texts,
    variants,
)

SAMPLE = """\
import os

class Greeter:
    '''Greets.'''

    def greet(self, name):
        '''Greets one.'''
        def inner(text):
            return text.upper()
        return inner(name)

    def size(self):
        return 3

print(Greeter().greet(os.getcwd()))
"""

OUTLINE = [
    OutlineUnit("Greeter", 3, 13),
    OutlineUnit("Greeter.greet", 6, 10),
    OutlineUnit("Greeter.greet.inner", 8, 9),
    OutlineUnit("Greeter.size", 12, 13),
]


def test_every_line_of_the_file_is_in_exactly_one_own_text() -> None:
    """The own texts, without the stand-in lines, hold each line of the file once."""
    units = own_texts(SAMPLE, OUTLINE)
    kept = [
        line
        for unit in units.values()
        for line in unit.text.splitlines()
        if not line.startswith("[unit ")
    ]
    assert sorted(kept) == sorted(SAMPLE.splitlines())


def test_lines_are_numbered_at_line_feeds_only() -> None:
    """A form feed, a line separator, a next-line character and a lone carriage return stay
    inside their line. The carriage return of a Windows line end is left out."""
    odd = "b\N{LINE SEPARATOR}c\x85d\re"
    assert code_lines(f"a\x0c\n{odd}\r\nf\n") == ["a\x0c", odd, "f"]
    assert code_lines("a\n\n") == ["a", ""] and code_lines("") == []


def test_a_form_feed_moves_no_line_into_another_unit() -> None:
    """codalu's outline counts line feeds only. The changed line belongs to `one` with a form
    feed above it too, and `two` and the top level are unchanged."""
    text = "import os\n\x0c\ndef one():\n    return 1\ndef two():\n    return 2\n"
    outline = [OutlineUnit("one", 3, 4), OutlineUnit("two", 5, 6)]
    before = own_texts(text, outline)
    assert before["one"].text == "def one():\n    return 1"
    assert before["two"].text == "def two():\n    return 2"
    after = text.replace("return 1", "return os.remove('x')")
    edited = edited_units(text, after, outline, outline)
    assert [unit.name for unit in edited.touched] == ["one"]


def test_a_unit_s_own_text_leaves_out_the_units_inside_it_and_names_them() -> None:
    """A class keeps its head and documentation; each method is one stand-in line. The
    top level has its own lines and no stand-in line for the class."""
    units = own_texts(SAMPLE, OUTLINE)
    assert list(units) == [TOP, "Greeter", "Greeter.greet", "Greeter.greet.inner", "Greeter.size"]
    assert units["Greeter"].text.splitlines() == [
        "class Greeter:",
        "    '''Greets.'''",
        "",
        "[unit Greeter.greet]",
        "",
        "[unit Greeter.size]",
    ]
    assert "[unit Greeter.greet.inner]" in units["Greeter.greet"].text
    assert "return text.upper()" not in units["Greeter.greet"].text
    assert units[TOP].text.splitlines() == [
        "import os",
        "",
        "",
        "print(Greeter().greet(os.getcwd()))",
    ]


def test_a_unit_added_at_the_top_level_leaves_the_top_level_as_it_was() -> None:
    """A function appended to the file, a class removed from it and a class renamed: the
    top level's own text is the same each time, because its own lines are. A method
    added to the class changes the class, which names its methods."""
    before = own_texts(SAMPLE, OUTLINE)
    added = SAMPLE + "\n\ndef extra():\n    return 1\n"
    with_extra = own_texts(added, [*OUTLINE, OutlineUnit("extra", 18, 19)])
    assert differing(before, with_extra) == (["extra"], [])

    renamed = SAMPLE.replace("class Greeter:", "class Welcomer:").replace(
        "print(Greeter().greet(os.getcwd()))", "print(os.getcwd())"
    )
    same_lines = SAMPLE.replace("print(Greeter().greet(os.getcwd()))", "print(os.getcwd())")
    other_names = [
        OutlineUnit(u.name.replace("Greeter", "Welcomer"), u.first_line, u.last_line)
        for u in OUTLINE
    ]
    assert own_texts(renamed, other_names)[TOP].text == own_texts(same_lines, OUTLINE)[TOP].text

    grown = SAMPLE.replace(
        "    def size(self):\n        return 3\n",
        "    def size(self):\n        return 3\n\n    def name(self):\n        return 'g'\n",
    )
    outline = [
        OutlineUnit("Greeter", 3, 16),
        *OUTLINE[1:],
        OutlineUnit("Greeter.name", 15, 16),
    ]
    changed, removed = differing(before, own_texts(grown, outline))
    assert (changed, removed) == (["Greeter", "Greeter.name"], [])


def test_each_unit_names_the_unit_directly_around_it() -> None:
    """The parent of a method is its class, of a class the top level, of the top level None."""
    units = own_texts(SAMPLE, OUTLINE)
    assert units[TOP].parent is None
    assert units["Greeter"].parent == TOP
    assert units["Greeter.greet"].parent == "Greeter"
    assert units["Greeter.greet.inner"].parent == "Greeter.greet"


IMPL = """\
struct Basket {
    items: Vec<u32>,
}

impl Basket {
    fn total(&self) -> u32 {
        self.items.iter().sum()
    }
}

impl Other {
    fn name(&self) -> u32 {
        1
    }
}
"""

IMPL_OUTLINE = [
    OutlineUnit("Basket", 1, 3),
    OutlineUnit("Basket.total", 6, 8),
    OutlineUnit("Other.name", 12, 14),
]
"""The units as codalu names them for Rust: a method of an `impl` block has the type's
name in front, and its lines are outside the type's."""


def test_a_method_written_outside_its_type_has_the_type_as_its_parent() -> None:
    """`Basket.total` is written in an `impl` block, outside the lines of `Basket`. Its
    name puts it into `Basket`, and the file has that unit: `Basket` is its parent, and
    the own text of `Basket` names it, as a class names a method of its body. The lines
    of the `impl` block stay with the top level, which names no unit.

    `Other.name` is the confounder: the file has no unit `Other`, so its parent is the
    top level, where its lines are."""
    units = own_texts(IMPL, IMPL_OUTLINE)
    assert units["Basket.total"].parent == "Basket"
    assert units["Basket"].text == "struct Basket {\n    items: Vec<u32>,\n}\n[unit Basket.total]"
    assert units["Other.name"].parent == TOP
    assert "[unit" not in units[TOP].text and "impl Basket {" in units[TOP].text
    assert sorted(
        line for unit in units.values() for line in unit.text.splitlines() if "[unit" not in line
    ) == sorted(IMPL.splitlines())


def test_a_method_added_outside_its_type_changes_the_type() -> None:
    """A second method in the `impl` block changes the own text of `Basket`, which names
    one more unit now, and leaves the top level as it was."""
    grown = IMPL.replace("impl Basket {\n", "impl Basket {\n    fn size(&self) -> u32 { 2 }\n")
    outline = [
        OutlineUnit("Basket", 1, 3),
        OutlineUnit("Basket.size", 6, 6),
        OutlineUnit("Basket.total", 7, 9),
        OutlineUnit("Other.name", 13, 15),
    ]
    changed, removed = differing(own_texts(IMPL, IMPL_OUTLINE), own_texts(grown, outline))
    assert (changed, removed) == (["Basket", "Basket.size"], [])


def test_a_changed_method_body_changes_only_that_method() -> None:
    """Neither the class nor the top level differs when a line inside a method changes."""
    later = SAMPLE.replace("return 3", "return 4")
    changed, removed = differing(own_texts(SAMPLE, OUTLINE), own_texts(later, OUTLINE))
    assert (changed, removed) == (["Greeter.size"], [])


def test_a_unit_that_only_moved_is_unchanged() -> None:
    """Lines added above shift every unit; none of them differs."""
    later = "import sys\n\n" + SAMPLE
    moved = [OutlineUnit(u.name, u.first_line + 2, u.last_line + 2) for u in OUTLINE]
    changed, removed = differing(own_texts(SAMPLE, OUTLINE), own_texts(later, moved))
    assert (changed, removed) == ([TOP], [])


def test_a_removed_method_is_named_and_changes_its_class() -> None:
    """Without `size`, `Greeter.size` is removed and the own text of `Greeter` differs."""
    later = SAMPLE.replace("    def size(self):\n        return 3\n", "")
    shorter = [OutlineUnit("Greeter", 3, 11), *OUTLINE[1:3]]
    changed, removed = differing(own_texts(SAMPLE, OUTLINE), own_texts(later, shorter))
    assert (changed, removed) == (["Greeter"], ["Greeter.size"])


def test_blank_lines_and_trailing_white_space_do_not_change_a_unit() -> None:
    """An empty line added inside a method leaves every unit as it was."""
    later = SAMPLE.replace("        return 3\n", "\n        return 3   \n")
    grown = [*OUTLINE[:3], OutlineUnit("Greeter.size", 12, 14)]
    grown[0] = OutlineUnit("Greeter", 3, 14)
    assert differing(own_texts(SAMPLE, OUTLINE), own_texts(later, grown)) == ([], [])


def test_two_units_of_one_name_are_numbered() -> None:
    """The second definition of a name is `name#2`."""
    text = "def f():\n    return 1\ndef f():\n    return 2\n"
    units = own_texts(text, [OutlineUnit("f", 1, 2), OutlineUnit("f", 3, 4)])
    assert list(units) == [TOP, "f", "f#2"]
    assert "return 2" in units["f#2"].text


def test_a_name_without_a_number_stands_for_every_definition_of_it() -> None:
    """calu's parser and the word search name a property's getter and setter alike. Such a
    name stands for both units of an outline, and for the units of the same name inside a
    numbered one. A numbered name stands for that one unit. A name that only begins like
    another, and a name the outline does not have, stand for nothing more."""
    names = ["", "Box", "Box.size", "Box.size#2", "Box.size#2.check", "Box.sized", "f", "f#2"]
    assert variants(names, "Box.size") == {"Box.size", "Box.size#2"}
    assert variants(names, "Box.size#2") == {"Box.size#2"}
    assert variants(names, "Box.size.check") == {"Box.size#2.check"}
    assert variants(names, "f") == {"f", "f#2"}
    assert variants(names, "Box.sized") == {"Box.sized"}
    assert variants(names, TOP) == {TOP}
    assert variants(names, "Box.gone") == set()
    assert variants(names, "f#3") == set()


def test_a_unit_beyond_the_text_is_left_out() -> None:
    """An outline of another text does not break the cut: lines that are not there are cut."""
    units = own_texts("x = 1\n", [OutlineUnit("f", 5, 9)])
    assert list(units) == [TOP]


def test_a_file_without_text_has_an_empty_top_level() -> None:
    """The top level is there also for an empty file."""
    assert own_texts("", [])[TOP].text == ""


def test_a_doc_comment_above_a_definition_belongs_to_the_unit() -> None:
    """Group C of the scenario catalogue: a server gives the range of a TypeScript function
    from `export function` on. The JSDoc block and the annotation above it are the unit's
    own text, so a change of the comment alone is a change of that unit and of no other."""
    text = (
        "import { log } from './log'\n"
        "\n"
        "/**\n"
        " * Prints hello world.\n"
        " */\n"
        "@traced\n"
        "export function printIt(): void { log('hello') }\n"
    )
    outline = [OutlineUnit("printIt", 7, 7)]
    units = own_texts(text, outline)
    assert units["printIt"].text.splitlines()[0] == "/**"
    assert "Prints hello world." not in units[TOP].text
    later = text.replace("Prints hello world.", "Prints hello world and the environment.")
    assert differing(units, own_texts(later, outline)) == (["printIt"], [])


def test_code_and_a_class_docstring_above_a_unit_stay_with_the_unit_around() -> None:
    """A statement directly above a function, and a class's docstring directly above its
    first method, do not begin like a comment: they belong to the enclosing unit."""
    text = (
        "LIMIT = 3\n"
        "def f():\n"
        "    return LIMIT\n"
        "class C:\n"
        '    """Counts."""\n'
        "    def m(self):\n"
        "        return 1\n"
    )
    outline = [OutlineUnit("f", 2, 3), OutlineUnit("C", 4, 7), OutlineUnit("C.m", 6, 7)]
    units = own_texts(text, outline)
    assert "LIMIT = 3" in units[TOP].text
    assert '"""Counts."""' in units["C"].text
    assert '"""Counts."""' not in units["C.m"].text


def test_a_comment_between_two_units_belongs_to_the_one_below() -> None:
    """A comment above a method, inside a class, goes to the method and not to the class
    or to the method before it."""
    text = (
        "class C:\n"
        "    def a(self):\n"
        "        return 1\n"
        "    # Returns two.\n"
        "    def b(self):\n"
        "        return 2\n"
    )
    outline = [OutlineUnit("C", 1, 6), OutlineUnit("C.a", 2, 3), OutlineUnit("C.b", 5, 6)]
    units = own_texts(text, outline)
    assert units["C.b"].text.splitlines()[0].strip() == "# Returns two."
    assert "# Returns two." not in units["C"].text
    assert "# Returns two." not in units["C.a"].text
