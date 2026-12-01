"""Which units of a file a change touches, for one task each in the change review.

The change-review design, section 6, "Which units": the language server's outline of the
file, cut with the changed lines of the diff. Each function, method or class that a changed
line touches is a task; changed lines outside every definition are the task "the top level
of the file". Without an outline the file is one task. No parser of calu's own: the units
come from a code navigator (`calu.refindex.navigator.NavigatorIndex.units_around`).

    diff  -> `new_side_lines`: the lines of the present file the change touches
          -> the navigator: the innermost unit around each line ("" for the top level)
          -> `touched`: each unit once, in the order of the file
"""

import re
from collections.abc import Sequence

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
"""The head of a hunk of a unified diff; the group is the hunk's first line in the new file."""


def new_side_lines(diff: str) -> list[int]:
    """Return the lines of the present file that a unified diff touches.

    An added line counts. A removed line counts as the line of the present file at its
    place, so that a unit that only lost lines is still touched.

    Args:
        diff: The unified diff of one file.

    Returns:
        The 1-based line numbers, each once, ascending. Empty for a diff without hunks.
    """
    found: set[int] = set()
    line = 0
    inside = False
    for text in diff.splitlines():
        head = HUNK.match(text)
        if head:
            line = int(head.group(1))
            inside = True
            continue
        if not inside or text.startswith("\\"):
            continue
        if text.startswith("+"):
            found.add(line)
            line += 1
        elif text.startswith("-"):
            found.add(max(line, 1))
        elif text.startswith(" ") or not text:
            line += 1
        else:
            inside = False  # the next file's header
    return sorted(found)


def touched(names: Sequence[str | None]) -> list[str] | None:
    """Turn the units around the changed lines into the units to judge.

    Args:
        names: Per changed line, the innermost unit around it ("" for the top level of the
            file), or None where the file could not be outlined.

    Returns:
        Each unit once, in the order given; None if any line could not be placed, because
        then the file is judged as one task.
    """
    if any(name is None for name in names):
        return None
    return list(dict.fromkeys(name for name in names if name is not None))
