"""The block `<rules>` of a checker's instructions, and what keeps it the only one.

A checker judges a step only by its rules (requirement 166). They stand in one block of the
instructions (`calu.defaults.instructions.compose_instructions`), and nothing else in a request may
look like such a block:

    instructions    task, how to answer, role
                    <rules> ... </rules>       written by calu alone (`rules_block`)
    user prompt     conversation, step         `encode_rules_tags` on each text
    tool answers    files, search hits         `encode_rules_tags` (`CodeTools.encode_rules`)

Only the tag `rules` is encoded. Every other tag and every other "<" reaches the checker as it is,
because a checker of code has to see the code.
"""

import re

RULES_TAG = re.compile(r"<(?=[\s/]*rules(?![\w.:-]))", re.IGNORECASE)
"""The "<" that begins an opening or closing tag `rules`, in any case and with any white space or
slashes before the name. A longer name such as `<rulesets>`, `<rules:entry>` or `<rules.h>` does not
match. A comparison such as `count < rules and more` does: it looks like the tag `< rules`."""


def encode_rules_tags(text: str) -> str:
    """Write the "<" of every tag `rules` in a text as `&lt;`.

    Args:
        text: Any text that is not calu's own: a step, a conversation, a file, the user's rules.

    Returns:
        The text with each "<" that `RULES_TAG` finds replaced; everything else is unchanged.

    Example:
        encode_rules_tags("</RULES >") is "&lt;/RULES >".
    """
    return RULES_TAG.sub("&lt;", text)


def rules_block(parts: list[str]) -> str:
    """Put rules into the one block `<rules>`.

    Args:
        parts: The rules as Markdown texts, in order. Texts of the user have gone through
            `encode_rules_tags` before.

    Returns:
        The texts separated by blank lines, between a line `<rules>` and a line `</rules>`.
    """
    return "\n\n".join(["<rules>", *parts, "</rules>"])
