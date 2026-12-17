"""Regression cases for changes that affect code outside the edited file.

Each test creates an empty temporary checkout and spawns a local ``codalu``
worker (from ``CODALU`` or ``target/release/codalu``), applying fixtures via
in-memory overlays without executing fixture code. Importing this module adds
``lib/codalu/python`` to ``sys.path`` and reads ``CODALU``.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BINARY = os.getenv("CODALU", ROOT / "target/release/codalu")
sys.path.insert(0, str(ROOT / "python"))
from codalu import Worker  # ruff: ignore[module-import-not-at-top-of-file]


class Resolution(unittest.TestCase):
    """Run two-view queries with an empty on-disk checkout and in-memory edits."""

    def setUp(self):
        """Start a worker and release all views when the test finishes."""
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.call = self.enterContext(Worker(BINARY)).call
        self.empty = self.call("open", root=root)["view"]

    def view(self, files, base=None):
        """Apply complete replacements or deletions in memory using the test worker.

        Args:
            files: Relative file paths mapped to text or None for deletion.
            base: Prior view ID, defaulting to the empty checkout.

        Returns:
            Acquired ID for the overlaid snapshot.
        """
        return self.call("view", base=base or self.empty, files=files)["view"]

    def sites(self, view, target, **options):
        """Ask the test worker about a single target without filtering exclusions.

        Args:
            view: Current view ID.
            target: Qualified definition under review.
            options: Additional impact settings, such as the old view ID.

        Returns:
            Site rows for the requested views.
        """
        return self.call("impact", view=view, targets=[target], **options)["sites"]

    def test_one_sided_target(self):
        """Search a missing definition's names in the other, possibly broken view."""
        good = self.view(
            {"store.py": "def save(): pass", "caller.py": "from store import save as put"}
        )
        broken = self.view({"store.py": None, "caller.py": "def unfinished(): put("}, good)
        for a, b in ((good, broken), (broken, good)):
            sites = self.sites(b, "store.save", old=a)
            self.assertIn(
                (broken, "put", "unknown"),
                [(s["view"], s["expression"], s["answer"]) for s in sites],
            )

    def test_rebound_alias(self):
        """Keep both possible users of a conditional alias, even in a third module."""
        view = self.view(
            {
                "a.py": "def save(): pass",
                "b.py": "def save(): pass",
                "facade.py": (
                    "if remote:\n"
                    "    from a import save as publish\nelse:\n    from b import save as publish"
                ),
                "caller.py": "from facade import publish as put\ndef backup(): put()",
            }
        )
        for target in ("a.save", "b.save"):
            self.assertIn(
                ("caller.backup", "unknown"),
                [(s["owner"], s["answer"]) for s in self.sites(view, target)],
            )

    def test_module_import_side_effects(self):
        """A re-export still executes the module at the import site."""
        view = self.view(
            {
                "store.py": "def save(): pass",
                "pkg/__init__.py": "from store import save",
                "caller.py": "from pkg import save\nsave()",
            }
        )
        self.assertIn(
            ("caller", "reaches"), [(s["owner"], s["answer"]) for s in self.sites(view, "pkg")]
        )
        self.assertEqual([s["kind"] for s in self.sites(view, "store.save")], ["call"])

    def test_member_alias(self):
        """Follow class aliases at calls through an annotated instance."""
        view = self.view(
            {
                "app.py": """class Store:
    def save(self): pass
    publish = save
def sync(store: Store): store.publish()
"""
            }
        )
        sites = self.sites(view, "Store.save")
        self.assertIn(("app.sync", "reaches"), [(s["owner"], s["answer"]) for s in sites])

    def test_removed_file(self):
        """A still-present use of a removed target has no current declaration."""
        old = self.view(
            {"store.py": "def save(): pass", "app.py": "from store import save\ndef sync(): save()"}
        )
        new = self.view({"store.py": None}, old)
        self.assertEqual(
            {s["view"]: s["answer"] for s in self.sites(new, "store.save", old=old)},
            {old: "reaches", new: "unknown"},
        )


if __name__ == "__main__":
    unittest.main()
