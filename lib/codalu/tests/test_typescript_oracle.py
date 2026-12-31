"""Check what the TypeScript compiler adds to the answers of ``impact``.

The scenario ``typescript/type_oracle`` uses common names on values Codalu can't type itself.
TypeScript accepts any object whose members fit, so the confounders matter: an object type
the class fits, a union with the class in it, an intersection, ``any``.

Without the program (see ``oracles.py``) the tests are skipped.
"""

import shutil
import tempfile
import unittest
from pathlib import Path

from oracles import PROGRAMS, OracleTest

TSC = PROGRAMS / "typescript/tsc"


@unittest.skipUnless(TSC.is_file(), "no TypeScript 7 (scripts/get-type-checkers.sh)")
class TypeScriptOracle(OracleTest):
    """Uses of common names, decided with and without the compiler."""

    scenario = "typescript/type_oracle"
    language = "typescript"
    scope = ("app",)
    suffixes = ("uses.ts", "legacy.js")

    def setUp(self):
        """Put the scenario's library where the compiler looks for installed packages."""
        super().setUp()
        self.setup = {"kind": "typescript", "program": str(TSC)}
        (self.root / "installed").rename(self.root / "node_modules")
        self.view = self.open()

    def store(self, name, setup=None):
        """Ask for the uses of a unit of ``store.ts``.

        Args:
            name: The unit's name in the file.
            setup: The type checker's setup; none is asked by default.

        Returns:
            As ``answers``.
        """
        return self.answers(f"app.src.store.{name}", self.view, setup)

    def test_a_method_is_decided_by_the_class_that_declares_it(self):
        """A map can't run ``Database.get``; an object type with only ``get`` might."""
        alone = self.store("Database.get")
        self.assertEqual(alone.pop("property with a signature of its own"), "ruled_out")
        self.assertEqual(set(alone.values()), {"unknown"})
        self.assertEqual(
            self.store("Database.get", self.setup),
            {
                "library map": "ruled_out",
                "library class": "ruled_out",
                "class below a library class": "ruled_out",
                "the class": "reaches",
                "subclass with its own": "ruled_out",
                "over several lines": "reaches",
                "one of two": "reaches",
                "two classes": "reaches",
                "read without a call": "reaches",
                "property with a signature of its own": "ruled_out",
                "intersection": "unknown",
                "object with more members": "ruled_out",
                "object type the class fits": "unknown",
                "any": "unknown",
                "documented type": "reaches",
                "no type": "unknown",
            },
        )

    def test_a_call_on_the_base_class_can_run_the_override(self):
        """The base's documentation covers the call, whichever class the value has."""
        found = self.store("Replica.get", self.setup)
        self.assertEqual(found["the class"], "covered")
        self.assertEqual(found["one of two"], "covered")
        self.assertEqual(found["subclass with its own"], "reaches")
        self.assertEqual(found["library map"], "ruled_out")

    def test_a_class_below_a_library_class_can_hide_behind_it(self):
        """``Settings`` is a ``Map``, so a value known only as a ``Map`` may be one."""
        found = self.store("Settings.get", self.setup)
        self.assertEqual(found["library map"], "unknown")
        self.assertEqual(found["class below a library class"], "reaches")
        self.assertEqual(found["the class"], "ruled_out")

    def test_a_class_inherits_nothing_from_what_it_implements(self):
        """``Files implements Closeable`` from a library. A ``Map`` still has more than it."""
        found = self.store("Files.get", self.setup)
        self.assertEqual(found["library map"], "ruled_out")
        self.assertEqual(found["the class"], "ruled_out")
        self.assertEqual(found["object type the class fits"], "unknown")

    def test_a_library_interface_can_be_satisfied_by_any_class(self):
        """``Database`` has a ``read`` and never names ``Readable``."""
        self.assertEqual(
            self.store("Database.read", self.setup),
            {"library interface the class fits": "unknown"},
        )

    def test_a_property_is_decided_by_the_members_its_type_requires(self):
        """A ``Row`` fits ``{ id }`` and not ``{ id, at }``, because it has no ``at``."""
        expected = {
            "a row": "reaches",
            "destructured row": "reaches",
            "another interface": "ruled_out",
            "type literal the row fits": "unknown",
            "type literal with more": "ruled_out",
        }
        self.assertEqual(self.store("Row.id", self.setup), expected)
        self.assertEqual(self.store("Row.id")["type literal with more"], "unknown")

    def test_a_function_is_no_number_but_may_be_a_callback(self):
        """A name with a type that may be callable can hold the function, others can't."""
        self.assertEqual(
            self.store("run", self.setup),
            {
                "the function": "reaches",
                "number": "ruled_out",
                "library function": "ruled_out",
                "property that may hold it": "unknown",
                "callback": "unknown",
                "interface with an inherited signature": "unknown",
                "interface without a signature": "ruled_out",
                "function that returns an array": "unknown",
                "array of functions": "ruled_out",
            },
        )
        self.assertEqual(self.store("run")["number"], "unknown")

    def test_only_new_and_super_construct(self):
        """Calling a function constructs nothing by itself, with or without the compiler."""
        for setup in (None, self.setup):
            found = self.store("Database.constructor", setup)
            self.assertEqual(found["the constructor"], "reaches")
            self.assertEqual(found["subclass without its own"], "reaches")
            self.assertEqual(found["value of the class"], "reaches")
            self.assertEqual(found["some class"], "unknown")
            self.assertNotIn("a function", found)

    def test_a_member_of_a_type_uses_the_type(self):
        """``Database.usual()`` and ``Stage.Open`` name their class and enum."""
        self.assertEqual(self.store("Database", self.setup)["static method"], "reaches")
        self.assertEqual(self.store("Stage", self.setup), {"member of the enum": "reaches"})

    def test_a_changed_file_is_read_again(self):
        """After an edit the running compiler answers for the new text, also of another file."""
        self.assertEqual(self.store("Database.get", self.setup)["library map"], "ruled_out")
        (self.root / "app/src/made.ts").write_text(
            'import { Database } from "./store";\n'
            'export const seen: Database = new Database("s");\n'
        )
        uses = self.root / "app/src/uses.ts"
        text = uses.read_text().replace(
            'const seen = new Map([["a", 1]]);', 'import { seen } from "./made";'
        )
        uses.write_text(text)
        self.view = self.worker.call("view", base=self.view)["view"]
        self.assertEqual(self.store("Database.get", self.setup)["library map"], "reaches")

    def test_a_worktree_without_installed_packages(self):
        """The project's own types are known there, a library's are not."""
        with tempfile.TemporaryDirectory() as other:
            tree = Path(other).resolve() / "tree"
            shutil.copytree(self.root / "app", tree / "app")
            view = self.open(tree)
            found = self.answers("app.src.store.Database.get", view, self.setup, tree)
        self.assertEqual(found["the class"], "reaches")
        self.assertEqual(found["library map"], "ruled_out")
        self.assertEqual(found["library class"], "unknown")

    def test_a_setting_for_another_language_is_refused(self):
        """A program under the wrong language, or with places it can't use, is not ignored."""
        with self.assertRaisesRegex(ValueError, "for another language"):
            self.worker.call(
                "impact",
                view=self.view,
                targets=["app.src.store.run"],
                type_oracles={"python": self.setup},
            )
        reply = self.worker.call(
            "impact",
            view=self.view,
            targets=["app.src.store.run"],
            type_oracles={"typescript": self.setup | {"extra_paths": ["x"]}},
        )
        self.assertIn("Python only", reply["type_oracle"][0]["problem"])


if __name__ == "__main__":
    unittest.main()
