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
    """Check that disk, overlay and restarted views resolve the same projects."""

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

    def test_project_stubs(self):
        """Two projects can depend on different versions of the same external package."""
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
