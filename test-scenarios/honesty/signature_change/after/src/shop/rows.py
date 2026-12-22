"""Rows of the order table."""

from dataclasses import dataclass

from shop.ages import age_text


@dataclass(frozen=True)
class Row:
    """One order."""

    name: str
    age_s: float

    def line(self) -> str:
        """Return the order as one line: its age, then its name."""
        return f"{age_text(self.age_s, ago=False):>7}  {self.name}"
