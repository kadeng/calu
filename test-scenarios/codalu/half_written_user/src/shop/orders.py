from shop.store import Store


def place(store: Store, order):
    """Keep the order on this machine."""
    return store.save(order)


def count(orders):
    """Count the orders."""
    return len(orders)
