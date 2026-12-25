"""Helpers for the tests of Kotlin, Java and C# projects.

A unit is named after its package, its file and its place in the file: ``save`` in
``Store.kt`` of the package ``shop`` is ``shop.StoreKt.save``, and in ``Store.java`` it is
``shop.StoreJava.Store.save``. C# files are named like those of Java, with ``Cs``. Importing
this module adds nothing to what ``scenario`` does.
"""

import re

from scenario import Scenario

_FILE = re.compile(r"^.*?(?:Kt|Java|Cs)\.")
"""Package and file of a unit's name."""


class JvmScenario(Scenario):
    """Helpers that write the uses of a unit in a short form."""

    def uses(self, review, target, answer, **conditions):
        """List the owners of a target's uses with one answer.

        Args:
            review: The review returned by ``compare``.
            target: Fully qualified unit name.
            answer: The wanted answer.
            conditions: Further fields of a site that must match, such as ``kind``.

        Returns:
            Sorted owner names without package and file. An owner with several uses comes
            once for each.
        """
        sites = review.sites(target, answer=answer, **conditions)
        return sorted(_FILE.sub("", s["owner"]) for s in sites)

    def assert_uses(self, review, target, **expected):
        """Check every use of a target, in both versions.

        Args:
            review: The review returned by ``compare``.
            target: Fully qualified unit name.
            expected: Per answer the owners as ``uses`` lists them, separated by spaces.
                An answer that is not given must have no use.
        """
        for old in (False, True):
            for answer in ("reaches", "covered", "unknown", "ruled_out"):
                owners = expected.get(answer, "").split()
                with self.subTest(target=target, answer=answer, old=old):
                    self.assertEqual(self.uses(review, target, answer, old=old), sorted(owners))
