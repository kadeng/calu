from app.store import save


def run():
    """Keep the first record on this machine."""
    return save(1)
