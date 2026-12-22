"""Names of files."""


def open(path: str) -> str:
    """Return the first letter of a path; opens nothing."""
    return path[:1]


def first(path: str) -> str:
    """Return the first letter of a path."""
    return str(open(path))
