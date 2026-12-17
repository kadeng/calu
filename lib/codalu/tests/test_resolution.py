"""Regression cases for changes that affect code outside the edited file.

Each test creates an empty temporary checkout and spawns a local ``codalu``
worker (from ``CODALU`` or ``target/release/codalu``), applying fixtures via
in-memory overlays without executing fixture code. Importing this module adds
``lib/codalu/python`` to ``sys.path`` and reads ``CODALU``.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BINARY = os.getenv("CODALU", ROOT / "target/release/codalu")
sys.path.insert(0, str(ROOT / "python"))
from codalu import Worker  # ruff: ignore[module-import-not-at-top-of-file]


class Resolution(unittest.TestCase):
    """Run two-view queries with an empty on-disk checkout and in-memory edits."""

    def setUp(self):
        """Start a worker and release all views when the test finishes."""
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.call = self.enterContext(Worker(BINARY)).call
        self.empty = self.call("open", root=root)["view"]

    def view(self, files, base=None):
        """Apply complete replacements or deletions in memory using the test worker.

        Args:
            files: Relative file paths mapped to text or None for deletion.
            base: Prior view ID, defaulting to the empty checkout.

        Returns:
            Acquired ID for the overlaid snapshot.
        """
        return self.call("view", base=base or self.empty, files=files)["view"]

    def sites(self, view, target, **options):
        """Ask the test worker about a single target without filtering exclusions.

        Args:
            view: Current view ID.
            target: Qualified definition under review.
            options: Additional impact settings, such as the old view ID.

        Returns:
            Site rows for the requested views.
        """
        return self.call("impact", view=view, targets=[target], **options)["sites"]

    def test_one_sided_target(self):
        """Search a missing definition's names in the other, possibly broken view."""
        good = self.view(
            {"store.py": "def save(): pass", "caller.py": "from store import save as put"}
        )
        broken = self.view({"store.py": None, "caller.py": "def unfinished(): put("}, good)
        for a, b in ((good, broken), (broken, good)):
            sites = self.sites(b, "store.save", old=a)
            self.assertIn(
                (broken, "put", "unknown"),
                [(s["view"], s["expression"], s["answer"]) for s in sites],
            )

    def test_rebound_alias(self):
        """Keep both possible users of a conditional alias, even in a third module."""
        view = self.view(
            {
                "a.py": "def save(): pass",
                "b.py": "def save(): pass",
                "facade.py": (
                    "if remote:\n"
                    "    from a import save as publish\nelse:\n    from b import save as publish"
                ),
                "caller.py": "from facade import publish as put\ndef backup(): put()",
            }
        )
        for target in ("a.save", "b.save"):
            self.assertCountEqual(
                [(s["owner"], s["answer"]) for s in self.sites(view, target)],
                [
                    ("caller", "unknown"),
                    ("caller.backup", "unknown"),
                    ("facade", "reaches"),
                    ("facade", "ruled_out"),
                ],
            )

    def test_module_import_side_effects(self):
        """A re-export still executes the module at the import site."""
        view = self.view(
            {
                "store.py": "def save(): pass",
                "pkg/__init__.py": "from store import save",
                "caller.py": "from pkg import save\nsave()",
            }
        )
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in self.sites(view, "pkg")],
            [("caller", "reaches")],
        )
        self.assertEqual(
            [(s["owner"], s["kind"], s["answer"]) for s in self.sites(view, "store.save")],
            [("caller", "call", "reaches")],
        )

    def test_member_alias(self):
        """Follow class aliases at calls through an annotated instance."""
        view = self.view(
            {
                "app.py": """class Store:
    def save(self): pass
    publish = save
def sync(store: Store): store.publish()
"""
            }
        )
        sites = self.sites(view, "Store.save")
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in sites],
            [("app", "reaches"), ("app.sync", "reaches")],
        )

    def test_removed_file(self):
        """A still-present use of a removed target has no current declaration."""
        old = self.view(
            {"store.py": "def save(): pass", "app.py": "from store import save\ndef sync(): save()"}
        )
        new = self.view({"store.py": None}, old)
        self.assertEqual(
            {s["view"]: s["answer"] for s in self.sites(new, "store.save", old=old)},
            {old: "reaches", new: "unknown"},
        )

    def test_type_inference_unions_overloads_self_and_dict_get(self):
        """Preserve empty containers, stub overloads, unions, and Self substitution."""
        view = self.call(
            "view",
            base=self.empty,
            files={
                "shapes.py": (
                    "from typing import Awaitable, Self\n"
                    "class Circle:\n"
                    "    def draw(self) -> None: pass\n"
                    "class Square:\n"
                    "    def draw(self) -> None: pass\n"
                    "class Base:\n"
                    "    @classmethod\n"
                    "    def create(cls) -> list[Self]: return []\n"
                    "    def tag(self) -> str: return 'base'\n"
                    "class Child(Base):\n"
                    "    def tag(self) -> str: return 'child'\n"
                    "async def fetch() -> Awaitable[Circle | Square]: ...\n"
                    "def quoted() -> \"Circle\" | \"Square\": ...\n"
                    "async def use_all(\n"
                    "    d: dict[str, Square], fallback: Circle, flag: bool\n"
                    ") -> None:\n"
                    "    items = [Circle()] if flag else []\n"
                    "    items[0].draw()\n"
                    "    (await fetch()).draw()\n"
                    "    quoted().draw()\n"
                    "    d.get('missing', fallback).draw()\n"
                    "    for c in Child.create():\n"
                    "        c.tag()\n"
                ),
                "stubs.pyi": (
                    "from typing import overload\n"
                    "from shapes import Circle, Square\n"
                    "@overload\n"
                    "def choose(x: int) -> Circle: ...\n"
                    "@overload\n"
                    "def choose(x: str) -> Square: ...\n"
                ),
                "stub_caller.py": "from stubs import choose\ndef run(): choose('a').draw()\n",
            },
        )
        self.assertEqual(view["coverage_gaps"], [])
        vid = view["view"]
        # Empty `[]` stays `list[?]` so BOTH Square.draw and Circle.draw on `[Circle()] if
        # flag else []` include uncertainty `unknown` (never falsely `ruled_out` on Square!),
        # and stub `.pyi` overloads union both Circle and Square!
        self.assertEqual(
            [
                (s["owner"], s["expression"], s["answer"])
                for s in self.sites(vid, "shapes.Circle.draw")
            ],
            [
                ("shapes.use_all", "items[0].draw", "unknown"),
                ("shapes.use_all", "await fetch().draw", "reaches"),
                ("shapes.use_all", "quoted().draw", "reaches"),
                ("shapes.use_all", "d.get('missing', fallback).draw", "reaches"),
                ("stub_caller.run", "choose('a').draw", "reaches"),
            ],
        )
        self.assertEqual(
            [
                (s["owner"], s["expression"], s["answer"])
                for s in self.sites(vid, "shapes.Square.draw")
            ],
            [
                ("shapes.use_all", "items[0].draw", "unknown"),
                ("shapes.use_all", "await fetch().draw", "reaches"),
                ("shapes.use_all", "quoted().draw", "reaches"),
                ("shapes.use_all", "d.get('missing', fallback).draw", "reaches"),
                ("stub_caller.run", "choose('a').draw", "reaches"),
            ],
        )
        # Child.create() substitutes Self -> list[shapes.Child], reaching Child.tag.
        self.assertEqual(
            [
                (s["owner"], s["answer"])
                for s in self.sites(vid, "shapes.Child.tag")
                if s["kind"] == "call"
            ],
            [("shapes.use_all", "reaches")],
        )

    def test_relevant_files_two_hop_callable_and_compound_calls(self):
        """Follow 2-hop aliases, callable fields/properties, compound Op()(1), and nn.Module."""
        view = self.call(
            "view",
            base=self.empty,
            files={
                "ops.py": (
                    "from typing import Any, Callable\n"
                    "alias_static = staticmethod\n"
                    "class Op:\n"
                    "    def __call__(self, x: int) -> int: return x\n"
                    "class Inner:\n"
                    "    def __call__(self, x: int) -> int: return x\n"
                    "class Holder:\n"
                    "    def __init__(self, op: Op) -> None:\n"
                    "        self.op = op\n"
                    "    @property\n"
                    "    def prop_op(self) -> Op: return Op()\n"
                    "class Svc:\n"
                    "    @alias_static\n"
                    "    def ping() -> None: pass\n"
                    "def passthrough(fn: Callable[..., Any]) -> Callable[..., Any]: return fn\n"
                    "@passthrough\n"
                    "def wrapped() -> Inner: return Inner()\n"
                    "AliasOp = Op\n"
                ),
                "mid.py": "from ops import AliasOp\ndef make_op() -> AliasOp: return AliasOp()\n",
                "a_caller.py": (
                    "from mid import make_op\n"
                    "from ops import Holder, Op, Svc, wrapped\n"
                    "def two_hop(): make_op()(1)\n"
                    "def field_and_prop(h: Holder):\n"
                    "    h.op(1)\n"
                    "    h.prop_op(1)\n"
                    "def compound_and_list(layers: list[Op]):\n"
                    "    Op()(1)\n"
                    "    layers[0](1)\n"
                    "def dec_untrusted():\n"
                    "    wrapped()(1)\n"
                    "def call_static(s: Svc):\n"
                    "    s.ping()\n"
                ),
                "torch_app.py": (
                    "import torch\n"
                    "class Sibling:\n"
                    "    def __call__(self, x): return x\n"
                    "class Net(torch.nn.Module):\n"
                    "    def forward(self, x): return x\n"
                    "class Other(torch.nn.Module):\n"
                    "    def helper(self): pass\n"
                    "def make_net(): return unknown_builder()\n"
                    "def run(n: Net, o: Other, s: Sibling, batch):\n"
                    "    n(batch)\n"
                    "    o(batch)\n"
                    "    s(batch)\n"
                    "    m = make_net()\n"
                    "    m(batch)\n"
                ),
            },
        )
        self.assertEqual(view["coverage_gaps"], [])
        vid = view["view"]
        self.assertEqual(
            [
                (s["owner"], s["expression"], s["answer"])
                for s in self.sites(vid, "ops.Op.__call__")
                if s["kind"] == "call"
            ],
            [
                ("a_caller.two_hop", "make_op()", "reaches"),
                ("a_caller.field_and_prop", "h.op", "reaches"),
                ("a_caller.field_and_prop", "h.prop_op", "reaches"),
                ("a_caller.compound_and_list", "Op()", "reaches"),
                ("a_caller.compound_and_list", "layers[0]", "reaches"),
            ],
        )
        # Non-generic Callable[..., Any] decorator must not trust wrapped() blindly.
        self.assertEqual(
            [
                (s["owner"], s["answer"])
                for s in self.sites(vid, "ops.Inner.__call__")
                if s["kind"] == "call"
            ],
            [("a_caller.dec_untrusted", "unknown")],
        )
        # Bound method resolution follows resolved `alias_static = staticmethod`.
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in self.sites(vid, "ops.Svc.ping")],
            [("a_caller.call_static", "reaches")],
        )
        # Unstubbed torch.nn.Module: Net reaches, Other & unannotated m stay unknown,
        # while non-Module Sibling is skipped as unrelated.
        self.assertEqual(
            {
                (s["owner"], s["expression"], s["answer"])
                for s in self.sites(vid, "torch_app.Net.forward")
            },
            {
                ("torch_app.run", "n", "reaches"),
                ("torch_app.run", "o", "unknown"),
                ("torch_app.run", "m", "unknown"),
            },
        )

    def test_metaclass_pep562_indirect_ctor_and_source_path(self):
        """Cover metaclass, Cached methods, ctors, PEP 562, SourcePath, diamond super, cm."""
        view = self.call(
            "view",
            base=self.empty,
            files={
                "meta.py": (
                    "class Meta(type):\n"
                    "    def __call__(cls, *a, **kw): return super().__call__(*a, **kw)\n"
                    "class Base(metaclass=Meta):\n"
                    "    pass\n"
                    "class Sub(Base):\n"
                    "    pass\n"
                    "class Cached:\n"
                    "    def __call__(self, fn): return fn\n"
                    "class Worker:\n"
                    "    @Cached()\n"
                    "    def run(self): pass\n"
                    "def call_sub(w: Worker):\n"
                    "    Sub()\n"
                    "    w.run()\n"
                ),
                "ctors.py": (
                    "from typing import Type\n"
                    "class Foo:\n"
                    "    def __init__(self, x: int): pass\n"
                    "def get_cls() -> Type[Foo]: return Foo\n"
                    "class Factory:\n"
                    "    cls: type[Foo] = Foo\n"
                    "GLOBAL_CLS: type[Foo] = Foo\n"
                    "CLASSES = [Foo]\n"
                    "def alt() -> int: return 1\n"
                    "def via_all(f: Factory, c: Type[Foo]):\n"
                    "    f.cls(1)\n"
                    "    CLASSES[0](1)\n"
                    "    get_cls()(1)\n"
                    "    GLOBAL_CLS(1)\n"
                    "    c(1)\n"
                    "def via_shadow(cond: bool):\n"
                    "    val = alt()\n"
                    "    if cond:\n"
                    "        from ctors import alt as val\n"
                    "    val()\n"
                ),
                "pkg/__init__.py": (
                    "EXPORTED = 1\n"
                    "from ctors import Foo\n"
                    "def __getattr__(name: str): return name\n"
                ),
                "uses_pkg.py": (
                    "import pkg\n"
                    "def check():\n"
                    "    _ = pkg.EXPORTED\n"
                    "    _ = pkg.Foo\n"
                    "    _ = pkg.dynamic_name\n"
                ),
                "no_pkg.py": "def other(x): return x.dynamic_name\n",
                "app/src/mod.py": "def job(): pass\n",
                "app/conf/job.yaml": "entry:\n  script: src/mod.py\n  target: app.src.mod.job\n",
                "diamond.py": (
                    "from contextlib import contextmanager\n"
                    "from functools import lru_cache\n"
                    "from typing import Iterator\n"
                    "class Item:\n"
                    "    def draw(self): pass\n"
                    "class A:\n"
                    "    def make(self) -> Item: return Item()\n"
                    "class B(A):\n"
                    "    def make(self): return super().make()\n"
                    "class C(A):\n"
                    "    def make(self) -> Item: return Item()\n"
                    "class D(B, C):\n"
                    "    pass\n"
                    "def untyped_dec(fn): return fn\n"
                    "@lru_cache\n"
                    "@contextmanager\n"
                    "def open_item() -> Iterator[Item]: yield Item()\n"
                    "@untyped_dec\n"
                    "@contextmanager\n"
                    "def open_untyped() -> Iterator[Item]: yield Item()\n"
                    "def coop(b: B):\n"
                    "    super_d = D()\n"
                    "    b.make().draw()\n"
                    "def use_cm():\n"
                    "    with open_item() as item:\n"
                    "        item.draw()\n"
                    "def use_untyped_cm():\n"
                    "    with open_untyped() as item:\n"
                    "        item.draw()\n"
                ),
            },
        )
        self.assertEqual(view["coverage_gaps"], [])
        vid = view["view"]
        self.assertEqual(
            [
                (s["owner"], s["kind"], s["answer"])
                for s in self.sites(vid, "meta.Meta.__call__")
            ],
            [
                ("meta.Meta.__call__", "call", "unknown"),
                ("meta", "select", "reaches"),
                ("meta.call_sub", "construct", "reaches"),
            ],
        )
        # @Cached callable decorator on method must not classify w.run() as static-ruled_out.
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in self.sites(vid, "meta.Worker.run")],
            [("meta.call_sub", "reaches")],
        )
        # Indirect constructors & Type[Foo] reach; shadowed local keeps val() unknown.
        self.assertEqual(
            {
                (s["owner"], s["expression"], s["answer"])
                for s in self.sites(vid, "ctors.Foo.__init__")
                if s["kind"] == "construct"
            },
            {
                ("ctors.via_all", "f.cls", "reaches"),
                ("ctors.via_all", "CLASSES[0]", "reaches"),
                ("ctors.via_all", "get_cls()", "reaches"),
                ("ctors.via_all", "GLOBAL_CLS", "reaches"),
                ("ctors.via_all", "c", "reaches"),
            },
        )
        self.assertEqual(
            [(s["expression"], s["answer"]) for s in self.sites(vid, "ctors.alt")],
            [("alt", "reaches"), ("ctors.alt", "reaches"), ("val", "unknown")],
        )
        # PEP 562 __getattr__ scopes to files touching pkg and rules out static members.
        self.assertEqual(
            [(s["expression"], s["answer"]) for s in self.sites(vid, "pkg.__getattr__")],
            [
                ("pkg.EXPORTED", "ruled_out"),
                ("pkg.Foo", "ruled_out"),
                ("pkg.dynamic_name", "reaches"),
            ],
        )
        # SourcePath in app/conf/job.yaml matches app/src/mod.py via ancestor root & source_roots.
        self.assertEqual(
            [(s["path"], s["kind"], s["answer"]) for s in self.sites(vid, "app.src.mod.job")],
            [
                ("app/conf/job.yaml", "source_path", "unknown"),
                ("app/conf/job.yaml", "name_in_text", "reaches"),
            ],
        )
        with tempfile.TemporaryDirectory() as sr_dir:
            sr_path = Path(sr_dir)
            (sr_path / "app/src").mkdir(parents=True)
            (sr_path / "app/conf").mkdir(parents=True)
            (sr_path / "app/src/mod.py").write_text("def job(): pass\n")
            (sr_path / "app/conf/job.yaml").write_text(
                "entry:\n  script: mod.py\n  target: mod.job\n"
            )
            sr_view = self.call("open", root=sr_dir, source_roots=["app/src"])["view"]
            self.assertEqual(
                [
                    (s["path"], s["kind"], s["answer"])
                    for s in self.sites(sr_view, "mod.job")
                ],
                [
                    ("app/conf/job.yaml", "source_path", "unknown"),
                    ("app/conf/job.yaml", "name_in_text", "reaches"),
                ],
            )
        # Diamond super() inside B.make is tainted; stacked @lru_cache+@contextmanager
        # preserves Item while untyped decorators stay unknown.
        self.assertEqual(
            {(s["owner"], s["answer"]) for s in self.sites(vid, "diamond.Item.draw")},
            {
                ("diamond.coop", "unknown"),
                ("diamond.use_cm", "reaches"),
                ("diamond.use_untyped_cm", "unknown"),
            },
        )

    def test_ts_and_rust_resolution_fixes(self):
        """Cover TS #methods/generics/Map/utils and Rust traits/.await/?/tuples."""
        view = self.call(
            "view",
            base=self.empty,
            files={
                "ts_app.ts": (
                    "export class Circle { draw(): void {} }\n"
                    "export class Service {\n"
                    "    #secret(): void {}\n"
                    "    run(): void { this.#secret() }\n"
                    "}\n"
                    "export class Box<T> { val: T; constructor(v: T) { this.val = v } }\n"
                    "export function makeBox<T>(v: T): Box<T> { return new Box<T>(v) }\n"
                    "export function takeMap(\n"
                    "    m: Map<string, Circle>,\n"
                    "    rm: ReadonlyMap<string, Circle>,\n"
                    "    ro: Readonly<Circle>,\n"
                    "    nn: NonNullable<Circle | null>,\n"
                    "    aw: Awaited<Promise<Circle>>,\n"
                    ") {\n"
                    "    m.get('k').draw();\n"
                    "    rm.get('k').draw();\n"
                    "    ro.draw();\n"
                    "    nn.draw();\n"
                    "    aw.draw();\n"
                    "    new Box<Circle>(nn);\n"
                    "    makeBox<Circle>(nn);\n"
                    "}\n"
                ),
                "store.rs": "pub struct Local;\nimpl Local { pub fn touch(&self) {} }\n",
                "types.rs": "pub type Active = crate::store::Local;\n",
                "traits.rs": (
                    "pub trait TraitA { fn run(&self); }\n"
                    "pub trait TraitB { fn run(&self); }\n"
                    "pub struct Worker;\n"
                    "impl Worker { pub fn run(&self) {} }\n"
                    "impl TraitA for Worker { fn run(&self) {} }\n"
                    "impl TraitB for Worker { fn run(&self) {} }\n"
                    "pub fn use_all(a: &dyn TraitA, b: &dyn TraitB, w: &Worker) {\n"
                    "    a.run();\n"
                    "    b.run();\n"
                    "    w.run();\n"
                    "    TraitA::run(w);\n"
                    "    Worker::run(w);\n"
                    "}\n"
                    "pub trait Render { fn render(&self); }\n"
                    "pub struct Node;\n"
                    "impl Render for Node { fn render(&self) {} }\n"
                    "pub fn render_sync<T: Render + Send + Sync>(x: &T) { x.render(); }\n"
                    "pub fn via_alias(a: crate::types::Active) { a.touch(); }\n"
                    "pub struct Target;\n"
                    "impl Target { pub fn hit(&self) {} }\n"
                    "async fn get_res() -> Result<Target, ()> { Err(()) }\n"
                    "fn get_opt() -> Option<Target> { None }\n"
                    "pub async fn use_res() -> Result<(), ()> {\n"
                    "    get_res().await?.hit();\n"
                    "    get_opt().unwrap().hit();\n"
                    "    get_opt().expect(\"missing\").hit();\n"
                    "    Ok(())\n"
                    "}\n"
                ),
            },
        )
        self.assertEqual(view["coverage_gaps"], [])
        vid = view["view"]
        # Service.#secret must NOT have `#secret` stripped as duplicate suffix!
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in self.sites(vid, "ts_app.Service.#secret")],
            [("ts_app.Service.run", "reaches")],
        )
        self.assertEqual(
            {(s["owner"], s["answer"]) for s in self.sites(vid, "ts_app.Circle.draw")},
            {("ts_app.takeMap", "reaches")},
        )
        self.assertEqual(len(self.sites(vid, "ts_app.Circle.draw")), 5)
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in self.sites(vid, "ts_app.Box.constructor")],
            [("ts_app.makeBox", "reaches"), ("ts_app.takeMap", "reaches")],
        )
        # Rust multi-trait + inherent collision: TraitA/TraitB/inherent do not clobber each other!
        self.assertEqual(
            {(s["expression"], s["answer"]) for s in self.sites(vid, "crate.traits.Worker.run")},
            {
                ("a.run", "ruled_out"),
                ("b.run", "ruled_out"),
                ("w.run", "reaches"),
                ("TraitA.run", "ruled_out"),
                ("Worker.run", "reaches"),
            },
        )
        self.assertEqual(
            {(s["expression"], s["answer"]) for s in self.sites(vid, "crate.traits.TraitA.run")},
            {
                ("a.run", "reaches"),
                ("b.run", "ruled_out"),
                ("w.run", "ruled_out"),
                ("TraitA.run", "reaches"),
                ("Worker.run", "ruled_out"),
            },
        )
        self.assertEqual(
            {
                (s["expression"], s["answer"])
                for s in self.sites(vid, "crate.traits.Worker.run#2")
                if s["kind"] == "call"
            },
            {
                ("a.run", "covered"),
                ("b.run", "ruled_out"),
                ("w.run", "unknown"),
                ("TraitA.run", "covered"),
                ("Worker.run", "reaches"),
            },
        )
        # + Send + Sync marker bounds must not degrade render() to unknown or ruled_out!
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in self.sites(vid, "crate.traits.Node.render")],
            [("crate.traits.render_sync", "covered")],
        )
        # Cross-module `type Active = crate::store::Local` + `.await?` + `.unwrap()`/`.expect()`!
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in self.sites(vid, "crate.store.Local.touch")],
            [("crate.traits.via_alias", "reaches")],
        )
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in self.sites(vid, "crate.traits.Target.hit")],
            [
                ("crate.traits.use_res", "reaches"),
                ("crate.traits.use_res", "reaches"),
                ("crate.traits.use_res", "reaches"),
            ],
        )

    def test_core_ir_and_soundness_regressions(self):
        """Verify View::refresh parity, decorated factories, Rust traits, PEP 562, and PyO3."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            files = {
                "proto.py": (
                    "from typing import Protocol\n"
                    "class Named(Protocol):\n"
                    "    label: str\n"
                    "class Item:\n"
                    "    @property\n"
                    "    def label(self) -> str: return 'a'\n"
                    "class Dup:\n"
                    "    def go(self): pass\n"
                    "def use(x: Named): return x.label\n"
                    "def send(): return use(Item())\n"
                ),
                "other.py": "class Dup:\n    def go(self): pass\n",
                "ops.py": (
                    "class Op:\n"
                    "    def __call__(self, x: int) -> int: return x\n"
                    "def wrap(f): return f\n"
                    "@wrap\n"
                    "def make_op() -> Op: return Op()\n"
                    "class Factory:\n"
                    "    @wrap\n"
                    "    def make_op(self) -> Op: return Op()\n"
                    "def run_ops(fac: Factory):\n"
                    "    op = make_op()\n"
                    "    op(1)\n"
                    "    fac.make_op()(2)\n"
                ),
                "inst.py": (
                    "class Foo:\n"
                    "    def __init__(self): pass\n"
                    "xs = [Foo()]\n"
                    "def bad_call(): return xs[0]()\n"
                ),
                "pkg/__init__.py": "def __getattr__(name: str): return name\n",
                "reexp.py": "import pkg as p\n",
                "caller.py": "from reexp import p\ndef grab(): return p.lazy_item\n",
                "lib.rs": (
                    "pub trait Draw { fn draw(&self); }\n"
                    "pub trait SubDraw: Draw { fn draw(&self); }\n"
                    "pub trait Extra {}\n"
                    "pub struct A;\n"
                    "pub struct B;\n"
                    "impl Draw for A { fn draw(&self) {} }\n"
                    "impl Draw for B { fn draw(&self) {} }\n"
                    "impl SubDraw for B { fn draw(&self) {} }\n"
                    "impl Extra for A {}\n"
                    "pub fn use_dyn(x: &(dyn Draw + Extra)) { x.draw(); }\n"
                    "pub fn use_sub(x: &dyn SubDraw) { x.draw(); }\n"
                ),
                "pyo3_mod.rs": (
                    "use pyo3::prelude::*;\n"
                    "#[pyclass]\n"
                    "pub struct Id;\n"
                    "#[pymethods]\n"
                    "impl Id {\n"
                    "    #[new]\n"
                    "    pub fn new() -> Self { Id }\n"
                    "}\n"
                    "#[pymodule]\n"
                    "fn native(m: &Bound<'_, PyModule>) -> PyResult<()> {\n"
                    "    m.add_class::<Id>()?;\n"
                    "    Ok(())\n"
                    "}\n"
                ),
                "py_use.py": (
                    "from native import Id\n"
                    "def get_node_id(): return 1\n"
                    "def caller():\n"
                    "    fn_ref = get_node_id\n"
                    "    return fn_ref()\n"
                ),
            }
            for rel, content in files.items():
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            settings = {"declared_bindings": [{"provider": "Dup", "protocol": "Named"}]}
            base = self.call("open", root=folder, **settings)
            # Body-only edit triggers View::refresh; ambiguity gap & @property witness must survive.
            refreshed = self.call(
                "view",
                base=base["view"],
                files={"proto.py": files["proto.py"].replace("'a'", "'b'")},
                **settings,
            )
            self.assertEqual(base["coverage_gaps"], refreshed["coverage_gaps"])
            self.assertTrue(
                any("ambiguous" in g.get("cause", "") for g in refreshed["coverage_gaps"]),
                refreshed["coverage_gaps"],
            )
            vid = refreshed["view"]
            obs = {
                (o["implementation"], o["declaration"])
                for o in self.call("bindings", view=vid)["obligations"]
            }
            self.assertIn(("proto.Item.label", "proto.Named.label"), obs)
            # Decorated factory calls `op = make_op(); op(1)` and `fac.make_op()(2)` stay visible
            # (as `unknown`, never falsely `ruled_out`, because `@wrap` is an unknown decorator).
            op_hits = [
                (s["expression"], s["answer"])
                for s in self.sites(vid, "ops.Op.__call__")
                if s["owner"] == "ops.run_ops"
            ]
            self.assertIn(("op", "unknown"), op_hits)
            self.assertIn(("fac.make_op()", "unknown"), op_hits)
            # Instance list `xs = [Foo()]; xs[0]()` must NOT falsely reach Foo.__init__.
            init_hits = [
                (s["owner"], s["answer"])
                for s in self.sites(vid, "inst.Foo.__init__")
                if s["owner"] == "inst.bad_call"
            ]
            self.assertFalse(any(ans == "reaches" for _, ans in init_hits), init_hits)
            # PEP 562 via re-exported module alias touches pkg.__getattr__.
            self.assertTrue(
                any(s["owner"] == "caller.grab" for s in self.sites(vid, "pkg.__getattr__"))
            )
            # Rust `dyn Draw + Extra` keeps A.draw covered; A.draw does NOT match SubDraw.
            a_hits = {
                (s["owner"], s["answer"]) for s in self.sites(vid, "crate.A.draw")
            }
            self.assertIn(("crate.use_dyn", "covered"), a_hits)
            self.assertNotIn(("crate.use_sub", "covered"), a_hits)
            # PyO3 class `Id` must NOT substring-match `get_node_id`.
            id_hits = [
                s for s in self.sites(vid, "crate.pyo3_mod.Id.new") if s["owner"] == "py_use.caller"
            ]
            self.assertEqual(id_hits, [])


if __name__ == "__main__":
    unittest.main()
