"""Check coverage gap paths, the protocol version and the ``parse`` request.

``GapPaths`` checks that every coverage gap names its file, or says that it
names none. A caller runs a word search on exactly the files a gap names and
falls back completely for a gap whose ``path`` is ``None``. These cases copy
the scenario ``config/gap_paths`` into a temporary directory and never execute
it. The file with invalid UTF-8 is written by the test, since a scenario file
has to be valid UTF-8.

``ProtocolVersion`` runs the codalu program for its version and its request
schema. ``ParsedTexts`` sends texts to a worker's ``parse``; one of its tests
also reads the package's own ``python/`` directory.
"""

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

# `scenario` puts the client below `python/` on the path, so it comes first.
# isort: off
from scenario import BINARY, copy_scenario
from codalu import Worker
# isort: on

SCHEMA_OF_VERSION_5 = "05957f170b40fe6f8d89c8f84148c1e1531126ebfebc52ee8e5d621b60b14dd5"
"""SHA-256 of ``codalu schema`` at protocol version 5, without its descriptions
(``without_descriptions``), as JSON with sorted keys."""
PYTHON_SYNTAX = "Expected `)`, found newline at byte range 64..65"
TS_SYNTAX = "JavaScript or TypeScript syntax error"
AMBIGUOUS = "ambiguous unit Shape, include the module"
BINDING = [{"provider": "Shape", "protocol": "shapes.first.Drawable"}]
FIXED = "from app import save\n\n\ndef store(record):\n    return save(record)\n"


def gap_set(reply):
    """Reduce a reply's coverage gaps to comparable pairs.

    Args:
        reply: A worker reply with ``coverage_gaps``.

    Returns:
        The set of ``(path, cause)`` pairs; ``path`` is ``None`` for a gap about no file.
    """
    return {(gap["path"], gap["cause"]) for gap in reply["coverage_gaps"]}


class GapPaths(unittest.TestCase):
    """Pin the ``path`` field of file gaps and of gaps that concern no single file."""

    def setUp(self):
        """Copy the scenario into a fresh checkout, add an undecodable file and start a worker.

        The worker is stopped and the checkout removed after the test.
        """
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = copy_scenario("config/gap_paths", Path(temporary.name))
        (self.root / "web" / "latin1.ts").write_bytes(b"export const name = '\xe9t\xe9';\n")
        self.worker = Worker(BINARY)
        self.addCleanup(self.worker.__exit__)

    def test_file_gaps_name_their_file(self):
        """A parse error and an undecodable file each carry their checkout-relative path."""
        opened = self.worker.call("open", root=str(self.root))
        reply = self.worker.call("impact", view=opened["view"], targets=["app.save"])
        self.assertEqual(
            gap_set(reply),
            {
                ("pkg/unfinished.py", PYTHON_SYNTAX),
                ("web/unfinished.ts", TS_SYNTAX),
                ("web/latin1.ts", "invalid UTF-8"),
            },
        )
        # The broken file's use of the target is reported, not dropped with the facts.
        self.assertEqual(
            sorted({(s["path"], s["answer"]) for s in reply["sites"]}),
            [("app.py", "reaches"), ("pkg/unfinished.py", "unknown")],
        )

    def test_gap_about_no_file_has_a_null_path(self):
        """An ambiguous configured binding is about no file: its ``path`` is present and null."""
        opened = self.worker.call("open", root=str(self.root), declared_bindings=BINDING)
        reply = self.worker.call("bindings", view=opened["view"])
        self.assertEqual(
            gap_set(reply),
            {
                ("pkg/unfinished.py", PYTHON_SYNTAX),
                ("web/unfinished.ts", TS_SYNTAX),
                ("web/latin1.ts", "invalid UTF-8"),
                (None, AMBIGUOUS),
            },
        )
        for gap in reply["coverage_gaps"]:
            self.assertIn("path", gap)
        # The same spelling with its module is no gap: the null path is not a default.
        exact = [{"provider": "shapes.second.Shape", "protocol": "shapes.first.Drawable"}]
        named = self.worker.call("open", root=str(self.root), declared_bindings=exact)
        self.assertNotIn(None, {path for path, _ in gap_set(named)})

    def test_overlay_and_two_views_keep_the_paths(self):
        """An overlay that repairs one file drops that file's gap only, as a cold open does."""
        opened = self.worker.call("open", root=str(self.root), declared_bindings=BINDING)
        files = {"pkg/unfinished.py": FIXED}
        overlay = self.worker.call("view", base=opened["view"], files=files)
        after = {
            ("web/unfinished.ts", TS_SYNTAX),
            ("web/latin1.ts", "invalid UTF-8"),
            (None, AMBIGUOUS),
        }
        self.assertEqual(gap_set(overlay), after)
        both = self.worker.call(
            "impact", old=opened["view"], view=overlay["view"], targets=["app.save"]
        )
        self.assertEqual(
            {(gap["view"], gap["path"], gap["cause"]) for gap in both["coverage_gaps"]},
            {(overlay["view"], path, cause) for path, cause in after}
            | {(opened["view"], path, cause) for path, cause in after}
            | {(opened["view"], "pkg/unfinished.py", PYTHON_SYNTAX)},
        )
        (self.root / "pkg" / "unfinished.py").write_text(FIXED)
        with Worker(BINARY) as fresh:
            cold = fresh.call("open", root=str(self.root), declared_bindings=BINDING)
            self.assertEqual(gap_set(cold), after)

    def test_lost_worker_gap_has_a_null_path(self):
        """The client's gap for a dead worker is about no file."""
        self.worker.child.kill()
        self.worker.child.wait()
        reply = self.worker.call_or_gap("impact", view="lost", targets=["app.save"])
        (gap,) = reply["coverage_gaps"]
        self.assertIsNone(gap["path"])
        self.assertEqual((gap["scope"], gap["method"]), ("worker", "impact"))


