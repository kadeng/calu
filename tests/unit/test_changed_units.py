"""Which units of a file a change touches (`calu.changed_units`)."""

from calu.changed_units import new_side_lines, touched

DIFF = """\
--- a/src/parser.py
+++ b/src/parser.py
@@ -1,4 +1,5 @@
 def fields(line):
-    return sorted(line.split(","))
+    parts = line.split(",")
+    return sorted(parts)


@@ -10,3 +11,2 @@ def other():
 x = 1
-y = 2
 z = 3
"""


def test_added_lines_and_the_place_of_removed_lines_count() -> None:
    """The first hunk replaces line 2 by lines 2 and 3; the second removes a line, which
    counts as the line now at its place (12)."""
    assert new_side_lines(DIFF) == [2, 3, 12]


def test_a_diff_without_hunks_touches_nothing() -> None:
    """A diff of headers alone, or no diff, names no line."""
    assert new_side_lines("--- a/x\n+++ b/x\n") == []
    assert new_side_lines("") == []


def test_each_unit_is_named_once_and_an_unplaced_line_makes_it_one_task() -> None:
    """Units come once, in order; one line the navigator could not place gives None."""
    assert touched(["fields", "fields", "", "Parser.parse"]) == ["fields", "", "Parser.parse"]
    assert touched(["fields", None]) is None
    assert touched([]) == []
