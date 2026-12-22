"""The rates and fees of the shop."""

KINDS = ("standard", "reduced")


def rate(kind: str) -> float:
    """Return the tax rate of a kind of goods."""
    return 0.19 if kind == "standard" else 0.07
