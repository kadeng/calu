"""Exercise the optional Python client against a real standalone ``codalu`` binary.

Each test creates a temporary checkout and spawns one or more local ``codalu``
workers (from ``CODALU`` or ``target/release/codalu``; ``test_handles`` also
runs ``codalu schema`` via ``subprocess``). The tracing tests execute small
synthetic Python snippets in-process via ``exec()`` while profiling the calling
thread with ``codalu.observations`` (``sys.setprofile``).

Importing this module adds ``lib/codalu/python`` to ``sys.path`` and reads
``CODALU``.
"""

import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BINARY = Path(os.getenv("CODALU", ROOT / "target/release/codalu"))
sys.path.insert(0, str(ROOT / "python"))
import codalu  # ruff: ignore[module-import-not-at-top-of-file]


class Comparisons(unittest.TestCase):
    """What ``compare_observations`` asks, with a worker that is played."""

    def test_every_request_has_the_callers_parameters(self):
        """The type checkers are named for a setter ``#2`` as for the getter before it."""
        checkers = {"python": {"kind": "ty", "program": "ty"}}
        site = {"owner": "m.f", "line": 3, "end_line": 3, "kind": "write", "view": "v"}
        site |= {"target": "m.A.x#2", "answer": "reaches", "review": True}

        def call(method, targets=(), type_oracles=None, **_):
            """Settle the setter's use only for a request that names the type checkers.

            Args:
                method: The worker's method; not looked at.
                targets: The queried units.
                type_oracles: The type checkers of the request.
                **_: Further parameters; not looked at.

            Returns:
                A reply of ``impact`` with one site or none.
            """
            settled = targets == ["m.A.x#2"] and type_oracles == checkers
            return {"obligations": [], "sites": [site] if settled else []}

        worker = types.SimpleNamespace(call=call)
        row = {"view": "v", "owner": "m.f", "target": "m.A.x", "line": 3}
        found = codalu.compare_observations(worker, "v", [row], type_oracles=checkers)
        self.assertEqual(list(found), [(row, "reaches")])


