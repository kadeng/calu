"""A unit inside an anonymous function keeps its name when other code is added.

A reviewer compares two versions of a file unit by unit, by name. codalu used to number the
anonymous functions and blocks of a file in their order. One test added at the top of a test
file then renamed every function that is local to a later test: each counted as removed and as
new, and code elsewhere that uses the same name was sent to review.

The projects are the scenarios ``callback_added_before_others`` (TypeScript) and
``closure_added_before_others`` (Rust). Nothing in them is run.
"""

import unittest

from scenario import Scenario, load_scenario


class UnitNames(Scenario):
    """Which units differ after an edit, in the four indexing modes of ``Scenario.compare``."""

    def differing(self, name, path):
        """Compare the two versions of a scenario and read the units that differ in a file.

        Args:
            name: The scenario.
            path: The file.

        Returns:
            One (text before, text now) per unit of the file that codalu reports, without the
            file's top level; None for a version that has no unit of that name. Then the names
            of all units in the later version.
        """
        files = [load_scenario(f"{name}/{side}")[path].encode() for side in ("before", "after")]
        result = self.compare_scenario(name, [], outline=[path])

        def text(row, side):
            """Cut out the unit of one version.

            Args:
                row: An entry of ``changes``.
                side: 0 for the earlier version, 1 for the later one.

            Returns:
                Its text; None if the version does not have it.
            """
            found = row[("old", "new")[side]]
            unit = found and found["unit"]
            return unit and files[side][unit["start"] : unit["end"]].decode()

        rows = [
            row
            for row in result.diff["units"]
            if (at := row["new"] or row["old"])["path"] == path and at["unit"]["name"]
        ]
        names = [unit["name"] for unit in result.outlines[path]["units"]]
        return {(text(row, 0), text(row, 1)) for row in rows}, names

    def test_a_new_test_renames_no_function_of_another_test(self):
        """Six tests have a `makeStore` of their own; a seventh is added before them.

        Only the new one and the one with another body differ. Two of the tests have the same
        title, one has a table before its title, one a template, and one callback no title.
        """
        path = "tests/store.test.ts"
        found, names = self.differing("typescript/callback_added_before_others", path)
        self.assertEqual(
            found,
            {
                (None, "makeStore = () => 0"),
                ("makeStore = () => 2", "makeStore = () => 20"),
            },
        )
        stores = [name for name in names if name.endswith(".makeStore")]
        self.assertEqual((len(stores), len(set(stores))), (7, 7))

    def test_a_new_block_changes_only_its_function(self):
        """A block with a function in `totals` leaves `average` and what is inside it alone."""
        before, after = (
            load_scenario(f"typescript/callback_added_before_others/{side}")["src/store.ts"]
            for side in ("before", "after")
        )

        def totals(text):
            """Cut out the function `totals`.

            Args:
                text: The file.

            Returns:
                Its text without `export`.
            """
            return text[text.index("function totals") : text.index("\n}\n") + 2]

        found, _names = self.differing("typescript/callback_added_before_others", "src/store.ts")
        self.assertEqual(
            found,
            {
                (totals(before), totals(after)),
                (None, 'refuse = () => new Error("negative")'),
            },
        )

    def test_a_new_closure_in_rust(self):
        """A function with a closure is added at the top of the file.

        The `fn` in the closure of `totals` and the one in a `match` arm of `first` keep their
        names, so both functions around them are unchanged as well.
        """
        found, names = self.differing("rust/closure_added_before_others", "src/lib.rs")
        self.assertEqual(
            [(old, now.partition("(")[0]) for old, now in found], [(None, "pub fn positive")]
        )
        self.assertEqual(
            [name.rpartition(".")[2] for name in names],
            ["", "positive", "totals", "twice", "first", "checked"],
        )


if __name__ == "__main__":
    unittest.main()
