"""A module that has the same ID as a name its package exports.

``pkg/__init__.py`` with ``from .persist import persist`` makes ``pkg.persist`` the function
and the module it comes from. ``src/middleware.ts`` with an export from
``./middleware/persist`` does the same. codalu expanded the ID forever, gave up, and answered
``unknown`` for every use of anything in that module. A use under another name was missing:
``storage(1)`` with ``create_storage as storage`` in the package.

The projects are the two scenarios ``module_named_like_its_export``. Nothing in them is run.
"""

import unittest

from scenario import Scenario, load_scenario


class ModuleNames(Scenario):
    """Who uses the units of such a module, in the four indexing modes of ``compare``."""

    def users(self, result, target, *, old=False):
        """Read the answers for one target.

        Args:
            result: The review.
            target: The target.
            old: True for the earlier version.

        Returns:
            Owner (the module's ID for a use at a file's top level) -> the set of answers for
            the calls, imports and aliases there.
        """
        found = {}
        for site in result.sites(target, old=old):
            if site["kind"] in ("call", "import", "alias"):
                found.setdefault(site["owner"], set()).add(site["answer"])
        return found

    def test_python(self):
        """The function, a renamed import of its neighbour, and an object of the same name.

        `settings.reload()` can be the method of the object or the function of the module
        `pkg.settings`, so both stay `unknown`. `pkg.table` is a module and a function of
        another module.
        """
        files = load_scenario("python/module_named_like_its_export")
        text = files["pkg/persist.py"]
        edits = {"pkg/persist.py": text.replace("return value", "return [value]")}
        targets = [
            "pkg.persist.persist",
            "pkg.persist.create_storage",
            "pkg.settings.Settings.reload",
            "pkg.settings.reload",
            "pkg._formats.table",
            "pkg.table.cell",
        ]
        result = self.compare(files, edits, targets)
        reaches, unknown = {"reaches"}, {"unknown"}
        self.assertEqual(
            [self.users(result, target) for target in targets],
            [
                {"use.by_name": reaches, "use.by_attribute": reaches},
                {
                    "pkg": reaches,
                    "pkg.persist.persist": reaches,
                    "use.by_name": reaches,
                    "use.by_module": reaches,
                },
                {"use.by_object": unknown},
                {"use.by_object": unknown, "use.by_function": unknown},
                {"use.by_other_module": reaches},
                {"use.by_other_module": reaches},
            ],
        )

    def test_a_function_that_becomes_a_class(self):
        """A class can have a `create_storage` of its own, so the name says less than before.

        The edit changes nothing but the kind of `persist`. A view that is derived from the
        earlier one has to see it as a new one does. The package's `storage` stands for the
        name that is unclear now, so codalu reports a gap for the package's file.
        """
        files = load_scenario("python/module_named_like_its_export")
        text = files["pkg/persist.py"]
        edits = {"pkg/persist.py": text.replace("def persist(state):", "class persist:")}
        edits["pkg/persist.py"] = edits["pkg/persist.py"].replace(
            "    return create_storage(state)\n", "    state = 1\n"
        )
        target = "pkg.persist.create_storage"
        result = self.compare(
            files, edits, [target], gaps={"pkg/__init__.py": "unresolved package export"}
        )
        self.assertEqual(self.users(result, target, old=True)["use.by_module"], {"reaches"})
        self.assertEqual(self.users(result, target)["use.by_module"], {"unknown"})

    def test_typescript(self):
        """A function, a renamed export, and two classes with a function `create` beside them.

        `Button.create()` is the static method. `Panel` inherits it, so `Panel.create()` must
        not be taken for the function `create` of the file `Panel.ts` alone.
        """
        files = load_scenario("typescript/module_named_like_its_export")
        path = "src/middleware/persist.ts"
        edits = {path: files[path].replace("Creates a storage", "Creates a new storage")}
        targets = [
            "src.middleware.persist.persist",
            "src.middleware.persist.createStorage",
            "src.widgets.Button.Button.create",
            "src.widgets.Button.create",
            "src.widgets.Panel.create",
        ]
        result = self.compare(files, edits, targets)
        reaches, unknown, ruled_out = {"reaches"}, {"unknown"}, {"ruled_out"}
        self.assertEqual(
            [self.users(result, target) for target in targets],
            [
                {
                    "tests.barrel.byName": reaches,
                    "tests.barrel.byNamespace": reaches,
                    "tests.direct.direct": reaches,
                    "tests.direct.wholeModule": reaches,
                },
                {
                    "src.middleware": reaches,
                    "src.middleware.persist.persist": reaches,
                    "tests.barrel.byName": reaches,
                    "tests.direct.direct": reaches,
                    "tests.direct.wholeModule": reaches,
                },
                {"tests.barrel.byStatic": reaches, "tests.barrel.byInheritedStatic": reaches},
                {
                    "tests.barrel.byStatic": ruled_out,
                    "tests.barrel.byInheritedStatic": unknown,
                    "tests.direct.helper": unknown,
                },
                {
                    "tests.barrel.byStatic": ruled_out,
                    "tests.barrel.byInheritedStatic": unknown,
                    "tests.direct.helper": unknown,
                },
            ],
        )


if __name__ == "__main__":
    unittest.main()
