"""Review changes in small applications that use libraries.

The library declarations are synthetic. Each case creates its own import tree
beside the temporary checkout and asks fresh worker processes to compare the
two versions. Neither the applications nor their dependencies run.
"""

import tempfile
from pathlib import Path

from scenario import Scenario, write_files


class LibraryProjects(Scenario):
    """Read library contracts from separate search roots and limit reviews to the app."""

    def project(self, source, change, targets, *, libraries, paths=None, **settings):
        """Check an application edit in four fresh workers with fixed, synthetic libraries.

        Write the application and dependency files to separate temporary trees.
        The workers parse both sets without executing them.

        Args:
            source: Original main.py text.
            change: Unique old fragment and its replacement in main.py.
            targets: Qualified application units to check.
            libraries: Relative paths mapped to library source or stub text.
            paths: Optional additional application files by relative path.
            settings: Extra open parameters, including idioms and package scans.

        Returns:
            Review with both versions and their contract evidence.

        Raises:
            AssertionError: The edit wasn't unique or the indexing modes disagreed.
        """
        deps = Path(self.enterContext(tempfile.TemporaryDirectory()))
        write_files(deps, libraries)
        old, new = change
        self.assertEqual(source.count(old), 1)
        return self.compare(
            {"main.py": source, **(paths or {})},
            {"main.py": source.replace(old, new)},
            targets,
            settings={"search_roots": [str(deps)], **settings},
        )

    def test_torch_nested_module(self):
        """A tensor operation calls the stored model's forward through the module idiom."""
        source = """from torch.nn import Module
class Net(Module):
    def forward(self, x): return x
class Other(Module):
    def forward(self, x): return x + 2
class Pipeline:
    def __init__(self, model: Net):
        self.model = model
    def predict(self, batch):
        return self.model(batch)
def compare(other: Other, batch):
    return other(batch)
"""
        target = "main.Net.forward"
        r = self.project(
            source,
            ("return x\n", "return x + 1\n"),
            [target],
            libraries={
                "torch/nn/__init__.pyi": """class Module:
    def __call__(self, x): ...
    def forward(self, x):
        '''Compute one output.'''
"""
            },
        )
        self.assertIn((target, "torch.nn.Module.forward"), r.obligations())
        self.assertEqual(
            r.answers(target, expression="self.model"), {"main.Pipeline.predict": "reaches"}
        )
        self.assertEqual(r.answers(target, expression="other"), {"main.compare": "ruled_out"})

    def test_torch_call(self):
        """A concrete module call reaches forward, even with a negative package scan."""
        source = """import torch.nn as nn
class Classifier(nn.Module):
    def forward(self, x): return x
def predict(batch):
    model = Classifier()
    return model(batch)
def evaluate(model: nn.Module, batch): return model(batch)
"""
        target = "main.Classifier.forward"
        r = self.project(
            source,
            ("return x", "return x + 1"),
            [target],
            libraries={
                "torch/nn/__init__.pyi": """class Module:
    def __call__(self, *args, **kwargs): ...
    def forward(self, x): ...
"""
            },
            packages={"torch": []},
        )
        self.assertEqual(
            r.answers(target, expression="model"),
            {"main.predict": "reaches", "main.evaluate": "covered"},
        )
        self.assertIn((target, "torch.nn.Module.forward"), r.obligations())

    def test_torch_explicit_dunder_call(self):
        """Both forms of calling a module dispatch through the same framework method."""
        source = """from torch.nn import Module
class ReLU(Module):
    def forward(self, x): return max(0, x)
def implicit(layer: ReLU, tensor): return layer(tensor)
def explicit(layer: ReLU, tensor): return layer.__call__(tensor)
def direct(layer: ReLU, tensor): return layer.forward(tensor)
"""
        target = "main.ReLU.forward"
        r = self.project(
            source,
            ("max(0, x)", "max(0.1 * x, x)"),
            [target],
            libraries={
                "torch/nn/__init__.pyi": """class Module:
    def __call__(self, *args): ...
    def forward(self, x): ...
"""
            },
        )
        self.assertEqual(
            r.answers(target, expression="layer", kind="call"), {"main.implicit": "reaches"}
        )
        self.assertEqual(
            r.answers(target, expression="layer.__call__"), {"main.explicit": "reaches"}
        )
        self.assertEqual(r.answers(target, expression="layer.forward"), {"main.direct": "reaches"})

    def test_torch_reexported_base(self):
        """The framework exposes Module through torch.nn as well as its defining module."""
        source = """from torch.nn import Module as Layer
class Scale(Layer):
    def forward(self, x): return x * 2
def batch(layer: Scale, xs): return [layer(x) for x in xs]
"""
        target = "main.Scale.forward"
        r = self.project(
            source,
            ("x * 2", "x * 3"),
            [target],
            libraries={
                "torch/nn/__init__.pyi": "from .modules.module import Module as Module",
                "torch/nn/modules/module.pyi": """class Module:
    def __call__(self, *args): ...
    def forward(self, x): ...
""",
            },
        )
        self.assertEqual(r.answers(target, expression="layer"), {"main.batch": "reaches"})
        self.assertIn((target, "torch.nn.modules.module.Module.forward"), r.obligations())

    def test_copy_alias(self):
        """Shallow copying is governed by the convention even through an aliased copy.copy."""
        source = """import copy
from copy import copy as shallow
class Snapshot:
    def __init__(self, rows): self.rows = rows
    def __copy__(self): return Snapshot(self.rows)
def fork(s: Snapshot): return copy.copy(s)
def retain(s: Snapshot): return shallow(s)
"""
        target = "main.Snapshot.__copy__"
        r = self.project(
            source,
            ("Snapshot(self.rows)", "Snapshot(self.rows[:])"),
            [target],
            libraries={"copy.pyi": "def copy(x): ..."},
        )
        self.assertIn((target, "convention.__copy__"), r.obligations())
        self.assertEqual(r.sites(target), [])

    def test_deepcopy(self):
        """Recursive deep copies create one convention obligation and no per-call reviews."""
        source = """from copy import deepcopy
class Tree:
    def __init__(self, leaves): self.leaves = leaves
    def __deepcopy__(self, memo):
        return Tree(deepcopy(self.leaves, memo))
def clone(tree: Tree): return deepcopy(tree)
"""
        target = "main.Tree.__deepcopy__"
        r = self.project(
            source,
            ("self.leaves, memo", "self.leaves[:5], memo"),
            [target],
            libraries={"copy.pyi": "def deepcopy(x, memo=None): ..."},
        )
        self.assertIn((target, "convention.__deepcopy__"), r.obligations())
        self.assertEqual(r.sites(target), [])

    def test_thread_launch(self):
        """Starting a concrete thread and launching a Thread have different contracts."""
        source = """from threading import Thread as Base
class Exporter(Base):
    def run(self): print("export")
def nightly(job: Exporter): job.start()
def retry(job: Base): job.start()
"""
        target = "main.Exporter.run"
        r = self.project(
            source,
            ("export", "export + notify"),
            [target],
            libraries={
                "threading.pyi": """class Thread:
    def start(self) -> None: ...
    def run(self) -> None:
        '''Perform the thread's work.'''
"""
            },
        )
        self.assertEqual(
            r.answers(target, expression="job.start"),
            {"main.nightly": "reaches", "main.retry": "covered"},
        )
        self.assertIn((target, "threading.Thread.run"), r.obligations())

    def test_closing_alias(self):
        """contextlib.closing closes argument zero even when imported under another name."""
        source = """from contextlib import closing as managed
class Cursor:
    def close(self): pass
class Socket:
    def close(self): pass
def read(cur: Cursor):
    with managed(cur): pass
def listen(sock: Socket):
    with managed(sock): pass
"""
        r = self.project(
            source,
            (
                "class Cursor:\n    def close(self): pass",
                "class Cursor:\n    def close(self): print('flush')",
            ),
            ["main.Cursor.close"],
            libraries={"contextlib.pyi": "def closing(obj): ..."},
        )
        self.assertEqual(
            r.answers("main.Cursor.close", expression="managed"),
            {"main.read": "reaches", "main.listen": "ruled_out"},
        )

    def test_extension_idiom(self):
        """A custom serializer dispatches on its second argument through an aliased import."""
        source = """from archive import encode as pack
class Packet:
    def to_bytes(self): return b'v1'
class Label:
    def to_bytes(self): return b'label'
def write(tag: Label, data: Packet): return pack(tag, data)
def other(tag: Packet, data: Label): return pack(tag, data)
"""
        target = "main.Packet.to_bytes"
        r = self.project(
            source,
            ("v1", "v2"),
            [target],
            libraries={"archive.pyi": "def encode(tag, obj): ..."},
            packages={"archive": []},
            idioms=[{"function": "archive.encode", "member": "to_bytes", "argument": 1}],
        )
        self.assertEqual(
            r.answers(target, expression="pack"),
            {"main.write": "reaches", "main.other": "ruled_out"},
        )

    def test_package_scan_global_positive(self):
        """An adapter can forward to a second package that alone mentions flush."""
        source = """from exporter import submit
class Buffer:
    def flush(self): pass
def save(buf: Buffer): submit(buf)
"""
        r = self.project(
            source,
            ("pass", "print('sent')"),
            ["main.Buffer.flush"],
            libraries={"exporter.pyi": "def submit(stream): ..."},
            packages={"exporter": [], "transport": ["flush"]},
        )
        self.assertEqual(
            r.answers("main.Buffer.flush", expression="submit"), {"main.save": "unknown"}
        )

    def test_package_scan_global_negative(self):
        """When all packages lack the name, only the explicit application call needs review."""
        source = """from exporter import submit
class Buffer:
    def commit(self): pass
def save(buf: Buffer): submit(buf)
def local(buf: Buffer): buf.commit()
"""
        r = self.project(
            source,
            ("pass", "print('saved')"),
            ["main.Buffer.commit"],
            libraries={"exporter.pyi": "def submit(stream): ..."},
            packages={"exporter": ["flush"], "transport": ["send"]},
        )
        self.assertEqual(
            {s["owner"] for s in r.sites("main.Buffer.commit") if s["answer"] != "ruled_out"},
            {"main.local"},
        )

    def test_dependency_base_extension(self):
        """An external class without a method leaves calls through that class open."""
        source = """from pydantic import BaseModel
class Invoice(BaseModel):
    def export(self): return 'csv'
def query(row: BaseModel): return row.export()
def exact(row: Invoice): return row.export()
"""
        target = "main.Invoice.export"
        r = self.project(
            source,
            ("csv", "json"),
            [target],
            libraries={
                "pydantic/__init__.pyi": "class BaseModel:\n    def model_dump(self) -> dict: ..."
            },
        )
        self.assert_calls(r, target, [("main.query", "reaches"), ("main.exact", "reaches")])
        self.assertFalse(any(i == target for i, _ in r.obligations()))

    def test_framework_override(self):
        """A declared framework method binds overrides even if the framework owns the caller."""
        source = """from django.db.models import Model
class Invoice(Model):
    def save(self): print('local')
def persist(row: Model): row.save()
"""
        target = "main.Invoice.save"
        r = self.project(
            source,
            ("local", "replicated"),
            [target],
            libraries={
                "django/db/models/__init__.pyi": """class Model:
    def save(self):
        '''Write this instance to the configured store.'''
def execute(row: Model): row.save()
"""
            },
        )
        self.assert_calls(r, target, [("main.persist", "covered")])
        row = next(o for o in r.bindings[False]["obligations"] if o["implementation"] == target)
        self.assertEqual(
            (row["declaration"], row["documented"]), ("django.db.models.Model.save", True)
        )

    def test_dependency_stub_precedes_implementation(self):
        """The stub's public promise governs an override even if the source lacks the member."""
        source = """from vendor import Writer
class Archive(Writer):
    def finish(self): return 1
def close(writer: Writer): writer.finish()
"""
        target = "main.Archive.finish"
        r = self.project(
            source,
            ("return 1", "return 2"),
            [target],
            libraries={
                "vendor.pyi": "class Writer:\n    def finish(self) -> int: ...",
                "vendor.py": "class Writer:\n    pass",
            },
        )
        self.assertEqual(r.answers(target, expression="writer.finish"), {"main.close": "covered"})
        self.assertIn((target, "vendor.Writer.finish"), r.obligations())

    def test_undiscovered_dependency(self):
        """A missing dependency cannot disprove a call, even through a renamed type."""
        source = """from addon.drivers import Disk as Device
class Cache(Device):
    def sync(self): pass
def backup(dev: Device): dev.sync()
"""
        deps = Path(self.enterContext(tempfile.TemporaryDirectory()))
        r = self.compare(
            {"main.py": source},
            {"main.py": source.replace("pass", "print('flush')")},
            ["main.Cache.sync"],
            settings={"search_roots": [str(deps)]},
            gaps=["main.py"],
        )
        self.assert_calls(r, "main.Cache.sync", [("main.backup", "unknown")])

    def test_protocol_in_a_dependency(self):
        """The keyword argument of a storage SDK binds every method of its stream protocol."""
        source = """from blobstore import upload as send
class Reader:
    def read(self, size: int) -> bytes: return b'plain'
    def seek(self, offset: int) -> None: pass
class Preview:
    def read(self, size: int) -> bytes: return b'draft'
    def seek(self, offset: int) -> None: pass
def push(reader: Reader): send(key="file", body=reader)
"""
        r = self.project(
            source,
            ("plain", "encoded"),
            ["main.Reader.read", "main.Reader.seek"],
            libraries={
                "blobstore.pyi": """from typing import Protocol
class Stream(Protocol):
    def read(self, size: int) -> bytes: ...
    def seek(self, offset: int) -> None: ...
def upload(*, body: Stream, key: str) -> None: ...
"""
            },
        )
        self.assertEqual(
            r.obligations(),
            {
                ("main.Reader.read", "blobstore.Stream.read"),
                ("main.Reader.seek", "blobstore.Stream.seek"),
            },
        )
        self.assertEqual(
            {s["owner"] for s in r.sites("main.Reader.read", kind="select")}, {"main.push"}
        )

    def test_dependency_reexports(self):
        """Resolve a package façade, a relative submodule import and its separate protocol stub."""
        source = """from plugins import add
class Extension:
    def activate(self): return 0
def register(x: Extension): add(x)
"""
        r = self.project(
            source,
            ("return 0", "return 1"),
            ["main.Extension.activate"],
            libraries={
                "plugins/__init__.pyi": "from .manager import install as add",
                "plugins/manager.pyi": "from .api import Plugin\ndef install(plugin: Plugin): ...",
                "plugins/api.pyi": (
                    "from typing import Protocol\n"
                    "class Plugin(Protocol):\n    def activate(self): ..."
                ),
            },
        )
        self.assertIn(("main.Extension.activate", "plugins.api.Plugin.activate"), r.obligations())

    def test_sdk_method_slot(self):
        """A typed method slot accounts for the implicit self argument."""
        source = """from cloud import Client
class Producer:
    def stream(self): return b'one'
class Header:
    def stream(self): return b'tag'
def upload(c: Client, header: Header, body: Producer): c.put(header, body)
"""
        r = self.project(
            source,
            ("one", "two"),
            ["main.Producer.stream", "main.Header.stream"],
            libraries={
                "cloud.pyi": """from typing import Protocol
class Payload(Protocol):
    def stream(self) -> bytes: ...
class Client:
    def put(self, header, body: Payload) -> None: ...
"""
            },
        )
        self.assertEqual(r.obligations(), {("main.Producer.stream", "cloud.Payload.stream")})

    def test_dependency_result(self):
        """The SDK's result type can exclude a project method with the same short name."""
        source = """from httpx import get
class Record:
    def json(self): return 'local'
def request(url: str): return get(url).json()
def snapshot(record: Record): return record.json()
"""
        r = self.project(
            source,
            ("local", "disk"),
            ["main.Record.json"],
            libraries={
                "httpx/__init__.pyi": """class Response:
    def json(self): ...
def get(url: str) -> Response: ...
"""
            },
        )
        self.assert_calls(
            r, "main.Record.json", [("main.request", "ruled_out"), ("main.snapshot", "reaches")]
        )

    def test_unknown_sdk_result(self):
        """A dynamic dependency result stays unknown and the linter flags the receiver."""
        source = """from factory import build
class Store:
    def persist(self): return 1
def publish() -> None: build().persist()
"""
        r = self.project(
            source,
            ("return 1", "return 2"),
            ["main.Store.persist"],
            libraries={"factory.pyi": "def build(): ..."},
        )
        self.assert_calls(r, "main.Store.persist", [("main.publish", "unknown")])
        self.assertTrue(any("build" in d["message"] for d in r.lint["diagnostics"]))

    def test_claim_about_unknown_response(self):
        """The annotation that disambiguates json must accompany the exclusion."""
        source = """import requests
class Config:
    def json(self): return '{}'
def download(url: str):
    response: requests.Response = requests.get(url)
    return response.json()
"""
        target = "main.Config.json"
        r = self.project(
            source,
            ("return '{}'", "return '[]'"),
            [target],
            libraries={
                "requests/__init__.pyi": """class Response:
    def json(self): ...
def get(url: str): ...
"""
            },
        )
        self.assert_calls(r, target, [("main.download", "ruled_out")])
        (site,) = r.sites(target, owner="main.download")
        claim = site["claim"]
        self.assertEqual(claim["path"], "main.py")
        self.assertEqual(claim["start"], source.index("requests.Response"))

    def test_third_party_decorator_signature(self):
        """A typed forwarding decorator preserves an unrelated result's disjointness."""
        source = """from tracing import traced
class Live:
    def write(self): return 1
class DryRun:
    def write(self): pass
@traced
def preview() -> DryRun: return DryRun()
def run(): preview().write()
"""
        r = self.project(
            source,
            ("return 1", "return 2"),
            ["main.Live.write"],
            libraries={
                "tracing.pyi": """from typing import Callable, TypeVar
R = TypeVar("R")
def traced(fn: Callable[..., R]) -> Callable[..., R]: ...
"""
            },
        )
        self.assert_calls(r, "main.Live.write", [("main.run", "ruled_out")])

    def test_opaque_retry_factory(self):
        """An untyped decorator factory has no guarantee about what its wrapper returns."""
        source = """from tenacity import retry as attempt
class Live:
    def write(self): return 1
class DryRun:
    def write(self): pass
@attempt(tries=3)
def preview() -> DryRun: return DryRun()
def run(): preview().write()
"""
        r = self.project(
            source,
            ("return 1", "return 2"),
            ["main.Live.write"],
            libraries={"tenacity.pyi": "def retry(*, tries: int): ..."},
        )
        self.assert_calls(r, "main.Live.write", [("main.run", "unknown")])

    def test_fastapi_injection(self):
        """The endpoint selects a dependency provider when its default argument is evaluated."""
        source = """from fastapi import Depends, FastAPI
app = FastAPI()
def session(): return 'read'
@app.get("/accounts")
def accounts(db=Depends(session)): return db
"""
        r = self.project(
            source,
            ("read", "write"),
            ["main.session"],
            libraries={
                "fastapi.pyi": "def Depends(fn): ...\nclass FastAPI:\n    def get(self, path): ..."
            },
        )
        sites = r.sites("main.session", kind="reference")
        self.assertEqual(
            [(s["owner"], s["on_definition"], s["answer"]) for s in sites],
            [("main", "main.accounts", "reaches")],
        )

    def test_click_callback(self):
        """A decorator keyword argument selects the parser when the CLI is defined."""
        source = """import click
def parse_size(ctx, param, raw): return int(raw)
@click.command()
@click.option("--size", callback=parse_size)
def run(size): print(size)
"""
        r = self.project(
            source,
            ("int(raw)", "int(raw) * 1024"),
            ["main.parse_size"],
            libraries={"click.pyi": "def option(flag, **kwargs): ...\ndef command(): ..."},
        )
        sites = r.sites("main.parse_size", kind="reference")
        self.assertEqual(
            [(s["owner"], s["on_definition"], s["answer"]) for s in sites],
            [("main", "main.run", "reaches")],
        )

    def test_pandas_lambda(self):
        """A callback inside a lambda belongs to the function choosing that expression."""
        source = """from pandas import Series
from codec import pretty as display
def report(rows: Series):
    return rows.map(lambda item: display(item))
"""
        codec = "def pretty(item): return str(item)"
        deps = Path(self.enterContext(tempfile.TemporaryDirectory()))
        write_files(deps, {"pandas.pyi": "class Series:\n    def map(self, fn): ..."})
        r = self.compare(
            {"main.py": source, "codec.py": codec},
            {"codec.py": codec.replace("str", "repr")},
            ["codec.pretty"],
            settings={"search_roots": [str(deps)]},
        )
        self.assert_calls(r, "codec.pretty", [("main.report", "reaches")])
        self.assertEqual(r.answers("codec.pretty", kind="import"), {"main": "reaches"})

    def test_background_tasks(self):
        """A framework receives a bound method as a value and need not call it in project code."""
        source = """from fastapi import BackgroundTasks
class Mailer:
    def send(self, recipient): print(recipient)
class Mock:
    def send(self, recipient): pass
def signup(queue: BackgroundTasks, email: str, mail: Mailer):
    queue.add_task(mail.send, email)
def preview(queue: BackgroundTasks, email: str, mail: Mock):
    queue.add_task(mail.send, email)
"""
        r = self.project(
            source,
            ("print(recipient)", "print('urgent', recipient)"),
            ["main.Mailer.send"],
            libraries={
                "fastapi.pyi": "class BackgroundTasks:\n    def add_task(self, fn, *args): ..."
            },
        )
        self.assertEqual(
            r.answers("main.Mailer.send", expression="mail.send"),
            {"main.signup": "reaches", "main.preview": "ruled_out"},
        )

    def test_executor_partial(self):
        """Thread-pool submissions preserve explicit and partially applied function references."""
        source = """from concurrent.futures import Executor
from functools import partial
def resize(width: int, path: str): return width
def schedule(pool: Executor, path: str):
    pool.submit(resize, 128, path)
    pool.submit(partial(resize, 256), path)
"""
        r = self.project(
            source,
            ("return width", "return width * 2"),
            ["main.resize"],
            libraries={
                "concurrent/futures/__init__.pyi": (
                    "class Executor:\n    def submit(self, fn, *args): ..."
                ),
                "functools.pyi": "def partial(fn, *args): ...",
            },
        )
        self.assertEqual(
            [
                (s["owner"], s["line"], s["answer"])
                for s in r.sites("main.resize", kind="reference")
            ],
            [("main.schedule", 5, "reaches"), ("main.schedule", 6, "reaches")],
        )

    def test_pytest_string_patch(self):
        """A full patch path inside a test denotes the unit. Adjacent prose does not."""
        source = """def publish(): return 'production'
"""
        tests = """from unittest.mock import patch
def test_message():
    '''Check main.publish as a string in user-facing prose.'''
    # main.publish
    print("publish")
    with patch("main.publish") as stub:
        stub.return_value = "local"
"""
        r = self.project(
            source,
            ("production", "production-v2"),
            ["main.publish"],
            paths={"tests/test_app.py": tests},
            libraries={"unittest/mock.pyi": "def patch(name): ..."},
        )
        sites = r.sites("main.publish")
        self.assertEqual(
            [(s["owner"], s["kind"], s["line"], s["answer"]) for s in sites],
            [("tests.test_app.test_message", "name_in_text", 6, "reaches")],
        )
