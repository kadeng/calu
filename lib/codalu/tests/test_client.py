"""Exercise the optional client with a real standalone binary."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BINARY = Path(os.getenv("CODALU", ROOT / "target/release/codalu"))
sys.path.insert(0, str(ROOT / "python"))
import codalu  # ruff: ignore[module-import-not-at-top-of-file]
import codalu_tools  # ruff: ignore[module-import-not-at-top-of-file]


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
        """Compare independent test calls before feeding observations back."""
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
        reply = self.call("impact", view=view, targets=["app.save"], observations=edges)
        self.assertEqual(reply["counts"], {"reaches": 2})
        recorded = next(s for s in reply["sites"] if s["kind"] == "trace")
        self.assertEqual(recorded.get("column"), observed.get("column"))
        self.assertEqual(recorded["line"], recorded["end_line"])
        new = self.call("view", base=view, files={"app.py": source + "\n"})["view"]
        with self.assertRaises(ValueError):
            self.call("impact", view=new, targets=["app.save"], observations=edges)

    def test_trace_needs_actual_review_or_a_witness(self):
        """Trace a protocol call supplied by this test, outside the indexed project.

        The temporary module contains no evidence for the pair. A non-review
        row must fail the independent trace check. Repeat with an indexed use
        so the very same dispatch can be explained by a live obligation.
        """
        path = self.root / "app.py"
        source = (
            "from typing import Protocol\n"
            "class Drawable(Protocol):\n    def draw(self): ...\n"
            "class Circle:\n    def draw(self): pass\n"
            "def render(d: Drawable): d.draw()\n"
        )
        for suffix, expected in [("", None), ("render(Circle())\n", "covered")]:
            path.write_text(source + suffix)
            view = self.call("open", root=str(self.root))["view"]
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
        """A Hydra reference is useful for review but can't explain a Python call."""
        (self.root / "app.py").write_text("def save(): pass\ndef run(): save()\n")
        (self.root / "task.yaml").write_text("task:\n  _target_: app.save\n")
        view = self.call("open", root=str(self.root))["view"]
        edge = dict(view=view, owner="app.run", target="app.save", line=2)
        wrong = dict(edge, owner="app.save")
        self.assertEqual(list(codalu.missing_edges(self.worker, view, [edge, wrong])), [wrong])

    def test_trace_expression_owners(self):
        """Retain the actual call line in a generator and an escaped lambda."""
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
        """A live convention can explain len, but can't excuse a stale or unrelated edge."""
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
        """Never convert a stopped worker to an empty list of callers."""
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
            ),
            (
                "app.py",
                "def f(): pass\ndef apply(f): f()",
                "def f(): return 3\ndef apply(f): f()",
                "f",
            ),
            (
                "app.py",
                "from threading import Thread\nclass Task(Thread):\n    def run(self): pass",
                "from threading import Thread\nclass Task(Thread):\n    def run(self): pass"
                "\ndef dispatch(t:Task): t.start()",
                "Task.run",
            ),
            (
                "app.ts",
                "class Ball { draw() {} }",
                "class Ball { draw() {} }\nfunction use(b:Ball) { b.draw() }",
                "Ball.draw",
            ),
            ("app.ts", "function save() {}", "function save() { return 1 } save()", "save"),
        ]
        for index, (path, before, after, target) in enumerate(cases):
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

    def test_incomplete_edits(self):
        """Every prefix of these sample files must yield an outline or an explicit gap."""
        base = self.call("open", root=str(self.root))["view"]
        for path, text in {
            "x.py": "class Tree:\n    def draw(self): return self.枝.draw('🍃')",
            "x.ts": "class Tree { draw() { this.枝.draw('🍃'); } }",
            "x.tsx": "function Tree() { return <Branch label='🍃'/> }",
            "x.rs": 'fn draw(x: &Tree) { assert!(x.枝.draw("🍃")); }',
            "x.yaml": "tree:\n  _target_: garden.Tree\n  title: 🍃",
            "x.json": '{"tree":"garden.Tree", "title":"🍃"}',
            "x.xml": '<tree class="garden.Tree">🍃</tree>',
        }.items():
            for n in range(len(text) + 1):
                snapshot = self.call("view", base=base, files={path: text[:n]})
                view = snapshot["view"]
                outline = self.call("outline", view=view, path=path)
                self.assertTrue(outline["units"] or outline["coverage_gaps"])
                self.call("release", view=view)

    def test_package_scan_with_wildcard(self):
        """Scan attribute spellings even when the project can't resolve wildcard exports."""
        (self.root / "module.py").write_text("from vendor import *\nobj.save()")
        self.assertEqual(self.worker.scan_package(self.root, self.root / "cache"), ["save"])
        project = self.worker.call("open", root=str(self.root))
        self.assertTrue(any("wildcard" in g["cause"] for g in project["coverage_gaps"]))

    def test_package_cache(self):
        """Discard corrupt entries and rescan an equal-size rewrite."""
        cache = self.root / "cache"
        src = self.root / "pkg.py"
        src.write_text("def use(x): x.open()")
        stamp = src.stat().st_mtime_ns
        self.assertEqual(self.worker.scan_package(self.root, cache), ["open"])
        next(cache.glob("*.json")).write_text("bad")
        self.assertEqual(self.worker.scan_package(self.root, cache), ["open"])
        src.write_text("def use(x): x.read()")
        os.utime(src, ns=(stamp, stamp))
        self.assertEqual(self.worker.scan_package(self.root, cache), ["read"])

    def test_handles(self):
        """Release one reference at a time and recover from invalid requests."""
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

    def test_overlay_fix(self):
        """Suggest a return annotation only on an exact, parseable overlay."""
        source = "def show():\n    print('hello')\n"
        path = self.root / "app.py"
        path.write_text(source)
        view = self.call("open", root=str(self.root))["view"]
        suggest = codalu_tools.suggest_none_returns
        self.assertEqual(
            suggest(self.worker, view, "app.py", source), source.replace("():", "() -> None:")
        )
        self.assertIsNone(suggest(self.worker, view, "app.py", source + "\n"))
        self.assertEqual(path.read_text(), source)

    def test_pointwise_type(self):
        """Only apply an optional type to the precise view and receiver queried."""
        source = """class Shape:
    def draw(self): pass
def build(): return Shape()
def show():
    x = build()
    x.draw()
"""
        files = {"app.py": source}
        (self.root / "app.py").write_text(source)
        view = self.call("open", root=str(self.root))["view"]
        params = dict(view=view, targets=["Shape.draw"])
        site = self.call("impact", **params)["sites"][0]
        self.assertEqual(site["answer"], "unknown")
        probe = codalu_tools.probe_type
        self.assertIsNone(
            asyncio.run(probe(self.worker, view, files, site, executable="/nonexistent/codalu-ls"))
        )
        if server := os.getenv("CODALU_TYPE_SERVER"):
            self.assertEqual(
                asyncio.run(probe(self.worker, view, files, site, executable=server)), "Shape"
            )
            self.assertIsNone(
                asyncio.run(probe(self.worker, view, files, site, executable=server, seconds=0.05))
            )
        hint = dict(view=view, path="app.py", start=site["start"], receiver_type="Shape")
        reply = self.call("impact", **params, type_hints=[hint])
        self.assertEqual(reply["counts"], {"reaches": 1})
        hint["view"] = "expired"
        self.assertEqual(self.call("impact", **params, type_hints=[hint])["counts"], {"unknown": 1})


if __name__ == "__main__":
    unittest.main()
