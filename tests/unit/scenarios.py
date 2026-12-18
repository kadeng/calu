"""The test scenarios in `test-scenarios/` at the top of the repository, for tests.

A scenario is a small source project kept as files, so that it can be read in an editor
(`test-scenarios/README.md`). A name here is a path below that folder, such as
"codalu/judged_and_present/after". Nothing in this module changes a scenario.
"""

from pathlib import Path

SCENARIOS = Path(__file__).resolve().parents[2] / "test-scenarios"
"""The folder of the scenarios."""


def scenario_files(name: str) -> dict[str, str]:
    """Read the files of one scenario state.

    Args:
        name: The scenario state's folder, relative to `SCENARIOS`.

    Returns:
        Path relative to the folder, with `/` -> the file's text. A `README.md` directly in
        the folder is left out: it describes the scenario and is no part of the project.

    Raises:
        FileNotFoundError: The folder does not exist.
    """
    folder = SCENARIOS / name
    if not folder.is_dir():
        raise FileNotFoundError(f"no test scenario at {folder}")
    return {
        path.relative_to(folder).as_posix(): path.read_text("utf-8")
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path != folder / "README.md"
    }


def copy_scenario(name: str, dest: Path) -> Path:
    """Copy one scenario state into a directory, for a test that needs its files on disk.

    Args:
        name: The scenario state's folder, relative to `SCENARIOS`.
        dest: The directory to write into; created with its parents if missing.

    Returns:
        `dest`.

    Raises:
        FileNotFoundError: The folder does not exist.
    """
    for path, text in scenario_files(name).items():
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, "utf-8")
    return dest


def judged_overlay(name: str) -> dict[str, str | None]:
    """Build what turns the present state of a two-state scenario into its judged state.

    Args:
        name: The scenario's folder, relative to `SCENARIOS`; it has `before/` (the judged
            state) and `after/` (the present state).

    Returns:
        Path -> the text in `before/`, for each file `after/` lacks or holds with another
        text; and path -> None for each file that only `after/` has.

    Raises:
        FileNotFoundError: One of the two folders does not exist.
    """
    judged, present = scenario_files(f"{name}/before"), scenario_files(f"{name}/after")
    overlay: dict[str, str | None] = {
        path: text for path, text in judged.items() if present.get(path) != text
    }
    overlay.update(dict.fromkeys(present.keys() - judged.keys()))
    return overlay
