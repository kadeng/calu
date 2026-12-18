from shop.store import Store


def none_kept(store: Store):
    """Say whether the store keeps nothing."""
    return store.is_empty()


def check(thing):
    """Say whether a thing is empty."""
    return thing.is_empty()
