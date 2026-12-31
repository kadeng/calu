"""`calu.codalu.lookups`: codalu's outlines as calu's units, and the unit around a line.

The tests with the real program read the scenario
`test-scenarios/codalu/users_in_other_languages`: a function in Rust and one in TypeScript,
each with users in its own language, and a Scala file, which codalu does not read. The test
of what a unit uses reads `test-scenarios/codalu/callee_contracts` instead. All of them are
skipped when the program was not built.
"""

from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import pytest

from calu import dependents
from calu.codalu import lookups
from calu.codalu.scope import Scope, scope_of
from calu.codalu.service import CodaluService
from calu.codalu.views import ViewLedger
from calu.refindex.launch import plain
from calu.refindex.model import Unit
from calu.refindex.search import SearchIndex, checkout_files
from calu.unit_texts import OutlineUnit
from tests.unit.scenarios import copy_scenario
from tests.unit.test_codalu_real import BINARY

pytestmark = pytest.mark.anyio

SCENARIO = "codalu/users_in_other_languages"


def test_a_module_and_a_namespace_are_no_units_of_an_outline() -> None:
    """Entries of the kind "module" are left out: the file's top level and a namespace.
    The units inside a namespace keep its name in theirs. A second definition of a name
    keeps codalu's suffix."""
    reply = {
        "units": [
            {"name": "", "kind": "module", "line": 1, "end_line": 9},
            {"name": "NS", "kind": "module", "line": 1, "end_line": 3},
            {"name": "NS.inside", "kind": "function", "line": 2, "end_line": 2},
            {"name": "Box", "kind": "class", "line": 4, "end_line": 9},
            {"name": "Box.size", "kind": "get", "line": 5, "end_line": 6},
            {"name": "Box.size#2", "kind": "set", "line": 7, "end_line": 8},
        ]
    }
    assert lookups.outline_units(reply) == [
        OutlineUnit("NS.inside", 2, 2),
        OutlineUnit("Box", 4, 9),
        OutlineUnit("Box.size", 5, 6),
        OutlineUnit("Box.size#2", 7, 8),
    ]


def test_the_unit_around_a_line_is_the_innermost_one() -> None:
    """A line inside a method inside a class belongs to the method, also on the method's
    first and last line. A line of the class outside every method belongs to the class, and
    a line outside every unit to the top level."""
    units = [
        OutlineUnit("Box", 4, 12),
        OutlineUnit("Box.keep", 6, 9),
        OutlineUnit("Box.keep.inner", 7, 8),
        OutlineUnit("after", 14, 15),
    ]
    around = {line: lookups.unit_around(units, line) for line in (1, 4, 5, 6, 7, 8, 9, 12, 13, 14)}
    assert around == {
        1: "",
        4: "Box",
        5: "Box",
        6: "Box.keep",
        7: "Box.keep.inner",
        8: "Box.keep.inner",
        9: "Box.keep",
        12: "Box",
        13: "",
        14: "after",
    }


async def ledger_on(scenario: str, tmp_path: Path) -> AsyncIterator[ViewLedger]:
    """Open a ledger on a copy of a scenario, with the real program.

    Skips the test if the program was not built. Stops the worker at the end.

    Args:
        scenario: The scenario's folder below `test-scenarios`.
        tmp_path: The test's temporary directory.

    Yields:
        The ledger; its scope is every file of the copy.
    """
    if not BINARY.is_file():
        pytest.skip("codalu is not built")
    copy_scenario(scenario, tmp_path)
    service = CodaluService(tmp_path, BINARY, plain)

    def scope(also: frozenset[str]) -> Scope:
        """Build the scope from the files on disk.

        Args:
            also: Unused.

        Returns:
            The scope, with no file left out.
        """
        return scope_of(checkout_files(tmp_path).names, lambda name: False)

    yield ViewLedger(service, scope)
    await service.close()


@pytest.fixture
async def ledger(tmp_path: Path) -> AsyncIterator[ViewLedger]:
    """A ledger on a copy of `SCENARIO` (`ledger_on`).

    Args:
        tmp_path: The test's temporary directory.

    Yields:
        The ledger.
    """
    async for found in ledger_on(SCENARIO, tmp_path):
        yield found


