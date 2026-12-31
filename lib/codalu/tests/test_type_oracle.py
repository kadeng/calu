"""Check what a type checker adds to the answers of ``impact`` (``type_oracles``).

The scenario ``python/type_oracle`` uses common member names on values Codalu can't type
itself. The tests name a use by the text it passes, or else by its line. They state answers with
the type checker, and a few without it. The confounders are as important as the uses it settles:
a library protocol, a project class below ``dict``, a union that is known only in part.

The tests need the ``ty`` program: the one ``TY`` names, else calu's own in the environment of
the repository. Without it they are skipped. ``ty`` is started in a temporary copy.
"""

import os
import re
import shutil
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from scenario import BINARY, Worker, copy_scenario

HERE = Path(__file__).resolve()
TY = Path(os.getenv("TY") or HERE.parents[3] / ".venv/bin/ty")
USES = "backend/src/shop/uses.py"
STORE = "backend/src/shop/store.py"


@unittest.skipUnless(TY.is_file(), "no ty program (set TY)")
class TypeOracle(unittest.TestCase):
    """Uses of common names, decided with and without `ty`."""

    def setUp(self):
        """Copy the scenario into a fresh checkout and open it.

        The worker is stopped and the checkout removed after the test.
        """
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = copy_scenario("python/type_oracle", Path(temporary.name)).resolve()
        self.worker = self.enterContext(Worker(BINARY))
        self.setup = {
            "kind": "ty",
            "program": str(TY),
            "source_roots": ["backend/src"],
            "extra_paths": ["venv_packages"],
        }
        self.view = self.open(self.root)

    def open(self, root):
        """Open a checkout with the scenario's layout.

        Args:
            root: The checkout's root.

        Returns:
            The ID of its view.
        """
        return self.worker.call(
            "open", root=str(root), analysis=["backend"], source_roots=["backend/src"]
        )["view"]

    def answers(self, target, view=None, setup=None, root=None):
        """Ask for the uses of a unit in ``uses.py``.

        Args:
            target: The unit, below ``shop.store``.
            view: The view; the present one by default.
            setup: The type checker's setup; none is asked by default.
            root: The checkout of the view; the scenario's copy by default.

        Returns:
            Per use its answer, by the first text in quotes that stands alone in parentheses on
            its line, else by the line. Imports are left out.
        """
        asked = {"type_oracles": {"python": setup}} if setup else {}
        reply = self.worker.call(
            "impact", view=view or self.view, targets=[f"shop.store.{target}"], **asked
        )
        if setup:
            self.assertEqual([one["problem"] for one in reply["type_oracle"]], [""])
        lines = ((root or self.root) / USES).read_text().split("\n")
        found = {}
        for site in reply["sites"]:
            if site["path"] == USES and site["kind"] != "import":
                text = lines[site["line"] - 1].strip()
                quoted = re.search(r'\("([^"]+)"\)', text)
                found[quoted[1] if quoted else text] = site["answer"]
        return found

    def test_a_method_with_a_common_name(self):
        """A dict can't run ``Database.get``. An unknown part of a type decides nothing."""
        alone = self.answers("Database.get")
        self.assertEqual(alone["literal dict"], "unknown")
        self.assertEqual(alone["client"], "unknown")
        self.assertEqual(
            self.answers("Database.get", setup=self.setup),
            {
                "literal dict": "ruled_out",
                "library dict": "ruled_out",
                "client": "ruled_out",
                "no type": "unknown",
                "partly known": "unknown",
                "database": "reaches",
                "replica": "ruled_out",
                "either": "reaches",
                "settings": "ruled_out",
            },
        )

    def test_a_class_below_a_library_class_can_hide_behind_it(self):
        """``Settings`` is a ``dict``, so a value known only as a ``dict`` may be one."""
        found = self.answers("Settings.get", setup=self.setup)
        self.assertEqual(found["literal dict"], "unknown")
        self.assertEqual(found["library dict"], "unknown")
        self.assertEqual(found["settings"], "reaches")
        self.assertEqual(found["database"], "ruled_out")

    def test_a_library_protocol_can_be_satisfied_by_any_class(self):
        """``Database`` has a ``read`` and never names ``SupportsRead``. A file is no protocol."""
        self.assertEqual(
            self.answers("Database.read", setup=self.setup),
            {"source.read(1)": "unknown", "files[0].read(1)": "ruled_out"},
        )

    def test_the_first_answer_about_a_library_is_complete(self):
        """``ty`` unpacks its library files on first use, for several answers at the same time.

        Whether it drops one of them is chance, so this starts from an empty cache a few times.
        """
        for _ in range(4):
            cache = tempfile.TemporaryDirectory()
            self.addCleanup(cache.cleanup)
            with (
                unittest.mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache.name}),
                Worker(BINARY) as self.worker,
            ):
                found = self.answers("Database.read", self.open(self.root), self.setup)
            self.assertEqual(found["files[0].read(1)"], "ruled_out")

    def test_a_property_is_decided_by_the_class_that_declares_the_name(self):
        """Both sizes are an ``int``; only one of them runs ``Row.size``."""
        self.assertEqual(
            self.answers("Row.size", setup=self.setup),
            {"print(rows[0].size)": "reaches", "print(boxes[0].size)": "ruled_out"},
        )

    def test_a_callable_is_a_class_only_if_it_returns_its_instance(self):
        """``Callable[[str], Database]`` may be ``Database``, ``Callable[[str], str]`` can't."""
        found = self.answers("Database.__init__", setup=self.setup)
        self.assertEqual(found["returns text"], "ruled_out")
        self.assertEqual(found["returns a database"], "unknown")
        self.assertEqual(found["returns anything"], "unknown")
        self.assertEqual(found["function"], "unknown")

    def test_a_local_number_is_not_the_function_of_its_name(self):
        """``run`` is a number in one function and perhaps ``store.run`` in another."""
        found = self.answers("run", setup=self.setup)
        self.assertEqual(found["print(run)"], "ruled_out")
        self.assertEqual(found["function"], "unknown")

    def test_a_changed_file_is_read_again(self):
        """After an edit the running program answers for the new text, also of another file."""
        self.assertEqual(self.answers("Database.get", setup=self.setup)["client"], "ruled_out")
        library = self.root / "backend/src/shop/make.py"
        library.write_text(
            "from shop.store import Database\n\n\ndef connect():\n    return Database('')\n"
        )
        library.write_text(library.read_text().replace("connect()", "connect() -> Database"))
        uses = self.root / USES
        uses.write_text(
            uses.read_text()
            .replace("import Client, connect", "import Client")
            .replace(
                "from shop import store", "from shop import store\nfrom shop.make import connect"
            )
        )
        fresh = self.worker.call("view", base=self.view)["view"]
        self.assertEqual(self.answers("Database.get", fresh, self.setup)["client"], "reaches")

    def test_a_file_that_is_not_the_views_is_not_asked_about(self):
        """The view is older than the file, so an answer could be about another line."""
        uses = self.root / USES
        uses.write_text(uses.read_text() + "\n# changed\n")
        self.assertEqual(self.answers("Database.get", setup=self.setup)["literal dict"], "unknown")

    def worktree(self):
        """Make a second checkout of the scenario without its library.

        Returns:
            Its root. It is removed after the test.
        """
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        tree = Path(other.name).resolve() / "tree"
        shutil.copytree(self.root / "backend", tree / "backend")
        return tree

    def test_a_worktree_uses_its_own_sources_and_the_packages_of_the_main_checkout(self):
        """The worktree's own ``shop`` comes before the installed one.

        The environment holds the library, and the main checkout's ``shop`` as an editable
        package.
        """
        packages = self.root / ".venv/lib/python3.14/site-packages"
        packages.mkdir(parents=True)
        (self.root / ".venv/pyvenv.cfg").write_text("home = /usr/bin\nversion = 3.14.0\n")
        (self.root / ".venv/bin").mkdir()
        (self.root / ".venv/bin/python").symlink_to("/usr/bin/python3")
        shutil.copytree(self.root / "venv_packages/remotelib", packages / "remotelib")
        (packages / "shop.pth").write_text(f"{self.root / 'backend/src'}\n")
        tree = self.worktree()
        setup = {k: v for k, v in self.setup.items() if k != "extra_paths"}
        setup["environment"] = str(self.root / ".venv")
        found = self.answers("Database.get", self.open(tree), setup, tree)
        self.assertEqual(found["client"], "ruled_out")
        self.assertEqual(found["database"], "reaches")
        self.assertEqual(found["replica"], "ruled_out")

    def test_another_copy_of_the_project_is_no_library(self):
        """A ``Database`` from the main checkout rules nothing out in a worktree.

        Wrong search paths make ``ty`` find the main checkout's ``shop`` first.
        """
        tree = self.worktree()
        paths = [str(self.root / "venv_packages"), str(self.root / "backend/src")]
        found = self.answers(
            "Database.get", self.open(tree), self.setup | {"extra_paths": paths}, tree
        )
        self.assertEqual(found["database"], "unknown")
        self.assertEqual(found["replica"], "unknown")
        self.assertEqual(found["client"], "ruled_out")

    def test_a_program_that_does_not_start_is_reported_and_changes_nothing(self):
        """The answers are those without a type checker, and the reply says why."""
        setup = self.setup | {"program": str(self.root / "no-such-ty")}
        reply = self.worker.call(
            "impact",
            view=self.view,
            targets=["shop.store.Database.get"],
            type_oracles={"python": setup},
        )
        self.assertIn("did not start", reply["type_oracle"][0]["problem"])
        self.assertEqual(reply["type_oracle"][0]["settled"], 0)
        plain = self.worker.call("impact", view=self.view, targets=["shop.store.Database.get"])
        self.assertEqual(reply["counts"], plain["counts"])

    def test_an_unknown_setting_is_refused(self):
        """A misspelt field does not silently ask nobody."""
        with self.assertRaisesRegex(ValueError, "unknown field"):
            self.answers("Database.get", setup=self.setup | {"enviroment": "x"})


if __name__ == "__main__":
    unittest.main()
