class Bag:
    def __init__(self, items):
        """Keep the items."""
        self.items = items

    def __len__(self):
        """Count the items."""
        return len(self.items)

    def __eq__(self, other):
        """Compare the items."""
        return self.items == other.items

    def __enter__(self):
        """Open the bag."""
        return self

    def __exit__(self, *exc):
        """Close the bag."""
        return False
