from shop.rates import limit

TOTAL = limit()


def room(count):
    """Return how many more than count may be ordered."""
    return TOTAL - count
