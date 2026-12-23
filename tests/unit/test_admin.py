"""The file form of a rule list (`calu.admin`): what an editor shows and what is read back.

What `calu.admin` stores is tested in `tests/db/test_admin.py`.
"""

import re

import pytest

from calu import admin
from calu.setup import parse_rule_file


def row(pattern: str, comment: str = "") -> admin.RuleRow:
    """Build an enabled rule."""
    return admin.RuleRow(1, "global", "command-deny", pattern, comment, 0, True)


@pytest.mark.parametrize(
    ("pattern", "matches", "differs"),
    [
        ("^cat ", "cat x", "catastrophe"),
        (" -f", "rm -f", "x-f"),
        ("#tag", "a #tag", "a tag"),
        ("#a ", "#a b", "#ab"),
        (" ", "a b", "ab"),
        ("^a\\\\ ", "a\\ b", "a\\b"),
        ("^x\t", "x\ty", "x y"),
        ("^" + re.escape("echo a\necho b ") + "$", "echo a\necho b ", "echo a"),
        (re.escape("a\u2028b"), "a\u2028b", "a"),
        ("a\x85b", "a\x85b", "a"),
        ("(?x) a \x85 b", "a\x85b", "ab"),
        ("(?x) ^cat \u3000", "cat\u3000x", "catastrophe"),
        ("(?x) ^cat ", "catastrophe", "a cat"),
        ("(?x) ^cat # x\\\ny", "cat", "y"),
        ("(?x) ^cat\\ ", "cat x", "catastrophe"),
    ],
)
def test_a_rule_means_the_same_after_its_list_was_edited(
    pattern: str, matches: str, differs: str
) -> None:
    rows = [row("^first$"), row(pattern, "why"), row("^last$")]
    for text in (admin.rule_list_text(rows), admin.render_rule_list(rows, "command-deny", "x")):
        first, read, last = parse_rule_file("command-deny", text)
        assert (first.pattern, last.pattern) == ("^first$", "^last$")
        assert read.comment == "why"
        for compiled in (re.compile(pattern), re.compile(read.pattern)):
            assert compiled.search(matches)
            assert not compiled.search(differs)


def test_an_ordinary_pattern_is_shown_as_it_was_written() -> None:
    pattern = r"^git  push\s+[^ #]+ \# x( |$)"
    assert admin.rule_list_text([row(pattern)]) == pattern + "\n"


def test_a_comment_of_several_lines_does_not_become_rules() -> None:
    rows = [row("^sudo ", "no sudo\nask first")]
    for text in (admin.rule_list_text(rows), admin.render_rule_list(rows, "command-deny", "x")):
        (read,) = parse_rule_file("command-deny", text)
        assert read.comment == "no sudo ask first"
