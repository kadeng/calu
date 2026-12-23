"""Test the raw JSON-RPC interface with local workers and temporary files.

Each test spawns local ``codalu serve`` processes (using ``CODALU`` from the
environment or ``target/release/codalu``) against a temporary checkout. The
programs in strings are inputs to the index and are never imported or executed.
Failures can display fixture names, sites or worker errors.
"""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

BINARY = Path(os.getenv("CODALU", Path(__file__).resolve().parents[1] / "target/release/codalu"))

SHAPES = """from typing import Protocol, Any
class Drawable(Protocol):
    def draw(self): ...
class Shape:
    def draw(self):
        '''Draw on the canvas.'''
class Circle(Shape):
    def draw(self):
        '''Draw a circle.'''
class Child(Circle): pass
class Square(Shape):
    def draw(self): ...
def paint(x: Shape): x.draw()
def exact(x: Circle): x.draw()
def unrelated(x: Square | None): x.draw()
def uncertain(x: Any): x.draw()
def narrow(x: Shape):
    if isinstance(x, Circle): x.draw()
def display(x: Drawable): x.draw()
def register(): display(Circle())
"""


class Worker(unittest.TestCase):
    """Start a fresh worker per test. Only the fixtures below are written to disk."""

    def setUp(self):
        """Create an isolated checkout and worker."""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.start()

    def start(self):
        """Start another worker without reusing earlier views."""
        self.proc = subprocess.Popen(
            [BINARY, "serve"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        self.addCleanup(self.stop, self.proc)

    def stop(self, proc):
        """Close the command pipe and reap the given worker before closing its output.

        Args:
            proc: Child process created by start.

        Raises:
            subprocess.TimeoutExpired: The worker didn't exit within five seconds.
        """
        proc.stdin.close()
        proc.wait(timeout=5)
        proc.stdout.close()

    def ask(self, method, **params):
        """Exchange one JSON-RPC message with the current test worker.

        Args:
            method: Method name.
            params: Parameters sent as the request object.

        Returns:
            Successful result payload.

        Raises:
            AssertionError: The worker returned an error response.
        """
        self.proc.stdin.write(
            json.dumps(dict(id=1, jsonrpc="2.0", method=method, params=params)) + "\n"
        )
        self.proc.stdin.flush()
        reply = json.loads(self.proc.stdout.readline())
        self.assertNotIn("error", reply)
        return reply["result"]

    def checkout(self, **files):
        """Index fixture files on disk with the current test worker.

        Write sources under the temporary root, keeping earlier files unless replaced.

        Args:
            files: Relative paths and complete text to create or replace.

        Returns:
            ID of the acquired disk snapshot.
        """
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        return self.ask("open", root=str(self.root))["view"]

    def impact(self, view, target, **options):
        """Inspect the worker's classification of one target.

        Args:
            view: Current test snapshot ID.
            target: Qualified ID or unambiguous suffix.
            options: Optional impact parameters, including an older view.

        Returns:
            Site rows for the requested snapshots, including exclusions.
        """
        return self.ask("impact", view=view, targets=[target], **options)["sites"]

    def test_dispatch(self):
        """Distinguish all four answers, including guarded receivers."""
        v = self.checkout(**{"shapes.py": SHAPES})
        sites = self.impact(v, "Circle.draw")
        answers = {s["owner"]: s["answer"] for s in sites if s["expression"] == "x.draw"}
        self.assertEqual(
            answers,
            {
                "shapes.paint": "covered",
                "shapes.exact": "reaches",
                "shapes.unrelated": "ruled_out",
                "shapes.uncertain": "unknown",
                "shapes.narrow": "reaches",
                "shapes.display": "covered",
            },
        )
        self.assertEqual(len(self.ask("bindings", view=v, target="Circle.draw")["obligations"]), 2)

    def test_two_views(self):
        """Compare a re-export swap across overlays, refresh and restart."""
        files = {
            "local.py": "def save(): pass",
            "remote.py": "def save(): pass",
            "facade.py": "from local import save",
            "app.py": "from facade import save as store\ndef backup(): store()",
        }
        a = self.checkout(**files)
        b = self.ask("view", base=a, files={"facade.py": "from remote import save"})["view"]
        c = self.ask("view", base=b, files={"app.py": files["app.py"] + "\n"})["view"]
        diff = self.ask("changes", old=a, new=c)
        self.assertIn("remote.save", diff["candidates"])
        sites = self.ask("impact", old=a, new=c, targets=["local.save", "remote.save"])["sites"]
        self.assertEqual(
            {
                (s["view"], s["target"])
                for s in sites
                if s["owner"] == "app.backup" and s["answer"] == "reaches"
            },
            {(a, "local.save"), (c, "remote.save")},
        )
        self.assertEqual((self.root / "facade.py").read_text(), files["facade.py"])
        baseline = self.impact(c, "remote.save")
        self.checkout(**{"facade.py": "from remote import save", "app.py": files["app.py"] + "\n"})
        self.assertEqual(self.ask("view", base=a)["view"], c)
        self.start()
        self.assertEqual(self.impact(self.checkout(), "remote.save"), baseline)

    def test_protocol_witnesses(self):
        """Keep hand-over witnesses until the last direct use leaves a potential match."""
        text = """from typing import Protocol
class Closeable(Protocol):
    def close(self): pass
class Base:
    def close(self): pass
class Sub(Base):
    def close(self): pass
def finish(x:Closeable): x.close()
def work(p:Base): finish(p); finish(p)
"""
        v = self.checkout(**{"pool.py": text})
        for count, expected_check in [(2, "compatibility"), (1, "compatibility"), (0, "potential")]:
            obs = self.ask("bindings", view=v, target="Sub.close")["obligations"]
            matches = [o for o in obs if o["declaration"] == "pool.Closeable.close"]
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0]["check"], expected_check)
            hand_overs = [w for w in matches[0]["witnesses"] if w["kind"] == "hand_over"]
            self.assertEqual(len(hand_overs), count)
            text = text.replace("finish(p)", "pass", 1)
            v = self.ask("view", base=v, files={"pool.py": text})["view"]

    def test_selector(self):
        """A callable class is an Operation: report selectors, not anonymous calls."""
        text = """from typing import Callable
class RemoteLoggingComparator:
    def __call__(self, x): return len(x)
def sort(cmp:Callable): cmp("abc")
def report(): sort(RemoteLoggingComparator())
"""
        v = self.checkout(**{"app.py": text})
        sites = self.impact(v, "RemoteLoggingComparator.__call__")
        self.assertTrue(any(s["kind"] == "select" and s["owner"] == "app.report" for s in sites))
        self.assertFalse(any(s["owner"] == "app.sort" for s in sites))

    def test_typescript(self):
        """Bind a structural interface and fall back on incomplete source."""
        text = """interface Drawable { draw(): void }
class Ball { draw() {} }
function paint(x: Drawable) { x.draw() }
function run() { paint(new Ball()) }
"""
        v = self.checkout(**{"shapes.ts": text})
        self.assertIn("covered", [s["answer"] for s in self.impact(v, "Ball.draw")])
        broken = self.ask("view", base=v, files={"broken.ts": "new Ball().draw("})
        self.assertTrue(broken["coverage_gaps"])
        self.assertTrue(
            any(
                s["path"] == "broken.ts" and s["answer"] == "unknown"
                for s in self.impact(broken["view"], "Ball.draw")
            )
        )

    def test_hydra_and_getter(self):
        """Match YAML constructors and discriminate reads from writes."""
        v = self.checkout(
            **{
                "main.py": """class Cart:
    def __init__(self): pass
    @property
    def amount(self): return 0
    @amount.setter
    def amount(self, n): pass
def show(c:Cart): return c.amount
def set_value(c:Cart): c.amount = 0
""",
                "settings.yaml": "cart:\n  _target_: main.Cart\n  size: 2",
            }
        )
        sites = self.impact(v, "Cart.__init__")
        self.assertTrue(any(s["path"] == "settings.yaml" for s in sites))
        self.assertEqual([s["owner"] for s in self.impact(v, "main.Cart.amount")], ["main.show"])
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in self.impact(v, "main.Cart.amount#2")],
            [("main.set_value", "reaches")],
        )

    def test_defaults(self):
        """Attribute default argument evaluation to import time."""
        v = self.checkout(**{"main.py": "def choose(): pass\ndef run(x=choose()): pass"})
        self.assertEqual(self.impact(v, "choose")[0]["owner"], "main")
        self.assertEqual(self.impact(v, "choose")[0]["on_definition"], "main.run")

    def test_dynamic_slots(self):
        """Both app:save and app.save name the function. Bare prose still doesn't."""
        source = """def save(): pass
def test(module, monkeypatch):
    monkeypatch.setattr(module, "save", lambda: None)
    getattr(module, "save")
    print("save")
    print("app:save")
    print("app.save")
"""
        view = self.checkout(**{"app.py": source})
        sites = self.impact(view, "app.save")
        self.assertEqual(
            [(s["line"], s["answer"]) for s in sites],
            [(3, "unknown"), (4, "unknown"), (6, "reaches"), (7, "reaches")],
        )

    def test_claim(self):
        """Keep the location of the cast that justified an exclusion."""
        source = (
            SHAPES + "\nfrom typing import cast\ndef guessed(x):\n"
            "    shape=cast(Square,x)\n    shape.draw()\n"
        )
        view = self.checkout(**{"app.py": source})
        site = next(s for s in self.impact(view, "Circle.draw") if s["owner"] == "app.guessed")
        self.assertEqual(site["answer"], "ruled_out")
        self.assertEqual(site["claim"]["start"], source.index("Square,x"))

    def test_diamond(self):
        """Follow Python's C3 order through a diamond, then swap one base."""
        source = """class Root:
    def draw(self): pass
class Left(Root): pass
class Right(Root):
    def draw(self): pass
class Leaf(Left,Right): pass
def render(x:Leaf): x.draw()
"""
        old = self.checkout(**{"app.py": source})
        self.assertIn(
            "reaches",
            [
                s["answer"]
                for s in self.impact(old, "Right.draw")
                if s.get("expression") == "x.draw"
            ],
        )
        new = self.ask(
            "view", base=old, files={"app.py": source.replace("(Left,Right)", "(Left)")}
        )["view"]
        diff = self.ask("changes", old=old, new=new)
        self.assertIn(
            {"name": "app.Leaf.draw", "old": "app.Right.draw", "new": "app.Root.draw"},
            diff["bindings"],
        )

    def test_obligation_lifetime(self):
        """Changing a slot creates an obligation that outlives its first witness."""
        text = SHAPES.replace("x: Drawable", "x: Any").replace(
            "display(Circle())", "display(Circle()); display(Circle())"
        )
        a = self.checkout(**{"app.py": text})
        text = text.replace("display(x: Any)", "display(x: Drawable)")
        b = self.ask("view", base=a, files={"app.py": text})["view"]
        delta = self.ask("changes", old=a, new=b)
        self.assertEqual(
            [o["declaration"] for o in delta["added_obligations"]], ["app.Drawable.draw"]
        )
        c = self.ask("view", base=b, files={"app.py": SHAPES})["view"]
        delta = self.ask("changes", old=b, new=c)
        self.assertEqual(delta["removed_obligations"], [])
        self.assertEqual(delta["added_obligations"], [])

    def test_declarations(self):
        """A missing dependency leaves a gap until the stub supplies its base."""
        deps = self.root / "vendor"
        deps.mkdir()
        (self.root / "app.py").write_text(
            "from dep import Base\nclass Model(Base):\n    def export(self): pass\n"
            "def save(x:Base): x.export()"
        )
        old = self.ask("open", root=str(self.root), analysis=["app.py"], search_roots=[str(deps)])
        self.assertTrue(old["coverage_gaps"])
        self.assertEqual(self.impact(old["view"], "Model.export")[0]["answer"], "unknown")
        (deps / "dep.pyi").write_text("class Base: ...")
        new = self.ask("view", base=old["view"])
        self.assertFalse(new["coverage_gaps"])
        self.assertEqual(self.impact(new["view"], "Model.export")[0]["answer"], "reaches")

    def test_body_edit(self):
        """A method edit leaves its enclosing class and module out of the diff."""
        old = self.checkout(**{"app.py": SHAPES})
        updated = SHAPES.replace("Draw a circle.", "Draw a square.")
        new = self.ask("view", base=old, files={"app.py": updated})["view"]
        changes = self.ask("changes", old=old, new=new)
        self.assertEqual(changes["candidates"], ["app.Circle.draw"])
        self.assertEqual(changes["units"][0]["new"]["enclosing_class"]["name"], "Circle")
        self.assertEqual(
            self.impact(new, "Circle.draw"),
            self.impact(self.checkout(**{"app.py": updated}), "Circle.draw"),
        )

    def test_same_timestamp_and_removal(self):
        """Recheck equal-length, same-timestamp disk edits and a removed definition."""
        source = "def upload_key(): pass\ndef sync(): upload_key()\n"
        a = self.checkout(**{"app.py": source})
        path = self.root / "app.py"
        stamp = path.stat().st_mtime_ns
        path.write_text(source.replace("pass", "True"))
        os.utime(path, ns=(stamp, stamp))
        b = self.ask("view", base=a)["view"]
        self.assertNotEqual(a, b)
        self.assertEqual(self.impact(b, "upload_key")[0]["owner"], "app.sync")
        c = self.ask("view", base=b, files={"app.py": None})["view"]
        sites = self.ask("impact", old=a, new=c, targets=["app.upload_key"])["sites"]
        self.assertEqual([s["view"] for s in sites], [a])

    def test_incremental_body_refresh_matches_cold(self):
        """Body edits shifting transfer indices or adding locals reuse index tables cleanly."""
        pkg = {
            "pkg/__init__.py": "from nonexistent_dep import helper\n",
            "app.py": """from typing import Protocol
class Sink(Protocol):
    def send(self): ...
class Writer:
    def send(self): pass
def emit(s: Sink): s.send()
def run():
    w = Writer()
    emit(w)
""",
        }
        for name, text in pkg.items():
            full = self.root / name
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(text)
        opened = self.ask("open", root=str(self.root))
        self.assertTrue(opened["coverage_gaps"])
        edited = pkg["app.py"].replace(
            "    w = Writer()\n", "    tmp = len([])\n    w = Writer()\n"
        )
        refreshed = self.ask("view", base=opened["view"], files={"app.py": edited})
        self.assertNotIn("tables", refreshed["timings_us"])
        (self.root / "app.py").write_text(edited)
        cold = self.ask("open", root=str(self.root))
        self.assertEqual(refreshed["view"], cold["view"])
        self.assertEqual(refreshed["coverage_gaps"], cold["coverage_gaps"])
        self.assertEqual(
            self.ask("bindings", view=refreshed["view"])["obligations"],
            self.ask("bindings", view=cold["view"])["obligations"],
        )
        self.assertEqual(
            self.impact(refreshed["view"], "Writer.send"),
            self.impact(cold["view"], "Writer.send"),
        )

    def test_refresh_parity_exports_local_shadow_and_metaclass(self):
        """Refresh matches cold open for export gaps, local shadows, and metaclass signatures."""
        files = {
            "a.py": "def save(): pass\n",
            "mod_a.py": "from missing_dep import foo\n",
            "proto.py": (
                "from typing import Generic, Protocol, TypeVar\n"
                "T = TypeVar('T')\n"
                "class Sink(Protocol):\n"
                "    def send(self): ...\n"
                "class Writer:\n"
                "    def send(self): pass\n"
                "class Meta(type): pass\n"
                "class Box(Generic[T]):\n"
                "    def __init__(self, s: Sink): pass\n"
            ),
            "app.py": (
                "import mod_a\n"
                "def make(): return None\n"
                "def f():\n"
                "    from a import save\n"
                "    save()\n"
                "def emit():\n"
                "    pass\n"
            ),
            "caller.py": "from proto import Box, Writer\ndef go(): Box[int](Writer())\n",
        }
        for name, text in files.items():
            full = self.root / name
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(text)
        base = self.ask("open", root=str(self.root))
        self.assertEqual(base["coverage_gaps"], [])

        # Edit 1: body adds mod_a.foo() (calls_export gap) and shadows local import save = make().
        app_v1 = (
            "import mod_a\n"
            "def make(): return None\n"
            "def f():\n"
            "    from a import save\n"
            "    save = make()\n"
            "    save()\n"
            "def emit():\n"
            "    mod_a.foo()\n"
        )
        # Edit 2: also change Box class signature to add metaclass=Meta.
        proto_v1 = files["proto.py"].replace(
            "class Box(Generic[T]):", "class Box(Generic[T], metaclass=Meta):"
        )
        refreshed = self.ask(
            "view",
            base=base["view"],
            files={"app.py": app_v1, "proto.py": proto_v1},
        )
        (self.root / "app.py").write_text(app_v1)
        (self.root / "proto.py").write_text(proto_v1)
        cold = self.ask("open", root=str(self.root))

        self.assertEqual(refreshed["view"], cold["view"])
        self.assertEqual(refreshed["coverage_gaps"], cold["coverage_gaps"])
        self.assertTrue(
            any(
                g.get("cause") == "missing re-export provider" and g.get("name") == "mod_a.foo"
                for g in cold["coverage_gaps"]
            ),
            cold["coverage_gaps"],
        )
        for target in ("a.save", "proto.Writer.send"):
            self.assertEqual(
                self.impact(refreshed["view"], target),
                self.impact(cold["view"], target),
            )
        ref_callees = self.ask("callees", view=refreshed["view"], target="app.f")
        cold_callees = self.ask("callees", view=cold["view"], target="app.f")
        ref_callees.pop("query_us")
        cold_callees.pop("query_us")
        self.assertEqual(ref_callees, cold_callees)
        ref_changes = self.ask("changes", old=base["view"], new=refreshed["view"])
        cold_changes = self.ask("changes", old=base["view"], new=cold["view"])
        ref_changes.pop("query_us")
        cold_changes.pop("query_us")
        self.assertEqual(ref_changes, cold_changes)
        ref_bindings = self.ask("bindings", view=refreshed["view"])
        cold_bindings = self.ask("bindings", view=cold["view"])
        ref_bindings.pop("query_us")
        cold_bindings.pop("query_us")
        self.assertEqual(ref_bindings, cold_bindings)

        # Body edit removing mod_a.foo() must also clear the coverage gap incrementally.
        refreshed_v2 = self.ask(
            "view",
            base=refreshed["view"],
            files={"app.py": app_v1.replace("    mod_a.foo()\n", "    pass\n")},
        )
        (self.root / "app.py").write_text(app_v1.replace("    mod_a.foo()\n", "    pass\n"))
        cold_v2 = self.ask("open", root=str(self.root))
        self.assertEqual(refreshed_v2["view"], cold_v2["view"])
        self.assertEqual(cold_v2["coverage_gaps"], [])
        self.assertEqual(refreshed_v2["coverage_gaps"], [])

    def test_outline_emits_one_based_lines_and_skips_nested_git_worktrees(self):
        """`outline` reports 1-based line spans and disk scans skip nested `.git` checkouts."""
        (self.root / "app.py").write_text(
            "def first():\n    return 1\n\nclass Box:\n    def run(self):\n        return 2\n"
        )
        nested = self.root / ".worktrees" / "wt1"
        nested.mkdir(parents=True)
        admin = self.root / ".git" / "worktrees" / "wt1"
        admin.mkdir(parents=True)
        (admin / "commondir").write_text("../..\n")
        (self.root / ".git" / "index").touch()
        (nested / ".git").write_text(f"gitdir: {admin}\n")
        (nested / "ignored.py").write_text("def hidden():\n    return 0\n")

        opened = self.ask("open", root=str(self.root))
        self.assertEqual(opened["coverage_gaps"], [])
        self.assertEqual(opened["files"], 1)

        outline = self.ask("outline", view=opened["view"], path="app.py")
        by_name = {u["name"]: (u["line"], u["end_line"]) for u in outline["units"]}
        self.assertEqual(by_name[""], (1, 6))
        self.assertEqual(by_name["first"], (1, 2))
        self.assertEqual(by_name["Box"], (4, 6))
        self.assertEqual(by_name["Box.run"], (5, 6))


if __name__ == "__main__":
    unittest.main()
