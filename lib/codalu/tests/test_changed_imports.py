"""``changes`` reports every import that means something else in the later view.

A client relies on it: a name of ``imports`` (see ``parse``) without a row means the same in
both views, so code that uses it doesn't have to be judged again. A form that is missing here
would hide such code.
"""

import tempfile
import unittest
from pathlib import Path

# `scenario` puts the client below `python/` on the path, so it comes first.
# isort: off
from scenario import BINARY
from codalu import Worker
# isort: on

FILES = {
    "Cargo.toml": "[package]\nname = 'x'\nversion = '0.1.0'\n",
    "pkg/__init__.py": "from pkg.a import f\n",
    "pkg/a.py": "def f(): pass\nclass K:\n    def m(self): pass\n",
    "pkg/b.py": "def f(): pass\nclass K:\n    def m(self): pass\n",
    "u.py": "",
    "web/a.ts": "export function f() {}\nexport default function g() {}\n",
    "web/b.ts": "export function f() {}\nexport default function g() {}\n",
    "web/u.ts": "",
    "src/lib.rs": "mod a;\nmod b;\nmod u;\n",
    "src/a.rs": "pub fn f() {}\n",
    "src/b.rs": "pub fn f() {}\n",
    "src/u.rs": "",
}


class ChangedImports(unittest.TestCase):
    """One file with an import, and the same file with another one."""

    def setUp(self):
        """Write a small project in three languages to a temporary directory and open a view.

        Starts a local codalu worker for it (``CODALU`` from the environment or
        ``target/release/codalu``). Directory and worker are gone after the test.
        """
        folder = self.enterContext(tempfile.TemporaryDirectory())
        for path, text in FILES.items():
            target = Path(folder, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        self.worker = self.enterContext(Worker(BINARY))
        self.view = self.worker.call("open", root=folder)["view"]

    def rows(self, path, before, after):
        """Compare two texts of one file.

        Args:
            path: The file.
            before: Its text in the earlier view.
            after: Its text in the later one.

        Returns:
            Name -> set of (old, new), without the members below an imported module.
        """
        old, new = (
            self.worker.call("view", base=self.view, files={path: text})["view"]
            for text in (before, after)
        )
        found = {}
        for row in self.worker.call("changes", old=old, new=new)["bindings"]:
            found.setdefault(row["name"], set()).add((row["old"], row["new"]))
        shortest = min((name.count(".") for name in found), default=0)
        return {name: pairs for name, pairs in found.items() if name.count(".") == shortest}

    def test_another_source_is_reported(self):
        """Top-level imports of own files and libraries.

        The forms are named, renamed, default, module and wildcard imports, and ``require``.
        """
        for path, before, after, name, pair in (
            ("u.py", "from pkg.a import f", "from pkg.b import f", "u.f", ("pkg.a.f", "pkg.b.f")),
            ("u.py", "from json import loads", "from orjson import loads", "u.loads", None),
            ("u.py", "import json as j", "import orjson as j", "u.j", ("json", "orjson")),
            ("u.py", "import pkg.a as m", "import pkg.b as m", "u.m", ("pkg.a", "pkg.b")),
            ("u.py", "from pkg import a as m", "from pkg import b as m", "u.m", ("pkg.a", "pkg.b")),
            ("u.py", "from pkg.a import *", "from pkg.b import *", "u.*", ("pkg.a.*", "pkg.b.*")),
            ("u.py", "from x.y import q", "from x.z import q", "u.q", ("x.y.q", "x.z.q")),
            ("web/u.ts", 'import {f} from "./a"', 'import {f} from "./b"', "web.u.f", None),
            ("web/u.ts", 'import g from "./a"', 'import g from "./b"', "web.u.g", None),
            ("web/u.ts", 'import {m} from "left"', 'import {m} from "right"', "web.u.m", None),
            ("web/u.ts", 'import * as n from "./a"', 'import * as n from "./b"', "web.u.n", None),
            ("web/u.ts", 'const z = require("./a")', 'const z = require("./b")', "web.u.z", None),
            ("src/u.rs", "use crate::a::f;", "use crate::b::f;", "crate.u.f", None),
            ("src/u.rs", "use crate::a::{f as h};", "use crate::b::{f as h};", "crate.u.h", None),
            ("src/u.rs", "use serde::X;", "use other::X;", "crate.u.X", None),
        ):
            with self.subTest(after=after):
                found = self.rows(path, before + "\n", after + "\n")
                self.assertEqual(set(found), {name})
                (reported,) = found[name]
                self.assertNotEqual(reported[0], reported[1])
                if pair is not None:
                    self.assertEqual(reported, pair)

    def test_a_name_that_becomes_an_import_is_reported(self):
        """It was a constant, a function, a type, a loop variable, a builtin or nothing."""
        for path, before, after, name, pair in (
            ("u.py", "LIMIT = 4", "from ext import LIMIT", "u.LIMIT", ("u.LIMIT", "ext.LIMIT")),
            ("u.py", "def f(): pass", "from pkg.a import f", "u.f", ("u.f", "pkg.a.f")),
            ("u.py", "class K: pass", "from pkg.a import K", "u.K", ("u.K", "pkg.a.K")),
            ("u.py", "for i in []: pass", "from ext import i", "u.i", ("u.i", "ext.i")),
            ("u.py", "x = open", "from ext import open", "u.open", ("u.open", "ext.open")),
            ("web/u.ts", "const L = 4", 'import {L} from "./a"', "web.u.L", ("web.u.L", "web.a.L")),
            ("web/u.ts", "function f() {}", 'import {f} from "x"', "web.u.f", ("web.u.f", "x.f")),
            ("web/u.ts", "", 'import {f} from "x"', "web.u.f", ("web.u.f", "x.f")),
            ("src/u.rs", "const L: u8 = 4;", "use crate::a::L;", "crate.u.L", None),
            ("src/u.rs", "fn f() {}", "use crate::a::f;", "crate.u.f", ("crate.u.f", "crate.a.f")),
            ("src/u.rs", "", "use serde::X;", "crate.u.X", None),
        ):
            with self.subTest(before=before, after=after):
                found = self.rows(path, before + "\n", after + "\n")
                self.assertIn(name, found)
                (reported,) = found[name]
                self.assertNotEqual(reported[0], reported[1])
                if pair is not None:
                    self.assertEqual(reported, pair)

    def test_the_same_source_is_not_reported(self):
        """Another layout, an alias for the same unit, and a new name beside an old one."""
        for before, after, names in (
            ("from pkg.a import f\n", "from pkg.a import (\n    f,\n)\n", set()),
            ("from pkg.a import f\n", "from pkg import f\n", set()),
            ("from pkg.a import f\n", "from pkg.a import f, K\n", {"u.K"}),
        ):
            with self.subTest(after=after):
                self.assertEqual(set(self.rows("u.py", before, after)), names)

    def test_a_name_that_becomes_ambiguous_is_reported(self):
        """An assignment or a second import beside the first one."""
        for after in (
            "from pkg.a import f\nf = 1\n",
            "try:\n    from pkg.b import f\nexcept ImportError:\n    from pkg.a import f\n",
        ):
            with self.subTest(after=after):
                found = self.rows("u.py", "from pkg.a import f\n", after)
                self.assertIn(("pkg.a.f", "?"), found["u.f"])


if __name__ == "__main__":
    unittest.main()
