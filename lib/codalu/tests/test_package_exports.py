"""Check what an edit to a module that forwards or provides a name does to unchanged clients.

The edited modules are package initializers, ordinary Python modules and TypeScript files.

Each case runs the worker on copies of a synthetic checkout in a temporary directory.
The fixtures never execute.
"""

from scenario import Scenario


class PackageExports(Scenario):
    """Follow the public name across both views, including unresolved replacements."""

    def test_missing_forwarding_module(self):
        """A consumed public name in an ordinary module needs a provider too."""
        target = "local.save"
        result = self.compare_scenario(
            "python/missing_forwarding_module", [target], gaps=["facade.py"]
        )
        self.assert_calls(result, target, [("app.run", "reaches")], old=True)
        self.assert_calls(result, target, [("app.run", "unknown")])
        for reply in [result.diff, result.impact]:
            (gap,) = reply["coverage_gaps"]
            self.assertEqual(gap["view"], reply["view"])
            self.assertEqual((gap["name"], gap["destination"]), ("facade.send", "missing.save"))

    def test_local_field_initializer(self):
        """Imported class-field defaults and stdlib attributes on a module don't add gaps."""
        source = "import os\nfrom math import nan\nclass Reading:\n    value: float = nan"
        result = self.compare(
            {
                "sensor.py": source,
                "app.py": (
                    "import sensor\ndef sample(): return sensor.Reading()\n"
                    "def test_reading(patch): patch.setattr(sensor.os, 'getcwd', lambda: '/')"
                ),
            },
            {"sensor.py": source.replace("value:", "last:")},
            ["sensor.Reading"],
        )
        self.assertEqual(result.diff["coverage_gaps"], [])

    def test_use_through_module(self):
        """An attribute lookup on an imported module also consumes its forwarded name."""
        result = self.compare_scenario(
            "python/use_through_module", ["local.save"], gaps=["facade.py"]
        )
        self.assert_calls(result, "local.save", [("app.run", "reaches")], old=True)
        self.assert_calls(result, "local.save", [("app.run", "unknown")])

    def test_repair_missing_forwarded_name(self):
        """The old view keeps its gap even after the new provider supplies the export."""
        target = "local.save"
        result = self.compare_scenario(
            "python/repair_missing_forwarded_name", [target], gaps=["facade.py"]
        )
        self.assert_calls(result, target, [("app.run", "reaches")])
        self.assertEqual(result.bindings[False]["coverage_gaps"], [])
        for reply in [result.diff, result.impact]:
            (gap,) = reply["coverage_gaps"]
            self.assertEqual(gap["view"], reply["old"])

    def test_conditional_value_reexport(self):
        """Swapping one branch of a value alias changes its possible public destinations."""
        local, disk, remote = "store.local", "store.disk", "store.remote"
        result = self.compare_scenario("python/conditional_value_reexport", [local, disk, remote])
        self.assertTrue({disk, remote} <= set(result.diff["candidates"]))
        self.assertIn({"name": "facade.send", "old": disk, "new": None}, result.diff["bindings"])
        self.assertIn({"name": "app.publish", "old": None, "new": remote}, result.diff["bindings"])
        for target, old in [(local, True), (local, False), (disk, True), (remote, False)]:
            self.assert_calls(result, target, [("app.run", "unknown")], old=old)

    def test_alias_limit(self):
        """A long alias chain keeps a word candidate and reports the exhausted search."""
        aliases = "\n".join(f"a{i + 1} = a{i}" for i in range(36))
        source = f"def save(): pass\na0 = save\n{aliases}\ndef run(): a36()"
        result = self.compare(
            {"app.py": source},
            {"app.py": source.replace("pass", "return 1")},
            ["app.save"],
            gaps=["app.py"],
        )
        self.assert_calls(result, "app.save", [("app.run", "unknown")])
        self.assertTrue(
            any(
                g.get("name") == "app.a36" and "budget" in g["cause"]
                for g in result.impact["coverage_gaps"]
            )
        )

    def test_missing_typescript_reexport(self):
        """Include the barrel and the previous caller when the new file doesn't exist."""
        target = "local.save"
        result = self.compare_scenario(
            "typescript/missing_typescript_reexport", [target], gaps=["barrel.ts"]
        )
        self.assert_calls(result, target, [("app.run", "reaches")], old=True)
        self.assert_calls(result, target, [("app.run", "unknown")])
        self.assertIn(target, result.diff["candidates"])
        (gap,) = result.diff["coverage_gaps"]
        self.assertEqual(gap["view"], result.diff["view"])
        self.assertIn("./missing.js", gap["cause"])

    def test_private_typescript_export(self):
        """Removing export can strand a forwarded name even when the function remains."""
        source = "export function save() {}"
        before = {
            "local.ts": source,
            "barrel.ts": 'import {save} from "./local"; export {save as send}',
            "app.ts": 'import {send} from "./barrel"; function run() { send() }',
        }
        target = "local.save"
        result = self.compare(
            before,
            {"local.ts": source.removeprefix("export ")},
            [target],
            gaps=["barrel.ts"],
        )
        self.assert_calls(result, target, [("app.run", "reaches")], old=True)
        self.assert_calls(result, target, [("app.run", "unknown")])
        self.assertIn(target, result.diff["candidates"])

    def test_lost_star_export(self):
        """Deleting a wildcard provider leaves a gap in the re-exporting module."""
        target = "local.save"
        result = self.compare_scenario("typescript/lost_star_export", [target], gaps=["barrel.ts"])
        self.assert_calls(result, target, [("app.run", "reaches")], old=True)
        self.assert_calls(result, target, [("app.run", "unknown")])
        self.assertIn(target, result.diff["candidates"])

    def test_redirect_save(self):
        """Keep the old and new endpoints, even through a second package or value alias."""
        old, new = "mylib.local.save", "lylib.remote.save"
        result = self.compare_scenario(
            "python/redirect_save", [old, new], inspect=["client.indirect"]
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
        result = self.compare_scenario("python/redirect_relative_module", [left, right])
        self.assertTrue({left, right} <= set(result.diff["candidates"]))
        self.assertEqual(result.answers(left, old=True, kind="call"), {"use.backup": "reaches"})
        self.assertEqual(result.answers(right, kind="call"), {"use.backup": "reaches"})

    def test_redirect_class(self):
        """An annotation using an exported class can change the receiver of a method."""
        left, right = "lib.disk.Writer.save", "lib.cloud.Writer.save"
        result = self.compare_scenario("python/redirect_class", [left, right])
        self.assertTrue({left, right} <= set(result.diff["candidates"]))
        self.assertEqual(result.answers(left, old=True, kind="call"), {"use.backup": "reaches"})
        self.assertEqual(result.answers(right, kind="call"), {"use.backup": "reaches"})

    def test_unreadable_replacement(self):
        """Keep the old caller pending when a replacement declaration is unavailable."""
        target = "lib.disk.save"
        result = self.compare_scenario(
            "python/unreadable_replacement", [target], gaps=["lib/__init__.py"]
        )
        self.assertIn(target, result.diff["candidates"])
        self.assertEqual(result.answers(target, old=True, kind="call"), {"use.backup": "reaches"})
        self.assertEqual(result.answers(target, kind="call"), {"use.backup": "unknown"})

    def test_missing_member_in_existing_module(self):
        """A successful import of the module alone cannot explain a missing export."""
        target = "lib.disk.save"
        result = self.compare_scenario(
            "python/missing_member_in_existing_module", [target], gaps=["lib/__init__.py"]
        )
        gap = next(g for g in result.diff["coverage_gaps"] if g.get("name") == "lib.save")
        self.assertEqual(gap["destination"], "lib.cloud.save")
        self.assertIn(target, result.diff["candidates"])
        self.assertEqual(result.answers(target, old=True, kind="call"), {"use.backup": "reaches"})
        self.assertEqual(result.answers(target, kind="call"), {"use.backup": "unknown"})

    def test_export_lost_without_import_edit(self):
        """A named project must notice when the provider stops defining a public name."""
        target = "main::lib.disk.save"
        result = self.compare_scenario(
            "python/export_lost_without_import_edit",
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
        result = self.compare_scenario("python/exported_type_alias", [implementation])
        self.assertEqual(result.answers(implementation, kind="call"), {"use.backup": "reaches"})

    def test_wildcard_replacement(self):
        """Leave a gap when a wildcard could redirect names beyond the known exports."""
        target = "lib.disk.save"
        result = self.compare_scenario(
            "python/wildcard_replacement", [target], gaps=["lib/__init__.py"]
        )
        self.assertTrue(any("wildcard" in g["cause"] for g in result.diff["coverage_gaps"]))
        self.assertEqual(result.answers(target, old=True, kind="call"), {"use.backup": "reaches"})
        self.assertEqual(result.answers(target, kind="call"), {"use.backup": "unknown"})

    def test_broken_initializer(self):
        """The current parse gap must invalidate the callers of the old export."""
        target = "lib.disk.save"
        result = self.compare_scenario(
            "python/broken_initializer", [target], gaps=["lib/__init__.py"]
        )
        self.assertIn(target, result.diff["candidates"])
        self.assertEqual(result.answers(target, kind="call"), {"use.backup": "unknown"})

    def test_unchanged_destination(self):
        """Changing the import spelling alone leaves the resolved binding unchanged."""
        result = self.compare_scenario("python/unchanged_destination", ["lib.disk.save"])
        self.assertEqual(result.diff["bindings"], [])
        self.assertNotIn("lib.disk.save", result.diff["candidates"])
