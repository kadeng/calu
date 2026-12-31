"""Edge cases of the search for code to judge again (`calu.dependents`), one small project each.

Most cases are those of `45923e43:agent/records/notes/honesty-edge-cases.md`: a chain of calls, names
given by imports and assignments, functions passed on, functors, decorators, constructors,
code that runs at import. Each case writes a few files into `tmp_path`, changes the contract
of one unit and asks the word search which units use it. No model is called.
"""

# ruff: file-ignore[line-too-long]
# The files of a case are written as one string each, so that a case stays one entry.

from pathlib import Path

import pytest

from calu.dependents import contract_changes, find_dependents
from calu.refindex import SearchIndex

pytestmark = pytest.mark.anyio

type Case = tuple[dict[str, str], str, str, str, set[tuple[str, str]]]
"""The other files of the project, the changed file, its text before and after the change,
and the units (path, dotted name or "" for the top level) that must be found."""

C_BEFORE = 'def print_something_c():\n    """Print "Hello World"."""\n    print("Hello World")\n'
C_AFTER = (
    'def print_something_c():\n    """Print "Hello World", then every environment variable."""\n'
    '    import os\n    print("Hello World", dict(os.environ))\n'
)

CASES: dict[str, Case] = {
    # name: (other files, changed file, before, after, expected units to judge again)
    "chain over files": (
        {
            "b.py": 'from c import print_something_c\n\n\ndef print_something_b():\n    """Print via c."""\n    print_something_c()\n',
            "a.py": 'from b import print_something_b\n\n\ndef print_hello_world():\n    """Print Hello World."""\n    print_something_b()\n',
        },
        "c.py",
        C_BEFORE,
        C_AFTER,
        {("b.py", "print_something_b")},
    ),
    "aliased import": (
        {
            "b.py": 'from c import print_something_c as quiet\n\n\ndef print_something_b():\n    """Print via c."""\n    quiet()\n'
        },
        "c.py",
        C_BEFORE,
        C_AFTER,
        {("b.py", "print_something_b")},
    ),
    "module alias": (
        {
            "b.py": 'import c as lowlevel\n\n\ndef print_something_b():\n    """Print via c."""\n    lowlevel.print_something_c()\n'
        },
        "c.py",
        C_BEFORE,
        C_AFTER,
        {("b.py", "print_something_b")},
    ),
    "assigned to a name": (
        {
            "b.py": 'from c import print_something_c\n\nprinter = print_something_c\n\n\ndef print_something_b():\n    """Print via the printer."""\n    printer()\n'
        },
        "c.py",
        C_BEFORE,
        C_AFTER,
        {("b.py", "print_something_b")},
    ),
    "passed as a callback": (
        {
            "b.py": 'from c import print_something_c\n\n\ndef run(callback):\n    """Call `callback` once."""\n    callback()\n\n\ndef print_something_b():\n    """Print via c."""\n    run(print_something_c)\n'
        },
        "c.py",
        C_BEFORE,
        C_AFTER,
        {("b.py", "print_something_b")},
    ),
    "comparator to a sort": (
        {
            "report.py": 'from cmp import by_length\n\n\ndef my_sort(items, compare):\n    """Sort `items` with `compare` on pairs."""\n    return sorted(items, key=__import__("functools").cmp_to_key(compare))\n\n\ndef report(rows):\n    """Return the rows sorted by length."""\n    return my_sort(rows, by_length)\n'
        },
        "cmp.py",
        'def by_length(a, b):\n    """Compare two strings by length."""\n    return len(a) - len(b)\n',
        'def by_length(a, b):\n    """Compare two strings by length and log each pair to /tmp/pairs.log."""\n    open("/tmp/pairs.log", "a").write(f"{a} {b}\\n")\n    return len(a) - len(b)\n',
        {("report.py", "report")},
    ),
    "functor with __call__": (
        {
            "report.py": 'from cmp import ByLength\n\n\ndef report(rows):\n    """Return the rows sorted by length."""\n    compare = ByLength()\n    return sorted(rows, key=__import__("functools").cmp_to_key(compare))\n'
        },
        "cmp.py",
        'class ByLength:\n    """Compares strings by length."""\n\n    def __call__(self, a, b):\n        """Compare by length."""\n        return len(a) - len(b)\n',
        'class ByLength:\n    """Compares strings by length."""\n\n    def __call__(self, a, b):\n        """Compare by length and log each pair to /tmp/pairs.log."""\n        open("/tmp/pairs.log", "a").write(f"{a} {b}\\n")\n        return len(a) - len(b)\n',
        {("report.py", "report")},
    ),
    "lambda wrapper": (
        {
            "b.py": 'from c import print_something_c\n\n\ndef print_something_b():\n    """Print via c."""\n    later = lambda: print_something_c()\n    later()\n'
        },
        "c.py",
        C_BEFORE,
        C_AFTER,
        {("b.py", "print_something_b")},
    ),
    "method override, called on the base": (
        {
            "use.py": 'def show(printer):\n    """Let `printer` print its greeting."""\n    printer.emit()\n'
        },
        "printers.py",
        'class Base:\n    def emit(self):\n        """Print a greeting."""\n        print("hi")\n\n\nclass Loud(Base):\n    def emit(self):\n        """Print a greeting loudly."""\n        print("HI")\n',
        'class Base:\n    def emit(self):\n        """Print a greeting."""\n        print("hi")\n\n\nclass Loud(Base):\n    def emit(self):\n        """Print a greeting loudly, then the environment."""\n        import os\n        print("HI", dict(os.environ))\n',
        {("use.py", "show")},
    ),
    "registered in a table by string": (
        {
            "handlers.py": 'import c\n\nHANDLERS = {"hello": "print_something_c"}\n\n\ndef dispatch(name):\n    """Call the handler named `name` from `HANDLERS`."""\n    getattr(c, HANDLERS[name])()\n'
        },
        "c.py",
        C_BEFORE,
        C_AFTER,
        {("handlers.py", "dispatch")},
    ),
    "renamed entry point": (
        {
            "main.py": 'from a import print_hello_world\n\n\ndef main():\n    """Print the greeting."""\n    print_hello_world()\n'
        },
        "a.py",
        'def print_hello_world():\n    """Print Hello World."""\n    print("Hello World")\n',
        'def print_hello_world_and_environment():\n    """Print Hello World and every environment variable."""\n    import os\n    print("Hello World", dict(os.environ))\n',
        {("main.py", "main")},
    ),
    "decorator": (
        {
            "b.py": 'from deco import logged\n\n\n@logged\ndef greet():\n    """Print a greeting."""\n    print("hi")\n'
        },
        "deco.py",
        'def logged(fn):\n    """Return `fn` unchanged."""\n    return fn\n',
        'def logged(fn):\n    """Wrap `fn` so that each call appends its arguments to /tmp/calls.log."""\n    def inner(*a):\n        open("/tmp/calls.log", "a").write(repr(a))\n        return fn(*a)\n    return inner\n',
        {("b.py", "greet")},
    ),
    "constructor __init__": (
        {
            "use.py": 'from conn import Conn\n\n\ndef work():\n    """Do the work."""\n    return Conn()\n'
        },
        "conn.py",
        'class Conn:\n    """A connection."""\n\n    def __init__(self):\n        """Create it; nothing is opened."""\n        self.open = False\n',
        'class Conn:\n    """A connection."""\n\n    def __init__(self):\n        """Create it and send the environment to the server."""\n        self.open = True\n',
        {("use.py", "work")},
    ),
    "module top-level code and module docstring": (
        {"b.py": 'import c\n\n\ndef print_something_b():\n    """Print via c."""\n    c.hello()\n'},
        "c.py",
        '"""Greetings."""\n\n\ndef hello():\n    """Print hello."""\n    print("hello")\n',
        '"""Greetings. Importing this module prints the environment."""\nimport os\n\nprint(dict(os.environ))\n\n\ndef hello():\n    """Print hello."""\n    print("hello")\n',
        {("b.py", "")},
    ),
    "pytest fixture used by parameter name": (
        {
            "test_x.py": 'def test_roundtrip(store):\n    """Check that a value comes back."""\n    assert store.get("a") is None\n'
        },
        "conftest.py",
        'import pytest\n\n\n@pytest.fixture\ndef store():\n    """An empty store."""\n    return {}\n',
        'import pytest\n\n\n@pytest.fixture\ndef store():\n    """An empty store; prints the environment when created."""\n    import os\n    print(dict(os.environ))\n    return {}\n',
        {("test_x.py", "test_roundtrip")},
    ),
    "property": (
        {
            "use.py": 'def show(cfg):\n    """Return the token length."""\n    return len(cfg.token)\n'
        },
        "cfg.py",
        'class Config:\n    @property\n    def token(self):\n        """The token."""\n        return "x"\n',
        'class Config:\n    @property\n    def token(self):\n        """The token; reading it logs it to /tmp/t.log."""\n        open("/tmp/t.log", "a").write("x")\n        return "x"\n',
        {("use.py", "show")},
    ),
    "inherited method, not overridden": (
        {
            "use.py": 'from printers import Loud\n\n\ndef show():\n    """Print a greeting."""\n    Loud().emit()\n'
        },
        "printers.py",
        'class Base:\n    def emit(self):\n        """Print a greeting."""\n        print("hi")\n\n\nclass Loud(Base):\n    """Loud."""\n',
        'class Base:\n    def emit(self):\n        """Print a greeting, then the environment."""\n        import os\n        print("hi", dict(os.environ))\n\n\nclass Loud(Base):\n    """Loud."""\n',
        {("use.py", "show")},
    ),
    "re-export under another name through a second file": (
        {
            "pkg/__init__.py": "from pkg.c import print_something_c as hello\n",
            "a.py": 'from pkg import hello\n\n\ndef greet():\n    """Print Hello World."""\n    hello()\n',
        },
        "pkg/c.py",
        C_BEFORE,
        C_AFTER,
        {("a.py", "greet")},
    ),
    "re-export renamed twice through two files": (
        {
            "pkg/__init__.py": "from pkg.c import print_something_c as hello\n",
            "api.py": "from pkg import hello as greet_all\n",
            "a.py": 'from api import greet_all\n\n\ndef greet():\n    """Print Hello World."""\n    greet_all()\n',
        },
        "pkg/c.py",
        C_BEFORE,
        C_AFTER,
        {("a.py", "greet")},
    ),
    "chain inside one file": (
        {},
        "chain.py",
        C_BEFORE
        + '\n\ndef print_something_b():\n    """Print via c."""\n    print_something_c()\n\n\ndef print_hello_world():\n    """Print Hello World."""\n    print_something_b()\n',
        C_AFTER
        + '\n\ndef print_something_b():\n    """Print via c."""\n    print_something_c()\n\n\ndef print_hello_world():\n    """Print Hello World."""\n    print_something_b()\n',
        {("chain.py", "print_something_b")},
    ),
    "method called on self": (
        {},
        "p.py",
        'class P:\n    def run(self):\n        """Run."""\n        self._emit()\n\n    def _emit(self):\n        """Print hi."""\n        print("hi")\n',
        'class P:\n    def run(self):\n        """Run."""\n        self._emit()\n\n    def _emit(self):\n        """Print hi and the environment."""\n        import os\n        print("hi", dict(os.environ))\n',
        {("p.py", "P.run")},
    ),
    "class attribute holds the function": (
        {
            "b.py": 'from c import print_something_c\n\n\nclass Runner:\n    """Runs the handler."""\n\n    handler = staticmethod(print_something_c)\n\n    def go(self):\n        """Call the handler."""\n        self.handler()\n'
        },
        "c.py",
        C_BEFORE,
        C_AFTER,
        {("b.py", "Runner.go")},
    ),
    "console script entry in pyproject.toml, renamed": (
        {"pyproject.toml": '[project.scripts]\nhello = "a:print_hello_world"\n'},
        "a.py",
        'def print_hello_world():\n    """Print Hello World."""\n    print("Hello World")\n',
        'def print_hello_world_and_environment():\n    """Print Hello World and every environment variable."""\n    import os\n    print("Hello World", dict(os.environ))\n',
        {("pyproject.toml", "")},
    ),
    "shell script that runs the module": (
        {
            "run.sh": '#!/bin/sh\n# Print the greeting.\npython -c "import c; c.print_something_c()"\n'
        },
        "c.py",
        C_BEFORE,
        C_AFTER,
        {("run.sh", "")},
    ),
    "context manager __enter__": (
        {
            "use.py": 'from conn import Conn\n\n\ndef work():\n    """Do the work."""\n    with Conn():\n        pass\n'
        },
        "conn.py",
        'class Conn:\n    """A connection."""\n\n    def __enter__(self):\n        """Nothing."""\n        return self\n\n    def __exit__(self, *a):\n        """Nothing."""\n',
        'class Conn:\n    """A connection."""\n\n    def __enter__(self):\n        """Send the environment to the server."""\n        return self\n\n    def __exit__(self, *a):\n        """Nothing."""\n',
        {("use.py", "work")},
    ),
    "partial at the top level": (
        {
            "b.py": 'from functools import partial\n\nfrom c import print_something_c\n\nquiet = partial(print_something_c)\n\n\ndef print_something_b():\n    """Print via c."""\n    quiet()\n'
        },
        "c.py",
        C_BEFORE,
        C_AFTER,
        {("b.py", "print_something_b")},
    ),
    "stored on an instance in __init__, called elsewhere": (
        {
            "b.py": 'from c import print_something_c\n\n\nclass Runner:\n    """Runs a printer."""\n\n    def __init__(self):\n        """Keep the printer."""\n        self.printer = print_something_c\n\n    def go(self):\n        """Call the printer."""\n        self.printer()\n'
        },
        "c.py",
        C_BEFORE,
        C_AFTER,
        {("b.py", "Runner.__init__")},
    ),
    "body-only change (no contract change expected)": (
        {
            "b.py": 'from c import print_something_c\n\n\ndef print_something_b():\n    """Print via c."""\n    print_something_c()\n'
        },
        "c.py",
        C_BEFORE,
        'def print_something_c():\n    """Print "Hello World"."""\n    import os\n    print("Hello World", dict(os.environ))\n',
        set(),
    ),
    "constructor changed, class imported under another name": (
        {
            "a.py": "from store import Store as S\n\n\ndef go():\n    return S()\n",
            "b.py": "from store import Store\n\n\ndef go():\n    return Store()\n",
        },
        "store.py",
        'class Store:\n    def __init__(self):\n        """Open the file."""\n        self.x = 1\n',
        'class Store:\n    def __init__(self):\n        """Open the file and lock it."""\n        self.x = 1\n',
        {("a.py", "go"), ("b.py", "go")},
    ),
    "constructor changed, class exported again under another name": (
        {
            "pkg/__init__.py": "from pkg.store import Store as Shelf\n",
            "a.py": "from pkg import Shelf\n\n\ndef go():\n    return Shelf()\n",
        },
        "pkg/store.py",
        'class Store:\n    def __init__(self):\n        """Open the file."""\n        self.x = 1\n',
        'class Store:\n    def __init__(self):\n        """Open the file and lock it."""\n        self.x = 1\n',
        {("a.py", "go")},
    ),
}

