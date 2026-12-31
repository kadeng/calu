"""The scripts in `uitest/`, `scripts/` and `extensions/` import from modules of calu that exist.

Of `from package import name` only `package` is checked, so a missing submodule `name` is not
found.

Nothing else notices a module that does not exist: the type check covers `src/` and `tests/`,
and the scripts run by hand or in an editor's integration test. When the harnesses got their own
packages, two scripts kept importing modules that had moved.
"""

import ast
import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]

FOLDERS = ("uitest", "scripts", "extensions")


def scripts() -> list[str]:
    """List existing git-tracked Python files below `FOLDERS`, relative to the repository."""
    listed = subprocess.run(
        ["git", "ls-files", *(f"{folder}/*.py" for folder in FOLDERS)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return [path for path in listed.stdout.split() if (ROOT / path).is_file()]


@pytest.mark.parametrize("script", scripts())
def test_a_script_imports_only_modules_that_exist(script: str) -> None:
    """Reads the imports from the syntax tree; the script is not run."""
    tree = ast.parse((ROOT / script).read_text(encoding="utf-8"))
    wanted = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            wanted |= {name.name for name in node.names}
    own = {module for module in wanted if module and module.split(".")[0] == "calu"}
    missing = {module for module in own if importlib.util.find_spec(module) is None}
    assert missing == set()
