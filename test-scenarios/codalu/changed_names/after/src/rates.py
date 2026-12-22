"""Prices with tax."""

from tax import high as rate


class Table:
    """A table of prices."""

    columns = (
        "name",
        "price with tax",
    )
    width = 80

    def head(self):
        """Return the names of the columns."""
        return self.columns

    def line(self):
        """Return a line as wide as the table."""
        return "-" * self.width


def gross(price):
    """Return the price with the low tax."""
    return price * (1 + rate())


def net(price):
    """Return the price as it is."""
    return price
