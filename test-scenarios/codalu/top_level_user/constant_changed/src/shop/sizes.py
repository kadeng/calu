"""The sizes of the shop's boxes."""


def scale(size: int) -> int:
    """Return the size doubled."""
    return size * 2


LARGE = scale(25)


def fits(size: int) -> bool:
    """Say whether something of a size fits into a large box."""
    return size <= LARGE


def unit() -> str:
    """Return the unit of every size."""
    return "cm"
