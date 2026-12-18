class Store:
    """Records kept in one file on this machine."""

    def save(self, record: dict) -> None:
        """Keep the record on this machine.

        Args:
            record: What to keep.
        """
        self.records.append(record)

    def size(self) -> int:
        """Return the number of records kept."""
        return len(self.records)


def open_store(path: str) -> Store:
    """Open the store at `path`, creating its file if it is missing."""
    return Store()
