"""Which files of a checkout codalu reads and reports on, and where its imports start.

codalu infers no scope itself: it reads what `analysis` names and reports users in
`judgement`. calu builds both from the list of files its word search reads
(`calu.refindex.search.checkout_files`):

    analysis   = every file of the list
    judgement  = analysis without the files the honesty checks leave out

So a file the honesty checks leave out, such as a generated bundle, still resolves imports
and types, and no user is reported in it.

`source_roots` are the directories a Python import starts from. codalu names a module by
its path below such a root, and without the right root `from calu.x import f` finds
nothing: every use of `f` then comes back as unknown. calu derives the roots from the files
alone (`import_roots`).

Not passed yet: `search_roots` (the project's installed packages), which made codalu's
start on calu's own checkout take 32 s where it takes 2 s without them, and `projects`,
which a checkout with several Rust crates needs for exact `crate::` paths. Without them
codalu answers "unknown" more often, never "ruled out" wrongly.
"""

import posixpath
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PYTHON_SUFFIXES = (".py", ".pyi")
"""File name endings of Python sources and stubs."""


@dataclass(frozen=True)
class Scope:
    """The files and import roots of one checkout, as codalu's `open` takes them."""

    analysis: tuple[str, ...]
    """Every file codalu reads, relative to the checkout's root, sorted."""
    judgement: tuple[str, ...]
    """The files of `analysis` in which codalu reports users, sorted."""
    source_roots: tuple[str, ...]
    """The directories Python imports start from, relative to the checkout's root; "" is the
    root itself."""

    def open_params(self, root: Path) -> dict[str, Any]:
        """Build the parameters of codalu's `open` request for this scope.

        Args:
            root: The checkout's root directory.

        Returns:
            `root`, `analysis`, `judgement` and `source_roots`.
        """
        return {
            "root": str(root),
            "analysis": list(self.analysis),
            "judgement": list(self.judgement),
            "source_roots": list(self.source_roots),
        }


def import_roots(sources: Iterable[str], files: frozenset[str]) -> tuple[str, ...]:
    """Find the directories from which the Python files of a checkout are imported.

    A Python file is imported by the path below the first directory above it that is no
    package, that is, holds no `__init__.py`. For `src/calu/db/local.py` that directory is
    `src` when `src/calu` and `src/calu/db` are packages and `src` is not. The same rule
    puts a test's own directory on the import path under pytest.

    A namespace package (a package directory without `__init__.py`) is taken for a root. Its
    modules then get a name that is too short, and codalu answers "unknown" for them.

    Args:
        sources: The files whose roots are wanted, relative to the checkout's root with `/`.
            Files that are not Python are passed over.
        files: Every file of the checkout, in the same form; tells which directories are
            packages.

    Returns:
        The roots, sorted and without duplicates; "" for the checkout's root.
    """
    roots: set[str] = set()
    for name in sources:
        if not name.endswith(PYTHON_SUFFIXES):
            continue
        directory = posixpath.dirname(name)
        while directory and any(f"{directory}/__init__{end}" in files for end in PYTHON_SUFFIXES):
            directory = posixpath.dirname(directory)
        roots.add(directory)
    return tuple(sorted(roots))


def scope_of(
    files: Iterable[str], left_out: Callable[[str], bool], source_roots: Iterable[str] = ()
) -> Scope:
    """Build codalu's scope from the files of a checkout.

    The import roots come from the judged files only. A checkout often holds copies of
    whole small projects as test fixtures, and the honesty checks usually leave them out.
    Each would add roots of its own with module names that repeat, which codalu reports as
    duplicate definitions.

    Args:
        files: The checkout's files, relative to its root.
        left_out: Says whether the honesty checks leave a file out.
        source_roots: The import roots, if the project names them itself
            (`honesty.codalu.source_roots`); empty to derive them (`import_roots`).

    Returns:
        The scope.
    """
    analysis = tuple(sorted({name.replace("\\", "/") for name in files}))
    judgement = tuple(name for name in analysis if not left_out(name))
    given = (posixpath.normpath(root) for root in source_roots)
    named = tuple(dict.fromkeys("" if root == "." else root for root in given))
    return Scope(analysis, judgement, named or import_roots(judgement, frozenset(analysis)))
