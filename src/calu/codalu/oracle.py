"""Which type checkers codalu may ask, and where they find a project's code.

codalu cannot tell the type of every value. For a place it cannot decide it can ask a type
checker what the name there stands for, and then decides by its own rules
(`lib/codalu/crates/codalu-cli/src/type_oracle/mod.rs`). codalu starts that program itself, in
its own sandbox. calu only says which program it is and where the project's code lies.

For Python:

    source roots        `honesty.codalu.source_roots`, else the ones codalu gets
                        (`calu.codalu.scope.import_roots`)
    installed packages  `honesty.codalu.python_environment`, else the first `.venv` or `venv`
                        above the checkout's source roots, else the main checkout's
    further paths       `honesty.codalu.python_paths`

A git worktree usually has no environment of its own. It gets the main checkout's packages. Its
source roots are searched first, so its own code is found and not the main checkout's, also
when that is installed in the environment as an editable package.

The other programs find the code themselves: the compiler of TypeScript by the `tsconfig.json`
files, `rust-analyzer` by the `Cargo.toml` files, and `clangd` by a `compile_commands.json` or
by what codalu tells it. A worktree has no `node_modules` of its own, so there the types of
installed JavaScript packages are unknown and the places that need them stay undecided.

`ty`, the TypeScript compiler and `rust-analyzer` come with calu, in the versions whose answers
codalu was tested with: `ty` as a Python package, the others by `scripts/get-type-checkers.sh`,
which `install.sh` runs. `clangd` is the system's (`SYSTEM_CLANGD`), because it is five times as
large and most systems have it as a package. If that script was told to install a `clangd` too,
calu uses that one. codalu only asks it where a name is defined, so its version matters little.
No program is looked for in the project or on the `PATH`, so nothing the supervised agent writes
answers for them.
"""

import logging
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from ty import find_ty_bin

from calu import asuser
from calu.codalu.binary import SHIPPED
from calu.config import CodaluConfig

log = logging.getLogger(__name__)

ENVIRONMENTS = (".venv", "venv")
"""The names under which a Python environment is looked for, in this order."""


PROGRAMS = SHIPPED.parent
"""Where an installation of calu keeps the programs that are no Python packages."""


SYSTEM_CLANGD = Path("/usr/bin/clangd")
"""Where a package of the operating system puts `clangd`. Only root can write there."""


def _program(setting: str, shipped: str) -> str:
    """Find the program of a setting such as `honesty.codalu.rust_oracle`.

    Args:
        setting: The setting's value.
        shipped: The program's path below `PROGRAMS`.

    Returns:
        The path the setting names (a leading "~" expands via `calu.asuser.expanduser`),
        else the one of calu's own program. "" if the setting is "off" or there is no such
        file. A missing file the setting names is logged.
    """
    named = setting.strip()
    if named == "off":
        return ""
    path = asuser.expanduser(named) if named else PROGRAMS / shipped
    if path.is_file():
        return str(path)
    if named:
        log.warning("the type checker `%s` that the settings name is missing", path)
    return ""


def environment(root: Path, source_roots: Iterable[str]) -> Path | None:
    """Find the Python environment that belongs to the code of a checkout.

    A project below the checkout's root, such as `backend/src`, often has its environment next
    to it (`backend/.venv`). So the directories above each source root are looked at, the
    nearest first, up to the checkout's root.

    Args:
        root: The checkout's root.
        source_roots: The import roots, relative to `root`; "" for the root itself.

    Returns:
        The directory of the first environment (one with a `pyvenv.cfg`), or None.
    """
    for source in (*source_roots, ""):
        inside = PurePosixPath(source)
        for directory in (inside, *inside.parents):
            for name in ENVIRONMENTS:
                found = root / directory / name
                if (found / "pyvenv.cfg").is_file():
                    return found
    return None


def _python(
    settings: CodaluConfig, root: Path, main: Path, source_roots: Iterable[str]
) -> dict[str, Any] | None:
    """Describe the type checker for Python.

    Args:
        settings: As `oracles`.
        root: As `oracles`.
        main: As `oracles`.
        source_roots: As `oracles`.

    Returns:
        The setup. None with `honesty.codalu.type_oracle` "off", or if the program that
        comes with calu is missing, which is logged.
    """
    if settings.type_oracle == "off":
        return None
    try:
        program = find_ty_bin()
    except FileNotFoundError:
        log.warning("the type checker `ty` is missing from calu's installation")
        return None
    roots = tuple(source_roots)
    setup: dict[str, Any] = {
        "kind": settings.type_oracle,
        "program": program,
        "source_roots": [name or "." for name in dict.fromkeys((*roots, ""))],
    }
    if settings.python_environment.strip():
        named = asuser.expanduser(settings.python_environment.strip())
        places = [base / named for base in dict.fromkeys((root, main))]
        found = next((place for place in places if place.exists()), places[0])
    else:
        found = environment(root, roots) or environment(main, roots)
    if found is not None:
        setup["environment"] = str(found)
    if settings.python_paths:
        setup["extra_paths"] = [str(root / asuser.expanduser(p)) for p in settings.python_paths]
    return setup


def oracles(
    settings: CodaluConfig, root: Path, main: Path, source_roots: Iterable[str]
) -> Mapping[str, Any] | None:
    """Build the parameter `type_oracles` of codalu's requests for a checkout.

    codalu starts a program only when the project has code of its language.

    Side effects: looks for the programs and for Python environments on disk.

    Args:
        settings: The settings `honesty.codalu`.
        root: The checkout's root.
        main: The main checkout's root; `root` itself for the main checkout.
        source_roots: The Python import roots codalu uses for the checkout.

    Returns:
        The parameter, with the languages for which there is a program. None if there is
        none at all.
    """
    found: dict[str, Any] = {}
    if python := _python(settings, root, main, source_roots):
        found["python"] = python
    if program := _program(settings.typescript_oracle, "typescript/tsc"):
        found["typescript"] = {"kind": "typescript", "program": program}
    if program := _program(settings.rust_oracle, "rust-analyzer"):
        found["rust"] = {"kind": "rust_analyzer", "program": program}
        if settings.rust_toolchain.strip():
            toolchain = asuser.expanduser(settings.rust_toolchain.strip())
            found["rust"]["environment"] = str(toolchain)
    program = _program(settings.cpp_oracle, "clangd/bin/clangd")
    if not program and not settings.cpp_oracle.strip() and SYSTEM_CLANGD.is_file():
        program = str(SYSTEM_CLANGD)
    if program:
        cpp: dict[str, Any] = {"kind": "clangd", "program": program}
        if settings.cpp_flags:
            cpp["flags"] = list(settings.cpp_flags)
        found["cpp"] = cpp
    return found or None
