class Round:
    def area(self):
        """Return the area of a circle."""
        return 3


class Flat:
    def area(self):
        """Return 0: a flat thing has no area."""
        return 0


class Coin(Round):
    """A coin."""
