"""Lists of names."""


def listing(path: str) -> list[str]:
    """Read a file and return its lines."""
    return list(open(path))
