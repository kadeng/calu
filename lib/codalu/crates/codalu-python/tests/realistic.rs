//! Integration tests for [`codalu_python::check`] using in-memory Python 3.12+
//! module, `.pyi` stub, and half-written source fixtures. Nothing is imported,
//! executed, or read from disk.

use codalu_python::{Kind, check};

/// A module with the forms of imports, typing, classes, decorators and statements that
/// matter for usage search.
const MODULE: &str = r#"
"""A module with a docstring."""
from __future__ import annotations

import os.path as osp
import typing as t
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import lru_cache, wraps
from typing import TYPE_CHECKING, Any, Generic, Protocol, TypeVar, overload

from . import sibling
from .. import parent as up
from .shapes import *
from .shapes import Circle as C, Shape

if TYPE_CHECKING:
    from .heavy import Heavy

try:
    import ujson as json
except ImportError:
    import json

__all__ = ["Drawable", "Canvas"]

T = TypeVar("T", bound="Shape")
type Pair[K, V] = tuple[K, V]


class Drawable(Protocol):
    def draw(self) -> None: ...


def retry(times: int) -> Callable[[Callable[..., T]], Callable[..., T]]:
    def decorate(function: Callable[..., T]) -> Callable[..., T]:
        @wraps(function)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            return function(*args, **kwargs)
        return wrapper
    return decorate


@dataclass(frozen=True, slots=True)
class Canvas(Generic[T]):
    shapes: list[T] = field(default_factory=list)
    name: "str | None" = None

    class Meta:
        ordering = ("name",)

    @property
    def size(self) -> int:
        return len(self.shapes)

    @size.setter
    def size(self, value: int) -> None: ...

    @classmethod
    def empty(cls) -> "Canvas[T]":
        return cls()

    @staticmethod
    @lru_cache(maxsize=None)
    def default_name() -> str:
        return "canvas"

    @overload
    def get(self, index: int) -> T: ...
    @overload
    def get(self, index: slice) -> list[T]: ...
    def get(self, index):
        return self.shapes[index]

    @retry(times=3)
    async def render(self, *, scale: float = 1.0, **options: t.Any) -> None:
        async with self.lock() as guard, open(osp.join("a", "b")) as handle:
            for shape in self.shapes:
                shape.draw()
            results = [s.area() async for s in self.stream() if s]
        if (count := len(results)) > 10:
            print(f"{count!r:>{10}} shapes {self.name=} {'nested' + f'{count}'}")
        match options:
            case {"mode": "fast" | "slow" as mode, **rest}:
                self.mode = mode
            case [first, *others] if first:
                pass
            case Canvas(shapes=[Circle()]) | None:
                self.shapes[0].draw()
            case _:
                raise ValueError(options) from None

    def __call__(self, shape: T, /, *more: T) -> "Canvas[T]":
        callback = shape.draw
        draw = lambda s=shape: s.draw()
        getattr(shape, "draw")()
        return type(self)([shape, *more])

    def __iter__(self) -> Iterator[T]:
        yield from self.shapes


def first[S: Shape = Circle](items: list[S], *, default: S | None = None) -> S | None:
    global _cache
    def inner():
        nonlocal default
        default = None
    try:
        return items[0]
    except (IndexError, KeyError) as error:
        return default
    finally:
        del inner


class Meta(type):
    def __new__(mcs, name, bases, namespace, **kwargs):
        return super().__new__(mcs, name, bases, namespace)


class Model(Shape, metaclass=Meta, flag=True):
    x: int
    y = z = 0
    a, (b, *c) = 1, (2, 3, 4)
    total: float = 0.0


if __name__ == "__main__":
    Canvas[Circle]([C(1.0)]).render()
"#;

/// A stub file: signatures without bodies.
const STUB: &str = r#"
from typing import overload

class Circle:
    radius: float
    def __init__(self, radius: float = ...) -> None: ...
    @overload
    def scale(self, factor: int) -> Circle: ...
    @overload
    def scale(self, factor: float) -> Circle: ...

def area(shape: Circle) -> float: ...
"#;

/// A file in the middle of an edit: one call is not closed.
const HALF_WRITTEN: &str = r#"
def before(): ...

class Half:
    def method(self):
        return compute(1,

def after(): ...
"#;

/// Verify that `MODULE` parses with no syntax or version errors and reports
/// every class and function in source order, including nested definitions,
/// duplicate names for `@property`/`@size.setter` and `@overload`s, and both
/// `Meta` classes.
#[test]
fn a_realistic_module_parses_clean_and_gives_every_definition() {
    let checked = check(MODULE, Kind::Module);
    assert_eq!(checked.problems, []);
    assert_eq!(checked.unsupported, []);
    assert_eq!(
        checked.definitions,
        [
            "Drawable",
            "draw",
            "retry",
            "decorate",
            "wrapper",
            "Canvas",
            "Meta",
            "size",
            "size",
            "empty",
            "default_name",
            "get",
            "get",
            "get",
            "render",
            "__call__",
            "__iter__",
            "first",
            "inner",
            "Meta",
            "__new__",
            "Model",
        ]
    );
}

/// Verify that `STUB` parses with no syntax errors and retains the class,
/// `__init__`, both `scale` overloads, and the top-level function.
#[test]
fn a_stub_file_parses_clean() {
    let checked = check(STUB, Kind::Stub);
    assert_eq!(checked.problems, []);
    assert_eq!(
        checked.definitions,
        ["Circle", "__init__", "scale", "scale", "area"]
    );
}

/// Verify that an unclosed call in `HALF_WRITTEN` reports a syntax error while
/// Ruff still recovers the definitions before, around, and after the error.
#[test]
fn a_half_written_file_still_gives_the_definitions_around_the_error() {
    let checked = check(HALF_WRITTEN, Kind::Module);
    assert!(!checked.problems.is_empty());
    assert_eq!(checked.definitions, ["before", "Half", "method", "after"]);
}
