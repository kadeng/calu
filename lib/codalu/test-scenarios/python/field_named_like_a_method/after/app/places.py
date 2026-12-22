"""Classes with a field that is named like the method `Row.line`."""

from __future__ import annotations

import typing as t
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from app import kinds
from app.kinds import Count, Later, Number, Speaks

T = t.TypeVar("T")


# Fields that can't hold a function.


@dataclass(frozen=True)
class Place:
    """A place in a file."""

    path: str
    line: int


@dataclass(frozen=True)
class Renamed:
    """The type of the field is a declared alias of `int`."""

    line: Number


@dataclass(frozen=True)
class Maybe:
    """The field may be empty."""

    line: t.Optional[str] = None


@dataclass(frozen=True)
class Holder:
    """The field is an object of the project."""

    line: Place


class Counter:
    """A field without a declaration, only ever a number."""

    def __init__(self, line: int) -> None:
        """Start at a line."""
        self.line = 0
        self.line = line


class Child(Place):
    """Inherits the field."""


@dataclass(frozen=True)
class Found:
    """Containers of places."""

    sure: tuple[Place, ...] = ()
    unclear: list[Place] = field(default_factory=list)


# Fields that can hold a function, or of which nothing is known.


@dataclass
class Hook:
    """The field is a function."""

    line: Callable[[], str]


@dataclass
class Counted:
    """The type of the field is a name that `int` was assigned to, which Codalu doesn't follow."""

    line: Count


@dataclass
class Aliased:
    """The type of the field is an alias of an alias of `Callable`."""

    line: Later


@dataclass
class Either:
    """The field is a number or a function."""

    line: int | kinds.Handler


@dataclass
class Shaped:
    """The type of the field is a protocol that a function satisfies."""

    line: Speaks


@dataclass
class Loose:
    """Anything goes."""

    line: t.Any


@dataclass
class Generic_(t.Generic[T]):
    """The type of the field is chosen by the user of the class."""

    line: T


@dataclass
class Dated:
    """The type of the field comes from a library."""

    line: datetime


@dataclass
class Unknown:
    """The class of the field has a base that isn't known."""

    line: kinds.Foreign


class Empty:
    """A field that only its users fill."""

    def __init__(self) -> None:
        """Start without a line."""
        self.line = None


class Replaced:
    """A number first, then whatever `replace` gets."""

    def __init__(self) -> None:
        """Start at 0."""
        self.line = 0

    def replace(self, line) -> None:
        """Set the line."""
        self.line = line


class ReplacedAbove:
    """The same with the two assignments in the other order."""

    def replace(self, line) -> None:
        """Set the line."""
        self.line = line

    def reset(self) -> None:
        """Go back to 0."""
        self.line = 0


class Dynamic:
    """A class with a fallback for every name."""

    line: int = 0

    def __getattr__(self, name: str) -> t.Any:
        """Return something for any name."""
        return None


@dataclass
class Switch:
    """A number before the edit, and a function after it."""

    line: Callable[[], str]
