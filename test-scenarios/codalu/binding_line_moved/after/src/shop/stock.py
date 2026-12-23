from shop.rates import limit

SPARE = 1
TOTAL = limit()


def room(count):
    """Return how many more than count may be ordered."""
    return TOTAL - count


def spare():
    """Return how many are kept back."""
    return SPARE
