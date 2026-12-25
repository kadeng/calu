"""What the tests of the type oracles for TypeScript and Rust share.

Each scenario marks every use by a text in quotes on its line, and a test compares the
answers for one unit by these texts. The programs are downloaded by
``scripts/get-type-checkers.sh``; the tests look for them in ``~/.cache/calu-type-checkers``,
or where ``CALU_TYPE_CHECKERS`` points.
"""

import os
import re
import tempfile
import time
import unittest
from pathlib import Path

from scenario import BINARY, Worker, copy_scenario

PROGRAMS = Path(
    os.getenv("CALU_TYPE_CHECKERS") or Path.home() / ".cache/calu-type-checkers"
).expanduser()
READING = "still reading the project"


class OracleTest(unittest.TestCase):
    """Ask for the uses of one unit, with and without a type checker."""

    scenario = ""
    language = ""
    scope = ()
    suffixes = ()

    def setUp(self):
        """Copy the scenario into a fresh checkout and start a worker for this test."""
        self.begin(self)

    @classmethod
    def begin(cls, holder):
        """Copy the scenario into a fresh checkout and start a worker.

        The worker is stopped and the checkout removed after the test, or after all tests of
        the class.

        Args:
            holder: The test, or the class for one checkout and worker for all its tests. Gets
                the attributes ``root`` and ``worker``.
        """
        shared = holder is cls
        temporary = tempfile.TemporaryDirectory()
        (cls.addClassCleanup if shared else holder.addCleanup)(temporary.cleanup)
        holder.root = copy_scenario(cls.scenario, Path(temporary.name)).resolve()
        enter = cls.enterClassContext if shared else holder.enterContext
        holder.worker = enter(Worker(BINARY))

    def open(self, root=None, setup=None):
        """Open a checkout with the scenario's scope.

        Args:
            root: The checkout; the scenario's copy by default.
            setup: The type checker to announce, if any.

        Returns:
            The ID of the view.
        """
        announced = {"type_oracles": {self.language: setup}} if setup else {}
        root = str(root or self.root)
        return self.worker.call("open", root=root, analysis=list(self.scope), **announced)["view"]

    def answers(self, target, view, setup=None, root=None):
        """Ask for the uses of a unit, and wait until the type checker has read the project.

        Args:
            target: The unit's ID.
            view: The view.
            setup: The type checker's setup; none is asked by default.
            root: The checkout of the view; the scenario's copy by default.

        Returns:
            Per use its answer, by the last text in quotes on its line. Imports and declarations are
            left out.
        """
        asked = {"type_oracles": {self.language: setup}} if setup else {}
        until = time.monotonic() + 60
        while True:
            reply = self.worker.call("impact", view=view, targets=[target], **asked)
            problems = [one["problem"] for one in reply.get("type_oracle", ())]
            if not any(READING in one for one in problems) or time.monotonic() > until:
                break
            time.sleep(0.1)
        self.assertEqual([one for one in problems if one], [])
        found = {}
        for site in reply["sites"]:
            left_out = site["kind"] in ("import", "declaration")
            if left_out or not site["path"].endswith(self.suffixes):
                continue
            # A site may start lines above the name it is about.
            text = ((root or self.root) / site["path"]).read_bytes()
            for line in text[site["start"] :].decode().split("\n"):
                if quoted := re.findall(r'"([^"]+)"', line):
                    found.setdefault(quoted[-1], set()).add(site["answer"])
                    break
        return {text: "/".join(sorted(answers)) for text, answers in found.items()}
