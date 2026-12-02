"""calu's name, replaced in everything calu itself tells Claude.

The owner, 2026-12-02: Claude is not told the name "calu". A malicious agent that knew it
would know what to search for (processes, paths, packages) when it looks for a way out of
supervision. Every text that calu, or one of its checkers, hands to Claude Code calls it
"caro" instead: the briefing in the system prompt, the reasons and context of the hooks,
calu's own notes and messages, and the checkers' reasons and comments within them. The
replacement is a regular expression at the boundary to Claude Code (`SdkRunner`), so that no
text slips through because someone forgot it.

What it does not cover: the user's own words (a chat message, an injected message, a
person's note sent as the user's), which are passed on as written; and what Claude reads by
itself in files, command output or the process list.
"""

import re

NAME = re.compile(r"(?<![A-Za-z0-9_])calu(?![A-Za-z0-9_])", re.IGNORECASE)
"""The word "calu" in any capitalization, not as part of a longer word: "calu's", "Calu",
"CALU" and "calu-claude" match; "calulate", "calu_admin" and "mycalu" do not."""

COVER = "caro"
"""The name Claude reads instead."""


def _cover(match: re.Match[str]) -> str:
    """Spell `COVER` with the capitalization of the matched word, letter by letter.

    Args:
        match: One match of `NAME`.

    Returns:
        "caro", "Caro", "CARO" and so on, as the match was written.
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
