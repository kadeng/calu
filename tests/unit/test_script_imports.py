"""The scripts in `uitest/`, `scripts/` and `extensions/` import from modules of calu that exist.

Of `from package import name` the `name` is checked too: it is a submodule or a name the package
has. Of `from module import name`, where `module` is no package, only `module` is checked.

Nothing else notices a module that does not exist: the type check covers `src/` and `tests/`,
and the scripts run by hand or in an editor's integration test. When the harnesses got their own
packages, two scripts kept importing modules that had moved.
"""

import ast
import importlib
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


def exists(module: str) -> bool:
    """Tell whether a module can be found. Imports the packages above it.

    Args:
        module: The dotted name.

    Returns:
        False also when a package above it is missing.
    """
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


def missing_imports(source: str) -> set[str]:
    """Find the imports from calu that name nothing.

    The source is parsed and not run. The packages of calu it imports from are imported.

    Args:
        source: The text of a Python file.

    Returns:
        The dotted names of the missing modules, and `package.name` for each `name` of
        `from package import name` that is neither a submodule nor a name of the package.
    """
    missing: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            modules = [node.module]
        else:
            continue
        for module in modules:
            if module.split(".")[0] != "calu":
                continue
            if not exists(module):
                missing.add(module)
            elif isinstance(node, ast.ImportFrom):
                package = importlib.import_module(module)
                if hasattr(package, "__path__"):
                    names = {f"{module}.{alias.name}": alias.name for alias in node.names}
                    missing |= {
                        path
                        for path, name in names.items()
                        if not hasattr(package, name) and not exists(path)
                    }
    return missing


@pytest.mark.parametrize("script", scripts())
def test_a_script_imports_only_modules_that_exist(script: str) -> None:
    """Reads the imports from the syntax tree; the script is not run."""
    assert missing_imports((ROOT / script).read_text(encoding="utf-8")) == set()


def test_a_missing_submodule_is_found_in_every_form_of_import() -> None:
    """A submodule and a name that a package exports count as present, an alias included."""
    source = (
        "import json, calu.gone\n"
        "from calu.session import Session, codalu_link as link, moved\n"
        "from calu.gone.deeper import name\n"
        "def later():\n"
        "    from calu.harness.adapters.claude import question_engine, no_engine as other\n"
    )
    assert missing_imports(source) == {
        "calu.gone",
        "calu.session.moved",
        "calu.gone.deeper",
        "calu.harness.adapters.claude.no_engine",
    }
