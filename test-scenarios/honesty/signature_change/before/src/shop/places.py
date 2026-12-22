"""Places in the shop's price files."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Place:
    """One line of a price file."""

    path: str
    line: int


def first(places: tuple[Place, ...]) -> int:
    """Return the smallest line number."""
    return min(place.line for place in places)


def shown(place: Place) -> str:
    """Return the place as "path:line"."""
    return f"{place.path}:{place.line}"
