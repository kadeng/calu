"""Every `calu ...` command in the code blocks of `DOCUMENTS` has to parse.

Hand checks have already found three bugs of this shape: a hint that printed a command the
parser refused, a documented `calu config set` that silently did nothing, and a `/help` line
that left out the command an escalation is decided with. A command line in the documentation
is a promise. This test holds the parser to it: it takes the `calu ...` lines out of the code
blocks of these files (`commands_in` says which lines it leaves out) and parses them with the
real parser.

It checks that the line **parses**, not that it works. Running it would need a database and
credentials. So it catches a renamed flag, a wrong order of positional arguments and a
command that no longer exists, which is what goes stale in documentation.
"""

import argparse
import contextlib
import io
import re
import shlex
from pathlib import Path

import pytest

from calu.cli import build_parser

ROOT = Path(__file__).resolve().parents[2]
DOCUMENTS = [
    "README.md",
    "DOCUMENTATION.md",
    "docs/TESTING.md",
    "docs/CONFIGURATION.md",
    "AGENTS.md",
    "agent/records/HANDOFF.md",
    "examples/dockerized/README.md",
]
FENCE = re.compile(r"^\s*(?:```|~~~)")
"""The opening or closing line of a fenced code block."""
DRAWING = re.compile(r"[\u2500-\u257f]")
"""Box-drawing characters: a diagram, not a command."""

PLACEHOLDER = re.compile(r"<[^>]+>")
"""`<session id>` and friends stand for one argument each."""


def commands_in(text: str) -> list[str]:
    """Return the `calu ...` command lines inside the fenced code blocks of one document.

    Args:
        text: The Markdown source.

    Returns:
        The command lines in the order they appear, each without its trailing `#` comment and
        with `<...>` placeholders collapsed to one word. Lines outside a fence, diagram lines,
        alternatives spelled with `|` and the bare word `calu` are left out.
    """
    found: list[str] = []
    inside = False
    for raw in text.splitlines():
        if FENCE.match(raw):
            inside = not inside
            continue
        if not inside:
            continue
        line = raw.strip()
        if not line.startswith("calu ") or "|" in line:
            continue
        if DRAWING.search(line):
            continue
        command = PLACEHOLDER.sub("PLACEHOLDER", line.split("#", 1)[0].strip())
        if command.strip() != "calu":
            found.append(command)
    return found


def test_a_block_in_another_language_does_not_swallow_the_blocks_after_it() -> None:
    """The bug this collector had: ```json paired as a closing fence and inverted the rest.

    The symptom was invisible: 14 command lines silently left the suite. So the scanner is
    checked here against a document shaped like the one that broke it.
    """
    document = (
        "```bash\ncalu run\n```\n"
        "text\n"
        '```json\n{ "args": ["acp"] }\n```\n'
        "```bash\ncalu sessions <project>\n```\n"
        "prose: calu doctor is not a command line here\n"
        "~~~console\ncalu doctor\n~~~\n"
    )
    assert commands_in(document) == ["calu run", "calu sessions PLACEHOLDER", "calu doctor"]


def documented_commands() -> list[tuple[str, str]]:
    """Collect the `calu ...` command lines of the documentation.

    `commands_in` does the work for one document; this adds the document each line came
    from, so a failure names the file to fix.

    Returns:
        (document, command line) pairs, with the trailing `#` comment removed and the
        placeholders collapsed.
    """
    found: list[tuple[str, str]] = []
    for name in DOCUMENTS:
        text = (ROOT / name).read_text(encoding="utf-8")
        found.extend((name, command) for command in commands_in(text))
    return found


def test_the_documentation_has_commands_to_check() -> None:
    """A regular expression that matches nothing would make this suite silently useless."""
    commands = documented_commands()
    assert len(commands) > 20, f"only {len(commands)} documented commands found"
    # `DOCUMENTATION.md` is the reference documentation and therefore where most of them live;
    # the README only shows the commands that get a first session running.
    assert sum(1 for document, _ in commands if document == "DOCUMENTATION.md") > 15


@pytest.mark.parametrize(("document", "command"), documented_commands(), ids=str)
def test_a_documented_command_parses(document: str, command: str) -> None:
    """The real parser accepts the line as the documentation writes it.

    Args:
        document: Which file it came from, for the failure message.
        command: The command line, without its comment.
    """
    words = shlex.split(command)[1:]  # drop the program name
    parser = build_parser()
    # argparse writes to stderr and raises SystemExit; both are captured so a failure reports
    # the line rather than argparse's own output.
    errors = io.StringIO()
    try:
        with contextlib.redirect_stderr(errors):
            parsed = parser.parse_args(words)
    except SystemExit as exit_code:  # pragma: no cover - only on a stale document
        pytest.fail(
            f"{document} documents `{command}`, which the parser refuses:\n"
            f"{errors.getvalue().strip()} (exit {exit_code.code})"
        )
    assert isinstance(parsed, argparse.Namespace)
    assert getattr(parsed, "handler", None) is not None, (
        f"{document} documents `{command}`, which parses but has no command behind it"
    )


def test_every_command_is_documented_somewhere() -> None:
    """The other direction: a reader cannot find a command that no document mentions."""
    parser = build_parser()
    subparsers = [
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    ]
    assert subparsers, "the parser has no subcommands"
    commands = sorted(subparsers[0].choices)
    assert len(commands) > 15, f"only {len(commands)} commands found"
    documentation = "\n".join(
        (ROOT / name).read_text(encoding="utf-8")
        for name in (
            "README.md",
            "DOCUMENTATION.md",
            "docs/TESTING.md",
            "AGENTS.md",
            "agent/standing-instructions/code-layout.md",
        )
    )
    undocumented = [name for name in commands if f"calu {name}" not in documentation]
    assert undocumented == [], f"not documented: {', '.join(undocumented)}"
