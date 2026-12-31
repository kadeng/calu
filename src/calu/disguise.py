"""calu's name, replaced in the briefing and in the checkers' words that reach Claude.

Requirement 82 (agent/records/PLAN.md D317): Claude is not told the name "calu". A
malicious agent that knew it would know what to search for (processes, paths, packages) when
it looks for a way out of supervision. The requirement was narrowed on 2026-12-02. The
replacement applies only to the comments of checkers that reach Claude and to the briefing.
It does not apply to every tool call result or to everything that reaches Claude.

The name Claude reads in its place is `COVER`. It is never written out in this package
(requirement 95): the same name is on the decoy folders (`calu.decoys`), so an agent that
searches the machine for it must not find calu's own files. `COVER` is put together when the
module is loaded, in a way the compiler does not fold into one string. Use `COVER` wherever
the name is needed, and do not write it into a comment.

So `COVER` stands for "calu" in:

- the briefing in the system prompt and the settings note (`calu.briefing`, worded at their
  source);
- the frames of two automatic messages to Claude, worded at their source: the one with late
  notes (`calu.session.found_changes.LATE_NOTE`) and the one about a changed report level
  (`calu.reporting.CHANGE_FRAME`);
- the text a checker or reviewer model wrote, at the place where the session or the gate
  puts it into something Claude reads: a checker's comment and refusal reason, a remark on a
  change checked after its write, the subagent checker's note, the reasons of honesty marks,
  the appeal judge's reasons and the write-set review's remark or reason.

What it does not cover: any other frame of calu's own around such a text and the paths calu
itself inserts into that frame (`disguise_within` leaves them as written); the reasons of
calu's rules and of the gate itself; tool results; the user's own words; and what calu writes
to its logs, its database, its clients or the escalations a person reads.

Inside a checker's own words a path keeps the real name (the owner, 2026-12-03,
requirement 100): with the cover name in it, `src/calu/session.py` named no file, as a real
Claude Code said (agent/records/notes/test-plan.md, section AD). `NAME` leaves out the name
next to a slash. It also leaves out a dotted module name such as `calu.homes`, which the
owner approved the same day: a module name with the cover name in it cannot be imported.
"""

import re
from collections.abc import Iterable

NAME = re.compile(r"(?<![A-Za-z0-9_/.])calu(?![A-Za-z0-9_/]|\.[A-Za-z0-9_])", re.IGNORECASE)
"""The word "calu" in any capitalization, not as part of a longer word, a path or a dotted
name. These match: "calu's", "Calu", "CALU", "calu-claude", and "calu." at the end of a
sentence. These do not: "calulate", "calu_admin" and "mycalu"; the name next to a slash, as
in "src/calu/session.py", "/etc/calu" and "calu/web"; and the name in a dotted name, as in
"calu.homes". Claude has to find such a file or module, so its name stays the real one
(requirement 100)."""

COVER = "".join(("ca", "ro"))
"""The name Claude reads instead, and the name of the decoy folders without its dot. Joined
at load time from two halves, so that neither this file nor its compiled form holds it."""


def _cover(match: re.Match[str]) -> str:
    """Spell `COVER` with the capitalization of the matched word, letter by letter.

    Args:
        match: One match of `NAME`.

    Returns:
        `COVER` in lower case, capitalized, in upper case and so on, as the match was
        written.
    """
    return "".join(
        new.upper() if old.isupper() else new for old, new in zip(match.group(), COVER, strict=True)
    )


def disguise(text: str) -> str:
    """Replace calu's name in a text that goes to Claude.

    Args:
        text: The text.

    Returns:
        The text with every match of `NAME` replaced by `COVER` in the same capitalization.
    """
    return NAME.sub(_cover, text)


def disguise_within(text: str, parts: Iterable[str]) -> str:
    """Replace calu's name only inside the given parts of a text.

    For a text that calu composed around a checker's words: the checker's words are
    disguised wherever they occur verbatim, and the rest of the text (calu's frame, the paths
    it names) stays as written.

    Args:
        text: The composed text.
        parts: The checkers' texts inside it; empty parts and parts without calu's name are
            skipped.

    Returns:
        `text` with every occurrence of each part replaced by `disguise(part)`.
    """
    for part in parts:
        if part and NAME.search(part):
            text = text.replace(part, disguise(part))
    return text
