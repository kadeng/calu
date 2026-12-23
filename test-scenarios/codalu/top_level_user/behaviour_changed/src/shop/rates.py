"""The rates and fees of the shop."""

KINDS = ("standard", "reduced")


def rate(kind: str) -> float:
    """Return the tax rate of a kind of goods."""
    return 0.19 if kind == "standard" else 0.07


def fee(amount: float) -> float:
    """Return the handling fee for an amount."""
    return round(amount * 0.01, 2)
