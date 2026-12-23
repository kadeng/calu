import typing as t
from typing import Any, cast

from shapes import Circle, Square


class Box:
    item: Square = Square()


def cast_write(b: Box, c: bool, v: Any) -> None:
    if c:
        b.item = cast(Circle, v)
    b.item.draw()


def aliased_cast_write(b: Box, c: bool, v: Any) -> None:
    if c:
        b.item = t.cast("Circle", v)
    b.item.draw()


def annotated_write(b: Box, c: bool, v: Any) -> None:
    if c:
        b.item: Circle = v
    b.item.draw()


def annotated_call_write(b: Box, c: bool) -> None:
    if c:
        b.item: Circle = Circle()
    b.item.draw()


class Own:
    def __init__(self, v: Any) -> None:
        self.item = cast(Circle, v)
        self.other: Circle = v

    def show(self) -> None:
        self.item.draw()
        self.other.draw()


def local_cast(v: Any) -> None:
    item = cast(Circle, v)
    item.draw()
