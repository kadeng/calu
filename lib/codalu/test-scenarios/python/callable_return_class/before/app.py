from collections.abc import Callable as Call
from typing import Callable, TypeVar

import errors
from makers import Maker
from shapes import Base, Lone, Named, Plain, Shape

T = TypeVar("T")


def run(
    none: Callable[[], None],
    shape: Callable[[], Shape],
    plain: Call[[], Plain],
    lone: Callable[[], Lone],
    refused: Callable[[], errors.Refused],
    either: Callable[[], Shape | Lone],
    maybe: Callable[..., Lone | None],
    listed: Callable[[], list[Shape]],
    named: Callable[[], Named],
    abstract: Callable[[], Base],
    typed: Callable[[], type[Lone]],
    generic: Callable[[], T],
    aliased: Maker,
):
    none()
    shape()
    plain()
    lone()
    refused()
    either()
    maybe()
    listed()
    named()
    abstract()
    typed()
    generic()
    aliased()
