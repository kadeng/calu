"""Run small checked-in programs and compare calls with independent static results.

The programs are the scenarios ``python/runtime_trace``,
``python/runtime_generated_registry``, ``python/runtime_module_lambda``,
``typescript/runtime_trace`` and
``rust/runtime_trace`` below ``lib/codalu/test-scenarios``. Each test creates a
fresh temporary directory, writes one program into it, starts a local
``codalu`` worker (from ``CODALU`` or ``target/release/codalu``), and executes
the Python (via ``exec()`` + ``sys.setprofile``), TypeScript (via ``node``), or
Rust (compiled with ``rustc`` and run) program. No other project code is
executed, and no runtime trace is ever sent to the worker. Importing this
module adds ``lib/codalu/python`` to ``sys.path``, reads ``CODALU`` and loads
the source of the three ``runtime_trace`` programs.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scenario import load_scenario

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from codalu import (
    Worker,
    missing_edges,
    observations,
)

BINARY = Path(os.getenv("CODALU", Path(__file__).resolve().parents[1] / "target/release/codalu"))

PYTHON = load_scenario("python/runtime_trace")["fixture.py"]

TYPESCRIPT = load_scenario("typescript/runtime_trace")["fixture.mts"]


RUST = load_scenario("rust/runtime_trace")["main.rs"]


class TraceRecall(unittest.TestCase):
    """Check that Codalu's static answers account for each observed call at its source line."""

    def setUp(self):
        """Start a read-only worker and create an empty directory for one program."""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.worker = self.enterContext(Worker(BINARY))

    def snapshot(self, name, body):
        """Write one program to this test's temporary directory and index it.

        Args:
            name: Relative filename selecting the language.
            body: Complete program source. Indexing alone doesn't run it.

        Returns:
            The view ID to attach to independent observations.

        Raises:
            AssertionError: Indexing the fixture left a coverage gap.
        """
        (self.root / name).write_text(body)
        result = self.worker.call("open", root=str(self.root))
        self.assertEqual(result["coverage_gaps"], [])
        return result["view"]

    def test_python_calls(self):
        """Trace the Python program in this thread, including a lambda and with."""
        view = self.snapshot("fixture.py", PYTHON)
        namespace = {}
        exec(compile(PYTHON, str(self.root / "fixture.py"), "exec"), namespace)
        with observations(self.root, view) as edges:
            namespace["issue"]()
        self.assertGreaterEqual(len(edges), 14)
        self.assertIn(
            ("fixture.run_role", "fixture.Local.send"), {(e["owner"], e["target"]) for e in edges}
        )
        self.assertEqual(list(missing_edges(self.worker, view, edges)), [])

    def test_generated_and_indexed_calls(self):
        """Execute and profile a generated dataclass hook and calls through a mutable registry."""
        body = load_scenario("python/runtime_generated_registry")["registry.py"]
        view = self.snapshot("registry.py", body)
        namespace = {"__name__": __name__}
        exec(compile(body, str(self.root / "registry.py"), "exec"), namespace)
        with observations(self.root, view) as edges:
            for key in ("one", "two"):
                namespace["make"](key)
            namespace["skip"]()
        self.assertEqual(
            {(edge["owner"], edge["target"]) for edge in edges},
            {
                ("registry.make", "registry.first"),
                ("registry.make", "registry.second"),
                ("registry.make", "registry.Item.__post_init__"),
                ("registry.skip", "registry.Manual.__init__"),
            },
        )
        self.assertEqual(list(missing_edges(self.worker, view, edges)), [])

    def test_calls_inside_module_level_lambdas(self):
        """A lambda of the top level calls for the module, at its own line, also a nested one."""
        body = load_scenario("python/runtime_module_lambda")["fixture.py"]
        view = self.snapshot("fixture.py", body)
        namespace = {}
        exec(compile(body, str(self.root / "fixture.py"), "exec"), namespace)
        with observations(self.root, view) as edges:
            namespace["use"]()
        self.assertEqual(
            [(e["owner"], e["target"], e["line"]) for e in edges],
            [("fixture", "fixture.one", 9), ("fixture", "fixture.two", 10)],
        )
        self.assertEqual(list(missing_edges(self.worker, view, edges)), [])

    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_node_calls(self):
        """Execute the TypeScript fixture in Node and check every call it prints."""
        node = shutil.which("node")
        if "--experimental-strip-types" not in subprocess.check_output(
            [node, "--help"], text=True, env={"PATH": os.defpath}, timeout=10
        ):
            self.skipTest("this Node.js version cannot strip TypeScript annotations")
        view = self.snapshot("fixture.mts", TYPESCRIPT)
        stdout = subprocess.check_output(
            [node, "--no-warnings", "--experimental-strip-types", "fixture.mts"],
            cwd=self.root,
            text=True,
            env={"PATH": os.defpath},
            timeout=10,
        )
        edges = []
        for row in stdout.splitlines():
            owner, target, line = json.loads(row)
            edges.append(
                dict(view=view, owner="fixture." + owner, target="fixture." + target, line=line)
            )
        self.assertGreaterEqual(len(edges), 14)
        self.assertEqual(list(missing_edges(self.worker, view, edges)), [])

    @unittest.skipUnless(shutil.which("rustc"), "rustc is unavailable")
    def test_rust_calls(self):
        """Compile and run the Rust fixture in its temp directory and compare all observed calls."""
        view = self.snapshot("main.rs", RUST)
        exe = self.root / "sample"
        subprocess.run(
            ["rustc", "--edition=2024", "main.rs", "-o", str(exe)],
            cwd=self.root,
            check=True,
            capture_output=True,
            timeout=30,
        )
        stdout = subprocess.check_output([exe], cwd=self.root, text=True, timeout=5)
        owners = {}
        current = ""
        for number, text in enumerate(RUST.splitlines(), start=1):
            if text.startswith("fn "):
                current = text.split()[1].split("(")[0].split("<")[0]
            if any(
                tok in text for tok in (".draw();", ".radius();", "Render::draw(", "Circle::new()")
            ):
                owners[number] = "crate." + current
        edges = []
        for line in stdout.splitlines():
            target, n = line.split()
            edges.append(
                dict(view=view, owner=owners[int(n)], target="crate." + target, line=int(n))
            )
        self.assertGreaterEqual(len(edges), 14)
        self.assertEqual(list(missing_edges(self.worker, view, edges)), [])
