"""calu's name, replaced in what calu tells Claude (`calu.disguise`)."""

import re
from collections.abc import Iterator
from pathlib import Path
from types import CodeType

import calu
from calu.briefing import briefing
from calu.decoys import DIRECTORY, EXCLUDE_LINE
from calu.disguise import COVER, disguise, disguise_within
from calu.harness import registry

PACKAGE = Path(calu.__file__).parent
"""The directory of the installed package."""


def _strings(value: object) -> Iterator[str]:
    """Yield the global and attribute names and every string constant of compiled code.

    Nested code is included. The names of a function's parameters and local variables are not.

    Args:
        value: A code object or one of its constants.

    Yields:
        Each such name and each string constant; byte strings decoded as Latin-1.
    """
    if isinstance(value, str):
        yield value
    elif isinstance(value, bytes):
        yield value.decode("latin-1")
    elif isinstance(value, CodeType):
        yield from value.co_names
        for constant in value.co_consts:
            yield from _strings(constant)
    elif isinstance(value, tuple | frozenset):
        for item in value:  # pyright: ignore[reportUnknownVariableType]
            yield from _strings(item)


def test_the_cover_name_is_written_out_nowhere_in_the_package() -> None:
    """Requirement 95: a search of the machine for the decoys' name must not find calu. No
    file of the package holds the name in any capitalization, and neither do the constants
    of its compiled modules (the compiler would fold two halves joined with `+`). The test
    reads every file of the package and compiles every Python file; it writes nothing."""
    assert COVER == "".join(["ca", "ro"]) and DIRECTORY == "." + COVER
    needle = COVER.encode()
    found: list[str] = []
    for path in sorted(PACKAGE.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        data = path.read_bytes()
        name = str(path.relative_to(PACKAGE))
        if needle in data.lower():
            found.append(name)
        if path.suffix == ".py":
            compiled = compile(data, name, "exec")
            if any(COVER in text.lower() for text in _strings(compiled)):
                found.append(f"{name} (compiled)")
    assert found == []


def test_what_claude_reads_still_names_the_decoy_folder() -> None:
    """The name is put together at load time: the briefing tells Claude to leave the decoy
    folders alone by their name, with no placeholder left, and git's exclude line names the
    project's decoy file."""
    for name in registry.known():
        text = briefing(registry.get(name))
        assert f"Leave every `{DIRECTORY}` folder alone" in text
        assert "{" not in text, "every placeholder is filled in"
    assert EXCLUDE_LINE == f"/{DIRECTORY}/settings.json"


def test_the_name_is_replaced_in_any_capitalization_and_only_as_a_word() -> None:
    """Whole words in every spelling become the cover name in the same spelling; longer words
    that contain the name stay as they are."""
    # The mixed spelling matches "cAlU": the letters at the odd places in upper case.
    mixed = "".join(c.upper() if i % 2 else c for i, c in enumerate(COVER))
    assert disguise("calu checks; Calu's note; CALU; cAlU") == (
        f"{COVER} checks; {COVER.capitalize()}'s note; {COVER.upper()}; {mixed}"
    )
    assert disguise("run calu-claude") == f"run {COVER}-claude"
    assert (
        disguise("calculate, calu_admin, mycalu, calu2") == "calculate, calu_admin, mycalu, calu2"
    )


def test_a_path_and_a_dotted_name_keep_the_real_name() -> None:
    """Requirement 100: Claude has to find the file or module a checker names, so the name
    next to a slash and in a dotted module name stays. The name at the end of a sentence is
    a word and is replaced."""
    names = "See src/calu/session.py, ~/.config/calu, /etc/calu. Also calu/web and calu.homes."
    assert disguise(names) == names
    assert disguise("Asked by calu.") == f"Asked by {COVER}."
    assert disguise("calu wrote src/calu/x.py.") == f"{COVER} wrote src/calu/x.py."


def test_only_the_parts_within_a_text_are_replaced() -> None:
    """`disguise_within` replaces the name inside the checker's words and leaves the frame."""
    framed = "calu's frame: calu checks this. Weigh it."
    assert disguise_within(framed, ["calu checks this.", ""]) == (
        f"calu's frame: {COVER} checks this. Weigh it."
    )


REPOSITORY = Path(__file__).resolve().parents[2]
"""The root of the repository, found from this file's path (`tests/unit/`)."""


def test_the_cover_name_is_written_out_nowhere_in_the_python_files_of_the_tests() -> None:
    """Requirement 95, for the files outside the package: no Python file under `tests/`,
    `uitest/` or `scripts/` holds the cover name as a word in any capitalization (not
    directly preceded or followed by a letter, so a longer word that contains it, such as a
    user's first name, is no hit), so that a search of the machine for it does not find this
    project. The test reads those files (not `__pycache__`) and writes nothing."""
    word = re.compile(rf"(?<![A-Za-z]){re.escape(COVER)}(?![A-Za-z])", re.IGNORECASE)
    found: list[str] = []
    for directory in ("tests", "uitest", "scripts"):
        for path in sorted((REPOSITORY / directory).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            if word.search(path.read_text(encoding="utf-8", errors="replace")):
                found.append(str(path.relative_to(REPOSITORY)))
    assert found == []


def test_the_cover_name_is_written_out_nowhere_in_the_documents() -> None:
    """Requirement 95, for the documents: no Markdown file of the repository holds the cover
    name as a word in any capitalization. The documents for people write it with a character
    reference between its two halves, and the records say "the cover name" and "the decoy
    folder". The test reads `README.md`, `DOCUMENTATION.md`, `AGENTS.md`, `LICENSE.md` and
    every `*.md` file under `docs/`, `agent/records/`, `agent/standing-instructions/`,
    `extensions/` (without `node_modules`), `uitest/` and `.claude/skills/`. It writes nothing.
    The session traces in `agent/traces/` are not read: they are not in git and record what
    was said."""
    word = re.compile(rf"(?<![A-Za-z]){re.escape(COVER)}(?![A-Za-z])", re.IGNORECASE)
    files = [REPOSITORY / name for name in ("README.md", "DOCUMENTATION.md", "AGENTS.md")]
    files.append(REPOSITORY / "LICENSE.md")
    for directory in (
        "docs",
        "agent/records",
        "agent/standing-instructions",
        "extensions",
        "uitest",
        ".claude/skills",
    ):
        files.extend(
            path
            for path in sorted((REPOSITORY / directory).rglob("*.md"))
            if "node_modules" not in path.parts
        )
    assert len(files) > 20, "the documents are found"
    found = [
        str(path.relative_to(REPOSITORY))
        for path in files
        if path.is_file() and word.search(path.read_text(encoding="utf-8", errors="replace"))
    ]
    assert found == []
    half = f"{COVER[:2]}&#8288;{COVER[2:]}"
    assert half in (REPOSITORY / "README.md").read_text(encoding="utf-8"), (
        "the README names the folder with the character reference"
    )
