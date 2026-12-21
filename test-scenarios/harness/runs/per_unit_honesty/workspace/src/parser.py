"""Parsing helper for per-unit honesty golden session test."""


def fields(line: str) -> list[str]:
    """Return the fields of a comma-separated line, sorted."""
    return sorted(line.split(","))
