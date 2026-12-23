"""Exercise explicit project roots and scopes in synthetic checkouts.

The tests write files to temporary directories and start local workers. They
never import fixture modules or ask an editor to discover project settings.
"""

import json
import os
import subprocess
import tempfile
import time
import unittest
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
        target = "main.Local.run"
        r = self.compare_scenario(
            "config/checkout_relative_options",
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
        settings = {
            "projects": [
                project("right"),
                project("left"),
                project("app", depends_on=["right", "left"]),
            ]
        }
        r = self.compare_scenario(
            "cross-language/ambiguous_dependency",
            ["left::log.record", "right::log.record"],
            settings=settings,
            gaps=["app/src/main.py"],
        )
        for target in ("left::log.record", "right::log.record"):
            self.assert_calls(r, target, [("app::main.run", "unknown")])

    def test_package_and_test_roots(self):
        """A test imports through the project's package initializer and source root."""
        target = "api::shop.backend.upload"
        r = self.compare_scenario(
            "cross-language/package_and_test_roots",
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
        target = "file-io::crate.load.load"
        binary = "file-io::binary.load"
        r = self.compare_scenario(
            "cross-language/rust_workspace",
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
        target = "io::crate.reports.join.merge"
        top = "io::crate.join.merge"
        r = self.compare_scenario(
            "cross-language/nested_rust_reexport",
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
        result = self.compare_scenario(
            "config/text_names",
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
        forward = "app::main.Model.forward"
        close = "app::main.Model.close"
        result = self.compare_scenario(
            "cross-language/project_library_contracts",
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
        original = "app::vendor.first.run"
        replacement = "app::vendor.second.run"
        result = self.compare_scenario(
            "cross-language/imported_submodule_changes",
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

    def test_scopes_listed_file_by_file(self):
        """A scope that names single files reads and reports exactly those files.

        ``analysis`` mixes two files and a directory. A file beside the listed
        ones is not read, also when it lies in a listed file's directory. An
        entry covers a path component by component: ``src/app`` in
        ``judgement`` leaves out a caller in ``src/app2``, which is read
        because ``analysis`` lists it.
        """
        listed = ["src/app/store.py", "src/app/client.py", "src/app/sub", "src/app2/client.py"]
        target = "app.store.save"
        calls = {
            "app.client.run": "reaches",
            "app.sub.deep.deep": "reaches",
            "app2.client.other": "reaches",
        }
        for judgement, owners in [
            (None, ["app.client.run", "app.sub.deep.deep", "app2.client.other"]),
            (["src/app"], ["app.client.run", "app.sub.deep.deep"]),
            (["src/app/sub/deep.py", "src/app2"], ["app.sub.deep.deep", "app2.client.other"]),
        ]:
            settings = {"analysis": listed, "source_roots": ["src"]}
            if judgement is not None:
                settings["judgement"] = judgement
            with self.subTest(judgement=judgement):
                r = self.compare_scenario(
                    "config/scopes_listed_file_by_file", [target], settings=settings
                )
                # The unparseable file is not listed, so nothing reports it.
                self.assertEqual(r.bindings[False]["coverage_gaps"], [])
                self.assert_calls(r, target, [(owner, calls[owner]) for owner in owners])

    def test_invalid_layout(self):
        """Reject paths outside the checkout, unknown projects and tied roots."""
        with Worker(BINARY) as w:
            for projects in [
                [project("a"), project("a")],
                [{"name": "first", "root": "a"}, {"name": "second", "root": "a"}],
                [{"name": "outside", "root": "../other"}],
                [project("a", depends_on=["other"])],
                [project("a", depends_on=["a"])],
                [project("a", depends_on=["b"]), project("b", depends_on=["a"])],
            ]:
                with self.assertRaises(ValueError):
                    w.call("open", root=str(self.root), projects=projects)

    def test_overlay_seed_project_refs(self):
        """Restore external submodule and lazy re-export dependencies in overlays."""
        stubs = {
            "stubs/vendor/__init__.pyi": (
                "from ._a import BaseA as BaseA\nfrom ._b import BaseB as BaseB\n"
            ),
            "stubs/vendor/_a.pyi": "class BaseA:\n    def fa(self) -> None: ...\n",
            "stubs/vendor/_b.pyi": "class BaseB:\n    def fb(self) -> None: ...\n",
            "stubs/vendor/sub.pyi": "class Base:\n    def run(self) -> None: ...\n",
        }
        before = {
            **stubs,
            "app.py": (
                "import vendor\nclass LocalA(vendor.BaseA):\n    def fa(self) -> None: pass\n"
            ),
        }
        edited = {
            "app.py": (
                "import vendor\n"
                "class LocalA(vendor.BaseA):\n"
                "    def fa(self) -> None: pass\n"
                "class LocalB(vendor.BaseB):\n"
                "    def fb(self) -> None: pass\n"
                "class Local(vendor.sub.Base):\n"
                "    def run(self) -> None: pass\n"
                "def caller(x: vendor.sub.Base) -> None:\n"
                "    x.run()\n"
            )
        }
        r = self.compare(
            before,
            edited,
            ["vendor._b.BaseB.fb", "vendor.sub.Base.run"],
            settings={"search_roots": ["stubs"], "exclude": ["stubs"]},
        )
        self.assertIn(("app.LocalB.fb", "vendor._b.BaseB.fb"), r.obligations())
        self.assertIn(("app.Local.run", "vendor.sub.Base.run"), r.obligations())
        self.assertEqual(r.answers("vendor.sub.Base.run"), {"app.caller": "reaches"})

    def test_overlay_ts_value_aliases(self):
        """Restore TypeScript value_aliases re-exports incrementally in overlay views."""
        ts_rev = self.compare_scenario("cross-language/overlay_ts_value_aliases", ["impl.run"])
        self.assertEqual(
            sorted((s["owner"], s["kind"], s["answer"]) for s in ts_rev.sites("impl.run")),
            [
                ("barrel", "reference", "reaches"),
                ("main.invoke", "call", "reaches"),
            ],
        )

    def test_tsconfig_extends_and_references_non_tsconfig_json(self):
        """Retain raw_config for non-tsconfig JSON files via tsconfig extends and references."""
        files = {
            "tsconfig.json": json.dumps(
                {"files": [], "references": [{"path": "./configs/app_ref.json"}]}
            ),
            "configs/app_ref.json": json.dumps(
                {"extends": "./base.json", "include": ["../src/**/*"]}
            ),
            "configs/base.json": (
                "// shared aliases (baseUrl is relative to configs/)\n"
                '{"compilerOptions": {"baseUrl": "..", "paths": {"@app/*": ["src/*"]}}}\n'
            ),
            "src/util.ts": "export function ping(): number { return 1; }\n",
            "src/app.ts": (
                "import { ping } from '@app/util';\n"
                "export function run(): number { return ping(); }\n"
            ),
        }
        r = self.compare(
            files,
            {"src/util.ts": "export function ping(): number { return 2; }\n"},
            ["src.util.ping"],
        )
        self.assertEqual(
            sorted((s["owner"], s["kind"], s["answer"]) for s in r.sites("src.util.ping")),
            [("src.app.run", "call", "reaches")],
        )

    def test_rust_ambiguous_path_mount_emits_gap(self):
        """Emit an explicit coverage gap when one #[path] file with super:: has two parents."""
        r = self.compare_scenario(
            "cross-language/rust_ambiguous_path_mount_emits_gap",
            ["crate.top"],
            gaps={"src/shared.rs": "ambiguous Rust module mount"},
        )
        self.assertEqual(r.sites("crate.top", answer="reaches"), [])

    def test_exclude_globs(self):
        """Apply glob patterns in exclude across both directory scans and overlay validation."""
        r = self.compare_scenario(
            "config/exclude_globs",
            ["src.real.save"],
            settings={"exclude": ["*.gen.py", "**/node_modules", "packages/*/build"]},
        )
        self.assertEqual(
            sorted((s["owner"], s["kind"], s["answer"]) for s in r.sites("src.real.save")),
            [("src.caller.run", "call", "reaches")],
        )
        with Worker(BINARY) as w:
            view = w.call(
                "open",
                root=str(self.root),
                exclude=["*.gen.py", "**/node_modules", "packages/*/build"],
            )["view"]
            for blocked in [
                "src/other.gen.py",
                "web/node_modules/extra.py",
                "packages/core/build/extra.py",
            ]:
                with self.assertRaises(ValueError):
                    w.call("view", base=view, files={blocked: "x = 1\n"})

    def test_symlinks_non_utf8_paths_and_walk_io_gaps(self):
        """Emit explicit coverage gaps for symlinks, non-UTF8 filenames and unreadable dirs."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            outside = Path(folder) / "outside_dir"
            outside.mkdir()
            (outside / "shared.py").write_text("def shared(): return 1\n")
            write_files(
                root,
                {
                    "src/real.py": "def run(): return 1\n",
                    "src/caller.py": "from src.real import run\ndef go(): return run()\n",
                    "ignored.txt": "plain text\n",
                    "skip/hidden.py": "def hidden(): return 1\n",
                },
            )
            os.symlink(root / "src/real.py", root / "src/link_inside.py")
            os.symlink(root / "missing.py", root / "src/broken_link.py")
            os.symlink(outside, root / "src/ext_dir")
            os.symlink(root / "src/real.py", root / "skip/excluded_link.py")
            os.symlink(root / "ignored.txt", root / "note_link.txt")
            with open(os.fsencode(str(root / "src")) + b"/bad_\xff.py", "wb") as handle:
                handle.write(b"def bad_name(): return 1\n")

            locked = root / "locked_dir"
            locked.mkdir()
            chmod_locked = os.geteuid() != 0
            if chmod_locked:
                os.chmod(locked, 0o000)
            try:
                with Worker(BINARY) as w:
                    snap = w.call("open", root=str(root), exclude=["outside_dir", "skip"])
                    by_path = {}
                    for gap in snap["coverage_gaps"]:
                        by_path.setdefault(gap["path"], []).append(gap)
                    self.assertIn("src/link_inside.py", by_path)
                    self.assertEqual(by_path["src/link_inside.py"][0]["cause"], "symlink skipped")
                    self.assertIn("src/broken_link.py", by_path)
                    self.assertIn("src/ext_dir", by_path)
                    self.assertNotIn("skip/excluded_link.py", by_path)
                    self.assertNotIn("note_link.txt", by_path)
                    utf8_gap = [g for p, gs in by_path.items() if "bad_" in p for g in gs]
                    self.assertEqual(utf8_gap[0]["cause"], "non-UTF8 path")
                    if chmod_locked:
                        self.assertIn("locked_dir", by_path)
                        self.assertIn("io", by_path["locked_dir"][0])
                    imp = w.call("impact", view=snap["view"], targets=["src.real.run"])
                    self.assertEqual(
                        sorted((s["owner"], s["answer"]) for s in imp["sites"]),
                        [("src.caller.go", "reaches")],
                    )
                    overlaid = w.call(
                        "view",
                        base=snap["view"],
                        files={"src/real.py": "def run(): return 2\n"},
                    )
                    base_gaps = {
                        (g["path"], g.get("cause") or g.get("io")) for g in snap["coverage_gaps"]
                    }
                    over_gaps = {
                        (g["path"], g.get("cause") or g.get("io"))
                        for g in overlaid["coverage_gaps"]
                    }
                    self.assertEqual(over_gaps, base_gaps)
            finally:
                if chmod_locked:
                    os.chmod(locked, 0o755)

    @unittest.skipUnless(os.name == "posix", "POSIX inode and ctime metadata required")
    def test_unix_stamp_cache_hit_and_full_hash(self):
        """A refresh notices an edit that keeps a file's length and old mtime, by its ctime.

        A further refresh with ``full_hash=True`` gives the same view ID, because no file
        changed. The test doesn't observe whether a refresh reuses a cached stamp.
        """
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            a_py = root / "a.py"
            b_py = root / "b.py"
            write_files(
                root,
                {
                    "a.py": "def one(): return 1\ndef two(): return 2\n",
                    "b.py": "from a import one, two\ndef call(): return one()\n",
                },
            )
            old_ts = time.time() - 10.0
            os.utime(a_py, (old_ts, old_ts))
            os.utime(b_py, (old_ts, old_ts))
            with Worker(BINARY) as w:
                v1 = w.call("open", root=str(root))["view"]
                # Same byte length and preserved mtime (>2s old), but ctime advances.
                b_py.write_bytes(b"from a import one, two\ndef call(): return two()\n")
                os.utime(b_py, (old_ts, old_ts))
                v2 = w.call("view", base=v1)["view"]
                imp = w.call("impact", old=v1, new=v2, targets=["a.two"])
                answers = {
                    (s["view"], s["owner"]): s["answer"]
                    for s in imp["sites"]
                    if s["kind"] == "call"
                }
                self.assertEqual(answers.get((v1, "b.call")), None)
                self.assertEqual(answers.get((v2, "b.call")), "reaches")
                v3 = w.call("view", base=v2, full_hash=True)["view"]
                self.assertEqual(v3, v2)

    def test_rust_binaries_module_links_and_cross_project_config(self):
        """Isolate Rust binary crates, fix child/inline/path super links, and resolve config."""
        before = {
            "my-lib/src/lib.rs": "pub struct A;\nimpl A { pub fn get() {} }\n",
            "app/src/lib.rs": (
                '#[path = "custom/a.rs"]\nmod backend;\n'
                "mod custom;\nmod bar;\nmod foo;\n"
                "pub fn helper() {}\n"
                "pub fn top_fn() {}\n"
                "pub fn only_lib() {}\n"
                "mod child { pub fn f() {} }\n"
                "mod inner {\n"
                "    pub mod child { pub fn f() {} }\n"
                "    use child::f;\n"
                "    pub fn run() { f(); }\n"
                "}\n"
                "mod has_stub {\n"
                '    #[path = "stub.rs"]\n'
                "    mod mock;\n"
                "    use mock::send;\n"
                "    pub fn go() { send(); }\n"
                "}\n"
            ),
            "app/src/custom/mod.rs": "pub fn top_fn() {}\n",
            "app/src/custom/a.rs": "pub fn run_a() { super::top_fn(); }\n",
            "app/src/bar.rs": "pub fn f() {}\n",
            "app/src/foo/bar.rs": "pub fn f() {}\n",
            "app/src/foo.rs": "mod bar;\nuse bar as b;\npub fn c2() { b::f(); }\n",
            "app/src/has_stub/stub.rs": "pub fn send() {}\n",
            "app/src/main.rs": "mod cli;\nfn main() { cli::cmd(); }\n",
            "app/src/cli.rs": "pub fn cmd() { my_lib::A::get(); }\n",
            "app/src/bin/tool.rs": (
                "fn bin_helper() {}\nfn main() { bin_helper(); app::helper(); }\n"
            ),
            "app/src/bin/worker/main.rs": (
                "pub fn worker_only() {}\nfn main() { worker_only(); my_lib::A::get(); }\n"
            ),
            "app/src/conf.json": json.dumps(
                {
                    "a": "my_lib::A::get",
                    "b": "my-lib::A::get",
                    "c": "crate::cli::cmd",
                    "d": "::crate::only_lib",
                    "e": "crate::worker_only",
                }
            ),
        }
        r = self.compare(
            before,
            {"app/src/custom/a.rs": "pub fn run_a() { super::top_fn(); super::top_fn(); }\n"},
            [
                "my-lib::crate.A.get",
                "app::crate.helper",
                "app::bin.tool.bin_helper",
                "app::bin.worker.worker_only",
                "app::binary.cli.cmd",
                "app::crate.only_lib",
                "app::crate.top_fn",
                "app::crate.foo.bar.f",
                "app::crate.inner.child.f",
                "app::crate.has_stub.stub.send",
            ],
            settings={
                "projects": [
                    project("my-lib"),
                    project("app", depends_on=["my-lib"]),
                ]
            },
        )
        self.assertEqual(
            sorted(
                (json.dumps(s["owner"], sort_keys=True), s["kind"], s["answer"])
                for s in r.sites("my-lib::crate.A.get")
            ),
            sorted(
                (json.dumps(owner, sort_keys=True), kind, ans)
                for owner, kind, ans in [
                    ("app::bin.worker.main", "call", "reaches"),
                    ("app::binary.cli.cmd", "call", "reaches"),
                    ({"key_path": "a", "path": "app/src/conf.json"}, "name_in_text", "reaches"),
                    ({"key_path": "b", "path": "app/src/conf.json"}, "name_in_text", "reaches"),
                ]
            ),
        )
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in r.sites("app::crate.helper")],
            [("app::bin.tool.main", "reaches")],
        )
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in r.sites("app::bin.tool.bin_helper")],
            [("app::bin.tool.main", "reaches")],
        )
        self.assertEqual(
            sorted(
                (json.dumps(s["owner"], sort_keys=True), s["answer"])
                for s in r.sites("app::bin.worker.worker_only")
            ),
            sorted(
                (json.dumps(owner, sort_keys=True), ans)
                for owner, ans in [
                    ("app::bin.worker.main", "reaches"),
                    ({"key_path": "e", "path": "app/src/conf.json"}, "reaches"),
                ]
            ),
        )
        self.assertEqual(
            sorted(
                (json.dumps(s["owner"], sort_keys=True), s["answer"])
                for s in r.sites("app::binary.cli.cmd")
            ),
            sorted(
                (json.dumps(owner, sort_keys=True), ans)
                for owner, ans in [
                    ("app::binary.main", "reaches"),
                    ({"key_path": "c", "path": "app/src/conf.json"}, "reaches"),
                ]
            ),
        )
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in r.sites("app::crate.only_lib")],
            [({"key_path": "d", "path": "app/src/conf.json"}, "reaches")],
        )
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in r.sites("app::crate.top_fn", answer="reaches")],
            [("app::crate.custom.a.run_a", "reaches"), ("app::crate.custom.a.run_a", "reaches")],
        )
        self.assertEqual(
            sorted((s["owner"], s["answer"]) for s in r.sites("app::crate.foo.bar.f")),
            [("app::crate.foo.c2", "reaches"), ("app::crate.inner.run", "ruled_out")],
        )
        self.assertEqual(
            sorted((s["owner"], s["answer"]) for s in r.sites("app::crate.inner.child.f")),
            [("app::crate.foo.c2", "ruled_out"), ("app::crate.inner.run", "reaches")],
        )
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in r.sites("app::crate.has_stub.stub.send")],
            [("app::crate.has_stub.go", "reaches")],
        )

    def test_cli_layout_and_overlay_regressions(self):
        """Cover Rust submodules, 2-hop #[path], inline mods, symlinks, and TS overlay parity."""
        files = {
            "src/lib.rs": (
                "pub mod config;\n"
                "mod a {\n"
                "    mod child { pub fn f() {} }\n"
                "    use child::f;\n"
                "    pub fn run_a() { f(); }\n"
                "}\n"
                "mod b {\n"
                "    mod child { pub fn f() {} }\n"
                "    use child::f;\n"
                "    pub fn run_b() { f(); }\n"
                "}\n"
            ),
            "src/config.rs": "pub fn load() -> u32 { 1 }\n",
            "src/main.rs": ("mod cli;\nfn main() { let _ = crate::cli::go(); }\n"),
            "src/cli.rs": "pub fn go() -> u32 { 2 }\n",
            "src/bin/tool.rs": (
                '#[path = "../shared.rs"]\n'
                "mod shared;\n"
                "pub fn tool_fn() {}\n"
                "fn main() { shared::run(); }\n"
            ),
            "src/shared.rs": ('#[path = "leaf.rs"]\nmod leaf;\npub fn run() { leaf::go(); }\n'),
            "src/leaf.rs": "pub fn go() { super::super::tool_fn(); crate::tool_fn(); }\n",
            "src/bin/worker/main.rs": "mod sub;\nfn main() {}\n",
            "src/bin/worker/sub/main.rs": "pub fn nested() {}\n",
            "tsconfig.json": json.dumps({"compilerOptions": {"target": "ES2020"}}),
            "settings.json": json.dumps({"port": 8080}),
            "b.ts": "export function foo(): number { return 1 }\n",
            "a.ts": 'export * from "./b"\nexport function callA(): number { return 0 }\n',
            "use_a.ts": (
                'import { foo } from "./a"\nexport function callFoo(): number { return foo() }\n'
            ),
        }
        r = self.compare(
            files,
            {
                "src/config.rs": "pub fn load() -> u32 { 2 }\n",
                # Live overlay adds local `export function foo()` shadowing `export * from "./b"`.
                "a.ts": 'export * from "./b"\nexport function foo(): number { return 9 }\n',
            },
            [
                "crate.config.load",
                "binary.cli.go",
                "bin.tool.tool_fn",
                "crate.a.child.f",
                "crate.b.child.f",
                "b.foo",
            ],
            outline=["src/bin/worker/sub/main.rs"],
        )
        # `src/config.rs` stays under `crate`; `src/cli.rs` moves to `binary`.
        self.assertEqual(r.sites("binary.cli.go", answer="reaches")[0]["owner"], "binary.main")
        # 2-hop `#[path]` from `bin/tool.rs` resolves `super::super::tool_fn` and `crate::tool_fn`.
        tool_hits = [
            (s["owner"], s["answer"]) for s in r.sites("bin.tool.tool_fn", answer="reaches")
        ]
        self.assertEqual(len(tool_hits), 2)
        # Disjoint inline `mod a` / `mod b` `use child::f;` resolve with zero ambiguity gaps.
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in r.sites("crate.a.child.f")],
            [("crate.a.run_a", "reaches"), ("crate.b.run_b", "ruled_out")],
        )
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in r.sites("crate.b.child.f")],
            [("crate.a.run_a", "ruled_out"), ("crate.b.run_b", "reaches")],
        )
        # Nested `src/bin/worker/sub/main.rs` stays `bin.worker.sub.main`.
        worker_outline = r.outlines["src/bin/worker/sub/main.rs"]
        self.assertEqual(worker_outline["module"], "bin.worker.sub.main")
        self.assertIn("nested", {u["name"] for u in worker_outline["units"]})
        # TS overlay shadowing parity: `use_a.callFoo` reaches `b.foo` before, ruled out after.
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in r.sites("b.foo", old=True)],
            [("use_a.callFoo", "reaches")],
        )
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in r.sites("b.foo")],
            [("use_a.callFoo", "ruled_out")],
        )
        # Skipped symlink in a checkout does not break subsequent incremental refresh.
        with tempfile.TemporaryDirectory() as sym_dir, Worker(BINARY) as w:
            sym_root = Path(sym_dir)
            (sym_root / "app.py").write_text("def run(): return 1\n")
            (sym_root / "use.py").write_text("from app import run\ndef go(): return run()\n")
            os.symlink(sym_root / "app.py", sym_root / "link.py")
            v1 = w.call("open", root=sym_dir)
            self.assertTrue(any(g.get("cause") == "symlink skipped" for g in v1["coverage_gaps"]))
            v2 = w.call(
                "view",
                base=v1["view"],
                files={"app.py": "def run(): return 2\n"},
            )
            self.assertEqual(
                [
                    (s["owner"], s["answer"])
                    for s in w.call("impact", view=v2["view"], targets=["app.run"])["sites"]
                ],
                [("use.go", "reaches")],
            )

    def test_manifest_with_the_bytes_of_an_extended_config(self):
        """A `package.json` and a base tsconfig with equal bytes stay apart in the cache.

        A second open in one worker reuses the parsed files of the first view. It
        has to give the same view and still resolve the base config's path alias.
        """
        shared = '{"compilerOptions": {"paths": {"@lib/*": ["../src/lib/*"]}}}\n'
        for manifest in ("package.json", "package-lock.json"):
            with self.subTest(manifest=manifest), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                write_files(
                    root,
                    {
                        manifest: shared,
                        "cfg/base.json": shared,
                        "tsconfig.json": '{"extends": "./cfg/base.json"}\n',
                        "src/lib/store.ts": "export function save() {}\n",
                        "src/app.ts": (
                            'import { save } from "@lib/store";\n'
                            "export function run() { save(); }\n"
                        ),
                    },
                )
                handles = set()
                with Worker(BINARY) as w:
                    for _ in range(3):
                        view = w.call("open", root=folder)
                        self.assertEqual(view["coverage_gaps"], [])
                        sites = w.call("impact", view=view["view"], targets=["src.lib.store.save"])[
                            "sites"
                        ]
                        self.assertEqual(
                            [(s["owner"], s["answer"]) for s in sites if s["kind"] == "call"],
                            [("src.app.run", "reaches")],
                        )
                        handles.add(view["view"])
                self.assertEqual(len(handles), 1)

    def test_skipped_nested_checkouts_are_reported(self):
        """A skipped checkout leaves a gap unless it is a worktree of the opened repository."""
        with tempfile.TemporaryDirectory() as folder, Worker(BINARY) as w:
            root = Path(folder)
            caller = "from app import run\ndef go(): return run()\n"
            write_files(
                root,
                {
                    "app.py": "def run(): return 1\n",
                    ".git/index": "",
                    ".git/modules/sub/HEAD": "ref: refs/heads/main\n",
                    ".git/modules/sub/worktrees/subtree/commondir": "../..\n",
                    ".git/worktrees/copy/commondir": "../..\n",
                    "libs/sub/.git": "gitdir: ../../.git/modules/sub\n",
                    "libs/sub/use.py": caller,
                    "clone/.git/HEAD": "ref: refs/heads/main\n",
                    "clone/use.py": caller,
                    "clone/.git/worktrees/other/commondir": "../..\n",
                    "trees/copy/.git": f"gitdir: {root}/.git/worktrees/copy\n",
                    "trees/copy/app.py": "def run(): return 1\n",
                    "trees/other/.git": f"gitdir: {root}/clone/.git/worktrees/other\n",
                    "trees/other/use.py": caller,
                    "trees/subtree/.git": "gitdir: ../../.git/modules/sub/worktrees/subtree\n",
                    "trees/subtree/use.py": caller,
                },
            )
            expected = [
                {"path": path, "cause": "nested checkout skipped"}
                for path in ["clone", "libs/sub", "trees/other", "trees/subtree"]
            ]

            def gaps(reply):
                """Order a reply's gaps by path, because a scan follows the directory order.

                Args:
                    reply: Result of `open` or `view`.

                Returns:
                    The coverage gaps sorted by path.
                """
                return sorted(reply["coverage_gaps"], key=lambda gap: gap["path"])

            opened = w.call("open", root=folder)
            self.assertEqual(opened["files"], 1)
            self.assertEqual(gaps(opened), expected)
            self.assertEqual(w.call("view", base=opened["view"])["view"], opened["view"])
            edited = w.call("view", base=opened["view"], files={"app.py": "def run(): return 2\n"})
            self.assertEqual(gaps(edited), expected)
            # A checkout outside the chosen scope is no gap in it.
            for options, left in [
                ({"exclude": ["clone", "trees"]}, expected[1:2]),
                ({"analysis": ["app.py", "clone"]}, expected[:1]),
                ({"analysis": ["app.py"]}, []),
            ]:
                scoped = w.call("open", root=folder, **options)
                self.assertEqual(gaps(scoped), left, options)
            # The directory `trees` belongs to the same checkout.
            below = w.call("open", root=str(root / "trees"))
            self.assertEqual([gap["path"] for gap in gaps(below)], ["other", "subtree"])

    def test_worktrees_from_git(self):
        """Worktrees that git itself made leave a gap only where their files are not read.

        ``app`` holds a worktree of its own repository and one of ``lib``. A linked
        worktree as the root behaves like the main one. ``bare`` has a ``.git`` file
        that names a bare repository, so its only files are in the skipped worktree.
        """

        def git(*args):
            """Run git with a fixed identity and without the machine's configuration.

            Args:
                args: Arguments of the git command.
            """
            subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                check=True,
                capture_output=True,
                env={
                    "PATH": os.environ["PATH"],
                    "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_NOSYSTEM": "1",
                },
            )

        with tempfile.TemporaryDirectory() as folder, Worker(BINARY) as w:
            root = Path(folder)
            write_files(root, {f"{name}/{name}.py": "def run(): pass\n" for name in ["app", "lib"]})
            for name in ["app", "lib"]:
                git("-C", str(root / name), "init")
                git("-C", str(root / name), "add", ".")
                git("-C", str(root / name), "commit", "-m", "start")
            git("-C", str(root / "app"), "worktree", "add", str(root / "app/own"))
            git("-C", str(root / "app"), "worktree", "add", str(root / "app/own/inner"))
            git("-C", str(root / "lib"), "worktree", "add", str(root / "app/other"))
            git("clone", "--bare", str(root / "app"), str(root / "bare/.bare"))
            write_files(root, {"bare/.git": "gitdir: ./.bare\n"})
            git("-C", str(root / "bare"), "worktree", "add", str(root / "bare/tree"))
            for name, files, skipped in [
                ("app", 1, ["other"]),
                ("app/own", 1, []),
                ("bare", 0, ["tree"]),
            ]:
                opened = w.call("open", root=str(root / name))
                self.assertEqual(opened["files"], files, name)
                self.assertEqual(
                    opened["coverage_gaps"],
                    [{"path": path, "cause": "nested checkout skipped"} for path in skipped],
                    name,
                )

    def test_crate_reference_follows_a_moved_symbol(self):
        """A `crate::` name in a configuration file is linked again when its symbol moves.

        ``entry`` moves from the library to the binary, and ``both`` stays in the two crates,
        so its gap has to remain in both versions.
        """
        r = self.compare_scenario(
            "config/crate_reference_moves_between_library_and_binary",
            ["crate.entry", "binary.entry", "crate.both"],
            gaps={"conf.yaml": "ambiguous Rust crate reference"},
        )
        moved = [({"path": "conf.yaml", "key_path": "moved"}, "reaches")]
        for target, old, expected in [
            ("crate.entry", True, moved),
            ("binary.entry", False, moved),
        ]:
            self.assertEqual(
                [(s["owner"], s["answer"]) for s in r.sites(target, old=old)], expected
            )
        for old in (True, False):
            self.assertEqual(
                [(g["path"], g["name"], g["cause"]) for g in r.bindings[old]["coverage_gaps"]],
                [("conf.yaml", "crate.both", "ambiguous Rust crate reference")],
            )

    def test_crate_reference_after_the_binary_is_removed(self):
        """Without a second crate the old link to the binary is gone, not kept."""
        r = self.compare_scenario(
            "config/crate_reference_after_binary_is_removed", ["binary.entry", "crate.entry"]
        )
        site = [({"path": "conf.json", "key_path": "target"}, "reaches")]
        self.assertEqual(
            [(s["owner"], s["answer"]) for s in r.sites("binary.entry", old=True)], site
        )
        self.assertEqual([(s["owner"], s["answer"]) for s in r.sites("crate.entry")], site)

    def test_nested_binary_leaves_the_root_crates_modules(self):
        """Only the ``main.rs`` beside the crate's own ``lib.rs`` moves modules to ``binary``."""
        r = self.compare_scenario(
            "rust/nested_binary_with_a_module_named_like_the_crates",
            ["crate.cli.f", "binary.args.parse", "crate.tools.x.cli.g"],
            outline=["src/cli.rs", "src/args.rs", "tools/x/cli.rs"],
        )
        self.assertEqual(
            {path: o["module"] for path, o in r.outlines.items()},
            {
                "src/cli.rs": "crate.cli",
                "src/args.rs": "binary.args",
                "tools/x/cli.rs": "crate.tools.x.cli",
            },
        )
        self.assert_calls(r, "crate.cli.f", [("crate.user.go", "reaches")])
        self.assert_calls(r, "binary.args.parse", [("binary.main", "reaches")])
        # Without a configured root for tools/x codalu takes its main.rs for the module
        # `crate.tools.x.main`, whose `mod cli` it doesn't find: the call stays open.
        self.assert_calls(r, "crate.tools.x.cli.g", [("crate.tools.x.main.main", "unknown")])
