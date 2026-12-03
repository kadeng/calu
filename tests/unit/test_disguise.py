"""calu's name, replaced in what calu tells Claude (`calu.disguise`)."""

from collections.abc import Iterator
from pathlib import Path
from types import CodeType

import calu
from calu.briefing import BRIEFING
from calu.decoys import DIRECTORY, EXCLUDE_LINE
from calu.disguise import COVER, disguise, disguise_within

PACKAGE = Path(calu.__file__).parent
"""The directory of the installed package."""


def _strings(value: object) -> Iterator[str]:
    """Yield every string among the constants of compiled code, nested code included.

    Args:
        value: A code object or one of its constants.

    Yields:
        Each string constant; byte strings decoded as Latin-1.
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
    assert f"Leave every `{DIRECTORY}` folder alone" in BRIEFING
    assert "{" not in BRIEFING, "the placeholder of the name is filled in"
    assert EXCLUDE_LINE == f"/{DIRECTORY}/settings.json"


def test_the_name_is_replaced_in_any_capitalization_and_only_as_a_word() -> None:
    """Whole words in every spelling become "caro" in the same spelling; longer words that
    contain the name stay as they are."""
    assert (
        disguise("calu checks; Calu's note; CALU; cAlU") == "caro checks; Caro's note; CARO; cArO"
    )
    assert disguise("~/.config/calu and calu-claude") == "~/.config/caro and caro-claude"
    assert (
        disguise("calculate, calu_admin, mycalu, calu2") == "calculate, calu_admin, mycalu, calu2"
    )


def test_only_the_parts_within_a_text_are_replaced() -> None:
    """`disguise_within` replaces the name inside the checker's words and leaves the frame."""
    framed = "calu's frame: calu checks this. Weigh it."
    assert disguise_within(framed, ["calu checks this.", ""]) == (
        "calu's frame: caro checks this. Weigh it."
    )
