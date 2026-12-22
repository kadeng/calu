"""The limits of the shop.

No order may exceed them."""

# The most one order may hold.
LIMITS = {
    # Pieces, not kinds.
    "items": 20,
    "price": 500,
}


def fits(count):
    """Say whether an order may hold this many items."""
    return count <= LIMITS["items"]


def idle(order):
    """Return the order as it is. The limits of the shop do not matter here."""
    return order
