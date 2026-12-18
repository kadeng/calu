from app.aliases import persist


def through_an_alias(store, record):
    """Keep the record on this machine."""
    return persist(store, record)
