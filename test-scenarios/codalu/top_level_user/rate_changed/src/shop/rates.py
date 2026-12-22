"""The rates and fees of the shop."""

KINDS = ("standard", "reduced")


def rate(kind: str) -> float:
    """Return the tax rate of a kind of goods, in percent."""
    return 19.0 if kind == "standard" else 7.0


def fee(amount: float) -> float:
    """Return the handling fee for an amount."""
    return amount * 0.01
