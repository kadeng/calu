from typing import Any, Protocol, TypeVar
class Shape:
    def draw(self) -> None:
        '''Draw on the current canvas.'''
class Circle(Shape):
    def draw(self) -> None:
        '''Draw on a new canvas.'''
class Square(Shape):
    def draw(self) -> None: pass

import typing as t
from typing import TypeVar as TV
TV2 = t.TypeVar
class Triangle:
    def draw(self) -> None: pass
T1 = t.TypeVar("T1", bound=Shape)
T2 = TV("T2", bound=Shape)
T3 = TV2("T3", Circle, Square)
def use_mod(x: T1): x.draw()
def use_alias(x: T2): x.draw()
def use_constrained(x: T3): x.draw()
def use_pep695[T: (Circle, Square)](x: T): x.draw()
def use_quoted[T: ("Circle", "Square")](x: T): x.draw()
def use_unrelated(x: Triangle): x.draw()