def without_descriptions(schema):
    """Copy a JSON schema without the texts under ``description``.

    Args:
        schema: The schema, or a part of it.

    Returns:
        The copy; a property that is itself named ``description`` stays.
    """
    if isinstance(schema, list):
        return [without_descriptions(entry) for entry in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        key: without_descriptions(value)
        for key, value in schema.items()
        if not (key == "description" and isinstance(value, str))
    }


class ProtocolVersion(unittest.TestCase):
    """Pin the output of ``codalu protocol-version``."""

    def test_prints_the_version_and_a_newline(self):
        """The subcommand prints the integer 5 with a newline and exits with 0."""
        done = subprocess.run(
            [BINARY, "protocol-version"], capture_output=True, text=True, check=False
        )
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "5\n", ""))

    def test_rejects_arguments(self):
        """An extra argument is a usage error with exit code 2, not a version."""
        done = subprocess.run(
            [BINARY, "protocol-version", "extra"], capture_output=True, text=True, check=False
        )
        self.assertEqual((done.returncode, done.stdout), (2, ""))

    def test_the_request_schema_belongs_to_this_version(self):
        """The request schema is the one recorded for protocol version 5.

        The descriptions come from the doc comments of the Rust types and do not count.
        A caller compares the version alone before its first request. So a
        change of the requests has to raise ``PROTOCOL_VERSION`` in
        ``crates/codalu-cli/src/protocol.rs``. When this test fails, raise the
        version, then record the new hash and the new version here and in
        ``test_prints_the_version_and_a_newline``.
        """
        printed = subprocess.run([BINARY, "schema"], capture_output=True, check=True).stdout
        schema = json.dumps(without_descriptions(json.loads(printed)), sort_keys=True)
        self.assertEqual(hashlib.sha256(schema.encode()).hexdigest(), SCHEMA_OF_VERSION_5)


