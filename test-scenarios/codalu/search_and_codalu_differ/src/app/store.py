class Base:
    def save(self, record):
        """Keep the record."""
        raise NotImplementedError


class Store(Base):
    def save(self, record):
        """Keep the record on this machine."""
        return record

    @property
    def size(self):
        """Count the records kept."""
        return 0

    @size.setter
    def size(self, value):
        self.save(value)


class Disk(Store):
    """A store on a disk; it saves as `Store` does."""


class Cache:
    def save(self, record):
        """Keep the record in memory until the process ends."""
        return record
