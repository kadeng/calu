"""Check the helper functions of the scripts in ``tools/`` without a worker or a checkout.

Importing this module adds ``lib/codalu/tools`` to ``sys.path``; one of the scripts adds
``lib/codalu/python`` and reads ``CODALU``. The tests write to temporary directories only.
"""

import ast
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import audit_protocols
import split_ts_cases


class BrokenSignatures(unittest.TestCase):
    """The audit's edit of one method has to stay valid Python."""

    def rewrite(self, header, *members):
        """Break the first method of a class that the audit can rewrite.

        Args:
            header: The methods of the class, indented by four spaces.
            members: The matched methods, in the order codalu reports them.

        Returns:
            The rewritten method's name and the names of its keyword-only parameters,
            or None if the audit skips the class.
        """
        source = f"class Sender:\n{header}"
        match = {
            "start": 0,
            "end": len(source.encode()),
            "methods": [{"member": member} for member in members],
        }
        result = audit_protocols._break_first_method(source, match)
        if result is None:
            return None
        edited, member = result
        (cls,) = ast.parse(edited).body
        for node in cls.body:
            if node.name == member:
                return member, [arg.arg for arg in node.args.kwonlyargs]
        return member, None

    def test_parameter_lists(self):
        """One line, several lines and no parameters all get the additional parameter."""
        broken = ("send", ["_codalu_break_sig"])
        for header in (
            "    def send(self, x): pass\n",
            "    def send(self, x,): pass\n",
            "    def send(\n        self,\n        x,\n    ): pass\n",
            "    def send(\n        self,\n        x\n    ): pass\n",
            "    def send(): pass\n",
            "    def send(\n    ): pass\n",
        ):
            with self.subTest(header=header):
                self.assertEqual(self.rewrite(header, "send"), broken)

    def test_variadic_method_is_renamed(self):
        """A bare `*` cannot follow `*args`, so the method loses its name instead."""
        self.assertEqual(self.rewrite("    def send(self, *args,): pass\n", "send"), ("send", None))

    def test_unsupported_headers_are_skipped(self):
        """Parentheses and comments in the list make the audit take the next matched method."""
        for parameters in (
            "self, x=()",
            "self, x=tuple()",
            "self, x: Callable[[], int] = make(1), y=2",
            "\n        self,  # the sender\n    ",
        ):
            header = f"    def send({parameters}): pass\n"
            with self.subTest(parameters=parameters):
                self.assertIsNone(self.rewrite(header, "send"))
                self.assertEqual(
                    self.rewrite(header + "    def close(self): pass\n", "send", "close"),
                    ("close", ["_codalu_break_sig"]),
                )


class SplitCases(unittest.TestCase):
    """Every file of every case has to arrive below the output directory, once."""

    def setUp(self):
        """Create a temporary directory for the cases and the output."""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = self.root / "out"

    def split(self, *names):
        """Run the script on case directories of this test.

        Args:
            names: The directories, relative to the temporary directory.

        Returns:
            The exit code and the written files, as path below the output directory to text.
        """
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = split_ts_cases.main([str(self.out), *(str(self.root / name) for name in names)])
        files = {
            path.relative_to(self.out).as_posix(): path.read_text()
            for path in self.out.rglob("*")
            if path.is_file()
        }
        return code, files

    def write(self, name, text):
        """Write one case.

        Args:
            name: Its path below the temporary directory.
            text: Its content.
        """
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_names_become_relative(self):
        """Absolute, UNC and drive names lose their root in both slash forms."""
        for name, expected in {
            "//server/share/a.ts": "server/share/a.ts",
            r"\\server\share\a.ts": "server/share/a.ts",
            "/abs/a.ts": "abs/a.ts",
            "///x//a.ts": "x/a.ts",
            r"C:\x\a.ts": "C_/x/a.ts",
            "../.././a.ts": "a.ts",
        }.items():
            with self.subTest(name=name):
                self.assertEqual(split_ts_cases.safe_relative(name).as_posix(), expected)
        for name in ("//", "/", "..", "./"):
            with self.subTest(name=name):
                self.assertIsNone(split_ts_cases.safe_relative(name))

    def test_cases_with_equal_names_stay_apart(self):
        """The same stem in two directories, or with two endings, makes separate directories."""
        self.write("cases/a/x.ts", "let a = 1")
        self.write("cases/b/x.ts", "let b = 1")
        self.write("cases/b/x.tsx", "// @filename: x.ts\nlet c = 1")
        self.assertEqual(
            self.split("cases"),
            (
                0,
                {
                    "cases/a/x.ts/x.ts": "let a = 1",
                    "cases/b/x.ts/x.ts": "let b = 1",
                    "cases/b/x.tsx/x.ts": "let c = 1",
                },
            ),
        )

    def test_directories_with_equal_names_are_refused(self):
        """Two suites with one name would overwrite each other, so nothing is written."""
        self.write("one/cases/x.ts", "let a = 1")
        self.write("two/cases/x.ts", "let b = 1")
        self.assertEqual(self.split("one/cases", "two/cases"), (2, {}))
        self.write("two/more/x.ts", "let c = 1")
        self.assertEqual(
            self.split("one/cases", "two/more"),
            (0, {"cases/x.ts/x.ts": "let a = 1", "more/x.ts/x.ts": "let c = 1"}),
        )


if __name__ == "__main__":
    unittest.main()
