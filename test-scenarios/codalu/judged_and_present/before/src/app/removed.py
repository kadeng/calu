from app.store import save


def removed():
    """Keep the second record on this machine."""
    return save(2)
