"""Finding the code to judge again after a contract change (`calu.dependents`)."""

import ast
import re
from collections.abc import Sequence
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from calu import dependents
from calu.dependents import (
    ParsedFiles,
    SeenAs,
    _may_import,  # pyright: ignore[reportPrivateUsage]
    contract_changes,
    enclosing,
    enclosing_unit,
    enclosing_units,
    find_dependents,
)
from calu.refindex import SearchIndex
from calu.refindex.combined import CombinedIndex
from calu.refindex.judge import MatchJudge
from calu.unit_texts import OutlineUnit
from tests.unit.scenarios import copy_scenario

pytestmark = pytest.mark.anyio

STORE = '''class Store:
    def save(self, x):
        """Save x."""
        return x

    def load(self):
        """Load."""
        return 1
'''


def test_only_a_changed_signature_or_doc_comment_is_a_contract_change() -> None:
    """A new docstring and a new parameter change the contract; a change of the body alone,
    and a new definition, do not."""
    after = STORE.replace('"""Save x."""', '"""Save x and send it to the server."""').replace(
        "return 1", "return 2"
    )
    after += "\n\ndef fresh():\n    return 0\n"
    (change,) = contract_changes("store.py", STORE, after)
    assert (change.qualname, change.line, change.cause) == ("Store.save", 2, "store.py:Store.save")
    assert '"""Save x."""' in change.before and "send it to the server" in change.after
    renamed = STORE.replace("def save(self, x)", "def save(self, x, y=0)")
    assert [c.qualname for c in contract_changes("store.py", STORE, renamed)] == ["Store.save"]
    assert contract_changes("store.rs", STORE, after) == []


def test_the_unit_around_a_line_is_the_innermost_definition() -> None:
    """A line in a method belongs to the method, a line in a function nested in an `if` to
    that function, a line at the top level to no unit."""
    tree = ast.parse(
        "x = 1\n"
        "class A:\n"
        "    def f(self):\n"
        "        return 1\n"
        "if True:\n"
        "    def g():\n"
        "        return 2\n"
    )
    assert enclosing(tree, 4) == "A.f"
    assert enclosing(tree, 2) == "A"
    assert enclosing(tree, 7) == "g"
    assert enclosing(tree, 1) == ""
    assert enclosing(None, 4) == ""


TRICKY = '''import os
from a import (
    b,
    c,
)


@decorator(
    1,
)
class Outer:
    """Doc."""

    x = 1

    @property
    def value(self):
        def inner():
            return 1

        return inner()

    class Nested:
        async def run(self):
            import json

            return json

    def same(self):
        return 1

    def same(self, more=None):
        return 2


if os.name:

    def conditional():
        return [n for n in range(3)]

else:
    try:

        def conditional():
            return lambda: 1

    finally:
        pass

tail = 1
'''


@pytest.mark.parametrize(
    "source",
    [TRICKY, Path(dependents.__file__).read_text("utf-8")],
    ids=["tricky", "dependents.py"],
)
def test_many_lines_are_named_as_one_line_is(source: str, tmp_path: Path) -> None:
    """`enclosing_units` reads a table per file. For every line of a file the table gives
    what the walk through the syntax tree gives: decorators, nested classes, definitions in
    `if` and `try` blocks, a name defined twice, and lines past the last definition. A line
    of an `import` statement names no unit, as for `enclosing_unit`."""
    (tmp_path / "m.py").write_text(source, "utf-8")
    count = len(source.splitlines())
    lines = list(range(1, count + 5))
    one_by_one = [enclosing_unit(tmp_path, "m.py", line) for line in lines]
    assert enclosing_units(tmp_path, [("m.py", line) for line in lines]) == one_by_one
    # The second call reuses what the first one parsed.
    parsed: ParsedFiles = {}
    assert enclosing_units(tmp_path, [("m.py", 1)], parsed) == one_by_one[:1]
    (tmp_path / "m.py").write_text("", "utf-8")
    assert enclosing_units(tmp_path, [("m.py", line) for line in lines], parsed) == one_by_one


def test_a_file_that_cannot_be_parsed_names_no_unit(tmp_path: Path) -> None:
    """Another file type, a missing file and invalid Python are at the top level everywhere."""
    (tmp_path / "bad.py").write_text("def f(:\n", "utf-8")
    (tmp_path / "run.sh").write_text("echo hi\n", "utf-8")
    places = [("bad.py", 1), ("run.sh", 1), ("gone.py", 3)]
    assert enclosing_units(tmp_path, places) == ["", "", ""]


