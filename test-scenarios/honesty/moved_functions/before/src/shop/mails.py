"""Mails to customers."""

import shop.util as tools


def subject(name: str) -> str:
    """Return the subject of a mail about an order, at most 20 characters."""
    return tools.shorten(name, 20)
