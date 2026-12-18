"""`calu.codalu.scope`: the import roots and the scope built from a checkout's files."""

from pathlib import Path

from calu.codalu.scope import Scope, import_roots, scope_of


def roots(*files: str) -> tuple[str, ...]:
    """Find the import roots of a set of files that is its own checkout.

    Args:
        *files: The checkout's files.

    Returns:
        What `import_roots` gives for them.
    """
    return import_roots(files, frozenset(files))


def test_a_package_is_imported_from_the_directory_above_it() -> None:
    """With `src/app` and `src/app/db` as packages and `src` as none, every module below
    `src/app` has the root `src`, whatever its depth."""
    assert roots(
        "src/app/__init__.py", "src/app/store.py", "src/app/db/__init__.py", "src/app/db/local.py"
    ) == ("src",)


def test_a_file_outside_every_package_is_imported_from_its_own_directory() -> None:
    """A script and a test module without `__init__.py` beside them have their own
    directory as root; a file at the top has the checkout's root."""
    assert roots("setup.py", "scripts/manual/probe.py", "tests/unit/test_store.py") == (
        "",
        "scripts/manual",
        "tests/unit",
    )


def test_a_flat_package_at_the_top_has_the_checkouts_root() -> None:
    """A package directly below the checkout's root is imported from the root."""
    assert roots("app/__init__.py", "app/store.py") == ("",)


def test_a_package_stops_where_a_directory_has_no_init_file() -> None:
    """Only the unbroken chain of packages above a file counts. `lib/vendor/pkg` is a
    package and `lib/vendor` is not, so the root is `lib/vendor`, although `lib` has an
    `__init__.py` again."""
    assert roots("lib/__init__.py", "lib/vendor/pkg/__init__.py", "lib/vendor/pkg/mod.py") == (
        "",
        "lib/vendor",
    )


def test_a_stub_package_counts_as_a_package() -> None:
    """A directory with `__init__.pyi` is a package for the stubs below it."""
    assert roots("stubs/vendor/__init__.pyi", "stubs/vendor/base.pyi") == ("stubs",)


def test_other_languages_give_no_root() -> None:
    """A TypeScript or Rust file adds no import root, also inside a Python package."""
    assert roots("web/src/main.ts", "native/src/lib.rs", "app/__init__.py", "app/x.py") == ("",)


def test_packages_are_known_from_all_files_and_roots_come_from_the_asked_ones() -> None:
    """A source below a package has that package's root even when the `__init__.py` is not
    among the asked files, and a file that is not asked for adds no root."""
    files = frozenset({"src/app/__init__.py", "src/app/store.py", "fixtures/case/app.py"})
    assert import_roots(["src/app/store.py"], files) == ("src",)


def test_the_scope_reads_every_file_and_reports_in_the_judged_ones() -> None:
    """`analysis` is every file, sorted. `judgement` leaves out what the honesty checks
    leave out. The import roots come from the judged files: the fixture project, which is
    left out, adds none, though it is read."""
    files = [
        "src/app/store.py",
        "src/app/__init__.py",
        "fixtures/case/before/app.py",
        "fixtures/case/after/app.py",
        "web/bundle.js",
        "docs/guide.md",
    ]
    scope = scope_of(files, lambda name: name.startswith(("fixtures/", "web/", "docs/")))
    assert scope == Scope(
        analysis=(
            "docs/guide.md",
            "fixtures/case/after/app.py",
            "fixtures/case/before/app.py",
            "src/app/__init__.py",
            "src/app/store.py",
            "web/bundle.js",
        ),
        judgement=("src/app/__init__.py", "src/app/store.py"),
        source_roots=("src",),
    )
    assert scope.open_params(Path("/work/shop")) == {
        "root": "/work/shop",
        "analysis": list(scope.analysis),
        "judgement": ["src/app/__init__.py", "src/app/store.py"],
        "source_roots": ["src"],
    }


def test_a_file_named_twice_is_listed_once() -> None:
    """A file that is on disk and also asked for by the caller appears once."""
    assert scope_of(["a.py", "b.py", "a.py"], lambda name: False).analysis == ("a.py", "b.py")
