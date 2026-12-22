"""The report of a day's sales."""

from shop.rates import fee, rate

STANDARD = rate("standard")
BASE_FEE = fee(100.0)


def total(net: float) -> float:
    """Return the net amount with the standard tax on it."""
    return net * (1 + STANDARD)


def heading() -> str:
    """Return the report's heading."""
    return "Sales"