@pytest.fixture
async def shop(tmp_path: Path) -> AsyncIterator[ViewLedger]:
    """A ledger on a copy of the scenario `codalu/callee_contracts` (`ledger_on`).

    Args:
        tmp_path: The test's temporary directory.

    Yields:
        The ledger.
    """
    async for found in ledger_on("codalu/callee_contracts", tmp_path):
        yield found


async def test_what_a_unit_uses_comes_with_the_contracts(shop: ViewLedger) -> None:
    """The scenario's README has the table. `keep` calls `Store.save` twice on a typed
    parameter: it is listed once, with its signature and doc comment, and `Store.size`
    after it. The call on the untyped `other` stays unresolved. `nightly` reaches `keep`
    in its own file and `open_store` under the name it was imported as. `countdown`
    calls only itself, which is not listed. A name the file does not have gives None, as
    a file codalu does not know does."""
    view = await shop.present()
    jobs = "src/shop/jobs.py"
    keep = await lookups.uses(shop, view, jobs, "keep")
    assert keep == lookups.Uses(
        (
            lookups.Callee(
                "shop.store.Store.save",
                "src/shop/store.py",
                "def save(self, record: dict) -> None:",
                "Keep the record on this machine.\n\n        Args:\n            record: What to "
                "keep.\n        ",
            ),
            lookups.Callee(
                "shop.store.Store.size",
                "src/shop/store.py",
                "def size(self) -> int:",
                "Return the number of records kept.",
            ),
        ),
        ("other.save",),
    )
    nightly = await lookups.uses(shop, view, jobs, "nightly")
    assert nightly is not None
    assert [(used.target, used.path) for used in nightly.callees] == [
        ("shop.jobs.keep", jobs),
        ("shop.store.open_store", "src/shop/store.py"),
    ]
    assert nightly.callees[1].signature == "def open_store(path: str) -> Store:"
    assert nightly.unresolved == ("json.loads",)
    assert await lookups.uses(shop, view, jobs, "countdown") == lookups.Uses()
    assert await lookups.uses(shop, view, jobs, "idle") == lookups.Uses()
    assert await lookups.uses(shop, view, jobs, "no_such_unit") is None
    assert await lookups.uses(shop, view, "README.md", "keep") is None


async def test_the_unit_around_a_place_comes_from_codalus_outline(ledger: ViewLedger) -> None:
    """In Rust a method of an `impl` block is named after its type. In TypeScript an arrow
    function inside a method is a unit of its own, and a setter has the suffix "#2". A
    line outside every unit is the top level. For the Scala file codalu has no facts, so
    its place is not known."""
    present = await ledger.present()
    places = [
        ("src/b.rs", 1),
        ("src/b.rs", 5),
        ("src/b.rs", 16),
        ("web/client.ts", 3),
        ("web/client.ts", 10),
        ("web/client.ts", 11),
        ("web/client.ts", 19),
        ("app/Main.scala", 5),
    ]
    assert await lookups.units_around(ledger, present, places) == [
        "",
        "print_something_b",
        "Greeter.greet",
        "",
        "Recorder.keep.stored",
        "Recorder.keep",
        "Recorder.latest#2",
        None,
    ]


async def test_a_text_that_does_not_parse_has_no_outline(ledger: ViewLedger) -> None:
    """A view in which a file is cut off in the middle of a function reports a coverage gap
    for that file. `outline` then gives None, and still gives the units of the other
    files of the view."""
    present = await ledger.present()
    broken = "pub fn twice() {\n    print_something_c(\n"
    async with ledger.derived(present, {"src/c.rs": broken}) as view:
        assert await lookups.outline(ledger, view, "src/c.rs") is None
        whole = await lookups.outline(ledger, view, "src/b.rs")
    assert whole is not None and [unit.name for unit in whole] == [
        "print_something_b",
        "idle",
        "Greeter",
        "Greeter.greet",
    ]


