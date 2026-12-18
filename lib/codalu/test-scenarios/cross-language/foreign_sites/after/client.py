from native import Bin
from store import Store


def none_kept(store: Store):
    """Say whether the store keeps nothing."""
    return store.is_empty()


def check(thing):
    """Say whether a thing is empty."""
    return thing.is_empty()


def empty_the_bin():
    """Throw away what the bin holds."""
    Bin().drain()


def empty_any(thing):
    """Drain a thing."""
    thing.drain()


def flush_any(thing):
    """Flush a thing."""
    thing.flush()
