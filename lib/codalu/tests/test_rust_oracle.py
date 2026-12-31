"""Check what ``rust-analyzer`` adds to the answers of ``impact``.

The scenario ``rust/type_oracle`` uses common names on values Codalu can't type itself, also
inside macros. A call on a trait runs whichever implementation the value has, so the
confounders are two traits with a method of one name, and a trait of a library.

Without the program (see ``oracles.py``) or without ``cargo`` the tests are skipped, except those
of ``WhileReading``, which start ``played_language_server.py`` in its place.
"""

import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

from oracles import PROGRAMS, READING, OracleTest

ANALYZER = PROGRAMS / "rust-analyzer"
# Where rust-analyzer looks for it too.
CARGO = shutil.which("cargo") or shutil.which("cargo", path=Path.home() / ".cargo/bin")


MISSING = "no rust-analyzer (scripts/get-type-checkers.sh) or no cargo"


class RustOracleTest(OracleTest):
    """Uses of common names in the Rust scenario."""

    scenario = "rust/type_oracle"
    language = "rust"
    scope = ("shop", "parts")
    suffixes = ("uses.rs",)

    def store(self, name, setup=None):
        """Ask for the uses of a unit of ``store.rs``.

        Args:
            name: The unit's name in the file.
            setup: The type checker's setup; none is asked by default.

        Returns:
            As ``answers``.
        """
        return self.answers(f"crate.shop.src.store.{name}", self.view, setup)


@unittest.skipUnless(ANALYZER.is_file() and CARGO, MISSING)
class RustRules(RustOracleTest):
    """What each kind of use gets. The program reads the project once for all tests."""

    @classmethod
    def setUpClass(cls):
        """Open the scenario. The first question that names the program starts it."""
        super().setUpClass()
        cls.begin(cls)
        cls.setup = {"kind": "rust_analyzer", "program": str(ANALYZER)}
        cls.view = cls.open(cls)

    def setUp(self):
        """Keep the checkout and the worker of the class."""

    def test_a_method_with_a_common_name(self):
        """A map from a tuple can't run ``Database.get``, inside a macro neither."""
        self.assertEqual(set(self.store("Database.get").values()), {"unknown"})
        self.assertEqual(
            self.store("Database.get", self.setup),
            {
                "library map": "ruled_out",
                "library type": "ruled_out",
                "the type": "reaches",
                "in a macro": "reaches",
                "library map in a macro": "ruled_out",
                "over several lines": "reaches",
            },
        )

    def test_a_field_is_not_the_method_of_its_name(self):
        """``path`` is both, and only the call runs the method."""
        self.assertEqual(
            self.store("Database.path", self.setup), {"field": "ruled_out", "method": "reaches"}
        )

    def test_a_call_on_a_trait_can_run_each_of_its_implementations(self):
        """``Field`` has an ``area`` too, and ``Square`` does not implement it."""
        self.assertEqual(
            self.store("Square.area", self.setup),
            {
                "the implementation": "reaches",
                "trait object": "covered",
                "type parameter": "covered",
                "another trait": "ruled_out",
                "object of another trait": "ruled_out",
            },
        )
        trait = self.store("Shape.area", self.setup)
        self.assertEqual(trait["trait object"], "reaches")
        self.assertEqual(trait["the implementation"], "reaches")
        self.assertEqual(trait["another trait"], "ruled_out")

    def test_a_library_trait_can_hide_an_implementation(self):
        """``Square`` implements the library's ``Draw``; ``Meadow`` only has a ``draw``."""
        self.assertEqual(
            self.store("Square.draw", self.setup),
            {
                "library trait": "reaches",
                "no trait": "ruled_out",
                "library trait object": "unknown",
            },
        )
        self.assertEqual(
            self.store("Meadow.draw", self.setup),
            {
                "library trait": "ruled_out",
                "no trait": "reaches",
                "library trait object": "ruled_out",
            },
        )

    def test_a_trait_of_another_package(self):
        """Codalu doesn't know that ``parts::Part`` is the trait in ``parts/src/lib.rs``.

        So it can't say that ``Square`` has to keep that trait's promise. Such an implementation
        is a use of the trait's method, and a call on the trait stays undecided for ``Square``.
        """
        self.assertEqual(
            self.answers("crate.parts.src.lib.Part.weigh", self.view, self.setup),
            {
                "implementation of another package's trait": "reaches",
                "another trait of the project": "ruled_out",
                "object of another package's trait": "reaches",
            },
        )
        self.assertEqual(
            self.store("Square.weigh", self.setup),
            {
                "implementation of another package's trait": "reaches",
                "another trait of the project": "ruled_out",
                "object of another package's trait": "unknown",
            },
        )

    def test_a_function_is_no_number_but_may_be_behind_a_pointer(self):
        """A local ``run`` is a number in one place and a function pointer in the other.

        The call ``start()`` is not listed, only the import that renames the function: without
        ``source_roots`` Codalu doesn't know what ``crate`` stands for in this package.
        """
        self.assertEqual(
            self.store("run", self.setup),
            {"renamed import": "reaches", "number": "ruled_out", "function pointer": "unknown"},
        )

    def test_a_variant_uses_its_enum(self):
        """``Stage::Open`` names the type ``Stage``, also where Codalu sees only macro input."""
        self.assertEqual(
            self.store("Stage", self.setup),
            {"variant": "reaches", "variant in a macro": "reaches"},
        )


