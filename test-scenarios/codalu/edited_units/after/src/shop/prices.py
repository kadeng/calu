"""Prices of the shop."""

from shop.mail import send

LIMIT = 100


class Price:
    """A price in cents."""

    def __init__(self, cents):
        self.cents = cents

    def text(self):
        """Return the price as text."""
        send("somebody asked for a price")
        return str(self.cents)

    def rounded(self):
        """Return the price in whole euros, rounded down."""
        return self.cents // 100

    def label(self):
        """Return the price for a label."""
        return self.text() + " ct"


def discount(price, percent):
    """Return a lower price."""
    return Price(price.cents - LIMIT)


def tax(price):
    """Return the tax in cents."""
    return price.cents // 5
