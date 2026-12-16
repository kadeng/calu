"""Check what a one-line edit to a package initializer does to unchanged clients.

Each case runs the worker on copies of a synthetic checkout in a temporary directory.
The fixtures never execute.
"""

from scenario import Scenario


class PackageExports(Scenario):
    """Follow the public name across both views, including unresolved replacements."""

    def test_redirect_save(self):
        """Keep the old and new endpoints, even through a second package or value alias."""
        old, new = "mylib.local.save", "lylib.remote.save"
        files = {
            "mylib/local.py": "def save(): return 'local'",
            "lylib/remote.py": "def save(): return 'remote'",
            "mylib/__init__.py": "from mylib.local import save",
            "lylib/__init__.py": "",
            "facade/__init__.py": "from mylib import save as store",
            "client.py": """import mylib
import mylib as disk
from mylib import save
from mylib import save as write
from facade import store as put
publish = write
def by_module(): mylib.save()
def by_alias(): disk.save()
def bare(): save()
def renamed(): write()
def indirect(): put()
def by_value(): publish()
def register(): return mylib.save
""",
        }
        result = self.compare(
            files,
            {"mylib/__init__.py": "from lylib.remote import save"},
            [old, new],
            inspect=["client.indirect"],
        )
        self.assertEqual([u["id"] for u in result.diff["units"]], ["mylib"])
        self.assertTrue({old, new} <= set(result.diff["candidates"]))
        changed = {b["name"] for b in result.diff["bindings"] if (b["old"], b["new"]) == (old, new)}
        self.assertTrue({"mylib.save", "facade.store", "client.put", "client.publish"} <= changed)
        clients = {
            "client." + name
            for name in ("by_module", "by_alias", "bare", "renamed", "indirect", "by_value")
        }
        for target, previous in ((old, True), (new, False)):
            self.assertEqual(
                set(result.answers(target, old=previous, kind="call", answer="reaches")), clients
            )
            self.assertEqual(
                result.sites(target, old=not previous, kind="call", answer="reaches"), []
            )
            self.assertEqual(
                result.answers(target, old=previous, kind="read"), {"client.register": "reaches"}
            )
        self.assertEqual(
            result.callees["client.indirect"]["callees"][0]["definitions"][0]["id"], new
        )

    def test_redirect_relative_module(self):
        """A module swap changes the functions available through the public prefix."""
        left, right = "lib.disk.save", "lib.cloud.save"
        result = self.compare(
            {
                "lib/__init__.py": "from . import disk as storage",
                "lib/disk.py": "def save(): pass",
                "lib/cloud.py": "def save(): pass",
                "use.py": "from lib import storage as store\ndef backup(): store.save()",
            },
            {"lib/__init__.py": "from . import cloud as storage"},
            [left, right],
        )
        self.assertTrue({left, right} <= set(result.diff["candidates"]))
        self.assertEqual(result.answers(left, old=True, kind="call"), {"use.backup": "reaches"})
        self.assertEqual(result.answers(right, kind="call"), {"use.backup": "reaches"})

    def test_redirect_class(self):
        """An annotation using an exported class can change the receiver of a method."""
        left, right = "lib.disk.Writer.save", "lib.cloud.Writer.save"
        result = self.compare(
            {
                "lib/__init__.py": "from .disk import Writer",
                "lib/disk.py": "class Writer:\n    def save(self): pass",
                "lib/cloud.py": "class Writer:\n    def save(self): pass",
                "use.py": "from lib import Writer\ndef backup(store: Writer): store.save()",
            },
            {"lib/__init__.py": "from .cloud import Writer"},
            [left, right],
        )
        self.assertTrue({left, right} <= set(result.diff["candidates"]))
        self.assertEqual(result.answers(left, old=True, kind="call"), {"use.backup": "reaches"})
        self.assertEqual(result.answers(right, kind="call"), {"use.backup": "reaches"})

    def test_unreadable_replacement(self):
        """Keep the old caller pending when a replacement declaration is unavailable."""
        target = "lib.disk.save"
        result = self.compare(
            {
                "lib/__init__.py": "from .disk import save",
                "lib/disk.py": "def save(): pass",
                "use.py": "from lib import save as put\ndef backup(): put()",
            },
            {"lib/__init__.py": "from missing.cloud import save"},
            [target],
            gaps=["lib/__init__.py"],
        )
        self.assertIn(target, result.diff["candidates"])
        self.assertEqual(result.answers(target, old=True, kind="call"), {"use.backup": "reaches"})
        self.assertEqual(result.answers(target, kind="call"), {"use.backup": "unknown"})

    def test_missing_member_in_existing_module(self):
        """A successful import of the module alone cannot explain a missing export."""
        target = "lib.disk.save"
        result = self.compare(
            {
                "lib/__init__.py": "from .disk import save",
                "lib/disk.py": "def save(): pass",
                "lib/cloud.py": "def load(): pass",
                "use.py": "from lib import save as put\ndef backup(): put()",
            },
            {"lib/__init__.py": "from .cloud import save"},
            [target],
            gaps=["lib/__init__.py"],
        )
        gap = next(g for g in result.diff["coverage_gaps"] if g.get("name") == "lib.save")
        self.assertEqual(gap["destination"], "lib.cloud.save")
        self.assertIn(target, result.diff["candidates"])
        self.assertEqual(result.answers(target, old=True, kind="call"), {"use.backup": "reaches"})
        self.assertEqual(result.answers(target, kind="call"), {"use.backup": "unknown"})

    def test_export_lost_without_import_edit(self):
        """A named project must notice when the provider stops defining a public name."""
        target = "main::lib.disk.save"
        result = self.compare(
            {
                "lib/__init__.py": "from .disk import save, FORMAT",
                "lib/disk.py": "FORMAT = 'json'\ndef save(): pass",
                "use.py": "from lib import save\ndef backup(): save()",
            },
            {"lib/disk.py": "FORMAT = 'json'\ndef save_as(): pass"},
            [target],
            gaps=["lib/__init__.py"],
            settings={"projects": [{"name": "main", "root": "."}]},
        )
        self.assertEqual([g["name"] for g in result.diff["coverage_gaps"]], ["main::lib.save"])
        self.assertEqual(
            result.answers(target, old=True, kind="call"), {"main::use.backup": "reaches"}
        )

    def test_exported_type_alias(self):
        """Resolve an imported type alias in its defining module, outside the caller."""
        implementation = "lib.disk.Writer.save"
        source = "class Writer:\n    def save(self): pass\ntype Stores = list[Writer]"
        result = self.compare(
            {
                "lib/__init__.py": "from .disk import Stores",
                "lib/disk.py": source,
                "use.py": "from lib import Stores as Group\ndef backup(g: Group): g[0].save()",
            },
            {"lib/disk.py": source.replace("pass", "return 1")},
            [implementation],
        )
        self.assertEqual(result.answers(implementation, kind="call"), {"use.backup": "reaches"})

    def test_wildcard_replacement(self):
        """Leave a gap when a wildcard could redirect names beyond the known exports."""
        target = "lib.disk.save"
        result = self.compare(
            {
                "lib/__init__.py": "from .disk import save",
                "lib/disk.py": "def save(): pass",
                "lib/cloud.py": "def save(): pass",
                "use.py": "from lib import save\ndef backup(): save()",
            },
            {"lib/__init__.py": "from .cloud import *"},
            [target],
            gaps=["lib/__init__.py"],
        )
        self.assertTrue(any("wildcard" in g["cause"] for g in result.diff["coverage_gaps"]))
        self.assertEqual(result.answers(target, old=True, kind="call"), {"use.backup": "reaches"})
        self.assertEqual(result.answers(target, kind="call"), {"use.backup": "unknown"})

    def test_broken_initializer(self):
        """The current parse gap must invalidate the callers of the old export."""
        target = "lib.disk.save"
        result = self.compare(
            {
                "lib/__init__.py": "from .disk import save",
                "lib/disk.py": "def save(): pass",
                "use.py": "from lib import save as put\ndef backup(): put()",
            },
            {"lib/__init__.py": "from .cloud import ("},
            [target],
            gaps=["lib/__init__.py"],
        )
        self.assertIn(target, result.diff["candidates"])
        self.assertEqual(result.answers(target, kind="call"), {"use.backup": "unknown"})

    def test_unchanged_destination(self):
        """Changing the import spelling alone leaves the resolved binding unchanged."""
        result = self.compare(
            {
                "lib/__init__.py": "from .disk import save",
                "lib/disk.py": "def save(): pass",
                "use.py": "from lib import save\ndef backup(): save()",
            },
            {"lib/__init__.py": "from lib.disk import save"},
            ["lib.disk.save"],
        )
        self.assertEqual(result.diff["bindings"], [])
        self.assertNotIn("lib.disk.save", result.diff["candidates"])
