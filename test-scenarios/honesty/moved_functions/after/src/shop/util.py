"""Helpers of the shop."""

from shop.text import shorten

LIMIT = 40


def label(name: str) -> str:
    """Return a name for a label, cut to 40 characters."""
    return shorten(name, LIMIT)