class WhileReading(RustOracleTest):
    """What the program is told, and what is said about it, before it has read the project."""

    def setUp(self):
        """Put a played program into a directory of its own, which gets its log."""
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.place = Path(temporary.name)
        played = Path(__file__).with_name("played_language_server.py").read_text()
        program = self.place / "server"
        program.write_text(f"#!{sys.executable}\n{played}")
        program.chmod(0o755)
        self.setup = {"kind": "rust_analyzer", "program": str(program)}

    def ask(self):
        """Ask for the uses of a method with unknown sites.

        Returns:
            What the reply says about the type checker.
        """
        target = "crate.shop.src.store.Database.get"
        asked = {"type_oracles": {"rust": self.setup}}
        reply = self.worker.call("impact", view=self.view, targets=[target], **asked)
        return reply["type_oracle"][0]

    def told(self, method):
        """Wait up to 10 s for a notification.

        Args:
            method: The protocol's method name.

        Returns:
            The parameters of each message of this method so far; empty if none came.
        """
        until = time.monotonic() + 10
        while True:
            lines = (self.place / "messages").read_text().splitlines(keepends=True)
            messages = [json.loads(line) for line in lines if line.endswith("\n")]
            found = [m["params"] for m in messages if m["method"] == method]
            if found or time.monotonic() > until:
                return found
            time.sleep(0.02)

    def test_an_edit_before_the_first_question_is_announced(self):
        """The program may have read the old text since ``open`` started it."""
        self.view = self.open(setup=self.setup)
        store, more = self.root / "shop/src/store.rs", self.root / "shop/src/more.rs"
        store.write_text("// moved\n" + store.read_text())
        more.write_text("pub fn more() {}\n")
        self.view = self.open()
        self.assertIn(READING, self.ask()["problem"])
        self.assertIn(READING, self.ask()["problem"])
        (told,) = self.told("workspace/didChangeWatchedFiles")
        changes = {(change["uri"], change["type"]) for change in told["changes"]}
        self.assertEqual(changes, {(store.as_uri(), 2), (more.as_uri(), 1)})

    def test_a_program_that_ends_while_it_reads_is_started_again(self):
        """Its end is reported, not that it is still reading, and the next question starts one."""
        end = self.place / "end"
        end.touch()
        self.view = self.open(setup=self.setup)
        until = time.monotonic() + 10
        while READING in (problem := self.ask()["problem"]) and time.monotonic() < until:
            time.sleep(0.02)
        self.assertIn("the type checker has ended", problem)
        end.unlink()
        self.assertIn(READING, self.ask()["problem"])
        self.assertEqual(len(self.told("initialize")), 2)


@unittest.skipUnless(ANALYZER.is_file() and CARGO, MISSING)
class RustProgram(RustOracleTest):
    """How the program is run. Each test has a checkout and a program of its own."""

    def setUp(self):
        """Open the scenario and announce the program, which starts it."""
        super().setUp()
        self.setup = {"kind": "rust_analyzer", "program": str(ANALYZER)}
        self.view = self.open(setup=self.setup)

    def test_a_changed_file_is_read_again(self):
        """After an edit the running program answers for the new text, also of another file."""
        self.assertEqual(self.store("Database.get", self.setup)["library map"], "ruled_out")
        uses = self.root / "shop/src/uses.rs"
        uses.write_text(
            uses.read_text().replace("let (main, seen) = both();", "let (main, seen) = made();")
            + "\nfn made() -> (Database, Database) {\n    (both().0, both().0)\n}\n"
        )
        self.view = self.worker.call("view", base=self.view)["view"]
        self.assertEqual(self.store("Database.get", self.setup)["library map"], "reaches")

    def test_nobody_waits_for_a_program_that_is_still_reading(self):
        """The first question right after ``open`` comes back at once and says why."""
        started = time.monotonic()
        reply = self.worker.call(
            "impact",
            view=self.view,
            targets=["crate.shop.src.store.Database.get"],
            type_oracles={"rust": self.setup},
        )
        self.assertLess(time.monotonic() - started, 1)
        self.assertIn(READING, reply["type_oracle"][0]["problem"])
        self.assertEqual(reply["type_oracle"][0]["settled"], 0)

    def test_a_package_deep_in_the_checkout_and_without_a_lock_file(self):
        """The package is three levels down, and nobody has built it yet."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        deep = root / "code/rust/parts"
        shutil.copytree(self.root, deep)
        (deep / "shop/Cargo.lock").unlink()
        view = self.worker.call(
            "open",
            root=str(root),
            analysis=["code/rust/parts/shop"],
            type_oracles={"rust": self.setup},
        )["view"]
        found = self.answers(
            "crate.code.rust.parts.shop.src.store.Database.get", view, self.setup, root
        )
        self.assertEqual(found["library map"], "ruled_out")
        self.assertEqual(found["the type"], "reaches")
        self.assertFalse((deep / "shop/Cargo.lock").exists())

    def test_the_project_is_only_read(self):
        """No ``target`` directory appears and ``Cargo.lock`` stays as it is."""
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.store("Database.get", self.setup)
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
