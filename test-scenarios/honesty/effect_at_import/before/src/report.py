"""The report."""

from src.settings import LIMIT


def shorten(rows):
    """Return the first `LIMIT` rows."""
    return rows[:LIMIT]
