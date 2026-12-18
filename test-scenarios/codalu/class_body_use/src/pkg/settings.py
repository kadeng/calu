from dataclasses import dataclass, field

from pkg.limits import default_limit


@dataclass
class Settings:
    """The settings of a run. The limit and the retries default to the default limit."""

    limit: int = field(default_factory=lambda: default_limit())
    retries: int = default_limit()

    def describe(self):
        """Say the limit."""
        return f"limit {self.limit}"

    def reset(self):
        """Set the limit to the default limit."""
        self.limit = default_limit()

    def name(self):
        """Return the word "settings"."""
        return "settings"


def padded(size=default_limit()):
    """Return the size it is given, the default limit without one."""
    return size


def unrelated():
    """Return 3."""
    return 3


TOTAL = default_limit()


def budget():
    """Return the total."""
    return TOTAL