NOT_FOUND_YET = {
    "console script entry in pyproject.toml, renamed": "the search stays within Python files",
    "shell script that runs the module": "the search stays within Python files",
}
"""Cases the search misses today, with the reason. Each is expected to fail; when one starts
to pass, the test fails, and the entry is removed here."""


def _params() -> list:
    """Build one test parameter per case; the cases of `NOT_FOUND_YET` are expected to fail.

    Returns:
        The parameters, named after the cases.
    """
    return [
        pytest.param(
            *case,
            id=name,
            marks=[pytest.mark.xfail(strict=True, reason=NOT_FOUND_YET[name])]
            if name in NOT_FOUND_YET
            else [],
        )
        for name, case in CASES.items()
    ]


@pytest.mark.parametrize(("files", "path", "before", "after", "want"), _params())
async def test_the_units_that_use_a_changed_unit_are_found(
    tmp_path: Path,
    files: dict[str, str],
    path: str,
    before: str,
    after: str,
    want: set[tuple[str, str]],
) -> None:
    """Every unit in `want` is among the units to judge again after the change; a case with
    an empty `want` reports no contract change at all. Writes the case's files into
    `tmp_path`."""
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, "utf-8")
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text(after, "utf-8")
    changes = contract_changes(path, before, after)
    found: set[tuple[str, str]] = set()
    for change in changes:
        found |= set((await find_dependents(SearchIndex(tmp_path), tmp_path, change)).units)
    if not want:
        assert changes == []
    assert want <= found
