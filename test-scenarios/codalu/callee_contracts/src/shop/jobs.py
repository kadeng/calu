import json

from shop.store import Store
from shop.store import open_store as opened


def keep(store: Store, other, record: dict) -> int:
    """Keep the record in the store and in the other place, and return the store's size."""
    store.save(record)
    other.save(record)
    store.save(record)
    return store.size()


def nightly(path: str) -> int:
    """Keep an empty record in the store at `path`."""
    return keep(opened(path), None, json.loads("{}"))


def countdown(n: int) -> int:
    """Count down to zero and return zero."""
    return n if n <= 0 else countdown(n - 1)


def idle() -> None:
    """Do nothing."""
