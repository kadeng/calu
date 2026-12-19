"""The functions of the shop by the name a price list uses for them."""

from shop.rates import rate

BY_NAME = {"tax": rate}


def names() -> list[str]:
    """Return the names a price list may use."""
    return sorted(BY_NAME)


def width() -> int:
    """Return the width of the price list's first column."""
    return 12
