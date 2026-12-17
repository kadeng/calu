from typing import Any, Protocol, TypeVar
class Shape:
    def draw(self) -> None:
        '''Draw on the current canvas.'''
class Circle(Shape):
    def draw(self) -> None:
        '''Draw on a new canvas.'''
class Square(Shape):
    def draw(self) -> None: pass

from functools import lru_cache
from typing import Callable
Bound=TypeVar("Bound",bound=Shape)
Loose=TypeVar("Loose")
def bound(value:Bound): value.draw()
def loose(value:Loose): value.draw()
def preserves(f:Callable[[],Circle]) -> Callable[[],Circle]: return f
def opaque(f): return f
@preserves
def typed() -> Circle: return Circle()
@opaque
def dynamic() -> Square: return Square()
@lru_cache(maxsize=2)
def cached() -> Circle: return Circle()
def use_typed(): typed().draw()
def use_dynamic(): dynamic().draw()
def use_cached(): cached().draw()