async def test_the_dependents_are_the_units_around_the_places_that_use_it(tmp_path: Path) -> None:
    """Every place the index reports counts, decided or not, except an import. The changed
    unit itself is not among them."""
    (tmp_path / "store.py").write_text(STORE, "utf-8")
    (tmp_path / "app.py").write_text(
        "from store import Store\n\n\ndef run(store):\n    return store.save(1)\n\nstore.save(2)\n",
        "utf-8",
    )
    after = STORE.replace('"""Save x."""', '"""Save x remotely."""')
    (change,) = contract_changes("store.py", STORE, after)
    found = await find_dependents(SearchIndex(tmp_path), tmp_path, change)
    assert found.units == (("app.py", ""), ("app.py", "run"))
    assert found.complete


IMPORT_TIME = '''"""Doc."""
import logging
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from x import Y

log = logging.getLogger(__name__)
LIMIT = 3
NAMES = {"a": 1}


def f():
    """F."""
    return 1


if __name__ == "__main__":
    f()
'''


@pytest.mark.parametrize(
    ("added", "counts"),
    [
        ("TIMEOUT = 5\n", False),
        ("PATTERN = re.compile('x')\n", False),
        ("print(dict(os.environ))\n", True),
        ("os.environ['MODE'] = 'debug'\n", True),
        ("logging.basicConfig(level=10)\n", True),
        ("TOKEN = f()\n", True),
        ("for name in NAMES:\n    log.info(name)\n", True),
        ("try:\n    import fast\nexcept ImportError:\n    fast = None\n", False),
        ("try:\n    f()\nexcept OSError:\n    pass\n", True),
        ("if LIMIT > 2:\n    os.makedirs('/tmp/x', exist_ok=True)\n", True),
        ("if TYPE_CHECKING:\n    f()\nelse:\n    import fast\n", False),
        ("if TYPE_CHECKING:\n    import fast\nelse:\n    f()\n", True),
        ("if __name__ != '__main__':\n    f()\n", True),
    ],
)
def test_only_code_that_does_something_at_import_is_a_change_of_the_module(
    added: str, counts: bool
) -> None:
    """A new top-level statement is reported for the module, with the dotted name "", only
    if it does more than define a name: a call as a statement, an assignment to an item or
    an attribute, a loop, a call whose result is assigned (other than the listed value
    builders), or an `if` or `try` block that holds such a statement. Code under
    `if __name__ == "__main__":` or `if TYPE_CHECKING:` never counts, but the `else` branch
    of such an `if` does."""
    main = '\n\nif __name__ == "__main__":'
    after = IMPORT_TIME.replace(main, f"\n{added}{main}")
    assert after != IMPORT_TIME
    changes = contract_changes("pkg/mod.py", IMPORT_TIME, after)
    assert [change.qualname for change in changes] == ([""] if counts else [])
    if counts:
        (change,) = changes
        assert (change.cause, change.before, change.line) == ("pkg/mod.py:", "", 0)
        assert added.strip().splitlines()[0] in change.after
        assert change.what == "changed its code that runs at import"
    script = IMPORT_TIME.replace("    f()\n", "    f()\n    print(dict(os.environ))\n")
    assert contract_changes("pkg/mod.py", IMPORT_TIME, script) == []


def test_a_change_says_no_more_than_is_known() -> None:
    """The words for the log follow from who found the change. A unit that is gone is named as
    gone, whoever found it."""

    def said(seen_as: SeenAs, name: str = "f", after: str = "now") -> str:
        """Word one change.

        Args:
            seen_as: What is known.
            name: The unit.
            after: Its contract now.

        Returns:
            The words.
        """
        return dependents.ContractChange("a.py", name, 0, "before", after, seen_as).what

    assert said("promise") == "changed its signature or doc comment"
    assert said("answer") == "changed its contract (the honesty checker's answer)"
    assert said("new") == said("new", name="") == "is new"
    assert said("answer", after="") == said("promise", after="") == "was removed or renamed"
    assert said("answer", name="") == "changed its code that runs at import"
    inner = "has the same contract, but binds names that units inside it use"
    assert said("binds") == said("binds", name="") == inner


