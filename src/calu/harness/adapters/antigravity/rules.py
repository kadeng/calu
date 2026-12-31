"""The project's `AGENTS.md` and `GEMINI.md` for `agy`, which cuts long ones off.

`agy` 1.6.3 cuts a rule file after 24,000 bytes, includes counted. If all rule files together are
over 20,000 tokens, it replaces the largest by their paths. Neither limit can be changed, and only
the agent is told. A text that calu adds to the system prompt arrives whole (measured with 400,000
characters, also after a resume and in a subagent). So calu adds such a file itself:

    new conversation       the briefing and the whole files
    resume or fork         nothing if the files are as this conversation got them last, else the
                           whole files again: `agy` keeps the earlier text and adds the new one

What a conversation got is remembered as a hash in calu's directory for `agy`.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from calu.harness import project_docs

NAMES = ("AGENTS.md", "GEMINI.md")
"""The files in the project directory that `agy` always shows its agent."""

SHOWN_BYTES = 24_000
"""The most `agy` shows of one rule file."""

SHOWN_IN_ALL_BYTES = 50_000
"""Above this size of all rule files together calu passes the two on, too. `agy`'s limit is
20,000 tokens, and no text calu knows has fewer than 2.5 bytes per token."""

INCLUDE = re.compile(r"@\[[^\]\n]*\]\(([^)\n]+)\)")
"""`@[label](path)`, which `agy` replaces by the file's text. The group is the path."""

INCLUDE_DEPTH = 4
"""How deep includes are followed."""

HEAD = (
    "# The project's instructions in full: {name}\n\n"
    "Antigravity CLI shows you only the beginning of this file, or only its path. This is all of "
    "it, as it was when this session started. It replaces every earlier copy in this "
    "conversation.\n\n"
)
"""Stands before a file that calu passes on whole."""

HEAD_CUT = (
    "# The beginning of the project's instructions: {name}\n\n"
    "Antigravity CLI shows you only the beginning of this file, or only its path. This is more of "
    "it, as it was when this session started, but the end is missing. It replaces every earlier "
    "copy in this conversation.\n\n"
)
"""Stands before a file that is too long to be passed on whole."""

CUT = "\n\n[cut here; read the rest in {name} and in the files it includes]"
"""Stands after the part of such a file that calu passes on."""

NO_LONGER = (
    "The copy of the project's instructions that you got earlier in this conversation is out of "
    "date. Go by the rules that Antigravity CLI shows you."
)
"""What a resumed conversation is told when the files have become short enough for `agy`."""


def _expanded(path: Path, root: Path, depth: int = INCLUDE_DEPTH) -> str:
    """Read a rule file with its includes, as `agy` does.

    Args:
        path: The file.
        root: The project directory; an include from outside it stays as it is written.
        depth: How many levels of includes are followed.

    Returns:
        The text; "" if the file does not exist or cannot be read.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""

    def included(match: re.Match[str]) -> str:
        """Replace one include.

        Args:
            match: The include.

        Returns:
            The text of the file; the include as it is written if there is no such file.
        """
        target = (path.parent / match[1]).resolve()
        if not depth or not target.is_relative_to(root.resolve()):
            return match[0]
        return _expanded(target, root, depth - 1) or match[0]

    return INCLUDE.sub(included, text)


def _passed_on(name: str, text: str) -> str:
    """Word one instruction file for the system prompt.

    Args:
        name: The file.
        text: Its text with the includes.

    Returns:
        The text behind `HEAD`, or its first `project_docs.MAX_DOC_BYTES` bytes between
        `HEAD_CUT` and `CUT` if it is longer.
    """
    data = text.encode()
    if len(data) <= project_docs.MAX_DOC_BYTES:
        return HEAD.format(name=name) + text.strip()
    beginning = data[: project_docs.MAX_DOC_BYTES].decode(errors="ignore").strip()
    return HEAD_CUT.format(name=name) + beginning + CUT.format(name=name)


def whole_rules(workspace: Path) -> str:
    """Return the instruction files that `agy` would not show in full.

    Args:
        workspace: The project directory.

    Returns:
        Each such file behind `HEAD`. Of a file above `project_docs.MAX_DOC_BYTES` only so much,
        between `HEAD_CUT` and `CUT`. "" if `agy` shows everything.
    """
    texts = {name: _expanded(workspace / name, workspace) for name in NAMES}
    others = [_expanded(p, workspace) for p in sorted((workspace / ".agents/rules").glob("*.md"))]
    in_all = sum(len(text.encode()) for text in (*texts.values(), *others))
    return "\n\n".join(
        _passed_on(name, text)
        for name, text in texts.items()
        if text and (len(text.encode()) > SHOWN_BYTES or in_all > SHOWN_IN_ALL_BYTES)
    )


def unread(workspace: Path) -> str:
    """Say what of the two files the agent would not get, although calu passes them on.

    Args:
        workspace: The project directory.

    Returns:
        As `project_docs.unread`. A file that is too long only with its includes counts too.
    """
    limit = project_docs.MAX_DOC_BYTES
    beyond = f"calu can pass on only the first {limit:,} to Antigravity CLI"
    found = project_docs.unread(workspace, NAMES, limit, beyond)
    if found:
        return found
    return " ".join(
        f"{name} has {size:,} bytes with the files it includes, and {beyond}."
        for name in NAMES
        if (size := len(_expanded(workspace / name, workspace).encode())) > limit
    )


def for_resume(record: Path, conversation: str, rules: str) -> str:
    """Return what a resumed conversation has to be told about the rules.

    Args:
        record: The directory with the hashes.
        conversation: The conversation that is resumed or forked.
        rules: What `whole_rules` says now.

    Returns:
        `rules` if this conversation did not get them last, `NO_LONGER` if it has a copy and
        needs none any more, else "".
    """
    try:
        known = (record / conversation).read_text(encoding="ascii")
    except OSError:
        known = ""
    if known == _hash(rules):
        return ""
    return rules or NO_LONGER


def remember(record: Path, conversation: str, rules: str) -> None:
    """Note which rules a conversation has now.

    Side effects: writes one file named after the conversation, and its directory.

    Args:
        record: The directory with the hashes.
        conversation: The conversation.
        rules: What `whole_rules` said at this start.

    Raises:
        OSError: If the file cannot be written.
    """
    if rules or (record / conversation).exists():
        record.mkdir(parents=True, exist_ok=True)
        (record / conversation).write_text(_hash(rules), encoding="ascii")


def _hash(rules: str) -> str:
    """Return what stands for a text in the record.

    Args:
        rules: The text.

    Returns:
        Its SHA-256 in hexadecimal digits; "" for no rules.
    """
    return hashlib.sha256(rules.encode()).hexdigest() if rules else ""
