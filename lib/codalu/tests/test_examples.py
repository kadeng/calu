"""Check the README's backup example without importing or running its code.

Each test spawns local ``codalu`` CLI or worker processes (using ``CODALU``
from the environment or ``target/release/codalu``). The scope example copies
the two source files to a temporary directory. No test creates a backup.
Importing this module adds ``lib/codalu/python`` to ``sys.path`` and reads
``CODALU``.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/backup"
BINARY = Path(os.getenv("CODALU", ROOT / "target/release/codalu")).resolve()
sys.path.insert(0, str(ROOT / "python"))
from codalu import Worker  # ruff: ignore[module-import-not-at-top-of-file]


class BackupExample(unittest.TestCase):
    """Keep the locations, caller and version changes in the guide reproducible."""

    def test_lookup_both_directions(self):
        """Read the two example files with both command lines in the README."""
        result = json.loads(subprocess.check_output([BINARY, "impact", EXAMPLE, "storage.save"]))
        self.assertEqual(result["coverage_gaps"], [])
        self.assertEqual(
            [(s["line"], s["kind"], s["owner"], s["answer"]) for s in result["sites"]],
            [(5, "import", "app", "reaches"), (18, "call", "app.backup", "reaches")],
        )
        reverse = json.loads(
            subprocess.check_output(
                [BINARY, "query", "callees", EXAMPLE, '{"target":"app.backup"}']
            )
        )
        (use,) = reverse["callees"]
        self.assertEqual(use["expression"], "persist")
        self.assertEqual([d["id"] for d in use["definitions"]], ["storage.save"])

    def test_deletion(self):
        """Hide the definition in memory and compare the alias and call in both views."""
        with Worker(BINARY) as worker:
            old = worker.call("open", root=str(EXAMPLE))["view"]
            new = worker.call("view", base=old, files={"storage.py": None})["view"]
            diff = worker.call("changes", old=old, new=new)
            self.assertIn("storage.save", diff["candidates"])
            result = worker.call("impact", old=old, new=new, targets=["storage.save"])
        self.assertEqual(result["coverage_gaps"], [])
        for view, expected in [(old, "reaches"), (new, "unknown")]:
            sites = [s for s in result["sites"] if s["view"] == view]
            self.assertEqual(
                [(s["owner"], s["answer"]) for s in sites],
                [("app", expected), ("app.backup", expected)],
            )

    def test_scope(self):
        """Resolve the source definition but report callers only in the test directory.

        Place identical uses under src and tests in a temporary checkout
        and start the CLI there with the README's scope arguments.
        """
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ["src/storage.py", "src/app.py", "tests/check.py"]:
                path = root / name
                path.parent.mkdir(exist_ok=True)
                source = "storage.py" if name.endswith("storage.py") else "app.py"
                path.write_bytes((EXAMPLE / source).read_bytes())
            options = dict(
                analysis=["src", "tests"],
                source_roots=["src"],
                judgement=["tests"],
                targets=["storage.save"],
            )
            result = json.loads(
                subprocess.check_output(
                    [BINARY, "query", "impact", ".", json.dumps(options)], cwd=root
                )
            )
        self.assertEqual(result["coverage_gaps"], [])
        self.assertEqual(result["counts"], {"reaches": 2})
        self.assertEqual({s["path"] for s in result["sites"]}, {"tests/check.py"})
