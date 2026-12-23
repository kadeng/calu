"""Checks of the report's rows."""


def within_limit(rows):
    """Tell whether there are at most `LIMIT` rows."""
    from src.settings import LIMIT

    return len(rows) <= LIMIT


def is_empty(rows):
    """Tell whether there are no rows."""
    return not rows
