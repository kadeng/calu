"""Finding the code to judge again after a contract change (`calu.dependents`)."""

import ast
from pathlib import Path

import pytest

from calu import dependents
from calu.dependents import (
    ParsedFiles,
    contract_changes,
    enclosing,
    enclosing_unit,
    enclosing_units,
    find_dependents,
)
from calu.refindex import SearchIndex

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
    ],
)
def test_only_code_that_does_something_at_import_is_a_change_of_the_module(
    added: str, counts: bool
) -> None:
    """A new top-level statement is reported for the module, with the dotted name "", only
    if it does more than define a name: a call as a statement, an assignment to an item or
    an attribute, a loop, a call whose result is assigned (other than the listed value
    builders), or an `if` or `try` block that holds such a statement. Code under
    `if __name__ == "__main__":` never counts."""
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
