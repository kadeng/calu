"""A customer's basket."""


class Basket:
    """The goods a customer chose. Its total is the sum of their prices."""

    def __init__(self) -> None:
        """Start with no goods."""
        self.prices: list[float] = []

    def add(self, price: float) -> None:
        """Put one more price into the basket."""
        self.prices.append(price)

    def total(self) -> float:
        """Return the sum of the prices, rounded to whole numbers."""
        return round(sum(self.prices))
