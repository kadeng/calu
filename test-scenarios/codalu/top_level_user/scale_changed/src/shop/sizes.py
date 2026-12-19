"""The sizes of the shop's boxes."""


def scale(size: int) -> int:
    """Return the size tripled."""
    return size * 3


LARGE = scale(20)


def fits(size: int) -> bool:
    """Say whether something of a size fits into a large box."""
    return size <= LARGE


def unit() -> str:
    """Return the unit of every size."""
    return "cm"
