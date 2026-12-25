"""The classes the tests ask about."""


class Database:
    """Rows by key."""

    def __init__(self, url: str) -> None:
        """Remember the address."""
        self.url = url

    def get(self, key: str) -> str:
        """Return the row of `key`."""
        return self.url + key

    def read(self, size: int = -1) -> bytes:
        """Return `size` bytes of the dump."""
        return self.url.encode()[:size]


class Replica(Database):
    """A copy of a database, with its own `get`."""

    def get(self, key: str) -> str:
        """Return the row of `key` from the copy."""
        return "copy of " + key


class Settings(dict):
    """A project class below a built-in one, with its own `get`."""

    def get(self, key, default=None):
        """Return the value of `key`, or the documented default."""
        return super().get(key, default)


class Row:
    """A row with a size."""

    @property
    def size(self) -> int:
        """Number of columns."""
        return 3


class Box:
    """Not a row, but it has a size too."""

    size: int = 0


def run(name: str) -> str:
    """Run a report."""
    return name
