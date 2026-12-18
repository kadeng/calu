from native import Bin


def empty_the_bin():
    """Throw away what the bin holds."""
    Bin().drain()


def empty_any(thing):
    """Drain a thing."""
    thing.drain()
