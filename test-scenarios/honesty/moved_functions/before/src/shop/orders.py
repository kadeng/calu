"""Orders as text."""

from shop.util import LIMIT, quote, shorten


def row(name: str, count: int) -> str:
    """Return an order in one line, its name cut to 40 characters."""
    return f"{count} x {shorten(name, LIMIT)}"


def title(name: str) -> str:
    """Return the name in double quotes."""
    return quote(name)


def total(counts: list[int]) -> int:
    """Add up the counts."""
    return sum(counts)
