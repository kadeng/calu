"""Review changes in small applications that use libraries.

The library declarations are synthetic. Each case creates its own import tree
beside the temporary checkout and asks fresh worker processes to compare the
two versions. Neither the applications nor their dependencies run.
"""

import tempfile
from pathlib import Path

from scenario import (
    BINARY,
    SCENARIOS,
    Scenario,
    Worker,
    copy_scenario,
    load_scenario_pair,
    write_files,
)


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
            settings: Extra open parameters, including custom idioms.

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

    def project_scenario(self, name, targets, *, gaps=(), **settings):
        """Compare a ``before/`` + ``after/`` + ``deps/`` ecosystem scenario across four modes.

        Args:
            name: Scenario path relative to ``lib/codalu/test-scenarios``.
            targets: Qualified application units to check.
            gaps: Paths that are expected to have a coverage gap, as for ``compare``.
            settings: Extra open parameters, including custom idioms.

        Returns:
            Review with both versions and their contract evidence.
        """
        deps = Path(self.enterContext(tempfile.TemporaryDirectory()))
        copy_scenario(f"{name}/deps", deps)
        before, edits = load_scenario_pair(name)
        return self.compare(
            before,
            edits,
            targets,
            settings={"search_roots": [str(deps)], **settings},
            gaps=gaps,
        )

    def test_torch_nested_module(self):
        """A tensor operation calls the stored model's forward through the module idiom."""
        target = "main.Net.forward"
        r = self.project_scenario("python/torch_nested_module", [target])
        self.assertIn((target, "torch.nn.Module.forward"), r.obligations())
        self.assertEqual(
            r.answers(target, expression="self.model"), {"main.Pipeline.predict": "reaches"}
        )
        self.assertEqual(r.answers(target, expression="other"), {"main.compare": "ruled_out"})

    def test_torch_call(self):
        """An imported ``nn.Module`` subclass call reaches forward; a base-typed call is covered."""
        target = "main.Classifier.forward"
        r = self.project_scenario("python/torch_call", [target])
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
        target = "main.Scale.forward"
        r = self.project_scenario("python/torch_reexported_base", [target])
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
        r = self.project_scenario("python/closing_alias", ["main.Cursor.close"])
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
            idioms=[{"function": "archive.encode", "member": "to_bytes", "argument": 1}],
        )
        self.assertEqual(
            r.answers(target, expression="pack"),
            {"main.write": "reaches", "main.other": "ruled_out"},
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
        target = "main.Archive.finish"
        r = self.project_scenario("python/dependency_stub_precedes_implementation", [target])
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
        r = self.project_scenario(
            "python/protocol_in_a_dependency", ["main.Reader.read", "main.Reader.seek"]
        )
        bound = {
            (o["implementation"], o["declaration"])
            for o in r.bindings[False]["obligations"]
            if o["check"] == "compatibility"
        }
        self.assertEqual(
            bound,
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
        r = self.project_scenario("python/dependency_reexports", ["main.Extension.activate"])
        self.assertIn(("main.Extension.activate", "plugins.api.Plugin.activate"), r.obligations())

    def test_on_demand_dependencies_and_stdlib(self):
        """Load only referenced dependency declarations and skip missing-dep gaps for stdlib."""
        r = self.project_scenario("python/on_demand_dependencies_and_stdlib", ["main.Child.run"])
        self.assertEqual(r.bindings[False]["coverage_gaps"], [])
        self.assertIn(("main.Child.run", "vendor.used.Base.run"), r.obligations())

    def test_sdk_method_slot(self):
        """A typed method slot accounts for the implicit self argument."""
        r = self.project_scenario(
            "python/sdk_method_slot", ["main.Producer.stream", "main.Header.stream"]
        )
        bound = {
            (o["implementation"], o["declaration"])
            for o in r.bindings[False]["obligations"]
            if o["check"] == "compatibility"
        }
        self.assertEqual(bound, {("main.Producer.stream", "cloud.Payload.stream")})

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
        r = self.project_scenario("python/third_party_decorator_signature", ["main.Live.write"])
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
        r = self.project_scenario("python/background_tasks", ["main.Mailer.send"])
        self.assertEqual(
            r.answers("main.Mailer.send", expression="mail.send"),
            {"main.signup": "reaches", "main.preview": "ruled_out"},
        )

    def test_executor_partial(self):
        """Thread-pool submissions preserve explicit and partially applied function references."""
        r = self.project_scenario("python/executor_partial", ["main.resize"])
        self.assertEqual(
            [
                (s["owner"], s["line"], s["answer"])
                for s in r.sites("main.resize", kind="reference")
            ],
            [("main.schedule", 5, "reaches"), ("main.schedule", 6, "reaches")],
        )

    def test_pytest_string_patch(self):
        """A full patch path inside a test denotes the unit. Adjacent prose does not."""
        r = self.project_scenario("python/pytest_string_patch", ["main.publish"])
        sites = r.sites("main.publish")
        self.assertEqual(
            [(s["owner"], s["kind"], s["line"], s["answer"]) for s in sites],
            [("tests.test_app.test_message", "name_in_text", 6, "reaches")],
        )

    def test_conditional_dependency_reexports(self):
        """A dependency's name imported from two places loads both of them.

        Covers ``try``/``except ImportError`` re-exports, two wildcard re-exports, a
        base class imported either way, and a checkout module name bound to one of
        two packages. The edit adds a reference that needs one more dependency
        module, so the overlay has to load the same files as a fresh open. Every
        answer is "unknown": codalu doesn't decide which branch ran, and it doesn't
        expand the checkout's wildcard import, which is a gap of ``app.py``.
        """
        targets = [
            "alt.a.Base.save",
            "alt.b.Base.save",
            "stars.readers.Reader.read",
            "stars.writers.Writer.write",
            "typed.fast.Mixin.send",
            "typed.slow.Mixin.send",
        ]
        r = self.project_scenario(
            "python/conditional_dependency_reexports",
            targets,
            gaps={"app.py": "unresolved wildcard import"},
        )
        for target, callers in {
            "alt.a.Base.save": {"app.keep": "unknown", "app.again": "unknown"},
            "alt.b.Base.save": {"app.keep": "unknown", "app.again": "unknown"},
            "stars.readers.Reader.read": {"app.copy": "unknown"},
            "stars.writers.Writer.write": {"app.copy": "unknown"},
            "typed.fast.Mixin.send": {"app.notify": "unknown"},
            "typed.slow.Mixin.send": {"app.notify": "unknown"},
        }.items():
            self.assertEqual(r.answers(target, kind="call"), callers, target)
        with Worker(BINARY) as w:
            deps = SCENARIOS / "python/conditional_dependency_reexports/deps"
            view = w.call("open", root=str(self.root), search_roots=[str(deps)])
            # app, local, and every dependency file but `alt/unused.py`.
            self.assertEqual(view["files"], 12)
            sites = w.call("impact", view=view["view"], targets=["alt.extra.Extra.run"])["sites"]
            self.assertEqual(
                [(s["owner"], s["answer"]) for s in sites], [("local.start", "unknown")]
            )

    def test_module_global_behind_factories(self):
        """Unannotated factories and module globals that lead to each other in any order.

        `a.MODEL` is a global, `b.get` returns it, `d.SECOND` holds what `b.get` returned and
        `aa.again` returns that. `late.fill` assigns the same to a global of its module. The
        callers are in files that name neither the class nor `a.MODEL`. They reach the globals as an
        attribute of the module, by an import, and by an import that another module passes on.
        `a.OTHER` holds an object of another class, so its callers are not reported.
        """
        target = "a.Net.forward"
        r = self.project_scenario("python/module_global_behind_factories", [target])
        for old in (True, False):
            self.assertEqual(
                sorted(
                    (s["owner"], s["expression"], s["answer"]) for s in r.sites(target, old=old)
                ),
                [
                    ("a", "Net", "reaches"),
                    ("c.use", "get()", "unknown"),
                    ("d_use.use_imported", "SECOND", "unknown"),
                    ("e.use_again", "chain.again()", "unknown"),
                    ("hub_use.use_filled", "LATE", "unknown"),
                    ("hub_use.use_renamed", "model", "unknown"),
                    ("late_use.use_late", "late.LATE", "unknown"),
                ],
            )

    def test_initializers_of_globals_behind_factories(self):
        """A global of unknown type may hold a module when its initializer names a source of one.

        Every global has a name of its own and one file that calls it, so no global makes the
        file of another one relevant. The globals are plain numbers before the edit. The calls
        inside the initializers are left out of the comparison.
        """
        statements = {
            "{} = get().eval()": "",
            "{} = get().to('cuda')": "",
            "{} = torch.compile(get())": "",
            "{} = get() if __debug__ else None": "",
            "{} = None or get()": "",
            "{} = [get()]": "[0]",
            "{} = {{'a': get()}}": "['a']",
            "{}: Any = get()": "",
            "{}: t.Any = get()": "",
            "{} = MODEL.eval()": "",
            "{} = MODEL if __debug__ else None": "",
            "with get() as {}: pass": "",
        }
        known = ["{} = 2", "{}: int = len(str(get()))", "{} = OTHER", "{}: Other = get_other()"]
        header = (
            "import typing as t\nfrom typing import Any\nimport torch\n"
            "from a import MODEL, OTHER, Other\nfrom b import get, get_other\n"
        )
        before = {
            "a.py": (
                "import torch.nn as nn\n\n\nclass Net(nn.Module):\n"
                "    def forward(self, x):\n        return x\n\n\n"
                "class Other:\n    def __call__(self, x):\n        return x\n\n\n"
                "MODEL = Net()\nOTHER = Other()\n"
            ),
            "b.py": (
                "from a import MODEL, OTHER\n\n\ndef get():\n    return MODEL\n\n\n"
                "def get_other():\n    return OTHER\n"
            ),
        }
        edits, expected = {}, []
        for i, (statement, index) in enumerate([*statements.items(), *((k, "") for k in known)]):
            name = f"G{i}"
            before[f"m{i}.py"] = f"{header}{name} = 1\n"
            edits[f"m{i}.py"] = f"{header}{statement.format(name)}\n"
            before[f"use{i}.py"] = (
                f"import m{i}\nfrom m{i} import {name} as g\n\n\n"
                f"def attribute(x):\n    return m{i}.{name}{index}(x)\n\n\n"
                f"def imported(x):\n    return g{index}(x)\n"
            )
            if statement in statements:
                expected += [
                    (f"use{i}.attribute", f"m{i}.{name}{index}", "unknown"),
                    (f"use{i}.imported", f"g{index}", "unknown"),
                ]
        deps = Path(self.enterContext(tempfile.TemporaryDirectory()))
        copy_scenario("python/module_global_behind_factories/deps", deps)
        target = "a.Net.forward"
        r = self.compare(before, edits, [target], settings={"search_roots": [str(deps)]})
        for old, sites in ((True, []), (False, sorted(expected))):
            self.assertEqual(
                sorted(
                    (s["owner"], s["expression"], s["answer"])
                    for s in r.sites(target, old=old)
                    if s["path"].startswith("use")
                ),
                sites,
            )
