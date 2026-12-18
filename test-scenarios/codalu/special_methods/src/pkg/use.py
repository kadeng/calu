from pkg.model import Bag


def make():
    """Make a bag with one item."""
    return Bag([1])


def count(bag: Bag):
    """Count the items of a bag."""
    return len(bag)


def same(first: Bag, second: Bag):
    """Say whether two bags hold the same items."""
    return first == second


def within(bag: Bag):
    """Open a bag and return it."""
    with bag as opened:
        return opened


def nothing(numbers):
    """Count some numbers."""
    return len(numbers)
