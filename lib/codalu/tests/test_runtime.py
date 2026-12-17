"""Run the small programs below and compare calls with independent static results.

Each test creates a fresh temporary directory, starts a local ``codalu`` worker
(from ``CODALU`` or ``target/release/codalu``), and executes the embedded
Python (via ``exec()`` + ``sys.setprofile``), TypeScript (via ``node``), or
Rust (compiled with ``rustc`` and run) fixture. Only these embedded fixture
strings are executed; nothing from a checkout under analysis is imported, and
no runtime trace is ever sent to the worker. Importing this module adds
``lib/codalu/python`` to ``sys.path`` and reads ``CODALU``.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from codalu import Worker, missing_edges, observations

BINARY = Path(os.getenv("CODALU", Path(__file__).resolve().parents[1] / "target/release/codalu"))

PYTHON = """from typing import Protocol
from copy import copy

class Sink(Protocol):
    def send(self, value:int) -> int: ...

class Base:
    def send(self, value:int) -> int: return value

class Local(Base):
    def send(self, value:int) -> int: return super().send(value)

class Other:
    def send(self, value:int) -> int: return value + 1

class Relay:
    def __init__(self, target:Local): self.target=target
    def __enter__(self) -> 'Relay': return self
    def __exit__(self, *exc): pass
    def __call__(self, n:int): return self.target.send(n)

def run_base(s:Base):
    return s.send(1)

def run_role(s:Sink):
    return s.send(2)

def untyped(s):
    return s.send(3)

def issue():
    value=Local()
    with Relay(value) as sender:
        sender(10)
    run_role(value)
    run_base(value)
    untyped(Other())
    copy(value).send(5)
    values:list[Local] = [value]
    for item in iter(values):
        item.send(6)
    return sum(map(lambda n: value.send(n), [7,8]))
"""

TYPESCRIPT = """// Record the caller line with V8, independently of Codalu's source ranges.
function entered(target:string) {
    Error.prepareStackTrace = (_, frames) => frames
    const frame = new Error().stack[2]
    console.log(JSON.stringify([frame.getFunctionName(), target, frame.getLineNumber()]))
}

interface Sink { send(n:number):void }
class Base { send(n:number) { entered('Base.send') } }
class Local extends Base { send(n:number) { entered('Local.send') } }
class Other { send(n:number) { entered('Other.send') } }

function runBase(s:Base) { s.send(1) }
function runRole(s:Sink) { s.send(2) }
function dynamic(s:any) { s.send(3) }
function issue() {
    const value = new Local()
    runBase(value)
    runRole(value)
    dynamic(new Other())
    value["send"](4)
    const rows: Local[] = [value]
    for (const item of rows) item.send(5)
    const other = new Other()
    other?.send(6)
}
issue()
"""


RUST = """trait Render {
    #[track_caller]
    fn draw(&self);
}
struct Circle;
struct Square;
impl Render for Circle {
    fn draw(&self) {
        println!("Circle.draw {}", std::panic::Location::caller().line());
    }
}
impl Render for Square {
    fn draw(&self) {
        println!("Square.draw {}", std::panic::Location::caller().line());
    }
}
fn direct(c: &Circle) {
    c.draw();
}
fn generic<T: Render>(shape: &T) {
    shape.draw();
}
fn erased(shape: &dyn Render) {
    shape.draw();
}
fn main() {
    direct(&Circle);
    generic(&Circle);
    generic(&Square);
    erased(&Circle);
    erased(&Square);
}
"""


class TraceRecall(unittest.TestCase):
    """Validate actual dispatch at a source line, before feeding back evidence."""

    def setUp(self):
        """Start a read-only worker and create an empty directory for one program."""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.worker = self.enterContext(Worker(BINARY))

    def snapshot(self, name, body):
        """Write the embedded fixture to this test's temporary directory and index it.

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
        """Trace the embedded Python program in this thread, including a lambda and with."""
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
        body = """from dataclasses import dataclass as record
@record(frozen=True)
class Item:
    index: int
    def __post_init__(self): assert self.index >= 0
class Child(Item): pass
@record(frozen=True)
class Manual(Item):
    def __init__(self): pass
def first(): return 1
def second(): return 2
choices = {"one": first, "two": second}
def make(key): return Child(choices[key]())
def skip(): return Manual()
"""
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

    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_node_calls(self):
        """Execute the TypeScript fixture in Node and check the six recorded calls."""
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
        self.assertEqual(len(edges), 6)
        self.assertEqual(list(missing_edges(self.worker, view, edges)), [])

    @unittest.skipUnless(shutil.which("rustc"), "rustc is unavailable")
    def test_rust_calls(self):
        """Compile and run the Rust fixture in its temp directory and compare five calls."""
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
        for number, text in enumerate(RUST.splitlines(), start=1):
            if text.startswith("fn "):
                name = text.split()[1].split("(")[0].split("<")[0]
            if ".draw();" in text:
                owners[number] = "crate." + name
        edges = []
        for line in stdout.splitlines():
            target, n = line.split()
            edges.append(
                dict(view=view, owner=owners[int(n)], target="crate." + target, line=int(n))
            )
        self.assertEqual(len(edges), 5)
        self.assertEqual(list(missing_edges(self.worker, view, edges)), [])
