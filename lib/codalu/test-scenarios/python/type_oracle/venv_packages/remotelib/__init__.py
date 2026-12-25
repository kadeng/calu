"""An installed package without a word about the shop."""


class Client:
    """A connection to somewhere else."""

    def get(self, path: str) -> bytes:
        """Fetch `path`."""
        return path.encode()


def connect() -> Client:
    """Open a connection."""
    return Client()
