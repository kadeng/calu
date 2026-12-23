"""Compare Python docstrings with declarations without importing the checked code.

The tests read the client, tools, examples and tests below this directory's parent.
They inspect real declarations, leaving example programs in strings alone.
Reviewers still decide whether a description is useful and true.
"""

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def body_nodes(function):
    """Inspect one callable's statements without borrowing a nested function's result.

    Args:
        function: Parsed function or async function definition.

    Yields:
        Syntax nodes belonging to the given body, excluding nested scopes.
    """
    todo = list(function.body)
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield node
        todo.extend(ast.iter_child_nodes(node))


class Contracts(unittest.TestCase):
    """Catch missing module, class and callable contracts after signature changes."""

    def test_documented_declarations(self):
        """Read local Python files and compare docstrings with their declarations.

        Report file, line and the mismatched names on failure. Only the source
        text is parsed, so this test doesn't start workers or execute fixtures.
        """
        for directory in ("python", "tests", "tools", "examples"):
            for path in sorted((ROOT / directory).rglob("*.py")):
                if path.is_symlink():
                    continue
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                self.assertTrue(ast.get_docstring(tree), path)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        with self.subTest(file=path.name, line=node.lineno, name=node.name):
                            doc = ast.get_docstring(node)
                            self.assertTrue(doc, "missing contract")
                            if not isinstance(node, ast.ClassDef):
                                self.check_signature(node, doc)

    def check_signature(self, function, doc):
        """Check named inputs and that a returned or yielded value is documented.

        A result section on a function that returns or yields nothing is not detected.

        Args:
            function: Parsed callable whose receiver is implicit in method docs.
            doc: Cleaned Google-style docstring attached to that callable.

        Raises:
            AssertionError: The parameter list doesn't match, or the ``Returns:`` or
                ``Yields:`` section is missing.
        """
        args = function.args
        parameters = [*args.posonlyargs, *args.args, args.vararg, *args.kwonlyargs, args.kwarg]
        names = [p.arg for p in parameters if p and p.arg not in {"self", "cls"}]
        section = doc.partition("Args:\n")[2].split("\n\n")[0]
        written = re.findall(r"^    \*{0,2}(\w+):\s+\S", section, re.MULTILINE)
        self.assertEqual(written, names)
        for node in body_nodes(function):
            if isinstance(node, (ast.Yield, ast.YieldFrom)):
                self.assertRegex(doc, r"\nYields:\n    \S")
            elif isinstance(node, ast.Return) and node.value is not None:
                self.assertRegex(doc, r"\nReturns:\n    \S")
