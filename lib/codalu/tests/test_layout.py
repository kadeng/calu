"""Exercise explicit project roots and scopes in synthetic checkouts.

The tests write files to temporary directories and start local workers. They
never import fixture modules or ask an editor to discover project settings.
"""

import tempfile
from pathlib import Path

from scenario import BINARY, Scenario, Worker, write_files


def project(name, **settings):
    """Describe a synthetic project with its own source and test directories.

    Args:
        name: Both the project ID and its checkout-relative directory.
        settings: Other project settings, such as dependencies or search roots.

    Returns:
        Configuration for open with src and tests as the import roots.
    """
    return dict(name=name, root=name, source_roots=["src"], test_roots=["tests"], **settings)


class Layout(Scenario):
    """Verify multi-project layout rules across four indexing modes and direct worker calls."""

    def test_exact_bytes(self):
        """Preserve CRLF and multibyte characters between disk and overlay snapshots."""
        source = 'def save(): return 1\r\ndef run(): print("mañana"); save()\r\n'
        edited = source.replace("mañana", "明日")
        result = self.compare({"app.py": source}, {"app.py": edited}, ["app.save"])
        self.assertEqual(result.diff["candidates"], ["app.run"])
        for old, contents in [(True, source), (False, edited)]:
            (site,) = result.sites("app.save", old=old, kind="call", answer="reaches")
            self.assertEqual(site["start"], contents.encode().rindex(b"save()"))
            self.assertEqual(site["line"], 2)

    def test_checkout_relative_options(self):
        """Resolve stubs from the checkout and include all callers under a dot root.

        The temporary workers run outside this fixture's root. Neither the
        import nor the caller should depend on their working directory.
        """
        files = {
            "src/main.py": "from vendor import Base\nclass Local(Base):\n    def run(self): pass",
            "tests/client.py": "from main import Local\ndef check(x: Local): x.run()",
            "stubs/vendor.pyi": "class Base:\n    def run(self): ...",
        }
        target = "main.Local.run"
        r = self.compare(
            files,
            {"src/main.py": files["src/main.py"].replace("pass", "return 1")},
            [target],
            settings={
                "analysis": ["src", "tests"],
                "source_roots": ["src"],
                "test_roots": ["tests"],
                "judgement": ["."],
                "search_roots": ["stubs"],
            },
        )
        self.assert_calls(r, target, [("client.check", "reaches")])
        self.assertIn((target, "vendor.Base.run"), r.obligations())

    def test_isolated_packages(self):
        """An import of store in one project cannot read a sibling project's store."""
        files = {}
        for root in ("a", "b"):
            files.update(
                {
                    root + "/src/store.py": "def save(): return 1",
                    root + "/tests/check.py": "from store import save\ndef run(): return save()",
                    root + "/vendor/store.py": "def save(): return 3",
                }
            )
        paths = ["a/src/store.py", "a/tests/check.py"]
        target = "a::store.save"
        review = self.compare(
            files,
            {paths[0]: "def save(): return 2"},
            [target],
            outline=paths,
            settings={"projects": [project("a"), project("b")]},
        )
        self.assertEqual(review.diff["candidates"], [target])
        self.assert_calls(
            review, target, [("a::check.run", "reaches"), ("b::check.run", "ruled_out")]
        )
        self.assertEqual(review.outlines[paths[0]]["project"], "a")
        self.assertEqual(review.outlines[paths[0]]["root_kind"], "source")
        self.assertEqual(review.outlines[paths[1]]["root_kind"], "test")

    def test_dependency_between_projects(self):
        """Only declared project dependencies can supply an absolute import."""
        files = {
            "lib/src/model.py": "class Writer:\n    def save(self): pass",
            "app/src/main.py": "from model import Writer\ndef run(w: Writer): w.save()",
        }
        result = self.compare(
            files,
            {"lib/src/model.py": files["lib/src/model.py"].replace("pass", "return 1")},
            ["lib::model.Writer.save"],
            settings={"projects": [project("lib"), project("app", depends_on=["lib"])]},
        )
        self.assert_calls(result, "lib::model.Writer.save", [("app::main.run", "reaches")])

    def test_ambiguous_dependency(self):
        """Two declared providers produce a gap instead of a directory-order choice."""
        files = {
            "left/src/log.py": "def record(): return 'a'",
            "right/src/log.py": "def record(): return 'b'",
            "app/src/main.py": "from log import record\ndef run(): record()",
        }
        settings = {
            "projects": [
                project("right"),
                project("left"),
                project("app", depends_on=["right", "left"]),
            ]
        }
        r = self.compare(
            files,
            {"left/src/log.py": "def record(): return 'c'"},
            ["left::log.record", "right::log.record"],
            settings=settings,
            gaps=["app/src/main.py"],
        )
        for target in ("left::log.record", "right::log.record"):
            self.assert_calls(r, target, [("app::main.run", "unknown")])

    def test_package_and_test_roots(self):
        """A test imports through the project's package initializer and source root."""
        files = {
            "api/src/shop/__init__.py": "from .backend import upload",
            "api/src/shop/backend.py": "def upload(): pass",
            "api/tests/check.py": "from shop import upload\ndef check(): upload()",
        }
        target = "api::shop.backend.upload"
        r = self.compare(
            files,
            {"api/src/shop/backend.py": "def upload(): return 1"},
            [target],
            settings={"projects": [project("api")], "judgement": ["api/tests"]},
        )
        self.assert_calls(r, target, [("api::check.check", "reaches")])

    def test_crate_roots(self):
        """Local crate paths are relative to each project's Rust root."""
        files = {
            k + "/src/" + name: body
            for k in ("a", "b")
            for name, body in (
                ("lib.rs", "mod sink; pub fn run() { crate::sink::save(); }"),
                ("sink.rs", "pub fn save() {}"),
            )
        }
        target = "a::crate.sink.save"
        r = self.compare(
            files,
            {"a/src/sink.rs": "pub fn save() { let n=1; }"},
            [target],
            settings={"projects": [project("a"), project("b")]},
        )
        self.assert_calls(r, target, [("a::crate.run", "reaches"), ("b::crate.run", "ruled_out")])

    def test_rust_workspace(self):
        """Keep a library, its binary, a client crate and an integration test distinct.

        The library re-exports a function under the same name as a module.
        The binary declares its own function with that spelling. Every
        qualified call must still follow the right import or crate root.
        """
        files = {
            "file-io/src/lib.rs": "mod load; pub use load::{load, Options};",
            "file-io/src/load.rs": "pub struct Options; pub fn load() {}",
            "file-io/src/main.rs": """
use file_io::load as read;
fn load() {}
fn main() { read(); crate::load(); }
""",
            "file-io/tests/load.rs": "use file_io::load; fn check() { load(); }",
            "app/src/lib.rs": """
use file_io::{load as fetch, Options};
fn run() { fetch(); file_io::load(); }
""",
            "other/src/lib.rs": "fn run() { file_io::load(); }",
        }
        target = "file-io::crate.load.load"
        binary = "file-io::binary.load"
        r = self.compare(
            files,
            {"file-io/src/load.rs": files["file-io/src/load.rs"].replace("{}", "{ return; }")},
            [target, binary],
            settings={
                "projects": [
                    project("file-io"),
                    project("app", depends_on=["file-io"]),
                    project("other"),
                ]
            },
            inspect=["app::crate.run"],
        )
        self.assertCountEqual(
            [h["owner"] for h in r.sites(target, kind="call", answer="reaches")],
            [
                "file-io::binary.main",
                "file-io::tests.load.check",
                "app::crate.run",
                "app::crate.run",
            ],
        )
        self.assertTrue(r.sites(target, owner="other::crate.run", answer="unknown"))
        self.assertEqual(
            [s["expression"] for s in r.sites(binary, kind="call", answer="reaches")],
            ["crate.load"],
        )

    def test_nested_rust_reexport(self):
        """Resolve a bare child import relative to mod.rs before looking at the crate root."""
        files = {
            "io/src/lib.rs": "mod join; pub mod reports;",
            "io/src/join.rs": "pub fn merge() {}",
            "io/src/reports/mod.rs": "mod join; pub use join::merge;",
            "io/src/reports/join.rs": "pub fn merge() {}",
            "io/tests/check.rs": "use io::reports::merge; fn test() { merge(); }",
        }
        target = "io::crate.reports.join.merge"
        top = "io::crate.join.merge"
        r = self.compare(
            files,
            {"io/src/reports/mod.rs": "mod join; pub use crate::join::merge;"},
            [target, top],
            settings={"projects": [project("io")]},
        )
        for name, old in [(target, True), (top, False)]:
            self.assertTrue(r.sites(name, old=old, owner="io::tests.check.test", answer="reaches"))
            self.assertTrue(
                r.sites(name, old=not old, owner="io::tests.check.test", answer="ruled_out")
            )
            self.assertIn(name, r.diff["candidates"])

    def test_remove_rust_library(self):
        """The remaining main.rs becomes the crate root even on an incremental refresh."""
        r = self.compare(
            {"lib.rs": "pub fn run() {}", "main.rs": "fn run() {} fn main() { crate::run(); }"},
            {"lib.rs": None},
            ["crate.run", "binary.run"],
        )
        self.assertTrue(r.sites("binary.run", old=True, owner="binary.main", answer="reaches"))
        self.assertTrue(r.sites("crate.run", owner="crate.main", answer="reaches"))

    def test_project_stubs(self):
        """Two projects can depend on different versions of the same external package.

        Writes separate stub files into two extra temporary directories outside
        the checkout root and assigns each as a project's ``search_roots``.
        """
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            write_files(Path(a), {"vendor.pyi": "class Base:\n    def run(self): ..."})
            write_files(Path(b), {"vendor.pyi": "class Base:\n    def build(self): ..."})
            files = {
                f"{k}/src/main.py": (
                    "from vendor import Base\nclass Local(Base):\n    def run(self): pass"
                )
                for k in ("a", "b")
            }
            r = self.compare(
                files,
                {"a/src/main.py": files["a/src/main.py"].replace("pass", "return 1")},
                ["a::main.Local.run"],
                settings={
                    "projects": [project("a", search_roots=[a]), project("b", search_roots=[b])]
                },
            )
            self.assertEqual(r.obligations(), {("a::main.Local.run", "a::vendor.Base.run")})

    def test_text_names(self):
        """A qualified string names a module even if a local variable shadows its name.

        The YAML loader and a project using a dependent library see the
        same import paths in all four versions of the temporary checkout.
        """
        target = "lib::app.run"
        files = {
            "lib/src/app.py": "def run(): pass",
            "app/src/conf.yml": "task: {_target_: app:run}",
            "app/src/client.py": 'def entry(app): return "app:run"',
            "app/src/style.ts": 'export function entry(app: string) { return "app:run" }',
            "other/src/app.py": "def run(): pass",
            "other/src/conf.yml": "task: {_target_: app.run}",
        }
        result = self.compare(
            files,
            {"lib/src/app.py": "def run(): return 1"},
            [target],
            settings={
                "projects": [project("app", depends_on=["lib"]), project("lib"), project("other")]
            },
        )
        self.assertEqual(
            sorted(s["path"] for s in result.sites(target, kind="name_in_text", answer="reaches")),
            ["app/src/client.py", "app/src/conf.yml", "app/src/style.ts"],
        )

    def test_project_library_contracts(self):
        """Recognize library idioms after qualifying the stub with a project name."""
        source = """from torch.nn import Module
from contextlib import closing as managed
from copy import copy as clone
class Model(Module):
    def forward(self, x): return x
    def close(self): pass
def predict(m: Model, x):
    other = clone(m)
    with managed(other):
        return other(x)
"""
        forward = "app::main.Model.forward"
        close = "app::main.Model.close"
        files = {
            "app/src/main.py": source,
            "app/stubs/torch/nn/__init__.pyi": (
                "class Module:\n    def forward(self, x): ...\n    def __call__(self, *args): ..."
            ),
            "app/stubs/contextlib.pyi": "def closing(obj): ...",
            "app/stubs/copy.pyi": "def copy(obj): ...",
        }
        result = self.compare(
            files,
            {"app/src/main.py": source.replace("return x", "return x + 1")},
            [forward, close],
            settings={"projects": [project("app", search_roots=["stubs"])]},
        )
        self.assertEqual(
            result.answers(forward, expression="other"), {"app::main.predict": "reaches"}
        )
        self.assertEqual(
            result.answers(close, expression="managed"), {"app::main.predict": "reaches"}
        )

    def test_qualified_suffix(self):
        """The unprefixed module and name suffice only when they are unique."""
        write_files(self.root, {"a/src/main.py": "def run(): pass"})
        with Worker(BINARY) as worker:
            first = worker.call("open", root=str(self.root), projects=[project("a"), project("b")])
            found = worker.call("unit", view=first["view"], target="main.run")
            self.assertEqual(found["definition"]["id"], "a::main.run")
            second = worker.call(
                "view", base=first["view"], files={"b/src/main.py": "def run(): pass"}
            )
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                worker.call("unit", view=second["view"], target="main.run")

    def test_dependency_refresh(self):
        """A disk refresh must notice a changed stub even after a body-only overlay.

        Write two versions of the stub in a temporary directory. The overlay
        keeps the declaration seen by its base. A disk scan must reread it.
        """
        app = "from vendor import Base\nclass Local(Base):\n    def run(self): pass"
        main = "app/src/main.py"
        stub = "app/stubs/vendor.pyi"
        write_files(self.root, {main: app, stub: "class Base:\n    def run(self): ..."})
        with Worker(BINARY) as worker:
            before = worker.call(
                "open", root=str(self.root), projects=[project("app", search_roots=["stubs"])]
            )["view"]
            write_files(self.root, {stub: "class Base:\n    def fly(self): ..."})
            overlay = worker.call("view", base=before, files={main: app + "\n"})["view"]
            write_files(self.root, {main: app + "\n"})
            disk = worker.call("view", base=overlay)["view"]
            for view, expected in ((before, 1), (overlay, 1), (disk, 0)):
                rows = worker.call("bindings", view=view, target="app::main.Local.run")
                self.assertEqual(len(rows["obligations"]), expected)

    def test_imported_submodule_changes(self):
        """Switching the imported submodule must invalidate links even if both bind vendor."""
        app = "import vendor.first\ndef show(): vendor.first.run()"
        files = {
            "app/src/main.py": app,
            "app/stubs/vendor/__init__.pyi": "",
            "app/stubs/vendor/first.pyi": "def run(): ...",
            "app/stubs/vendor/second.pyi": "def run(): ...",
        }
        original = "app::vendor.first.run"
        replacement = "app::vendor.second.run"
        result = self.compare(
            files,
            {"app/src/main.py": app.replace("first", "second")},
            [original, replacement],
            settings={"projects": [project("app", search_roots=["stubs"])]},
        )
        self.assertEqual(
            result.answers(original, old=True, kind="call"), {"app::main.show": "reaches"}
        )
        self.assertEqual(result.answers(replacement, kind="call"), {"app::main.show": "reaches"})

    def test_nested_project(self):
        """A more specific root wins. Exclusions apply to overlays as well as disk scans."""
        write_files(
            self.root,
            {
                "src/a.py": "def a(): pass",
                "src/lib/sub.py": "def b(): pass",
                "src/ignored/conflict.py": "def incomplete(",
            },
        )
        with Worker(BINARY) as w:
            snap = w.call(
                "open",
                root=str(self.root),
                projects=[{"name": "outer", "root": "."}, {"name": "inner", "root": "src/lib"}],
                exclude=["src/ignored"],
            )
            self.assertEqual(snap["coverage_gaps"], [])
            self.assertEqual(snap["files"], 2)
            self.assertEqual(
                w.call("outline", view=snap["view"], path="src/lib/sub.py")["module"], "inner::sub"
            )
            with self.assertRaises(ValueError):
                w.call("view", base=snap["view"], files={"src/ignored/conflict.py": ""})

    def test_hidden_and_gitignored_worktrees_excluded(self):
        """Explicitly excluded worktree and build directories do not pollute the checkout.

        Passes ``exclude=[".worktrees", "build"]`` so stale copies and syntax
        errors inside those directories neither add callers nor create gaps.
        """
        files = {
            "src/storage.py": "def save(x: int) -> int:\n    return x\n",
            "src/app.py": "from storage import save\ndef run() -> int:\n    return save(1)\n",
            ".worktrees/feature-a/.git": "gitdir: ../../.git/worktrees/feature-a\n",
            ".worktrees/feature-a/src/storage.py": "def save(x: int) -> int:\n    return x + 1\n",
            ".worktrees/feature-a/src/app.py": (
                "from storage import save\n"
                "def stale_worktree_caller() -> int:\n"
                "    return save(2)\n"
            ),
            ".worktrees/feature-a/src/broken.py": "def broken(\n",
            "build/generated.py": "from storage import save\ndef gen(): return save(3)\n",
        }
        r = self.compare(
            files,
            {"src/storage.py": "def save(x: int) -> int:\n    return x + 10\n"},
            ["storage.save"],
            settings={
                "source_roots": ["src"],
                "exclude": [".worktrees", "build"],
            },
        )
        self.assertEqual(r.bindings[False]["coverage_gaps"], [])
        self.assert_calls(r, "storage.save", [("app.run", "reaches")])

    def test_invalid_layout(self):
        """Reject paths outside the checkout, unknown projects and tied roots."""
        with Worker(BINARY) as w:
            for projects in [
                [project("a"), project("a")],
                [{"name": "first", "root": "a"}, {"name": "second", "root": "a"}],
                [{"name": "outside", "root": "../other"}],
                [project("a", depends_on=["other"])],
            ]:
                with self.assertRaises(ValueError):
                    w.call("open", root=str(self.root), projects=projects)