class ParsedTexts(unittest.TestCase):
    """The units of a text that belongs to no view (``parse``)."""

    def setUp(self):
        """Start a worker. No checkout is opened."""
        self.worker = self.enterContext(Worker(BINARY))

    def units(self, path, text):
        """Parse a text without syntax errors.

        Args:
            path: The file's name.
            text: Its text.

        Returns:
            (name, first line, last line, signature, documentation) of each unit.
        """
        reply = self.worker.call("parse", path=path, text=text)
        self.assertEqual((reply["path"], reply["gaps"]), (path, []))
        return [
            (u["name"], u["line"], u["end_line"], u["signature"], u["doc"]) for u in reply["units"]
        ]

    def test_units_of_each_language(self):
        """Nested units have dotted names. A decorator belongs to its unit's lines."""
        self.assertEqual(
            self.units("a.py", 'class A:\n    @prop\n    def f(self, x: int):\n        """D."""\n'),
            [
                ("", 1, 4, "", ""),
                ("A", 1, 4, "class A:", ""),
                ("A.f", 2, 4, "@prop\n    def f(self, x: int):", "D."),
            ],
        )
        self.assertEqual(
            [row[:3] for row in self.units("a.ts", "export class A {\n  f() {\n  }\n}\n")],
            [("", 1, 4), ("A", 1, 4), ("A.f", 2, 3)],
        )
        self.assertEqual(
            [row[:3] for row in self.units("a.rs", "struct A;\nimpl A {\n    fn f() {}\n}\n")],
            [("", 1, 4), ("A", 1, 1), ("A.f", 3, 3)],
        )

    def binds(self, path, text):
        """Parse a text and read the names each unit binds.

        Args:
            path: The file's name.
            text: Its text.

        Returns:
            Unit -> its names, sorted, without the units that bind none.
        """
        units = self.worker.call("parse", path=path, text=text)["units"]
        return {unit["name"]: unit["binds"] for unit in units if unit["binds"]}

    def test_names_a_python_unit_binds(self):
        """Imports, assignments, parameters, patterns, loops and ``with`` bind names.

        A ``def``, a ``class`` and a star import add no name. A name that is only
        read is not bound, and a function's names are its own. An attribute that a
        method sets on ``self`` is a name of the class.
        """
        text = (
            "import os\nimport a.b as c\nfrom x import y as z, w\nfrom s import *\n"
            "ONE, (TWO, *REST) = 1, (2, [])\nTYPED: int\nCHAIN = LINK = read()\n"
            "for STEP in ONE: pass\nwith open(w) as FILE: pass\nif (WALRUS := 3): pass\n"
            "match ONE:\n    case [HEAD, *_]: pass\n"
            "def f(arg):\n    local = 1\n    def inner(): return local\n"
            "class K:\n    attr = other\n    typed: int\n    def m(self): self.made = 1\n"
        )
        self.assertEqual(
            self.binds("a.py", text),
            {
                "": sorted(
                    "os c z w ONE TWO REST TYPED CHAIN LINK STEP FILE WALRUS HEAD".split(),
                ),
                "f": ["arg", "local"],
                "K": ["attr", "made", "typed"],
                "K.m": ["self"],
            },
        )

    def test_names_a_typescript_and_a_rust_unit_bind(self):
        """Renamed imports, destructuring and type aliases, and the module of a namespace."""
        self.assertEqual(
            self.binds(
                "a.ts",
                'import def, { a as b } from "./x";\nimport * as ns from "./y";\n'
                "const LIMIT = 5;\nconst { p, q: [r, ...s], ...t } = read();\n"
                "type Id = string;\nnamespace N { export const inner = LIMIT; }\n"
                "function f(u) { const v = 1; }\nclass K { static made = 1; }\n",
            ),
            {
                "": ["Id", "LIMIT", "b", "def", "ns", "p", "r", "s", "t"],
                "N": ["inner"],
                "f": ["u", "v"],
                "K": ["made"],
            },
        )
        self.assertEqual(
            self.binds(
                "a.rs",
                "use a::{b as c, d::{self, e}};\nuse g::*;\nconst LIMIT: u32 = 5;\n"
                "static mut COUNT: u32 = 5;\ntype Id = u32;\n"
                "mod m { pub const INNER: u32 = 3; }\n"
                "fn f(u: u32) { let (v, w) = (LIMIT, 2); }\n",
            ),
            {
                "": ["COUNT", "Id", "LIMIT", "c", "d", "e"],
                "m": ["INNER"],
                "f": ["u", "v", "w"],
            },
        )

    def test_names_that_an_import_alone_binds(self):
        """A name that something else binds as well is not in ``imports``.

        That other thing can be an assignment before or after the import, a second import, a
        loop, a ``global`` in a function, or a definition.
        """
        line = "from a import f, g as h\n"
        for path, text, expected in (
            ("m.py", line, ["f", "h"]),
            ("m.py", line + "x: f = h()\n", ["f", "h"]),
            ("m.py", line + "f = 1\n", ["h"]),
            ("m.py", "f = 1\n" + line, ["h"]),
            ("m.py", line + "for f in x: pass\n", ["h"]),
            ("m.py", line + "def k():\n    global f\n    f = 2\n", ["h"]),
            ("m.py", line + "def f(): pass\n", ["h"]),
            ("m.py", "try:\n    from a import f\nexcept E:\n    f = None\n", []),
            ("m.py", "if x:\n    from a import f\nelse:\n    from b import f\n", []),
            ("m.ts", 'import d, { f, g as h } from "./a";\nconst z = f;\n', ["d", "f", "h"]),
            ("m.rs", "use a::{f, g as h};\nconst Z: u32 = 1;\n", ["f", "h"]),
        ):
            with self.subTest(text=text):
                units = self.worker.call("parse", path=path, text=text)["units"]
                self.assertEqual(units[0]["imports"], expected)

    def test_syntax_error_and_unknown_language(self):
        """A syntax error is a gap. A file without units of any language is refused."""
        reply = self.worker.call("parse", path="a.py", text="def f(:\n")
        self.assertEqual(len(reply["gaps"]), 1)
        for path in ("notes.md", "settings.yaml"):
            with self.assertRaisesRegex(ValueError, "no language that has units"):
                self.worker.call("parse", path=path, text="x")

    def test_same_units_as_the_outline_of_a_view(self):
        """``parse`` and ``outline`` agree on every unit of the package's own client."""
        root = Path(__file__).resolve().parents[1] / "python"
        view = self.worker.call("open", root=str(root))["view"]
        outline = self.worker.call("outline", view=view, path="codalu.py")
        parsed = self.worker.call("parse", path="codalu.py", text=(root / "codalu.py").read_text())
        self.assertEqual(parsed["content_hash"], outline["content_hash"])
        fields = ("name", "line", "end_line", "signature", "doc", "binds", "hash")
        self.assertEqual(
            [[unit[field] for field in fields] for unit in parsed["units"]],
            [[unit[field] for field in fields] for unit in outline["units"]],
        )


if __name__ == "__main__":
    unittest.main()