class ClientTests(unittest.TestCase):
    """Each test owns its worker and temporary checkout."""

    def setUp(self):
        """Create a checkout and arrange worker cleanup."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.worker = self.enterContext(codalu.Worker(BINARY))
        self.call = self.worker.call

    def test_trace(self):
        """Execute a synthetic module under ``observations`` and verify recall against ``impact``.

        Runs the temporary ``app.py`` via ``exec()``, checks that the recorded
        edge matches the static view, and verifies that a modified overlay view
        reports the stale observation as missing.
        """
        path = self.root / "app.py"
        source = "def save(): pass\ndef sync(): save()\n"
        path.write_text(source)
        view = self.call("open", root=str(self.root))["view"]
        namespace = {}
        exec(compile(source, str(path), "exec"), namespace)
        with codalu.observations(self.root, view) as edges:
            namespace["sync"]()
        (observed,) = edges
        self.assertEqual(
            {k: observed[k] for k in ("view", "owner", "target", "line")},
            dict(view=view, owner="app.sync", target="app.save", line=2),
        )
        self.assertEqual(list(codalu.missing_edges(self.worker, view, edges)), [])
        new = self.call("view", base=view, files={"app.py": source + "\n"})["view"]
        self.assertEqual(list(codalu.missing_edges(self.worker, new, edges)), edges)

    def test_trace_needs_actual_review_or_a_witness(self):
        """Execute and trace a protocol call supplied outside the indexed project.

        Runs synthetic ``app.py`` via ``exec()`` under ``observations``. Without
        an oracle verdict, a structural match explains the call as ``covered``
        via a ``potential`` obligation. Once excluded by the oracle, the call
        becomes ``ruled_out`` and fails the trace check; adding an explicit
        indexed use overrides the exclusion and restores coverage.
        """
        path = self.root / "app.py"
        source = (
            "from typing import Protocol\n"
            "class Drawable(Protocol):\n    def draw(self): ...\n"
            "class Circle:\n    def draw(self): pass\n"
            "def render(d: Drawable): d.draw()\n"
        )
        excluded = [{"provider": "app.Circle", "protocol": "app.Drawable"}]
        for suffix, extra, expected in [
            ("", {}, "covered"),
            ("", {"excluded_bindings": excluded}, None),
            ("render(Circle())\n", {"excluded_bindings": excluded}, "covered"),
        ]:
            path.write_text(source + suffix)
            view = self.call("open", root=str(self.root), **extra)["view"]
            namespace = {}
            exec(compile(source + suffix, str(path), "exec"), namespace)
            with codalu.observations(self.root, view) as edges:
                namespace["render"](namespace["Circle"]())
            (edge,) = edges
            self.assertEqual(edge["owner"], "app.render")
            self.assertEqual(
                list(codalu.compare_observations(self.worker, view, edges)), [(edge, expected)]
            )

    def test_trace_separates_calls_on_one_line(self):
        """Run a module with repeated calls after a multibyte character.

        The temporary program calls a project decorator and the same function
        twice. Check the byte columns where available. Simulate a bad exclusion
        at one position to exercise the comparator independently of dispatch.
        """
        path = self.root / "app.py"
        line = "é = save(), save()"
        source = "def wrap(f): return f\n@wrap\ndef save(): pass\n" + line + "\n"
        path.write_text(source)
        view = self.call("open", root=str(self.root))["view"]
        with codalu.observations(self.root, view) as edges:
            exec(compile(source, str(path), "exec"), {})
        self.assertEqual({e["target"] for e in edges}, {"app.wrap", "app.save"})
        self.assertEqual({e["owner"] for e in edges}, {"app"})
        self.assertEqual(list(codalu.missing_edges(self.worker, view, edges)), [])
        calls = [e for e in edges if e["target"] == "app.save"]
        sites = self.call("impact", view=view, targets=["app.save"])["sites"]
        offsets = [line.encode().index(b"save"), line.encode().rindex(b"save")]
        self.assertEqual([s["column"] for s in sites], offsets)
        if "column" in calls[0]:
            self.assertEqual([e["column"] for e in calls], offsets)
        bad = [dict(sites[0], answer="unknown"), dict(sites[1], answer="ruled_out", review=False)]
        self.assertEqual(
            codalu._trace_answer(dict(line=4, column=offsets[0]), bad, set()), "unknown"
        )
        self.assertIsNone(codalu._trace_answer(dict(line=4, column=offsets[1]), bad, set()))
        self.assertIsNone(codalu._trace_answer(dict(line=4), bad, set()))

    def test_trace_ignores_config_locations(self):
        """A Hydra YAML reference is useful for review but cannot explain a Python call.

        Passes synthetic observation dicts without executing fixture code.
        """
        (self.root / "app.py").write_text("def save(): pass\ndef run(): save()\n")
        (self.root / "task.yaml").write_text("task:\n  _target_: app.save\n")
        view = self.call("open", root=str(self.root))["view"]
        edge = dict(view=view, owner="app.run", target="app.save", line=2)
        wrong = dict(edge, owner="app.save")
        self.assertEqual(list(codalu.missing_edges(self.worker, view, [edge, wrong])), [wrong])

    def test_trace_expression_owners(self):
        """Execute a generator and escaped lambda under ``observations`` and keep call lines."""
        path = self.root / "app.py"
        source = (
            "def save(): return 1\n"
            "def total():\n"
            "    return sum(\n"
            "        save() for _ in range(3)\n"
            "    )\n"
            "def make():\n"
            "    return lambda: save()\n"
        )
        path.write_text(source)
        view = self.call("open", root=str(self.root))["view"]
        namespace = {}
        exec(compile(source, str(path), "exec"), namespace)
        callback = namespace["make"]()
        with codalu.observations(self.root, view) as edges:
            self.assertEqual(namespace["total"](), 3)
            self.assertEqual(callback(), 1)
        self.assertEqual(
            [(e["owner"], e["line"]) for e in edges], [("app.total", 4), ("app.make", 7)]
        )
        self.assertEqual(list(codalu.missing_edges(self.worker, view, edges)), [])

    def test_trace_convention(self):
        """Execute ``len()`` under ``observations`` and check convention matching boundaries.

        Verifies that a live ``__len__`` convention witness explains the call
        without per-site entries, while stale views, unknown/unused targets,
        and nonexistent callers still report as missing edges.
        """
        path = self.root / "app.py"
        source = (
            "class Buffer:\n"
            "    def __len__(self): return 0\n"
            "def size(buf): return len(buf)\n"
            "def unused(): pass\n"
        )
        path.write_text(source)
        view = self.call("open", root=str(self.root))["view"]
        namespace = {}
        exec(compile(source, str(path), "exec"), namespace)
        with codalu.observations(self.root, view) as edges:
            namespace["size"](namespace["Buffer"]())
        (edge,) = edges
        self.assertEqual(edge["target"], "app.Buffer.__len__")
        self.assertEqual(
            list(codalu.compare_observations(self.worker, view, edges)), [(edge, "convention")]
        )
        wrong = [
            dict(edge, view="stale"),
            dict(edge, target="app.unknown"),
            dict(edge, target="app.unused"),
            dict(edge, owner="app.nonexistent"),
        ]
        self.assertCountEqual(list(codalu.missing_edges(self.worker, view, wrong)), wrong)

    def test_lost_worker(self):
        """Kill the child process and ensure ``call_or_gap`` never reports zero sites."""
        self.worker.child.kill()
        self.worker.child.wait()
        result = self.worker.call_or_gap("impact", view="lost", targets=["app.save"])
        self.assertNotIn("sites", result)
        self.assertEqual(result["coverage_gaps"][0]["scope"], "worker")

    def test_four_modes(self):
        """Compare full results from overlays, refresh, cold open and a new process."""
        cases = [
            (
                "app.py",
                "def task(): pass\ndef run(): task()",
                "def task(): return 3\ndef run(): task()",
                "task",
                "app.run",
            ),
            (
                "app.py",
                "def f(): pass\ndef apply(f): f()",
                "def f(): return 3\ndef apply(f): f()",
                "f",
                "app.apply",
            ),
            (
                "app.py",
                "from threading import Thread\nclass Task(Thread):\n    def run(self): pass",
                "from threading import Thread\nclass Task(Thread):\n    def run(self): pass"
                "\ndef dispatch(t:Task): t.start()",
                "Task.run",
                "app.dispatch",
            ),
            (
                "app.ts",
                "class Ball { draw() {} }",
                "class Ball { draw() {} }\nfunction use(b:Ball) { b.draw() }",
                "Ball.draw",
                "app.use",
            ),
            ("app.ts", "function save() {}", "function save() { return 1 } save()", "save", None),
        ]
        for index, (path, before, after, target, owner) in enumerate(cases):
            with self.subTest(index=index):
                root = self.root / str(index)
                root.mkdir()
                (root / path).write_text(before)
                base = self.call("open", root=str(root))["view"]
                overlay = self.call("view", base=base, files={path: after})["view"]
                expected = self.call("impact", view=overlay, targets=[target])
                self.assertTrue(expected["sites"])
                if target == "f":
                    self.assertEqual(expected["counts"], {"unknown": 1})
                expected.pop("query_us")
                expected_changes = self.call("changes", old=base, new=overlay)
                expected_changes.pop("query_us")
                expected_callees = (
                    self.call("callees", view=overlay, target=owner) if owner else None
                )
                if expected_callees is not None:
                    expected_callees.pop("query_us")
                (root / path).write_text(after)
                with codalu.Worker(BINARY) as restarted:
                    for client, view in [
                        (self.worker, self.call("view", base=base)["view"]),
                        (self.worker, self.call("open", root=str(root))["view"]),
                        (restarted, restarted.call("open", root=str(root))["view"]),
                    ]:
                        actual = client.call("impact", view=view, targets=[target])
                        actual.pop("query_us")
                        self.assertEqual(actual, expected)
                        if owner:
                            callees = client.call("callees", view=view, target=owner)
                            callees.pop("query_us")
                            self.assertEqual(callees, expected_callees)
                        base_view = base if client is self.worker else None
                        if base_view is not None:
                            changes = client.call("changes", old=base_view, new=view)
                            changes.pop("query_us")
                            self.assertEqual(changes, expected_changes)

    def test_incomplete_edits(self):
        """Every prefix of a file can be outlined, and the full file outlines without a gap.

        At least one incomplete prefix per file has to emit a coverage gap.
        """
        base = self.call("open", root=str(self.root))["view"]
        samples = {
            "x.py": (
                "class Tree:\n    def draw(self): return self.枝.draw('🍃')",
                {"", "Tree", "Tree.draw"},
            ),
            "x.ts": (
                "class Tree { draw() { this.枝.draw('🍃'); } }",
                {"", "Tree", "Tree.draw"},
            ),
            "x.tsx": ("function Tree() { return <Branch label='🍃'/> }", {"", "Tree"}),
            "x.rs": ('fn draw(x: &Tree) { assert!(x.枝.draw("🍃")); }', {"", "draw"}),
            "x.yaml": ("tree:\n  _target_: garden.Tree\n  title: 🍃", {""}),
            "x.json": ('{"tree":"garden.Tree", "title":"🍃"}', {""}),
            "x.xml": ('<tree class="garden.Tree">🍃</tree>', {""}),
        }
        for path, (text, final_units) in samples.items():
            saw_gap = False
            for n in range(len(text) + 1):
                snapshot = self.call("view", base=base, files={path: text[:n]})
                view = snapshot["view"]
                outline = self.call("outline", view=view, path=path)
                names = {u["name"] for u in outline["units"]}
                self.assertIn("", names)
                if outline["coverage_gaps"]:
                    saw_gap = True
                if n == len(text):
                    self.assertEqual(outline["coverage_gaps"], [], (path, outline))
                    self.assertEqual(names, final_units, (path, outline))
                self.call("release", view=view)
            self.assertTrue(saw_gap, f"expected at least one incomplete-prefix gap for {path}")

    def test_wildcard_gap(self):
        """Report a coverage gap when a module uses an unresolvable wildcard import."""
        (self.root / "module.py").write_text("from vendor import *\nobj.save()")
        project = self.worker.call("open", root=str(self.root))
        self.assertTrue(any("wildcard" in g["cause"] for g in project["coverage_gaps"]))

    def test_handles(self):
        """Check ``codalu schema``, handle reference counting, and path-traversal rejection.

        Runs ``codalu schema`` as a subprocess, acquires and releases the same
        view ID twice, and verifies that a rejected ``../outer.py`` overlay
        leaves the existing view usable until its final release.
        """
        schema = json.loads(subprocess.check_output([BINARY, "schema"]))
        self.assertEqual(schema["title"], "Request")
        view = self.call("open", root=str(self.root))["view"]
        self.assertEqual(self.call("view", base=view)["view"], view)
        self.call("release", view=view)
        with self.assertRaises(ValueError):
            self.call("view", base=view, files={"../outer.py": "pass"})
        self.assertEqual(self.call("stats", view=view)["files"], 0)
        self.call("release", view=view)
        with self.assertRaises(ValueError):
            self.call("stats", view=view)

    def test_field_origin(self):
        """Follow initializer parameters across methods, retaining judgement scope."""
        (self.root / "model.py").write_text("class Shape:\n    def draw(self): pass")
        (self.root / "app.py").write_text("""from model import Shape
