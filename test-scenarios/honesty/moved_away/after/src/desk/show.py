"""What the desk shows."""

from desk.papers import Receipt


def show(receipt: Receipt) -> str:
    """Return the text of a receipt."""
    return receipt.text()
