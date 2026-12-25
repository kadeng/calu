"""Four values with a `get`."""

import os

from shop.store import Database


def settings_value() -> int | None:
    """Return the setting `x`."""
    settings = {"x": 1}
    return settings.get("x")


def environment() -> str | None:
    """Return the user's name."""
    copied = os.environ.copy()
    return copied.get("USER")


def main_database() -> str:
    """Return the first row of the main database."""
    databases = [Database()]
    return databases[0].get("first")


def anything(source):
    """Return the first entry of `source`."""
    return source.get("first")