class Painter:
    def __init__(self, shape: Shape):
        self.item = shape
    def run(self):
        self.item.draw()
""")
        view = self.call("open", root=str(self.root), judgement=["app.py"])["view"]
        answer = self.call("impact", view=view, targets=["Shape.draw"])
        self.assertEqual(answer["counts"], {"reaches": 1})
        self.assertEqual(answer["sites"][0]["owner"], "app.Painter.run")

    def test_trace_keeps_equal_functions_of_two_files_apart(self):
        """Trace functions and modules whose code is the same in two files.

        Python compares code objects without their file name. Each call still has to be
        recorded with the function and the caller of its own file.
        """
        texts = {
            "a.py": "def save(): pass\ndef sync(f): f()\n",
            "b.py": "def save(): pass\ndef sync(f): f()\n",
            "u.py": "def run(f): f()\ndef other(f): return f()\n",
            "m.py": "import a\na.save()\n",
            "n.py": "import a\na.save()\n",
        }
        spaces, codes = {}, {}
        for name, text in texts.items():
            path = self.root / name
            path.write_text(text)
            codes[name] = compile(text, str(path), "exec")
            spaces[name] = {}
        for name in ("a.py", "b.py", "u.py"):
            exec(codes[name], spaces[name])
        save_a, save_b = spaces["a.py"]["save"], spaces["b.py"]["save"]
        self.assertEqual(save_a.__code__, save_b.__code__)

        with codalu.observations(self.root, "v") as edges:
            spaces["u.py"]["run"](save_a)
            spaces["u.py"]["run"](save_b)
            spaces["u.py"]["other"](save_b)
            spaces["a.py"]["sync"](save_a)
            spaces["b.py"]["sync"](save_a)
        self.assertEqual(
            [(e["owner"], e["target"], e["line"]) for e in edges],
            [
                ("u.run", "a.save", 1),
                ("u.run", "b.save", 1),
                ("u.other", "b.save", 2),
                ("a.sync", "a.save", 2),
                ("b.sync", "a.save", 2),
            ],
        )

        # Module code that is equal in two files also has two owners.
        module = types.ModuleType("a")
        module.save = save_a
        self.enterContext(unittest.mock.patch.dict(sys.modules, a=module))
        self.assertEqual(codes["m.py"], codes["n.py"])
        with codalu.observations(self.root, "v") as edges:
            exec(codes["m.py"], {})
            exec(codes["n.py"], {})
        self.assertEqual(
            [(e["owner"], e["target"], e["line"]) for e in edges],
            [("m", "a.save", 2), ("n", "a.save", 2)],
        )


if __name__ == "__main__":
    unittest.main()
