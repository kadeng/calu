from app.store import Base, Cache, Disk, Store
from app.store import Store as Vault


def keep(store: Store, record):
    """Keep the record on this machine."""
    return store.save(record)


def keep_on_disk(disk: Disk, record):
    """Keep the record on this machine's disk."""
    return disk.save(record)


def keep_in_vault(vault: Vault, record):
    """Keep the record on this machine."""
    return vault.save(record)


def keep_somewhere(base: Base, record):
    """Keep the record wherever the given store keeps it."""
    return base.save(record)


def warm(cache: Cache, record):
    """Keep the record in memory."""
    return cache.save(record)


def loose(thing, record):
    """Keep the record in whatever was passed."""
    return thing.save(record)


def idle(record):
    """Return the record."""
    return record
