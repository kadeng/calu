"""Texts and numbers for the shop's help page."""

HELP = "The rate of exchange is not the shop's business."

rate = 1.1


def help_text() -> str:
    """Return the help page's first line."""
    return HELP


def exchanged(amount: float) -> float:
    """Return an amount in the other currency."""
    return amount * rate
