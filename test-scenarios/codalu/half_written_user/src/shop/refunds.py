from shop.store import Store


def refund(store: Store, order):
    """Keep the refund of an order on this machine."""
    return store.save({"refund": order}


def total(refunds):
    """Add the refunds up."""
    return sum(refunds)
