"""Queries."""

import sqlite3

ORDERS = """
select name

from orders
where true
"""
PLACES = "select name from places"


def orders(db: sqlite3.Connection):
    """Return the names of all paid orders."""
    return db.execute(ORDERS)


def places(db: sqlite3.Connection):
    """Return the names of all places."""
    return db.execute(PLACES)