async def test_the_importers_of_a_module_are_found_by_their_import_statements(
    tmp_path: Path,
) -> None:
    """For a module whose import-time code changed, the unit around every import statement
    that names it is returned: absolute, by a shorter path, relative, and inside a function.
    A file that only holds the module's name as a word, and an import of another module of
    that name's prefix, are not. Writes the files into `tmp_path`."""
    files = {
        "src/pkg/__init__.py": "",
        "src/pkg/mod.py": "print('at import')\n",
        "src/pkg/near.py": "from . import mod\n",
        "src/pkg/near2.py": "from .mod import thing\n",
        "src/pkg/sub/deep.py": "from ..mod import thing\n",
        "src/app.py": "import pkg.mod\n",
        "src/app2.py": "from pkg import mod as m\n",
        "src/lazy.py": 'def later():\n    """Import late."""\n    import pkg.mod\n',
        "src/word.py": "mod = 3\nprint(mod)\n",
        "src/other.py": "from pkg.model import mod\n",
        "src/pkg/sub/own.py": "from . import mod\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, "utf-8")
    (change,) = contract_changes("src/pkg/mod.py", "", "print('at import')\n")
    found = await find_dependents(SearchIndex(tmp_path), tmp_path, change)
    assert set(found.units) == {
        ("src/pkg/near.py", ""),
        ("src/pkg/near2.py", ""),
        ("src/pkg/sub/deep.py", ""),
        ("src/app.py", ""),
        ("src/app2.py", ""),
        ("src/lazy.py", "later"),
    }


async def test_importing_from_a_package_counts_for_its_init_file(tmp_path: Path) -> None:
    """An import of a module inside a package runs the package's `__init__.py`, so it is
    found for a change of that file's import-time code. Writes the files into `tmp_path`."""
    files = {
        "pkg/__init__.py": "print('at import')\n",
        "pkg/inner.py": "X = 1\n",
        "use.py": "from pkg.inner import X\n",
        "use2.py": "import pkg\n",
        "none.py": "import other\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, "utf-8")
    (change,) = contract_changes("pkg/__init__.py", "", "print('at import')\n")
    found = await find_dependents(SearchIndex(tmp_path), tmp_path, change)
    assert set(found.units) == {("use.py", ""), ("use2.py", "")}


RUST_CALLEE = """/// Print "Hello World".
pub fn print_something_c() {
    println!("Hello World");
}

/// Print it twice.
pub fn twice() {
    print_something_c();
    print_something_c();
}
"""

RUST_USER = """use crate::c::print_something_c;

/// Print "Hello World" by calling `print_something_c`.
pub fn print_something_b() {
    print_something_c();
}

/// Does not use it.
pub fn idle() {}

struct Greeter;

impl Greeter {
    /// Greets.
    fn greet(&self) {
        print_something_c();
    }
}
"""


def outlined_by(outline: dict[str, list[OutlineUnit]]) -> dependents.UnitsAround:
    """Build the caller's naming of units from a fixed outline per file.

    A session passes `find_dependents` such a function on codalu's outlines
    (`calu.session.codalu_link._around`); this one stands in for it.

    Args:
        outline: File -> its units with the lines each spans.

    Returns:
        A function that names, for each (file, line), the smallest unit whose lines hold
        the line; "" for a line outside every unit of an outlined file, None for a file
        without an outline.
    """

    async def name(places: Sequence[tuple[str, int]]) -> list[str | None]:
        """Name the unit around each place.

        Args:
            places: (file, 1-based line) per place.

        Returns:
            One name per place, as `outlined_by` says.
        """
        named: list[str | None] = []
        for path, line in places:
            if path not in outline:
                named.append(None)
                continue
            around = [unit for unit in outline[path] if unit.first_line <= line <= unit.last_line]
            around.sort(key=lambda unit: unit.last_line - unit.first_line)
            named.append(around[0].name if around else "")
        return named

    return name


async def test_in_any_language_the_unit_around_a_use_comes_from_the_callers_outline(
    tmp_path: Path,
) -> None:
    """Requirement 58: a unit is a function, method or class in every language. For a Rust
    file, which calu does not parse, the caller's outline names the unit around each use:
    the functions that call the changed one are to judge again, the function next to them
    that does not is not, and the changed unit's own definition is left out. A line that
    only imports the unit, and a comment that mentions it, are no use. Without an outline
    the unit is not known, and the using file's module stands in. Writes into `tmp_path`."""
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "c.rs").write_text(RUST_CALLEE, "utf-8")
    (root / "src" / "b.rs").write_text(RUST_USER, "utf-8")
    outline = {
        "src/c.rs": [OutlineUnit("print_something_c", 1, 4), OutlineUnit("twice", 6, 10)],
        "src/b.rs": [
            OutlineUnit("print_something_b", 3, 6),
            OutlineUnit("idle", 8, 9),
            OutlineUnit("Greeter", 11, 11),
            OutlineUnit("Greeter.greet", 14, 17),
        ],
    }
    change = dependents.ContractChange("src/c.rs", "print_something_c", 0, "greets", "and env")
    found = await find_dependents(SearchIndex(root), root, change, outlined_by(outline))
    assert set(found.units) == {
        ("src/b.rs", "print_something_b"),
        ("src/b.rs", "Greeter.greet"),
        ("src/c.rs", "twice"),
    }
    bare = await find_dependents(SearchIndex(root), root, change)
    assert set(bare.units) == {("src/b.rs", "")}


async def test_a_python_unit_named_without_a_line_is_not_its_own_user(tmp_path: Path) -> None:
    """The review and the checkers name a changed unit without its line. The search then
    looks the line up, so the definition is no use of the unit: the units found are the
    same as with the line given, and the unit itself is not among them. Seen in a live
    run on 2026-12-18, where a changed test method was recorded as its own user. A unit
    that calls itself still is one: only the definition's line is left out. Writes into
    `tmp_path`."""
    root = copy_scenario("codalu/class_body_use", tmp_path / "project")
    limits = "src/pkg/limits.py"
    named = dependents.ContractChange(limits, "default_limit", 0, "Return 10.", "Return 20.")
    with_line = dependents.ContractChange(limits, "default_limit", 1, "Return 10.", "Return 20.")
    found = await find_dependents(SearchIndex(root), root, named)
    assert (limits, "default_limit") not in found.units
    assert found.units == (await find_dependents(SearchIndex(root), root, with_line)).units
    assert len(found.units) == 6

    (root / "src/pkg/count.py").write_text(
        "def down(n):\n    return down(n - 1) if n else 0\n\n\ndef idle():\n    return 0\n", "utf-8"
    )
    recursive = dependents.ContractChange("src/pkg/count.py", "down", 0, "counts", "and more")
    found = await find_dependents(SearchIndex(root), root, recursive)
    assert set(found.units) == {("src/pkg/count.py", "down")}


async def test_a_use_above_the_definition_is_not_taken_for_the_definition(tmp_path: Path) -> None:
    """The scenario `dependents/use_above_definition`: `main` calls `helper` on line 3,
    and `helper` is defined on line 7. The checker named `helper` without a line, so calu
    guesses line 3 for the definition, and the search leaves that line out. The call still
    counts: `main` is to judge again. `helper` is too, because its real definition line
    is not the guessed one and so counts as a place inside it. `idle` is not. With the
    line known, the search leaves the definition out and reports `main` alone. Without an
    outline nothing is recorded: a use in the changed file itself names no unit."""
    root = copy_scenario("dependents/use_above_definition", tmp_path / "project")
    path = "src/main.rs"
    outline = {
        path: [OutlineUnit("main", 2, 4), OutlineUnit("helper", 7, 9), OutlineUnit("idle", 12, 12)]
    }
    change = dependents.ContractChange(path, "helper", 0, "doubles", "triples")
    found = await find_dependents(SearchIndex(root), root, change, outlined_by(outline))
    assert set(found.units) == {(path, "main"), (path, "helper")}
    known = dependents.ContractChange(path, "helper", 7, "doubles", "triples")
    found = await find_dependents(SearchIndex(root), root, known, outlined_by(outline))
    assert set(found.units) == {(path, "main")}
    bare = await find_dependents(SearchIndex(root), root, change)
    assert set(bare.units) == set()


def judging_marked_lines(call: str) -> FunctionModel:
    """Build a reference judge that decides by the line marked as the place.

    Args:
        call: The text that makes a marked line a use of the unit.

    Returns:
        A model that answers "yes" for a place whose marked line (`>>`) holds `call`, and
        "no" for any other place.
    """

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        """Answer each place of the request by its marked line.

        Args:
            messages: The messages; the last one holds the request.
            info: Names the output tool.

        Returns:
            One verdict per place.
        """
        text = "\n".join(
            str(part.content) for part in messages[-1].parts if isinstance(part, UserPromptPart)
        )
        verdicts = [
            {
                "number": number,
                "refers": "yes" if re.search(rf"^>> .*{re.escape(call)}", body, re.M) else "no",
                "reason": "the marked line",
            }
            for number, body in enumerate(text.split("## Place ")[1:], start=1)
        ]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"places": verdicts})])

    return FunctionModel(answer)


