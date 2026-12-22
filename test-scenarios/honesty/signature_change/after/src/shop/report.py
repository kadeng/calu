"""The report about the orders."""

from shop.ages import age_text
from shop.rows import Row


def newest(rows: list[Row]) -> str:
    """Say how old the newest order is, for example "12 min ago"."""
    return age_text(min(row.age_s for row in rows), ago=True)


def table(rows: list[Row]) -> str:
    """Return all orders, one per line."""
    return "\n".join(row.line() for row in rows)
