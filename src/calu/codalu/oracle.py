"""Which type checker codalu may ask, and where that finds a project's code.

codalu cannot tell the type of every value. For a place it cannot decide it can ask a type
checker what the name there stands for, and then decides by its own rules
(`lib/codalu/crates/codalu-cli/src/type_oracle/mod.rs`). codalu starts that program itself, in
its own sandbox. calu only says which program it is and where the project's code lies:

    source roots        `honesty.codalu.source_roots`, else the ones codalu gets
                        (`calu.codalu.scope.import_roots`)
    installed packages  `honesty.codalu.python_environment`, else the first `.venv` or `venv`
                        above the checkout's source roots, else the main checkout's
    further paths       `honesty.codalu.python_paths`

A git worktree usually has no environment of its own. It gets the main checkout's packages. Its
source roots are searched first, so its own code is found and not the main checkout's, also
when that is installed in the environment as an editable package.

`ty` comes with calu, in the version whose answers codalu was tested with. It is not looked for
in the project or on the `PATH`, so nothing the supervised agent writes answers for it.
"""

import logging
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from ty import find_ty_bin

from calu.config import CodaluConfig

log = logging.getLogger(__name__)

ENVIRONMENTS = (".venv", "venv")
"""The names under which a Python environment is looked for, in this order."""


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


def oracles(
    settings: CodaluConfig, root: Path, main: Path, source_roots: Iterable[str]
) -> Mapping[str, Any] | None:
    """Build the parameter `type_oracles` of codalu's `impact` request for a checkout.

    Side effects: looks for the program and for environments on disk.

    Args:
        settings: The settings `honesty.codalu`.
        root: The checkout's root.
        main: The main checkout's root; `root` itself for the main checkout.
        source_roots: The import roots codalu uses for the checkout.

    Returns:
        The parameter. None with `honesty.codalu.type_oracle` "off", or if the program that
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
        named = Path(settings.python_environment.strip()).expanduser()
        places = [base / named for base in dict.fromkeys((root, main))]
        found = next((place for place in places if place.exists()), places[0])
    else:
        found = environment(root, roots) or environment(main, roots)
    if found is not None:
        setup["environment"] = str(found)
    if settings.python_paths:
        setup["extra_paths"] = [str(root / Path(p).expanduser()) for p in settings.python_paths]
    return {"python": setup}
