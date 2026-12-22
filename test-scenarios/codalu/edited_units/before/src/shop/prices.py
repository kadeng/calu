"""Prices of the shop."""

from shop.mail import send

LIMIT = 10


class Price:
    """A price in cents."""

    def __init__(self, cents):
        self.cents = cents

    def text(self):
        """Return the price as text."""
        return str(self.cents)

    def rounded(self):
        """Return the price in euros."""
        return self.cents // 100

    def label(self):
        """Return the price for a label."""
        return self.text() + " ct"


def discount(price):
    """Return a lower price."""
    return Price(price.cents - LIMIT)


class Old:
    """A price of last year."""

    def text(self):
        """Return nothing."""
        return ""