async def test_a_form_feed_above_a_call_does_not_hide_it_from_the_judge(tmp_path: Path) -> None:
    """The Python scenario of `dependents/form_feed`: the search finds the call of `save`, and
    the reference judge is shown the call as the place, not the docstring above it. So
    `export` is to judge again."""
    root = copy_scenario("dependents/form_feed/python", tmp_path / "project")
    index = CombinedIndex(
        SearchIndex(root), MatchJudge(root, judging_marked_lines("save(record, path)"))
    )
    change = dependents.ContractChange("store.py", "save", 1, "writes", "and appends")
    found = await find_dependents(index, root, change)
    assert set(found.units) == {("report.py", "export")}


@pytest.mark.parametrize("line", [4, 0])
async def test_a_form_feed_moves_no_use_into_another_unit(tmp_path: Path, line: int) -> None:
    """The Rust scenario of `dependents/form_feed`: calu does not parse the files and names
    the unit around a use from the outline. The call belongs to `export`, not to `idle` on
    the next line. The definition of `save` is no use of it, whether its line is known or
    looked up (0)."""
    root = copy_scenario("dependents/form_feed/rust", tmp_path / "project")
    outline = {
        "src/store.rs": [OutlineUnit("save", 4, 4), OutlineUnit("close", 5, 5)],
        "src/report.rs": [OutlineUnit("export", 5, 5), OutlineUnit("idle", 6, 6)],
    }
    change = dependents.ContractChange("src/store.rs", "save", line, "writes", "and appends")
    found = await find_dependents(SearchIndex(root), root, change, outlined_by(outline))
    assert set(found.units) == {("src/report.rs", "export")}


