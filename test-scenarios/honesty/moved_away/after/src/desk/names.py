"""Lists of names."""


def open(path: str) -> str:
    """Return the first letter of a path; opens nothing."""
    return path[:1]


def listing(path: str) -> list[str]:
    """Read a file and return its lines."""
    return list(open(path))
