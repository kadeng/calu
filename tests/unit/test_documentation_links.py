"""Every relative link in the Markdown files of `DOCUMENTS` points at something that exists.

A link to a file that was renamed, or to a heading that was rewritten, makes the documentation
lie about itself, and nothing says so. Markdown renders a dead anchor as an ordinary link that
quietly scrolls nowhere. A hand check on 2026-11-10 found one: the guide's own table of
contents still pointed at a section that had been renamed. One such link is too many to leave
to hand checks.

An anchor is checked only when its target is one of these files too. An `http(s)` link is not
checked: it needs the network and would make the suite depend on other people's servers.
"""

import re
from pathlib import Path

import pytest

from calu.harness.adapters.antigravity.rules import SHOWN_BYTES

ROOT = Path(__file__).resolve().parents[2]

DOCUMENTS = (
    "README.md",
    "DOCUMENTATION.md",
    "LICENSE.md",
    "AGENTS.md",
    "agent/standing-instructions/code-layout.md",
    "agent/standing-instructions/repository-files.md",
    "agent/records/HANDOFF.md",
    "agent/records/PLAN.md",
    "agent/records/REQUIREMENTS.md",
    "docs/TESTING.md",
    "docs/CONFIGURATION.md",
    "src/calu/defaults/checkers/README.md",
)

LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
"""An inline Markdown link; the group is its target."""


def anchors_of(text: str) -> set[str]:
    """Return the heading anchors a Markdown document offers.

    The rule is GitHub's: lower-case the heading, drop everything that is not a word
    character, a space or a hyphen, then replace spaces with hyphens. `## The models: Claude
    Code's account` therefore becomes `the-models-claude-codes-account`.

    Args:
        text: The document's source.

    Returns:
        The anchors, without the leading `#`.
    """
    found: set[str] = set()
    for line in text.splitlines():
        if line.startswith("#"):
            title = line.lstrip("#").strip()
            found.add(re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-"))
    return found


@pytest.mark.parametrize("name", DOCUMENTS)
def test_every_relative_link_and_anchor_resolves(name: str) -> None:
    """Check one document's links against the files and headings they name.

    Args:
        name: The document, relative to the repository root.
    """
    text = (ROOT / name).read_text(encoding="utf-8")
    known = {other: anchors_of((ROOT / other).read_text(encoding="utf-8")) for other in DOCUMENTS}
    broken: list[str] = []
    for target in LINK.findall(text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        file_part, _, anchor = target.partition("#")
        path = ((ROOT / name).parent / file_part).resolve() if file_part else (ROOT / name)
        if not path.exists():
            broken.append(f"{target}: no such file")
            continue
        relative = str(path.relative_to(ROOT))
        if anchor and relative in known and anchor not in known[relative]:
            broken.append(f"{target}: {relative} has no heading with that anchor")
    assert broken == [], f"{name}:\n  " + "\n  ".join(broken)


def test_the_check_would_notice_a_dead_anchor() -> None:
    """The anchor rule has to match GitHub's, or the test above passes on anything."""
    anchors = anchors_of("# calu\n## The models: Claude Code's account, and the checkers' own\n")
    assert "the-models-claude-codes-account-and-the-checkers-own" in anchors
    assert "calu" in anchors
    assert "the-models" not in anchors


def test_every_module_is_in_the_contributors_table() -> None:
    """`code-layout.md` lists what each module of `src/calu` is for.

    A module it omits is hard to find, so the test fails when one is missing. The first check,
    on 2026-11-11, found five missing modules, among them `honesty.py`.
    """
    layout = "agent/standing-instructions/code-layout.md"
    table = (ROOT / layout).read_text(encoding="utf-8")
    package = ROOT / "src" / "calu"
    missing = []
    for entry in sorted(package.iterdir()):
        if entry.name.startswith(("_", ".")) or entry.name == "py.typed":
            continue
        key = f"`src/calu/{entry.name}/`" if entry.is_dir() else f"`src/calu/{entry.name}`"
        if entry.is_dir() or entry.suffix == ".py":
            if key not in table:
                missing.append(key)
    assert missing == [], f"{layout} does not say what these are for: {', '.join(missing)}"


def test_an_agent_gets_all_of_agents_md_and_learns_of_every_standing_instruction() -> None:
    """AGENTS.md fits into what every agent shows by itself, also without calu.

    Each file in `agent/standing-instructions/` is mandatory reading, so AGENTS.md names it.
    """
    text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert len(text.encode()) <= SHOWN_BYTES
    directory = ROOT / "agent" / "standing-instructions"
    files = [path.relative_to(ROOT).as_posix() for path in sorted(directory.rglob("*.md"))]
    assert len(files) >= 2
    assert [name for name in files if f"`{name}`" not in text] == []