async def test_the_word_search_names_its_users_by_codalus_units(ledger: ViewLedger) -> None:
    """`find_dependents` with the word search alone knows no unit in a Rust file and takes
    the whole file for the user. With codalu's outlines it names the three units that
    call the changed function, and leaves out the unit that does not."""
    root = ledger.root
    change = dependents.ContractChange("src/c.rs", "print_something_c", 0, "greets", "and env")
    present = await ledger.present()

    async def around(places: Sequence[tuple[str, int]]) -> list[str | None]:
        """Name the unit around each place from the present view.

        Args:
            places: (file, line) per place.

        Returns:
            What `lookups.units_around` gives.
        """
        return await lookups.units_around(ledger, present, places)

    bare = await dependents.find_dependents(SearchIndex(root), root, change)
    assert set(bare.units) == {("src/b.rs", "")}
    found = await dependents.find_dependents(SearchIndex(root), root, change, around)
    assert set(found.units) == {
        ("src/b.rs", "print_something_b"),
        ("src/b.rs", "Greeter.greet"),
        ("src/c.rs", "twice"),
    }


def test_of_units_that_begin_on_one_line_the_inner_one_is_around_it() -> None:
    """A class written on one line with its method has the method's lines: the line belongs
    to the method. A class that begins on its method's line and ends later is around only
    the lines after the method, also when it comes last in the outline."""
    one_line = [OutlineUnit("A", 1, 1), OutlineUnit("A.m", 1, 1)]
    assert lookups.unit_around(one_line, 1) == "A.m"
    longer = [OutlineUnit("A", 1, 5), OutlineUnit("A.m", 1, 3)]
    for units in (longer, longer[::-1]):
        assert [lookups.unit_around(units, line) for line in (1, 3, 4)] == ["A.m", "A.m", "A"]


async def write_project(ledger: ViewLedger, files: dict[str, str]) -> str:
    """Write files into a ledger's checkout and read it.

    Args:
        ledger: The ledger.
        files: Path relative to the checkout's root -> text.

    Returns:
        The id of the present view.
    """
    for name, text in files.items():
        path = ledger.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
    return await ledger.present()


BOXES = """class Box:
    @property
    def size(self):
        return 1

    @size.setter
    def size(self, value):
        def check(limit):
            return limit

        self.kept = check(value)
"""


async def test_a_unit_inside_a_second_definition_is_found_by_its_plain_name(
    ledger: ViewLedger,
) -> None:
    """`check` lies in the setter, codalu's `Box.size#2`. calu names it `Box.size.check`,
    and its one call is found. `Box.size` with a line nearest to `check` still means the
    setter and not the function inside it."""
    view = await write_project(ledger, {"boxes.py": BOXES})
    inner = await lookups.impact(ledger, view, Unit("boxes.py", "Box.size.check", 8))
    assert inner is not None and inner.target == "boxes.Box.size#2.check"
    assert [(s.line, s.unit, s.answer) for s in inner.sites] == [(11, "Box.size#2", "reaches")]
    outlines = lookups.Outlines(ledger, view)
    assert await lookups.target_of(outlines, Unit("boxes.py", "Box.size", 8)) == "boxes.Box.size#2"


async def test_a_unit_that_moved_into_a_package_is_not_the_one_asked_for(
    ledger: ViewLedger,
) -> None:
    """Only `pkg/words.py` defines `quote`. `words.quote` is the end of its id, but no unit
    of the view: there is no answer and no contract for it. The whole id has both."""
    view = await write_project(
        ledger,
        {
            "pkg/__init__.py": "",
            "pkg/words.py": 'def quote():\n    """Quote."""\n',
            "speaker.py": "from pkg.words import quote\n\n\ndef say():\n    quote()\n",
        },
    )
    assert await lookups.impact_of(ledger, view, "words.quote") is None
    assert await lookups.contract_of(ledger, view, "words.quote") == ""
    impact = await lookups.impact_of(ledger, view, "pkg.words.quote")
    assert impact is not None and ("speaker.py", "say") in impact.units("reaches")
    assert await lookups.contract_of(ledger, view, "pkg.words.quote") == "def quote():\nQuote."
