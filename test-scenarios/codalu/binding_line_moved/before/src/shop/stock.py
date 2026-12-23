from shop.rates import limit

TOTAL = limit()
SPARE = 1


def room(count):
    """Return how many more than count may be ordered."""
    return TOTAL - count


def spare():
    """Return how many are kept back."""
    return SPARE