RUST_RECURSIVE = """/// Count down.
pub fn countdown(n: u32) {
    if n > 0 {
        countdown(n - 1);
    }
}
"""


async def test_a_unit_that_calls_itself_is_judged_again_in_any_language(tmp_path: Path) -> None:
    """A recursive unit relies on its own contract, so it is to judge again after a contract
    change, as in Python. For a file calu does not parse, only the definition's own line is
    left out; every place inside the unit was left out before. Writes into `tmp_path`."""
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "r.rs").write_text(RUST_RECURSIVE, "utf-8")
    outline = {"src/r.rs": [OutlineUnit("countdown", 1, 6)]}
    change = dependents.ContractChange("src/r.rs", "countdown", 0, "counts", "and prints")
    found = await find_dependents(SearchIndex(root), root, change, outlined_by(outline))
    assert set(found.units) == {("src/r.rs", "countdown")}


STAR_LINES = {
    "rust": (
        "src/step.rs",
        2,
        {
            "src/step.rs": [OutlineUnit("step", 2, 4)],
            "src/total.rs": [
                OutlineUnit("add", 3, 5),
                OutlineUnit("clear", 7, 9),
                OutlineUnit("noted", 11, 16),
            ],
        },
        {("src/total.rs", "add"), ("src/total.rs", "clear")},
    ),
    "c": (
        "step.c",
        2,
        {
            "step.c": [OutlineUnit("step", 2, 4)],
            "total.c": [OutlineUnit("put", 3, 5), OutlineUnit("noted", 7, 11)],
        },
        # The declaration on line 1 is a place at the top level of the file.
        {("total.c", "put"), ("total.c", "")},
    ),
}
"""Project of `dependents/star_lines` -> the file and line of `step`, the outlines, and the
units to judge again."""


@pytest.mark.parametrize("project", STAR_LINES)
async def test_a_line_that_writes_through_a_pointer_is_no_comment(
    tmp_path: Path, project: str
) -> None:
    """The scenario `dependents/star_lines`: a call on a line such as `*p = step(3);` counts
    as a use, and a mention on a line of a block comment does not."""
    path, line, outline, want = STAR_LINES[project]
    root = copy_scenario(f"dependents/star_lines/{project}", tmp_path / "project")
    change = dependents.ContractChange(path, "step", line, "the next step", "the step before")
    found = await find_dependents(SearchIndex(root), root, change, outlined_by(outline))
    assert set(found.units) == want


@pytest.mark.parametrize(
    ("text", "may"),
    [
        ("import pkg.notes", True),
        ("from pkg import (  # the parts )\n    first,\n    # not this )\n    notes,\n)\n", True),
        ("from pkg import first, \\\n    second, \\\n    notes\n", True),
        ("from pkg import \\\n    (first,\n    notes)\n", True),
        ("from a import (b); from pkg import (\n    notes,\n)\n", True),
        ("x = 1; from pkg import notes", True),
        ("def f():\n    from . import a, notes as n\n", True),
        ("from pkg import first\nnotes = first.notes()\n", False),
        ("from pkg import (\n    first,\n)\nnotes = 1\n", False),
        ("# import the notes", True),  # may: the parser decides
        ("import notesbook", False),
    ],
)
def test_the_quick_look_rules_out_no_import(text: str, may: bool) -> None:
    """Parsing every file that holds a common word took seconds. A file with a real import of the
    name is never ruled out: that import would not be judged again."""
    assert _may_import(text, "notes") is may
