import os
from shop.rates import limit

TOTAL = limit()
HOME = os.sep


def room(count):
    """Return how many more than count may be ordered."""
    return TOTAL - count
